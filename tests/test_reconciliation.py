from decimal import Decimal

import pytest
from sqlalchemy import select

from app.db.models import Invoice
from app.services.discrepancies import load_discrepancies
from app.services.reconciliation import reconcile


def test_every_invoice_agrees_with_the_matcher(session):
    """The view must never show a different figure from the findings, for any invoice."""
    totals: dict[str, Decimal] = {}
    for d in load_discrepancies(session):
        totals[d.invoice_id] = totals.get(d.invoice_id, Decimal(0)) + d.financial_difference_gbp
    ids = session.scalars(select(Invoice.id)).all()
    assert len(ids) == 53
    for invoice_id in ids:
        view = reconcile(session, invoice_id)
        assert view.difference_gbp == totals.get(invoice_id, 0), invoice_id
        assert sum(line.difference_gbp for line in view.lines) == view.difference_gbp
        assert view.invoice_total_gbp - view.supported_total_gbp == view.difference_gbp


def test_quantity_finding_shows_the_same_remaining_quantity(session):
    for d in load_discrepancies(session):
        if d.type != "quantity_mismatch":
            continue
        view = reconcile(session, d.invoice_id)
        line = next(x for x in view.lines if x.description == d.item)
        remaining = max(0, (line.expected_quantity or 0) - line.billed_before)
        assert d.expected_value.split()[0].replace(",", "") == str(remaining)


@pytest.mark.parametrize(
    ("invoice_id", "basis", "basis_id"),
    [
        ("INV-3032", "order", "PO-2022"),
        ("INV-3010", "invoice", "INV-3004"),
        ("INV-3041", "none", None),
        ("INV-3034", "none", None),
    ],
)
def test_basis_of_comparison(session, invoice_id, basis, basis_id):
    view = reconcile(session, invoice_id)
    assert (view.basis, view.basis_id) == (basis, basis_id)


def test_invoice_endpoint(client):
    body = client.get("/api/invoices/INV-3032").json()
    assert (body["difference_gbp"], body["lines"][0]["expected_quantity"]) == ("1155.00", 40)
    missing = client.get("/api/invoices/INV-1")
    assert missing.status_code == 404
    assert "does not exist" in missing.json()["error"]["message"]
