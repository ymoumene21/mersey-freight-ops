"""Supplier email drafting from verified discrepancies. Nothing here can send anything."""

from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.db.models import Invoice, Supplier
from app.services.discrepancies import Discrepancy, DiscrepancyFilter, filter_discrepancies
from app.services.errors import DomainError, NotFoundError
from app.services.matching import DiscrepancyType
from app.services.money import format_gbp

MAX_INVOICES_PER_EMAIL = 10


class EmailDraft(BaseModel):
    to: str
    supplier: str
    subject: str
    body: str
    invoice_ids: list[str]
    purchase_order_ids: list[str]
    status: str = "draft_not_sent"


def _describe(item: Discrepancy) -> str:
    difference = item.financial_difference_gbp
    match item.type:
        case DiscrepancyType.DUPLICATE:
            earlier = item.actual_value.removeprefix("Repeats ")
            return (
                f"This appears to duplicate an invoice we already hold (our ref {earlier}). "
                f"Amount in question: {format_gbp(difference)}."
            )
        case DiscrepancyType.MISSING_PO:
            reason = (
                f"The purchase order quoted ({item.purchase_order_id}) does not match an order "
                "we have placed with you."
                if item.purchase_order_id
                else "No purchase order is quoted."
            )
            return f"{reason} Amount in question: {format_gbp(difference)}."
        case _:
            direction = "overcharge" if difference > 0 else "undercharge"
            return (
                f"{item.explanation} Expected {item.expected_value}, billed {item.actual_value} "
                f"({direction} of {format_gbp(abs(difference))})."
            )


def _requests(items: list[Discrepancy]) -> list[str]:
    """One concrete request per kind of problem present, in a fixed order."""
    kinds = {d.type for d in items}
    line_level = [d for d in items if d.type in (DiscrepancyType.PRICE, DiscrepancyType.QUANTITY)]
    requests = []
    if any(d.financial_difference_gbp > 0 for d in line_level):
        requests.append(
            "Please issue a credit note for the overcharge, or send evidence that we agreed the "
            "change."
        )
    if any(d.financial_difference_gbp < 0 for d in line_level):
        requests.append("Please confirm the correct price and reissue the invoice if needed.")
    if DiscrepancyType.DUPLICATE in kinds:
        requests.append("Please cancel the duplicate invoice, or explain what it covers.")
    if DiscrepancyType.MISSING_PO in kinds:
        requests.append(
            "Please send the correct purchase order number, or the name of the person who "
            "authorised the work."
        )
    return requests


def draft_supplier_email(session: Session, invoice_ids: list[str]) -> EmailDraft:
    """Draft one email covering outstanding discrepancies on one supplier's invoices."""
    wanted = list(dict.fromkeys(invoice_ids))
    if not 1 <= len(wanted) <= MAX_INVOICES_PER_EMAIL:
        raise DomainError(f"Choose between 1 and {MAX_INVOICES_PER_EMAIL} invoices.")
    invoices = {}
    for invoice_id in wanted:
        invoice = session.get(Invoice, invoice_id)
        if invoice is None:
            raise NotFoundError(f"Invoice {invoice_id} does not exist.")
        invoices[invoice_id] = invoice
    if len({i.supplier_id for i in invoices.values()}) > 1:
        raise DomainError("Those invoices belong to different suppliers. Draft one email each.")

    items = filter_discrepancies(session, DiscrepancyFilter(invoice_ids=frozenset(wanted)))
    clean = [i for i in wanted if i not in {d.invoice_id for d in items}]
    if clean:
        raise DomainError(f"No outstanding discrepancy on {', '.join(clean)}, nothing to raise.")

    supplier = session.get_one(Supplier, invoices[wanted[0]].supplier_id)
    sections = []
    for invoice_id in wanted:
        invoice = invoices[invoice_id]
        heading = (
            f"Your invoice {invoice.supplier_reference} (our ref {invoice_id}), "
            f"dated {invoice.invoice_date:%d %B %Y}, "
            f"purchase order {invoice.po_reference or 'not quoted'}:"
        )
        points = [f"- {_describe(d)}" for d in items if d.invoice_id == invoice_id]
        sections.append("\n".join([heading, *points]))

    plural = len(wanted) > 1
    subject_refs = ", ".join(wanted)
    order_ids = sorted({i.po_reference for i in invoices.values() if i.po_reference})
    subject = f"Invoice {'queries' if plural else 'query'}: {subject_refs}"
    if order_ids and not plural:  # Several of each would make an unreadable subject line.
        subject += f" ({', '.join(order_ids)})"
    body = "\n\n".join(
        [
            f"Dear {supplier.contact_name},",
            f"We have checked the following {supplier.name} "
            f"{'invoices' if plural else 'invoice'} against our purchase orders and need your "
            "help to resolve what we found.",
            *sections,
            "\n".join(_requests(items)),
            "The amounts above exclude VAT. Please reply within five working days.",
            "Kind regards,\nAccounts Payable\nMersey Freight",
        ]
    )
    return EmailDraft(
        to=supplier.email,
        supplier=supplier.name,
        subject=subject,
        body=body,
        invoice_ids=wanted,
        purchase_order_ids=order_ids,
    )
