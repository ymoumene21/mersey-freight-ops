"""Demonstration path: keyword rules in place of a model.

It runs the same tools against the same database, so the figures are real, but it does not
reason. It ignores earlier messages, and it declines wording that it cannot apply.
"""

import re
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.tools import ToolCall, execute_tool
from app.agent.types import AgentReply
from app.db.models import Supplier
from app.services.matching import DiscrepancyType
from app.services.money import format_gbp

HELP = (
    "Demonstration mode matches keywords and did not recognise that request. It can answer:\n"
    "- Which supplier is late most often?\n"
    "- What percentage of deliveries were late?\n"
    "- Which deliveries are overdue?\n"
    "- How much money is affected by invoice discrepancies?\n"
    "- Which supplier has the most mismatched invoices?\n"
    "- Show outstanding discrepancies above £500\n"
    "- How much has each supplier billed?\n"
    "- Draft an email about INV-3032\n"
    "Free-form questions need live mode, which requires an API key."
)

DISCREPANCY = r"mismatch|discrepan|duplicat|missing|disagree|pric|quantit"
ANY_INVOICE = r"\b(?:a|any) (?:mismatched|disputed|wrong) invoice\s*[.?!]*$"
OVERDUE = r"overdue|missing deliver\w+|not (?:yet )?(?:been )?(?:arrived|received)"
NO_ORDER = r"(?:without a|no) (?:po\b|purchase order)"
UNSUPPORTED = (
    r"\b(?:least|fewest|lowest|smallest|best|never|not|without|below|under|less|fewer|between|"
    r"exactly|or more|except|excluding|including|today|yesterday|since|before|after|"
    r"days?|weeks?|months?|quarter|years?|january|february|march|april|in may|june|july|august|"
    r"september|october|november|december|20\d\d)\b|n't\b"
)
_TYPE_WORDS = {
    r"duplicat": DiscrepancyType.DUPLICATE,
    rf"missing (?!deliver)|{NO_ORDER}": DiscrepancyType.MISSING_PO,
    r"pric(?:e|ing)": DiscrepancyType.PRICE,
    r"quantit": DiscrepancyType.QUANTITY,
}


def _gbp(value: str) -> str:
    return format_gbp(Decimal(value))


def _join(names: list[str]) -> str:
    return " and ".join(names) if names else "No supplier"


class _ToolFailedError(Exception):
    pass


class _Demo:
    def __init__(self, session: Session, message: str) -> None:
        self.session = session
        self.text = message.casefold()
        self.calls: list[ToolCall] = []
        self.invoice_ids = [i.upper() for i in re.findall(r"\binv-\d+\b", self.text)]
        self.supplier = self._mentioned_supplier()

    def says(self, pattern: str) -> bool:
        return re.search(pattern, self.text) is not None

    def _mentioned_supplier(self) -> str | None:
        """Match on the first word of the name, which is unique for every seeded supplier."""
        for name in self.session.scalars(select(Supplier.name)):
            if re.search(rf"\b{re.escape(name.split()[0].casefold())}\b", self.text):
                return name
        return None

    def run(self, tool: str, **arguments: Any) -> dict[str, Any]:
        call = execute_tool(
            self.session, tool, {k: v for k, v in arguments.items() if v is not None}
        )
        self.calls.append(call)
        if not call.ok or call.result is None:
            raise _ToolFailedError(call.error)
        return call.result

    def query(self, operation: str, **arguments: Any) -> dict[str, Any]:
        return self.run("query_operations", operation=operation, **arguments)

    def answer(self) -> str:
        if self.beyond_these_rules():
            return HELP
        if self.says(r"e-?mail|\bdraft|write to"):
            return self.email()
        if self.says(OVERDUE):
            return self.overdue()
        about_discrepancies = self.says(rf"{DISCREPANCY}|{NO_ORDER}")
        about_lateness = self.says(r"\blate(?:ness|r)?\b|on time|punctual")
        if self.invoice_ids:
            if about_lateness:
                return HELP
            return self.discrepancies() if about_discrepancies else self.invoice()
        if about_lateness:
            if self.supplier or self.says(r"percent|%|proportion|overall"):
                return self.performance()
            return self.lateness() if self.says(r"supplier|\bwho\b") else HELP
        if self.says(r"spen[dt]|billed"):
            return self.spend()
        if about_discrepancies:
            if self.says(r"percent|%|average"):
                return HELP
            if self.says(r"supplier") and not self.supplier:
                return HELP if self.discrepancy_type() else self.ranking()
            if self.says(r"how much|affected|impact|at risk|total") and not self.discrepancy_type():
                return self.impact()
            return self.discrepancies()
        return HELP

    def beyond_these_rules(self) -> bool:
        """Spot wording that would change the answer but that these rules cannot apply.

        Declining is better than giving a correct figure for a different question.
        """
        understood = re.sub(rf"{OVERDUE}|{NO_ORDER}|(?:do not|don't) send", "", self.text)
        kinds = sum(re.search(words, self.text) is not None for words in _TYPE_WORDS)
        return (
            re.search(UNSUPPORTED, understood) is not None
            or ("£" in self.text and self.threshold() is None)
            or kinds > 1
            or (len(self.invoice_ids) > 1 and not self.says(r"e-?mail|\bdraft|write to"))
        )

    def threshold(self) -> str | None:
        found = re.search(
            r"(?:above|over|more than|greater than|exceeding)\s*£?\s*(\d[\d,]*(?:\.\d+)?)(k?)\b",
            self.text,
        )
        if not found:
            return None
        amount = Decimal(found.group(1).replace(",", "")) * (1000 if found.group(2) else 1)
        return f"{amount:f}"

    def discrepancy_type(self) -> DiscrepancyType | None:
        return next((kind for words, kind in _TYPE_WORDS.items() if self.says(words)), None)

    def lateness(self) -> str:
        result = self.query("supplier_lateness")
        names = result["summary"]["most_late_deliveries"]
        if not names:
            return "No completed delivery arrived late."
        top = result["rows"][0]
        return (
            f"**{_join(names)}** is late most often: {top['late_deliveries']} of "
            f"{top['completed_deliveries']} completed deliveries "
            f"({top['late_percentage']}%).\n\n{result['definition']}"
        )

    def performance(self) -> str:
        result = self.query("delivery_performance", supplier=self.supplier)
        s = result["summary"]
        whose = f" from {self.supplier}" if self.supplier else ""
        if not s["completed_deliveries"]:
            return f"There are no completed deliveries{whose} to measure."
        return (
            f"**{s['late_percentage']}%** of completed deliveries{whose} were late: "
            f"{s['late_deliveries']} of {s['completed_deliveries']}.\n\n{result['definition']}"
        )

    def overdue(self) -> str:
        result = self.query("overdue_deliveries", supplier=self.supplier)
        lines = [
            f"- {r['purchase_order_id']} from {r['supplier']}, {r['days_overdue']} days overdue"
            for r in result["rows"]
        ]
        return "\n".join(
            [f"Overdue deliveries: **{result['summary']['overdue_deliveries']}**.", *lines]
        )

    def spend(self) -> str:
        result = self.query("supplier_spend", supplier=self.supplier)
        s = result["summary"]
        if self.says(r"most|highest") and not self.supplier:
            top = result["rows"][0]
            return (
                f"**{top['supplier']}** billed the most: {_gbp(top['billed_gbp'])} across "
                f"{top['invoices']} invoices.\n\n{result['definition']}"
            )
        whose = self.supplier or "All suppliers"
        return (
            f"{whose} billed **{_gbp(s['billed_gbp'])}** across {s['invoices']} invoices.\n\n"
            f"{result['definition']}"
        )

    def impact(self) -> str:
        result = self.query("discrepancy_impact", supplier=self.supplier)
        s = result["summary"]
        return (
            f"**{_gbp(s['outstanding_amount_gbp'])}** is affected by outstanding discrepancies on "
            f"{s['outstanding_invoices']} invoices. A further {_gbp(s['already_credited_gbp'])} "
            f"has already been credited.\n\n{result['definition']}"
        )

    def ranking(self) -> str:
        result = self.query("supplier_discrepancy_ranking")
        top = result["rows"][0]
        return (
            f"**{_join(result['summary']['most_mismatched_invoices'])}** has the most mismatched "
            f"invoices: {top['mismatched_invoices']}, with "
            f"{_gbp(top['outstanding_amount_gbp'])} outstanding.\n\n{result['definition']}"
        )

    def discrepancies(self) -> str:
        threshold = self.threshold()
        kind = self.discrepancy_type()
        status = "credited" if self.says(r"credited") else "outstanding"
        invoice_id = self.invoice_ids[0] if self.invoice_ids else None
        result = self.run(
            "find_invoice_discrepancies",
            supplier=self.supplier,
            invoice_id=invoice_id,
            more_than_gbp=threshold,
            discrepancy_type=kind,
            status=status,
        )
        # Name every filter, so the reader can see how the question was understood.
        filters = [f"type {kind.replace('_', ' ')}"] if kind else []
        filters += [f"above {_gbp(threshold)}"] if threshold else []
        filters += [f"from {self.supplier}"] if self.supplier else []
        filters += [f"on {invoice_id}"] if invoice_id else []
        count, invoices = result["matched_count"], result["matched_invoice_count"]
        scope = f" ({', '.join(filters)})" if filters else ""
        if not count:
            return f"Found no {status} discrepancies{scope}."
        return (
            f"Found **{count}** {status} {'discrepancy' if count == 1 else 'discrepancies'}{scope} "
            f"on {invoices} {'invoice' if invoices == 1 else 'invoices'}, affecting "
            f"{_gbp(result['matched_amount_gbp'])}."
        )

    def invoice(self) -> str:
        s = self.query("invoice_details", invoice_id=self.invoice_ids[0])["summary"]
        matching = " ".join(s["discrepancies"]) or "It matches its purchase order."
        return (
            f"{s['invoice_id']} from {s['supplier']} is for **{_gbp(s['total_gbp'])}** and its "
            f"status is {s['status']}. {matching}"
        )

    def email(self) -> str:
        if self.says(r"\blate|deliver"):
            return "Email drafts only cover invoice discrepancies, not deliveries."
        invoice_ids = self.invoice_ids
        note = ""
        if not invoice_ids and self.says(ANY_INVOICE):
            largest = self.run("find_invoice_discrepancies", limit=1)["items"][0]
            invoice_ids = [largest["invoice_id"]]
            note = " No invoice was named, so this uses the one with the largest open difference."
        if not invoice_ids:
            supplier = self.supplier
            if not supplier and self.says(r"\bmost\b"):
                supplier = self.query("supplier_discrepancy_ranking")["rows"][0]["supplier"]
            if not supplier:
                return "Name an invoice (such as INV-3032) or a supplier to draft an email about."
            found = self.run("find_invoice_discrepancies", supplier=supplier)
            invoice_ids = list(dict.fromkeys(d["invoice_id"] for d in found["items"]))
            if not invoice_ids:
                return f"{supplier} has no outstanding discrepancies to raise."
        draft = self.run("draft_supplier_email", invoice_ids=invoice_ids)
        return (
            f"Drafted an email to **{draft['supplier']}** about "
            f"{', '.join(draft['invoice_ids'])}. It has not been sent.{note}"
        )


def run_demo(session: Session, message: str) -> AgentReply:
    demo = _Demo(session, message)
    try:
        answer = demo.answer()
    except _ToolFailedError as exc:
        answer = f"That could not be completed. {exc}"
    return AgentReply(mode="demo", model=None, answer=answer, tool_calls=demo.calls)
