"""The three agent tools: typed inputs, JSON schemas for the model, and execution.

This is the only route from the agent to the data. Inputs are validated here even though the API
is asked to enforce the schema, because model output is never trusted.
"""

import json
import logging
import time
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Annotated, Any

from anthropic import transform_schema
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, WithJsonSchema
from sqlalchemy.orm import Session

from app.services.analytics import Operation, QueryParams, run_operation
from app.services.discrepancies import (
    DiscrepancyFilter,
    StatusFilter,
    report,
    resolve_supplier,
)
from app.services.emails import MAX_INVOICES_PER_EMAIL, draft_supplier_email
from app.services.errors import DomainError
from app.services.matching import DiscrepancyType

logger = logging.getLogger(__name__)

RecordId = Annotated[str, Field(max_length=20), AfterValidator(lambda v: v.strip().upper())]
SupplierQuery = Annotated[str, Field(max_length=80)]
Pounds = Annotated[Decimal, Field(ge=0, le=10_000_000), WithJsonSchema({"type": "number"})]


class ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FindDiscrepanciesInput(ToolInput):
    supplier: SupplierQuery | None = Field(None, description="Supplier name, part name or ID.")
    invoice_id: RecordId | None = Field(None, description="One invoice, such as INV-3010.")
    discrepancy_type: DiscrepancyType | None = Field(None, description="Only this type.")
    more_than_gbp: Pounds | None = Field(
        None, description="Only differences strictly greater than this many pounds, either way."
    )
    status: StatusFilter = Field(
        "outstanding", description="outstanding unless the user asks about credited or all."
    )
    limit: int = Field(25, ge=1, le=50, description="Maximum rows, 1 to 50. Usually 25.")


class QueryOperationsInput(ToolInput):
    operation: Operation = Field(description="Which analysis to run.")
    supplier: SupplierQuery | None = Field(None, description="Supplier name, part name or ID.")
    invoice_id: RecordId | None = Field(None, description="Required for invoice_details only.")
    date_from: date | None = Field(
        None,
        description="First day included. Promised date for deliveries, else invoice date.",
    )
    date_to: date | None = Field(None, description="Last day included.")
    limit: int = Field(10, ge=1, le=50, description="Maximum rows, 1 to 50. Usually 10.")


class DraftEmailInput(ToolInput):
    invoice_ids: list[RecordId] = Field(
        min_length=1,
        max_length=MAX_INVOICES_PER_EMAIL,
        description="Invoices to raise, all from one supplier, each with an open discrepancy.",
    )


def _find(session: Session, args: FindDiscrepanciesInput) -> BaseModel:
    return report(
        session,
        DiscrepancyFilter(
            supplier_id=resolve_supplier(session, args.supplier).id if args.supplier else None,
            invoice_ids=frozenset({args.invoice_id}) if args.invoice_id else None,
            type=args.discrepancy_type,
            more_than_gbp=args.more_than_gbp,
            status=args.status,
        ),
        args.limit,
    )


def _query(session: Session, args: QueryOperationsInput) -> BaseModel:
    if args.date_from and args.date_to and args.date_from > args.date_to:
        raise DomainError("date_from must not be after date_to.")
    params = QueryParams(
        supplier_id=resolve_supplier(session, args.supplier).id if args.supplier else None,
        invoice_id=args.invoice_id,
        date_from=args.date_from,
        date_to=args.date_to,
        limit=args.limit,
    )
    return run_operation(session, args.operation, params)


def _draft(session: Session, args: DraftEmailInput) -> BaseModel:
    return draft_supplier_email(session, args.invoice_ids)


class Tool[InputT: ToolInput]:
    def __init__(
        self,
        name: str,
        description: str,
        input_model: type[InputT],
        handler: Callable[[Session, InputT], BaseModel],
    ) -> None:
        self.name = name
        self.input_model = input_model
        self.handler = handler
        self.definition = {
            "name": name,
            "description": description,
            "strict": True,
            "input_schema": _strict_schema(input_model),
        }


def _strict_schema(model: type[ToolInput]) -> dict[str, Any]:
    """Every property is required and nullable where optional, so the model must decide each one."""
    schema = transform_schema(model)
    schema["required"] = list(schema["properties"])
    return schema


TOOLS: dict[str, Tool] = {
    tool.name: tool
    for tool in (
        Tool(
            "find_invoice_discrepancies",
            "List invoices that disagree with their purchase order: price mismatches, quantity "
            "mismatches, duplicate invoices and missing purchase orders. Returns the count and "
            "total amount for everything matched, plus one row per discrepancy with the invoice, "
            "supplier, purchase order, expected and actual values, financial difference and the "
            "whole invoice's difference across all its problems. Use "
            "it for specific discrepancies or to get invoice IDs for an email.",
            FindDiscrepanciesInput,
            _find,
        ),
        Tool(
            "query_operations",
            "Run one predefined analysis. supplier_lateness ranks suppliers by late deliveries. "
            "delivery_performance gives the overall late percentage. overdue_deliveries lists "
            "goods past their promised date and not received. discrepancy_impact totals the money "
            "affected by invoice discrepancies. supplier_discrepancy_ranking ranks suppliers by "
            "mismatched invoices. supplier_spend totals billing by supplier. invoice_details "
            "shows one invoice with its lines. Each result states the definition it used.",
            QueryOperationsInput,
            _query,
        ),
        Tool(
            "draft_supplier_email",
            "Draft (never send) an email to a supplier about outstanding discrepancies on one or "
            "more of its invoices. The figures and wording come from verified records. The user "
            "can open the full draft from your reply, so do not repeat it.",
            DraftEmailInput,
            _draft,
        ),
    )
}


class ToolCall(BaseModel):
    """What was run and what came back. The interface shows both to the user."""

    name: str
    input: dict[str, Any]
    ok: bool
    result: dict[str, Any] | None = None
    error: str | None = None
    duration_ms: int

    def content(self) -> str:
        """The text returned to the model."""
        return json.dumps(self.result if self.ok else {"error": self.error}, ensure_ascii=False)


def execute_tool(session: Session, name: str, raw_input: Any) -> ToolCall:
    """Run one tool. Every failure becomes a result the agent can read and react to."""
    started = time.perf_counter()
    result, error = None, None
    try:
        tool = TOOLS.get(name)
        if tool is None:
            raise DomainError(f"Unknown tool '{name}'.")
        outcome = tool.handler(session, tool.input_model.model_validate(raw_input))
        result = outcome.model_dump(mode="json")
    except ValidationError as exc:
        problems = (
            f"{'.'.join(map(str, e['loc'])) or 'input'}: {e['msg']}"
            for e in exc.errors(include_url=False)
        )
        error = "Invalid input. " + "; ".join(problems)
    except DomainError as exc:
        error = str(exc)
    except Exception:
        logger.exception("Tool %s failed", name)
        error = "The tool failed unexpectedly. No data was returned."
    return ToolCall(
        name=name,
        input=raw_input if isinstance(raw_input, dict) else {},
        ok=error is None,
        result=result,
        error=error,
        duration_ms=round((time.perf_counter() - started) * 1000),
    )
