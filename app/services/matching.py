"""Invoice to purchase order matching. Pure functions: no database, no framework, no LLM.

Rules, in order. The first of 1 and 2 that applies is the only finding for that invoice.

1. duplicate_invoice: an earlier invoice from the same supplier has the same reference (ignoring
   case, punctuation and leading zeros), or bills the same order with identical lines when
   nothing is left to bill on it. The whole invoice is at risk.
2. missing_purchase_order: no order is quoted, it does not exist, or it belongs to another
   supplier. The whole invoice is at risk.
3. quantity_mismatch: a line bills more than the quantity still unbilled on the order, or an item
   that was never ordered. Billing less is a normal part invoice and is not flagged.
4. price_mismatch: a line's unit price differs from the order, in either direction.

For rules 3 and 4 the differences on an invoice add up exactly to (amount billed - amount the
order supports), so nothing is counted twice when a line has both problems.

A credited invoice is still checked, but it uses up no quantity and is not an original. The
supplier can therefore bill again correctly after issuing a credit.
"""

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from enum import StrEnum


class DiscrepancyType(StrEnum):
    PRICE = "price_mismatch"
    QUANTITY = "quantity_mismatch"
    DUPLICATE = "duplicate_invoice"
    MISSING_PO = "missing_purchase_order"


@dataclass(frozen=True)
class LineItem:
    sku: str
    description: str
    quantity: int
    unit_price_pence: int

    @property
    def total_pence(self) -> int:
        return self.quantity * self.unit_price_pence


@dataclass(frozen=True)
class OrderRecord:
    id: str
    supplier_id: str
    lines: tuple[LineItem, ...]


@dataclass(frozen=True)
class InvoiceRecord:
    id: str
    supplier_id: str
    reference: str
    po_reference: str | None
    invoice_date: date
    lines: tuple[LineItem, ...]
    credited: bool = False

    @property
    def total_pence(self) -> int:
        return sum(line.total_pence for line in self.lines)


@dataclass(frozen=True)
class Finding:
    """One discrepancy. ``expected``/``actual`` are pence for prices and units for quantities;
    for whole-invoice findings they are text, because there is no single number to compare."""

    invoice_id: str
    supplier_id: str
    po_reference: str | None
    type: DiscrepancyType
    expected: int | str
    actual: int | str
    difference_pence: int
    explanation: str
    sku: str | None = None
    item: str | None = None


def normalise_reference(reference: str) -> str:
    """'07/2040', '07-2040' and ' 7 2040 ' are the same document to an accounts clerk."""
    parts = re.findall(r"[a-z]+|\d+", reference.casefold())
    return "-".join(part.lstrip("0") or "0" for part in parts)


def find_discrepancies(
    orders: Iterable[OrderRecord], invoices: Iterable[InvoiceRecord]
) -> list[Finding]:
    """Match every invoice, oldest first so the original is accepted before its duplicate."""
    orders_by_reference = {normalise_reference(order.id): order for order in orders}
    seen_references: dict[tuple[str, str], str] = {}
    accepted: dict[str, list[InvoiceRecord]] = defaultdict(list)
    findings: list[Finding] = []

    for invoice in sorted(invoices, key=lambda i: (i.invoice_date, i.id)):
        quoted = orders_by_reference.get(normalise_reference(invoice.po_reference or ""))
        order = quoted if quoted and quoted.supplier_id == invoice.supplier_id else None

        reference_key = (invoice.supplier_id, normalise_reference(invoice.reference))
        original = seen_references.get(reference_key)
        if original is None and order:
            original = _repeat_of(invoice, order, accepted[order.id])
        if original:
            findings.append(
                _whole_invoice_finding(
                    invoice,
                    DiscrepancyType.DUPLICATE,
                    expected="One invoice",
                    actual=f"Repeats {original}",
                    explanation=f"{invoice.id} bills again for what {original} already covers.",
                )
            )
            continue
        if not invoice.credited:
            seen_references[reference_key] = invoice.id

        if order is None:
            findings.append(_missing_order_finding(invoice, quoted))
            continue
        findings.extend(_line_findings(invoice, order, accepted[order.id]))
        if not invoice.credited:
            accepted[order.id].append(invoice)

    return findings


def _billed_quantity(invoices: Iterable[InvoiceRecord], sku: str) -> int:
    return sum(line.quantity for inv in invoices for line in inv.lines if line.sku == sku)


def _repeat_of(
    invoice: InvoiceRecord, order: OrderRecord, earlier: list[InvoiceRecord]
) -> str | None:
    """Return an earlier identical invoice, but only if the order is used up for these items."""
    ordered = {line.sku: line.quantity for line in order.lines}
    if any(
        _billed_quantity(earlier, line.sku) < ordered.get(line.sku, 0) for line in invoice.lines
    ):
        return None
    return next((e.id for e in earlier if set(e.lines) == set(invoice.lines)), None)


def _whole_invoice_finding(
    invoice: InvoiceRecord, kind: DiscrepancyType, *, expected: str, actual: str, explanation: str
) -> Finding:
    return Finding(
        invoice_id=invoice.id,
        supplier_id=invoice.supplier_id,
        po_reference=invoice.po_reference,
        type=kind,
        expected=expected,
        actual=actual,
        difference_pence=invoice.total_pence,
        explanation=explanation,
    )


def _missing_order_finding(invoice: InvoiceRecord, quoted: OrderRecord | None) -> Finding:
    if not invoice.po_reference:
        actual = "No order quoted"
        explanation = f"{invoice.id} does not quote a purchase order."
    elif quoted:
        actual = f"{invoice.po_reference} belongs to another supplier"
        explanation = f"{invoice.id} quotes {invoice.po_reference}, placed with another supplier."
    else:
        actual = f"{invoice.po_reference} not found"
        explanation = f"{invoice.id} quotes {invoice.po_reference}, which does not exist."
    return _whole_invoice_finding(
        invoice,
        DiscrepancyType.MISSING_PO,
        expected="Valid purchase order",
        actual=actual,
        explanation=explanation,
    )


def _line_findings(
    invoice: InvoiceRecord, order: OrderRecord, earlier: list[InvoiceRecord]
) -> list[Finding]:
    ordered = {line.sku: line for line in order.lines}
    findings = []

    def add(
        line: LineItem,
        kind: DiscrepancyType,
        *,
        expected: int,
        actual: int,
        difference_pence: int,
        explanation: str,
    ) -> None:
        findings.append(
            Finding(
                invoice_id=invoice.id,
                supplier_id=invoice.supplier_id,
                po_reference=invoice.po_reference,
                type=kind,
                sku=line.sku,
                item=line.description,
                expected=expected,
                actual=actual,
                difference_pence=difference_pence,
                explanation=explanation,
            )
        )

    for line in invoice.lines:
        agreed = ordered.get(line.sku)
        if agreed is None:
            add(
                line,
                DiscrepancyType.QUANTITY,
                expected=0,
                actual=line.quantity,
                difference_pence=line.total_pence,
                explanation=f"{line.description} was not on {order.id}.",
            )
            continue

        remaining = max(0, agreed.quantity - _billed_quantity(earlier, line.sku))
        excess = line.quantity - remaining
        if excess > 0:
            add(
                line,
                DiscrepancyType.QUANTITY,
                expected=remaining,
                actual=line.quantity,
                difference_pence=excess * agreed.unit_price_pence,
                explanation=f"{line.description}: billed {excess} more than {order.id} allows.",
            )
        price_gap = line.unit_price_pence - agreed.unit_price_pence
        if price_gap:
            direction = "above" if price_gap > 0 else "below"
            add(
                line,
                DiscrepancyType.PRICE,
                expected=agreed.unit_price_pence,
                actual=line.unit_price_pence,
                difference_pence=price_gap * line.quantity,
                explanation=f"{line.description}: unit price is {direction} the {order.id} price.",
            )
    return findings
