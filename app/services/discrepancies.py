"""Loads records, runs the matcher and shapes the results for the API, dashboard and agent."""

from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Invoice, InvoiceLine, PurchaseOrder, PurchaseOrderLine, Supplier
from app.services.errors import NotFoundError
from app.services.matching import (
    DiscrepancyType,
    Finding,
    InvoiceRecord,
    LineItem,
    OrderRecord,
    find_discrepancies,
)
from app.services.money import format_gbp, to_pence, to_pounds

StatusFilter = Literal["outstanding", "credited", "all"]


class Discrepancy(BaseModel):
    invoice_id: str
    supplier_id: str
    supplier: str
    supplier_reference: str
    purchase_order_id: str | None
    invoice_date: date
    invoice_status: str
    outstanding: bool
    type: DiscrepancyType
    item: str | None
    expected_value: str
    actual_value: str
    financial_difference_gbp: Decimal
    invoice_difference_gbp: Decimal
    explanation: str
    supplier_note: str | None


class DiscrepancyReport(BaseModel):
    """``matched_*`` describe everything that met the filters; ``items`` may be cut to a limit."""

    matched_count: int
    matched_invoice_count: int
    matched_amount_gbp: Decimal
    returned_count: int
    truncated: bool
    items: list[Discrepancy]


@dataclass(frozen=True)
class DiscrepancyFilter:
    supplier_id: str | None = None
    invoice_ids: frozenset[str] | None = None
    type: DiscrepancyType | None = None
    more_than_gbp: Decimal | None = None
    status: StatusFilter = "outstanding"
    date_from: date | None = None
    date_to: date | None = None


def resolve_supplier(session: Session, query: str) -> Supplier:
    """Find one supplier by ID or by name, accepting a partial name only if it is unambiguous."""
    wanted = query.strip().casefold()
    suppliers = session.scalars(select(Supplier).order_by(Supplier.id)).all()
    exact = [s for s in suppliers if wanted in (s.id.casefold(), s.name.casefold())]
    matches = exact or [s for s in suppliers if wanted and wanted in s.name.casefold()]
    if len(matches) == 1:
        return matches[0]
    options = ", ".join(s.name for s in matches or suppliers)
    problem = "matches more than one supplier" if matches else "does not match any supplier"
    raise NotFoundError(f"'{query}' {problem}. Options: {options}.")


def _line(row: InvoiceLine | PurchaseOrderLine) -> LineItem:
    return LineItem(row.sku, row.description, row.quantity, row.unit_price_pence)


def load_discrepancies(session: Session) -> list[Discrepancy]:
    """Every discrepancy in the database, largest absolute difference first."""
    suppliers = {s.id: s for s in session.scalars(select(Supplier))}
    invoices = {i.id: i for i in session.scalars(select(Invoice))}
    findings = find_discrepancies(
        [
            OrderRecord(o.id, o.supplier_id, tuple(map(_line, o.lines)))
            for o in session.scalars(select(PurchaseOrder))
        ],
        [
            InvoiceRecord(
                i.id,
                i.supplier_id,
                i.supplier_reference,
                i.po_reference,
                i.invoice_date,
                tuple(map(_line, i.lines)),
                credited=i.status == "credited",
            )
            for i in invoices.values()
        ],
    )
    totals: Counter[str] = Counter()
    for f in findings:
        totals[f.invoice_id] += f.difference_pence
    shaped = [
        _shape(f, invoices[f.invoice_id], suppliers[f.supplier_id].name, totals[f.invoice_id])
        for f in findings
    ]
    return sorted(
        shaped, key=lambda d: (-abs(d.financial_difference_gbp), d.invoice_id, d.type, d.item or "")
    )


def _shape(
    finding: Finding, invoice: Invoice, supplier_name: str, invoice_pence: int
) -> Discrepancy:
    def display(value: int | str) -> str:
        if isinstance(value, str):
            return value
        if finding.type is DiscrepancyType.PRICE:
            return f"{format_gbp(to_pounds(value))} per unit"
        return f"{value:,} unit{'' if value == 1 else 's'}"

    return Discrepancy(
        invoice_id=finding.invoice_id,
        supplier_id=finding.supplier_id,
        supplier=supplier_name,
        supplier_reference=invoice.supplier_reference,
        purchase_order_id=finding.po_reference,
        invoice_date=invoice.invoice_date,
        invoice_status=invoice.status,
        outstanding=invoice.status != "credited",
        type=finding.type,
        item=finding.item,
        expected_value=display(finding.expected),
        actual_value=display(finding.actual),
        financial_difference_gbp=to_pounds(finding.difference_pence),
        invoice_difference_gbp=to_pounds(invoice_pence),
        explanation=finding.explanation,
        supplier_note=invoice.supplier_note,
    )


def _matches(item: Discrepancy, wanted: DiscrepancyFilter) -> bool:
    return (
        (wanted.supplier_id is None or item.supplier_id == wanted.supplier_id)
        and (wanted.invoice_ids is None or item.invoice_id in wanted.invoice_ids)
        and (wanted.type is None or item.type is wanted.type)
        and (
            wanted.more_than_gbp is None
            or to_pence(abs(item.financial_difference_gbp)) > to_pence(wanted.more_than_gbp)
        )
        and (wanted.status == "all" or item.outstanding == (wanted.status == "outstanding"))
        and (wanted.date_from is None or item.invoice_date >= wanted.date_from)
        and (wanted.date_to is None or item.invoice_date <= wanted.date_to)
    )


def filter_discrepancies(session: Session, wanted: DiscrepancyFilter) -> list[Discrepancy]:
    return [d for d in load_discrepancies(session) if _matches(d, wanted)]


def amount_affected(items: list[Discrepancy]) -> Decimal:
    """Sum of absolute differences, so under-billing does not hide over-billing."""
    return sum((abs(d.financial_difference_gbp) for d in items), Decimal("0.00"))


def report(session: Session, wanted: DiscrepancyFilter, limit: int) -> DiscrepancyReport:
    """Unknown IDs are an error: "no discrepancies" would suggest the record exists and is fine."""
    if wanted.supplier_id and session.get(Supplier, wanted.supplier_id) is None:
        raise NotFoundError(f"Supplier {wanted.supplier_id} does not exist.")
    for invoice_id in wanted.invoice_ids or ():
        if session.get(Invoice, invoice_id) is None:
            raise NotFoundError(f"Invoice {invoice_id} does not exist.")
    matched = filter_discrepancies(session, wanted)
    return DiscrepancyReport(
        matched_count=len(matched),
        matched_invoice_count=len({d.invoice_id for d in matched}),
        matched_amount_gbp=amount_affected(matched),
        returned_count=min(len(matched), limit),
        truncated=len(matched) > limit,
        items=matched[:limit],
    )
