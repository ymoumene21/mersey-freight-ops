"""HTTP routes. Each one validates input, calls a service and returns its result."""

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.agent.demo import run_demo
from app.agent.live import run_live_agent
from app.agent.types import AgentError, AgentReply, Turn
from app.db.models import Supplier
from app.db.seed import DATA_AS_OF
from app.services.analytics import Operation, QueryParams, run_operation
from app.services.discrepancies import DiscrepancyFilter, DiscrepancyReport, StatusFilter, report
from app.services.emails import MAX_INVOICES_PER_EMAIL, EmailDraft, draft_supplier_email
from app.services.matching import DiscrepancyType
from app.services.reconciliation import Reconciliation, reconcile

router = APIRouter()

SUGGESTED_QUESTIONS = [
    "Which supplier is late most often?",
    "How much money is affected by invoice discrepancies?",
    "Which supplier has the most mismatched invoices?",
    "Show outstanding discrepancies above £500",
    "What percentage of deliveries were late?",
    "Draft an email to the supplier with the most mismatched invoices",
]


def get_session(request: Request) -> Iterator[Session]:
    with Session(request.app.state.engine) as session:
        yield session


SessionDep = Annotated[Session, Depends(get_session)]


class Meta(BaseModel):
    mode: Literal["live", "demo"]
    model: str | None
    data_as_of: date
    suppliers: list[dict[str, str]]
    suggested_questions: list[str]


class Dashboard(BaseModel):
    impact: dict[str, Any]
    impact_by_type: list[dict[str, Any]]
    deliveries: dict[str, Any]
    overdue_deliveries: int
    supplier_lateness: list[dict[str, Any]]


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000, pattern=r"\S")
    history: list[Turn] = Field(default=[], max_length=12)
    # "default" follows the server's mode. "demo" lets a user opt out of the live model.
    mode: Literal["default", "demo"] = "default"


class EmailRequest(BaseModel):
    invoice_ids: list[Annotated[str, Field(max_length=20)]] = Field(
        min_length=1, max_length=MAX_INVOICES_PER_EMAIL
    )


@router.get("/healthz", tags=["system"])
def health(session: SessionDep) -> dict[str, str]:
    session.execute(text("SELECT 1 FROM suppliers LIMIT 1")).scalar_one()
    return {"status": "ok"}


@router.get("/api/meta", tags=["system"])
def meta(request: Request, session: SessionDep) -> Meta:
    settings = request.app.state.settings
    return Meta(
        mode=settings.mode,
        model=settings.anthropic_model if settings.mode == "live" else None,
        data_as_of=DATA_AS_OF,
        suppliers=[
            {"id": s.id, "name": s.name}
            for s in session.scalars(select(Supplier).order_by(Supplier.name))
        ],
        suggested_questions=SUGGESTED_QUESTIONS,
    )


@router.get("/api/dashboard", tags=["data"])
def dashboard(session: SessionDep) -> Dashboard:
    params = QueryParams(limit=50)
    impact = run_operation(session, Operation.DISCREPANCY_IMPACT, params)
    overdue = run_operation(session, Operation.OVERDUE_DELIVERIES, params)
    return Dashboard(
        impact=impact.summary,
        impact_by_type=impact.rows,
        deliveries=run_operation(session, Operation.DELIVERY_PERFORMANCE, params).summary,
        overdue_deliveries=overdue.summary["overdue_deliveries"],
        supplier_lateness=run_operation(session, Operation.SUPPLIER_LATENESS, params).rows,
    )


@router.get("/api/discrepancies", tags=["data"])
def discrepancies(
    session: SessionDep,
    supplier_id: Annotated[str | None, Query(max_length=20)] = None,
    type: DiscrepancyType | None = None,
    more_than_gbp: Annotated[Decimal | None, Query(ge=0, le=10_000_000)] = None,
    status: StatusFilter = "outstanding",
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
) -> DiscrepancyReport:
    wanted = DiscrepancyFilter(
        supplier_id=supplier_id, type=type, more_than_gbp=more_than_gbp, status=status
    )
    return report(session, wanted, limit)


@router.get("/api/invoices/{invoice_id}", tags=["data"])
def invoice(invoice_id: Annotated[str, Path(max_length=20)], session: SessionDep) -> Reconciliation:
    """One invoice, line by line, against the order or original invoice it should match."""
    return reconcile(session, invoice_id)


@router.post("/api/emails/draft", tags=["assistant"])
def draft_email(body: EmailRequest, session: SessionDep) -> EmailDraft:
    """Draft only. The application has no code that sends email."""
    return draft_supplier_email(session, body.invoice_ids)


@router.post("/api/chat", tags=["assistant"])
def chat(body: ChatRequest, request: Request, session: SessionDep) -> AgentReply:
    state = request.app.state
    if state.settings.mode == "demo" or body.mode == "demo":
        return run_demo(session, body.message)
    if not state.live_limit.try_acquire():
        raise HTTPException(429, "The hourly limit for live AI requests has been reached.")
    if state.client is None:
        raise AgentError("not_configured", "No usable AI credentials were found.", 503)
    return run_live_agent(
        state.client, state.settings.anthropic_model, session, body.history, body.message
    )
