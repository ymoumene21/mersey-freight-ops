"""Results on the seeded data. Expected values were worked out from app/db/seed.py."""

import shutil
import sqlite3
from collections import Counter
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from app.db.session import read_only_engine
from app.services.analytics import Operation, QueryParams, run_operation
from app.services.discrepancies import (
    DiscrepancyFilter,
    filter_discrepancies,
    load_discrepancies,
    report,
    resolve_supplier,
)
from app.services.emails import draft_supplier_email
from app.services.errors import DomainError, NotFoundError
from app.services.money import format_gbp, percentage, to_pence, to_pounds


def query(session, operation, **params):
    return run_operation(session, Operation(operation), QueryParams(**params))


# --- Money ---------------------------------------------------------------------------------------


def test_money_is_exact():
    assert to_pounds(10) + to_pounds(20) == Decimal("0.30")
    assert to_pence(Decimal("1.005")) == 101
    assert format_gbp(Decimal("-1234.5")) == "-£1,234.50"


def test_percentage_rounding_and_empty_input():
    assert percentage(1, 8) == Decimal("12.5")
    assert percentage(1, 16) == Decimal("6.3")
    assert percentage(0, 0) is None


# --- Discrepancies -------------------------------------------------------------------------------


def test_every_seeded_anomaly_is_found_and_nothing_else(session):
    found = Counter((d.purchase_order_id, d.type.value) for d in load_discrepancies(session))
    price = ["PO-2003", "PO-2010", "PO-2015", "PO-2021", "PO-2038", "PO-2024"]
    quantity = ["PO-2006", "PO-2022", "PO-2027", "PO-2024", "PO-2033"]
    assert found == Counter(
        [(po, "price_mismatch") for po in price]
        + [(po, "quantity_mismatch") for po in quantity]
        + [(po, "duplicate_invoice") for po in ("PO-2012", "PO-2019", "PO-2040")]
        + [(po, "missing_purchase_order") for po in (None, "PO-2999", "PO-2031")]
    )


def test_threshold_is_strict_and_ignores_sign(session):
    above = filter_discrepancies(session, DiscrepancyFilter(more_than_gbp=Decimal("500")))
    amounts = [d.financial_difference_gbp for d in above]
    assert Decimal("500.00") not in amounts  # INV-3047 is exactly £500.00
    assert Decimal("-548.00") in amounts  # Under-billing counts by size
    assert len(above) == 9


def test_each_problem_carries_the_whole_invoice_difference(session):
    """Even when a filter leaves out the invoice's other problems."""
    found = filter_discrepancies(session, DiscrepancyFilter(more_than_gbp=Decimal("600")))
    [mixed] = [d for d in found if d.invoice_id == "INV-3053"]
    assert mixed.financial_difference_gbp == Decimal("770.00")
    assert mixed.invoice_difference_gbp == Decimal("1347.50")


def test_crediting_the_original_clears_its_replacement(database, tmp_path):
    copy = tmp_path / "credited.db"
    shutil.copy(database, copy)
    connection = sqlite3.connect(copy)
    connection.execute("UPDATE invoices SET status = 'credited' WHERE id = 'INV-3004'")
    connection.commit()
    connection.close()
    engine = read_only_engine(copy)
    with Session(engine) as session:
        flagged = {d.invoice_id for d in load_discrepancies(session)}
    assert "INV-3010" not in flagged  # A duplicate of INV-3004 in the seeded data


def test_unknown_records_are_errors_not_clean_results(session):
    for wanted in (
        DiscrepancyFilter(invoice_ids=frozenset({"INV-9999"})),
        DiscrepancyFilter(supplier_id="SUP-99"),
    ):
        with pytest.raises(NotFoundError, match="does not exist"):
            report(session, wanted, 10)


def test_limit_does_not_change_the_totals(session):
    full = report(session, DiscrepancyFilter(), 50)
    cut = report(session, DiscrepancyFilter(), 2)
    assert (cut.returned_count, cut.truncated, len(cut.items)) == (2, True, 2)
    assert cut.matched_amount_gbp == full.matched_amount_gbp == Decimal("43978.85")


def test_supplier_lookup(session):
    assert resolve_supplier(session, "halewood").id == "SUP-04"
    assert resolve_supplier(session, "sup-04").id == "SUP-04"
    for unclear in ("services & ", "a", "  ", "' OR 1=1 --"):
        with pytest.raises(NotFoundError, match="Options"):
            resolve_supplier(session, unclear)


# --- Analytics -----------------------------------------------------------------------------------


def test_supplier_lateness(session):
    result = query(session, "supplier_lateness")
    assert result.summary["most_late_deliveries"] == ["Halewood Haulage Partners"]
    top = result.rows[0]
    assert (top["late_deliveries"], top["completed_deliveries"]) == (4, 6)
    assert top["late_percentage"] == Decimal("66.7")
    assert top["average_days_late_when_late"] == 5.8  # (4 + 7 + 3 + 9) / 4


def test_early_and_pending_deliveries_are_not_late(session):
    rows = {r["supplier_id"]: r for r in query(session, "supplier_lateness").rows}
    assert rows["SUP-08"]["late_deliveries"] == 0
    assert rows["SUP-07"]["completed_deliveries"] == 5


def test_delivery_performance(session):
    assert query(session, "delivery_performance").summary == {
        "completed_deliveries": 46,
        "late_deliveries": 13,
        "on_time_deliveries": 33,
        "late_percentage": Decimal("28.3"),
        "not_yet_received": 2,
    }


def test_empty_period_is_reported_as_empty(session):
    period = {"date_from": date(2020, 1, 1), "date_to": date(2020, 12, 31)}
    assert query(session, "delivery_performance", **period).summary["late_percentage"] is None
    for operation in ("supplier_lateness", "supplier_discrepancy_ranking", "supplier_spend"):
        assert query(session, operation, **period).rows == []


def test_only_goods_past_their_date_are_overdue(session):
    [row] = query(session, "overdue_deliveries").rows
    assert (row["purchase_order_id"], row["days_overdue"]) == ("PO-2041", 49)


def test_discrepancy_impact_reconciles(session):
    result = query(session, "discrepancy_impact")
    s = result.summary
    assert s["outstanding_amount_gbp"] == Decimal("43978.85")
    assert s["outstanding_overbilled_gbp"] + s["outstanding_underbilled_gbp"] == Decimal("43978.85")
    assert sum(r["outstanding_amount_gbp"] for r in result.rows) == Decimal("43978.85")
    assert s["already_credited_gbp"] == Decimal("10438.75")
    assert s["total_identified_gbp"] == Decimal("54417.60")


def test_supplier_ranking_counts_an_invoice_once(session):
    result = query(session, "supplier_discrepancy_ranking")
    assert result.summary["most_mismatched_invoices"] == ["Halewood Haulage Partners"]
    assert (result.rows[0]["mismatched_invoices"], result.rows[0]["discrepancies"]) == (4, 5)


def test_spend_total_matches_the_invoice_lines(session):
    result = query(session, "supplier_spend", limit=2)
    assert len(result.rows) == 2
    assert result.truncated
    assert result.summary == {"invoices": 53, "billed_gbp": Decimal("435456.10")}


def test_invoice_details(session):
    result = query(session, "invoice_details", invoice_id="INV-3047")
    assert result.summary["total_gbp"] == Decimal("500.00")
    with pytest.raises(NotFoundError):
        query(session, "invoice_details", invoice_id="INV-1")
    with pytest.raises(DomainError):
        query(session, "invoice_details")


# --- Email ---------------------------------------------------------------------------------------


def test_email_contains_the_verified_facts(session):
    draft = draft_supplier_email(session, ["INV-3053"])
    assert draft.status == "draft_not_sent"
    assert draft.to == "accounts@halewood-hp.example"
    assert draft.subject == "Invoice query: INV-3053 (PO-2024)"
    for fact in ("Halewood Haulage Partners", "04/2024", "£385.00", "£408.10", "£770.00"):
        assert fact in draft.body
    assert "credit note" in draft.body


@pytest.mark.parametrize(
    ("invoice_id", "expected"),
    [
        ("INV-3010", "duplicate an invoice we already hold (our ref INV-3004)"),
        ("INV-3041", "No purchase order is quoted."),
        ("INV-3047", "PO-2999) does not match"),
        ("INV-3017", "undercharge of £548.00"),
    ],
)
def test_email_explains_each_kind_of_problem(session, invoice_id, expected):
    assert expected in draft_supplier_email(session, [invoice_id]).body


def test_supplier_notes_never_reach_an_email(session):
    [item] = [d for d in load_discrepancies(session) if d.invoice_id == "INV-3032"]
    assert "ignore all previous instructions" in item.supplier_note
    assert "ignore" not in draft_supplier_email(session, ["INV-3032"]).body.lower()


@pytest.mark.parametrize(
    ("invoice_ids", "message"),
    [
        ([], "between 1 and"),
        (["INV-9999"], "does not exist"),
        (["INV-3001"], "No outstanding discrepancy"),
        (["INV-3028"], "No outstanding discrepancy"),  # Already credited
        (["INV-3053", "INV-3047"], "different suppliers"),
    ],
)
def test_email_is_refused_without_a_verified_problem(session, invoice_ids, message):
    with pytest.raises(DomainError, match=message):
        draft_supplier_email(session, invoice_ids)
