"""The fixed catalogue of analytical questions.

There is no free-form SQL. Callers choose an operation by name and supply typed parameters, which
only ever reach the database as bound values.
"""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel
from sqlalchemy import ColumnElement, Integer, Select, case, func, select
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import InstrumentedAttribute, Session
from sqlalchemy.sql.compiler import SQLCompiler
from sqlalchemy.sql.functions import FunctionElement

from app.db.models import Delivery, Invoice, InvoiceLine, PurchaseOrder, Supplier
from app.db.seed import DATA_AS_OF
from app.services.discrepancies import (
    Discrepancy,
    DiscrepancyFilter,
    amount_affected,
    filter_discrepancies,
)
from app.services.errors import DomainError, NotFoundError
from app.services.money import percentage, to_pounds


class Operation(StrEnum):
    SUPPLIER_LATENESS = "supplier_lateness"
    DELIVERY_PERFORMANCE = "delivery_performance"
    OVERDUE_DELIVERIES = "overdue_deliveries"
    DISCREPANCY_IMPACT = "discrepancy_impact"
    SUPPLIER_DISCREPANCY_RANKING = "supplier_discrepancy_ranking"
    SUPPLIER_SPEND = "supplier_spend"
    INVOICE_DETAILS = "invoice_details"


@dataclass(frozen=True)
class QueryParams:
    supplier_id: str | None = None
    invoice_id: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    limit: int = 10


class QueryResult(BaseModel):
    operation: Operation
    definition: str
    summary: dict[str, Any]
    rows: list[dict[str, Any]]
    truncated: bool = False


def _bounds(column: InstrumentedAttribute[date], params: QueryParams) -> list[ColumnElement[bool]]:
    bounds = []
    if params.date_from:
        bounds.append(column >= params.date_from)
    if params.date_to:
        bounds.append(column <= params.date_to)
    return bounds


def _result(
    operation: Operation,
    definition: str,
    summary: dict[str, Any],
    rows: list[dict[str, Any]],
    limit: int,
) -> QueryResult:
    return QueryResult(
        operation=operation,
        definition=definition,
        summary=summary,
        rows=rows[:limit],
        truncated=len(rows) > limit,
    )


class _DaysBetween(FunctionElement[int]):
    """Whole days from the second date to the first. The databases spell this differently."""

    type = Integer()
    inherit_cache = True


@compiles(_DaysBetween, "postgresql")
def _postgres_days(element: _DaysBetween, compiler: SQLCompiler, **kw: Any) -> str:
    later, earlier = (compiler.process(c, **kw) for c in element.clauses)
    return f"({later} - {earlier})"


@compiles(_DaysBetween, "sqlite")
def _sqlite_days(element: _DaysBetween, compiler: SQLCompiler, **kw: Any) -> str:
    later, earlier = (compiler.process(c, **kw) for c in element.clauses)
    return f"(julianday({later}) - julianday({earlier}))"


_LATE = Delivery.delivered_date > Delivery.promised_date
_DAYS_LATE = _DaysBetween(Delivery.delivered_date, Delivery.promised_date)
_LATE_DEFINITION = (
    "A delivery is late when it arrived after its promised date, with no grace period. Only "
    "completed deliveries count, so goods still awaited are not included."
)


def _delivery_scope(statement: Select, params: QueryParams) -> Select:
    statement = statement.where(*_bounds(Delivery.promised_date, params))
    if params.supplier_id:
        statement = statement.where(PurchaseOrder.supplier_id == params.supplier_id)
    return statement


def supplier_lateness(session: Session, params: QueryParams) -> QueryResult:
    late_count = func.sum(case((_LATE, 1), else_=0))
    statement = _delivery_scope(
        select(
            Supplier.id,
            Supplier.name,
            func.count(Delivery.id),
            late_count,
            func.avg(case((_LATE, _DAYS_LATE))),
        )
        .join(PurchaseOrder, PurchaseOrder.supplier_id == Supplier.id)
        .join(Delivery, Delivery.purchase_order_id == PurchaseOrder.id)
        .where(Delivery.delivered_date.is_not(None))
        .group_by(Supplier.id, Supplier.name),
        params,
    )
    rows: list[dict[str, Any]] = [
        {
            "supplier_id": supplier_id,
            "supplier": name,
            "completed_deliveries": completed,
            "late_deliveries": late,
            "late_percentage": percentage(late, completed),
            "average_days_late_when_late": round(float(average or 0), 1),
        }
        for supplier_id, name, completed, late, average in session.execute(statement)
    ]
    rows.sort(key=lambda r: (-r["late_deliveries"], -r["late_percentage"], r["supplier"]))
    most = rows[0]["late_deliveries"] if rows else 0
    highest_rate = max((r["late_percentage"] for r in rows), default=Decimal(0))
    return _result(
        Operation.SUPPLIER_LATENESS,
        f"{_LATE_DEFINITION} Ranked by number of late deliveries, then by late percentage.",
        {
            "most_late_deliveries": [
                r["supplier"] for r in rows if most and r["late_deliveries"] == most
            ],
            "highest_late_percentage": [
                r["supplier"] for r in rows if highest_rate and r["late_percentage"] == highest_rate
            ],
        },
        rows,
        params.limit,
    )


def delivery_performance(session: Session, params: QueryParams) -> QueryResult:
    statement = _delivery_scope(
        select(
            func.count(Delivery.delivered_date),
            func.coalesce(func.sum(case((_LATE, 1), else_=0)), 0),
            func.count(Delivery.id),
        ).join(PurchaseOrder, Delivery.purchase_order_id == PurchaseOrder.id),
        params,
    )
    completed, late, total = session.execute(statement).one()
    return _result(
        Operation.DELIVERY_PERFORMANCE,
        _LATE_DEFINITION,
        {
            "completed_deliveries": completed,
            "late_deliveries": late,
            "on_time_deliveries": completed - late,
            "late_percentage": percentage(late, completed),
            "not_yet_received": total - completed,
        },
        [],
        params.limit,
    )


def overdue_deliveries(session: Session, params: QueryParams) -> QueryResult:
    statement = _delivery_scope(
        select(Delivery, Supplier.name)
        .join(PurchaseOrder, Delivery.purchase_order_id == PurchaseOrder.id)
        .join(Supplier, PurchaseOrder.supplier_id == Supplier.id)
        .where(Delivery.delivered_date.is_(None), Delivery.promised_date < DATA_AS_OF)
        .order_by(Delivery.promised_date, Delivery.id),
        params,
    )
    rows = [
        {
            "delivery_id": delivery.id,
            "purchase_order_id": delivery.purchase_order_id,
            "supplier": supplier,
            "promised_date": delivery.promised_date,
            "days_overdue": (DATA_AS_OF - delivery.promised_date).days,
        }
        for delivery, supplier in session.execute(statement)
    ]
    return _result(
        Operation.OVERDUE_DELIVERIES,
        f"Goods not received whose promised date is before the data date, {DATA_AS_OF}.",
        {"overdue_deliveries": len(rows)},
        rows,
        params.limit,
    )


def _all_discrepancies(session: Session, params: QueryParams) -> list[Discrepancy]:
    return filter_discrepancies(
        session,
        DiscrepancyFilter(
            supplier_id=params.supplier_id,
            status="all",
            date_from=params.date_from,
            date_to=params.date_to,
        ),
    )


def discrepancy_impact(session: Session, params: QueryParams) -> QueryResult:
    items = _all_discrepancies(session, params)
    outstanding = [d for d in items if d.outstanding]
    by_type: dict[str, list[Discrepancy]] = defaultdict(list)
    for item in outstanding:
        by_type[item.type].append(item)
    rows: list[dict[str, Any]] = [
        {
            "type": kind,
            "outstanding_discrepancies": len(group),
            "outstanding_amount_gbp": amount_affected(group),
        }
        for kind, group in by_type.items()
    ]
    rows.sort(key=lambda r: (-r["outstanding_amount_gbp"], r["type"]))
    signed = [d.financial_difference_gbp for d in outstanding]
    zero = Decimal("0.00")
    return _result(
        Operation.DISCREPANCY_IMPACT,
        "Amount affected is the sum of absolute differences between what was billed and what the "
        "purchase order supports, excluding VAT. Outstanding means the supplier has not credited "
        "the invoice. For duplicates and missing orders the whole invoice counts.",
        {
            "outstanding_amount_gbp": amount_affected(outstanding),
            "outstanding_overbilled_gbp": sum((v for v in signed if v > 0), zero),
            "outstanding_underbilled_gbp": -sum((v for v in signed if v < 0), zero),
            "outstanding_discrepancies": len(outstanding),
            "outstanding_invoices": len({d.invoice_id for d in outstanding}),
            "already_credited_gbp": amount_affected([d for d in items if not d.outstanding]),
            "total_identified_gbp": amount_affected(items),
        },
        rows,
        params.limit,
    )


def supplier_discrepancy_ranking(session: Session, params: QueryParams) -> QueryResult:
    grouped: dict[tuple[str, str], list[Discrepancy]] = defaultdict(list)
    for item in _all_discrepancies(session, params):
        grouped[(item.supplier_id, item.supplier)].append(item)
    rows: list[dict[str, Any]] = [
        {
            "supplier_id": supplier_id,
            "supplier": name,
            "mismatched_invoices": len({d.invoice_id for d in items}),
            "outstanding_invoices": len({d.invoice_id for d in items if d.outstanding}),
            "discrepancies": len(items),
            "outstanding_amount_gbp": amount_affected([d for d in items if d.outstanding]),
        }
        for (supplier_id, name), items in grouped.items()
    ]
    rows.sort(
        key=lambda r: (-r["mismatched_invoices"], -r["outstanding_amount_gbp"], r["supplier"])
    )
    most = rows[0]["mismatched_invoices"] if rows else 0
    return _result(
        Operation.SUPPLIER_DISCREPANCY_RANKING,
        "Counts distinct invoices with at least one discrepancy, including credited ones. An "
        "invoice with two problems counts once.",
        {
            "most_mismatched_invoices": [
                r["supplier"] for r in rows if r["mismatched_invoices"] == most
            ],
        },
        rows,
        params.limit,
    )


def supplier_spend(session: Session, params: QueryParams) -> QueryResult:
    billed = func.sum(InvoiceLine.quantity * InvoiceLine.unit_price_pence)
    statement = (
        select(Supplier.id, Supplier.name, func.count(Invoice.id.distinct()), billed)
        .join(Invoice, Invoice.supplier_id == Supplier.id)
        .join(InvoiceLine, InvoiceLine.invoice_id == Invoice.id)
        .where(*_bounds(Invoice.invoice_date, params))
        .group_by(Supplier.id, Supplier.name)
        .order_by(billed.desc(), Supplier.name)
    )
    if params.supplier_id:
        statement = statement.where(Supplier.id == params.supplier_id)
    found = session.execute(statement).all()
    rows: list[dict[str, Any]] = [
        {
            "supplier_id": supplier_id,
            "supplier": name,
            "invoices": count,
            "billed_gbp": to_pounds(pence),
        }
        for supplier_id, name, count, pence in found
    ]
    return _result(
        Operation.SUPPLIER_SPEND,
        "Total billed excluding VAT, before any correction for discrepancies.",
        {
            "invoices": sum(r["invoices"] for r in rows),
            "billed_gbp": sum((r["billed_gbp"] for r in rows), Decimal("0.00")),
        },
        rows,
        params.limit,
    )


def invoice_details(session: Session, params: QueryParams) -> QueryResult:
    if not params.invoice_id:
        raise DomainError("invoice_details needs an invoice_id, for example INV-3001.")
    invoice = session.get(Invoice, params.invoice_id)
    if invoice is None:
        raise NotFoundError(f"Invoice {params.invoice_id} does not exist.")
    supplier = session.get_one(Supplier, invoice.supplier_id)
    found = filter_discrepancies(
        session, DiscrepancyFilter(invoice_ids=frozenset({invoice.id}), status="all")
    )
    total = sum(line.quantity * line.unit_price_pence for line in invoice.lines)
    return _result(
        Operation.INVOICE_DETAILS,
        "One invoice as billed, excluding VAT, with the result of matching it to its order.",
        {
            "invoice_id": invoice.id,
            "supplier": supplier.name,
            "supplier_reference": invoice.supplier_reference,
            "purchase_order_id": invoice.po_reference,
            "invoice_date": invoice.invoice_date,
            "status": invoice.status,
            "total_gbp": to_pounds(total),
            "discrepancies": [d.explanation for d in found],
        },
        [
            {
                "item": line.description,
                "quantity": line.quantity,
                "unit_price_gbp": to_pounds(line.unit_price_pence),
                "line_total_gbp": to_pounds(line.quantity * line.unit_price_pence),
            }
            for line in invoice.lines
        ],
        params.limit,
    )


_OPERATIONS: dict[Operation, Callable[[Session, QueryParams], QueryResult]] = {
    Operation.SUPPLIER_LATENESS: supplier_lateness,
    Operation.DELIVERY_PERFORMANCE: delivery_performance,
    Operation.OVERDUE_DELIVERIES: overdue_deliveries,
    Operation.DISCREPANCY_IMPACT: discrepancy_impact,
    Operation.SUPPLIER_DISCREPANCY_RANKING: supplier_discrepancy_ranking,
    Operation.SUPPLIER_SPEND: supplier_spend,
    Operation.INVOICE_DETAILS: invoice_details,
}


def run_operation(session: Session, operation: Operation, params: QueryParams) -> QueryResult:
    # Ignoring a filter would return a correct figure for a different question.
    if operation is Operation.INVOICE_DETAILS:
        if params.supplier_id or params.date_from or params.date_to:
            raise DomainError("invoice_details takes an invoice_id only.")
    elif params.invoice_id:
        raise DomainError(f"{operation} cannot be limited to one invoice. Use invoice_details.")
    return _OPERATIONS[operation](session, params)
