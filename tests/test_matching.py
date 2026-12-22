"""Matching rules, on hand-built records with no database."""

from datetime import date

import pytest

from app.services.matching import (
    DiscrepancyType,
    InvoiceRecord,
    LineItem,
    OrderRecord,
    find_discrepancies,
    normalise_reference,
)

ORDER = OrderRecord(
    "PO-1", "S1", (LineItem("A", "Widget", 100, 250), LineItem("B", "Gadget", 10, 1999))
)
CORRECT = ORDER.lines


def invoice(number: int, lines: tuple[LineItem, ...] = CORRECT, **overrides) -> InvoiceRecord:
    values = {
        "id": f"INV-{number}",
        "supplier_id": "S1",
        "reference": f"REF {number}",
        "po_reference": "PO-1",
        "invoice_date": date(2026, 1, number),
        "lines": lines,
    }
    return InvoiceRecord(**(values | overrides))


def run(*invoices: InvoiceRecord):
    return find_discrepancies([ORDER], invoices)


def test_correct_invoice_has_no_findings():
    assert run(invoice(1)) == []


@pytest.mark.parametrize(("billed", "difference"), [(263, 1300), (240, -1000)])
def test_price_mismatch_in_either_direction(billed, difference):
    [finding] = run(invoice(1, (LineItem("A", "Widget", 100, billed),)))
    assert finding.type is DiscrepancyType.PRICE
    assert (finding.expected, finding.actual) == (250, billed)
    assert finding.difference_pence == difference


def test_overbilled_quantity_is_valued_at_the_agreed_price():
    [finding] = run(invoice(1, (LineItem("A", "Widget", 104, 250),)))
    assert finding.type is DiscrepancyType.QUANTITY
    assert (finding.expected, finding.actual, finding.difference_pence) == (100, 104, 1000)


def test_two_problems_on_one_line_add_up_to_the_true_overcharge():
    findings = run(invoice(1, (LineItem("A", "Widget", 110, 300),)))
    assert {f.type for f in findings} == {DiscrepancyType.QUANTITY, DiscrepancyType.PRICE}
    assert sum(f.difference_pence for f in findings) == 110 * 300 - 100 * 250


def test_item_that_was_never_ordered():
    [finding] = run(invoice(1, (LineItem("Z", "Mystery fee", 2, 500),)))
    assert finding.type is DiscrepancyType.QUANTITY
    assert (finding.expected, finding.actual, finding.difference_pence) == (0, 2, 1000)


def test_identical_part_invoices_within_the_order_are_not_flagged():
    half = (LineItem("A", "Widget", 50, 250),)
    assert run(invoice(1, half), invoice(2, half)) == []


def test_part_invoices_that_exceed_the_order_together():
    findings = run(
        invoice(1, (LineItem("A", "Widget", 60, 250),)),
        invoice(2, (LineItem("A", "Widget", 50, 250),)),
    )
    [finding] = findings
    assert finding.invoice_id == "INV-2"
    assert (finding.expected, finding.actual, finding.difference_pence) == (40, 50, 2500)


@pytest.mark.parametrize("reference", ["REF 1", "ref-1", "REF/001"])
def test_duplicate_by_reference_flags_only_the_later_invoice(reference):
    [finding] = run(invoice(2, reference=reference), invoice(1))
    assert finding.type is DiscrepancyType.DUPLICATE
    assert finding.invoice_id == "INV-2"
    assert finding.actual == "Repeats INV-1"
    assert finding.difference_pence == 100 * 250 + 10 * 1999


def test_duplicate_by_content_with_a_new_reference():
    [finding] = run(invoice(1), invoice(2, tuple(reversed(CORRECT))))
    assert finding.type is DiscrepancyType.DUPLICATE


def test_same_reference_from_another_supplier_is_not_a_duplicate():
    [finding] = run(invoice(1), invoice(2, reference="REF 1", supplier_id="S2", po_reference=None))
    assert finding.type is DiscrepancyType.MISSING_PO


def test_duplicate_takes_precedence_over_missing_order():
    findings = run(invoice(1, po_reference=None), invoice(2, reference="REF 1", po_reference=None))
    assert [f.type for f in findings] == [DiscrepancyType.MISSING_PO, DiscrepancyType.DUPLICATE]


@pytest.mark.parametrize(
    ("overrides", "actual"),
    [
        ({"po_reference": None}, "No order quoted"),
        ({"po_reference": "PO-9"}, "PO-9 not found"),
        ({"supplier_id": "S2"}, "PO-1 belongs to another supplier"),
    ],
)
def test_missing_purchase_order(overrides, actual):
    [finding] = run(invoice(1, **overrides))
    assert finding.type is DiscrepancyType.MISSING_PO
    assert finding.actual == actual
    assert finding.difference_pence == 100 * 250 + 10 * 1999


def test_reference_normalisation_keeps_distinct_numbers_apart():
    assert normalise_reference("07/2040") == normalise_reference(" 7-2040 ")
    assert normalise_reference("07/2040") != normalise_reference("072040")
    assert normalise_reference("1/11") != normalise_reference("11/1")


def test_a_credited_invoice_can_be_billed_again_correctly():
    wrong = invoice(1, (LineItem("A", "Widget", 100, 300),), credited=True)
    corrected = invoice(2, (LineItem("A", "Widget", 100, 250),), reference="REF 1")
    assert [f.invoice_id for f in run(wrong, corrected)] == ["INV-1"]


def test_an_identical_invoice_on_a_part_billed_order_is_a_quantity_mismatch():
    lines = (LineItem("A", "Widget", 60, 250),)
    [finding] = run(invoice(1, lines), invoice(2, lines))
    assert finding.type is DiscrepancyType.QUANTITY
    assert (finding.expected, finding.difference_pence) == (40, 20 * 250)


@pytest.mark.parametrize("written", ["po-1", "PO 1", " PO-0001 "])
def test_order_references_are_matched_however_they_were_typed(written):
    assert run(invoice(1, po_reference=written)) == []
