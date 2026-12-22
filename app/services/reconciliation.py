"""One invoice set out line by line against what it should match, for the reconciliation view.

The matching rules live in ``matching``. This module only lays out the figures they used, and the
tests check that its difference always equals the sum of the findings.
"""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Delivery, Invoice, InvoiceLine, PurchaseOrder, Supplier
from app.services.discrepancies import Discrepancy, load_discrepancies
from app.services.errors import NotFoundError
from app.services.matching import DiscrepancyType, normalise_reference
from app.services.money import to_pounds

WHOLE_INVOICE = (DiscrepancyType.DUPLICATE, DiscrepancyType.MISSING_PO)


class DeliveryRecord(BaseModel):
    promised_date: date
    delivered_date: date | None
    days_late: int | None


class ReconciledLine(BaseModel):
    """``expected_*`` come from the order, or from the original invoice for a duplicate."""

    description: str
    expected_quantity: int | None
    billed_before: int
    quantity: int
    expected_price_gbp: Decimal | None
    price_gbp: Decimal
    amount_gbp: Decimal
    difference_gbp: Decimal


class Reconciliation(BaseModel):
    invoice_id: str
    supplier_id: str
    supplier: str
    supplier_reference: str
    invoice_date: date
    invoice_status: str
    outstanding: bool
    supplier_note: str | None
    quoted_order: str | None
    order_date: date | None
    deliveries: list[DeliveryRecord]
    basis: Literal["order", "invoice", "none"]
    basis_id: str | None
    lines: list[ReconciledLine]
    invoice_total_gbp: Decimal
    supported_total_gbp: Decimal
    difference_gbp: Decimal
    findings: list[Discrepancy]


def _find_order(session: Session, invoice: Invoice) -> PurchaseOrder | None:
    wanted = normalise_reference(invoice.po_reference or "")
    orders = session.scalars(
        select(PurchaseOrder).where(PurchaseOrder.supplier_id == invoice.supplier_id)
    )
    return next((o for o in orders if normalise_reference(o.id) == wanted), None)


def _billed_before(
    session: Session, invoice: Invoice, order: PurchaseOrder, rejected: set[str]
) -> dict[str, int]:
    """Quantities already used up by earlier invoices that the matcher accepted."""
    billed: dict[str, int] = {}
    same_supplier = select(Invoice).where(
        Invoice.supplier_id == invoice.supplier_id, Invoice.status != "credited"
    )
    for other in session.scalars(same_supplier):
        earlier = (other.invoice_date, other.id) < (invoice.invoice_date, invoice.id)
        same_order = normalise_reference(other.po_reference or "") == normalise_reference(order.id)
        if earlier and same_order and other.id not in rejected:
            for line in other.lines:
                billed[line.sku] = billed.get(line.sku, 0) + line.quantity
    return billed


def reconcile(session: Session, invoice_id: str) -> Reconciliation:
    invoice = session.get(Invoice, invoice_id)
    if invoice is None:
        raise NotFoundError(f"Invoice {invoice_id} does not exist.")
    every = load_discrepancies(session)
    findings = [d for d in every if d.invoice_id == invoice_id]
    whole = next((d for d in findings if d.type in WHOLE_INVOICE), None)
    order = _find_order(session, invoice)

    expected: dict[str, tuple[int, int]] = {}
    before: dict[str, int] = {}
    basis: Literal["order", "invoice", "none"] = "none"
    basis_id = None
    if whole and whole.type is DiscrepancyType.DUPLICATE:
        original = session.get_one(Invoice, whole.actual_value.removeprefix("Repeats "))
        basis, basis_id = "invoice", original.id
        expected = {x.sku: (x.quantity, x.unit_price_pence) for x in original.lines}
    elif order and not whole:
        basis, basis_id = "order", order.id
        expected = {x.sku: (x.quantity, x.unit_price_pence) for x in order.lines}
        rejected = {d.invoice_id for d in every if d.type in WHOLE_INVOICE}
        before = _billed_before(session, invoice, order, rejected)

    def supported_pence(line: InvoiceLine) -> int:
        """What the order still allows for this line. A rejected invoice is not supported at all."""
        if basis != "order" or line.sku not in expected:
            return 0
        ordered, price = expected[line.sku]
        return min(line.quantity, max(0, ordered - before.get(line.sku, 0))) * price

    lines = []
    total = supported_total = 0
    for line in invoice.lines:
        amount, supported = line.quantity * line.unit_price_pence, supported_pence(line)
        total, supported_total = total + amount, supported_total + supported
        quantity, price = expected.get(line.sku, (None, None))
        lines.append(
            ReconciledLine(
                description=line.description,
                expected_quantity=quantity,
                billed_before=before.get(line.sku, 0),
                quantity=line.quantity,
                expected_price_gbp=None if price is None else to_pounds(price),
                price_gbp=to_pounds(line.unit_price_pence),
                amount_gbp=to_pounds(amount),
                difference_gbp=to_pounds(amount - supported),
            )
        )

    deliveries = (
        session.scalars(
            select(Delivery)
            .where(Delivery.purchase_order_id == order.id)
            .order_by(Delivery.promised_date)
        )
        if order
        else ()
    )
    return Reconciliation(
        invoice_id=invoice.id,
        supplier_id=invoice.supplier_id,
        supplier=session.get_one(Supplier, invoice.supplier_id).name,
        supplier_reference=invoice.supplier_reference,
        invoice_date=invoice.invoice_date,
        invoice_status=invoice.status,
        outstanding=invoice.status != "credited",
        supplier_note=invoice.supplier_note,
        quoted_order=invoice.po_reference,
        order_date=order.order_date if order else None,
        deliveries=[
            DeliveryRecord(
                promised_date=d.promised_date,
                delivered_date=d.delivered_date,
                days_late=max(0, (d.delivered_date - d.promised_date).days)
                if d.delivered_date
                else None,
            )
            for d in deliveries
        ],
        basis=basis,
        basis_id=basis_id,
        lines=lines,
        invoice_total_gbp=to_pounds(total),
        supported_total_gbp=to_pounds(supported_total),
        difference_gbp=to_pounds(total - supported_total),
        findings=findings,
    )
