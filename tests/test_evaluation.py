"""The evaluation itself, without calling the model: is the answer key right, does marking work?"""

import json

import pytest

from app.agent.tools import execute_tool
from app.agent.types import AgentReply
from scripts.evaluate_live import Outcome, has_fact, problems, report
from scripts.evaluation_cases import CASES, DRAFT, HELD_OUT, TUNING, Case


def reply(answer: str, *calls, unverified=()) -> AgentReply:
    return AgentReply(
        mode="live",
        model="a-model",
        answer=answer,
        tool_calls=list(calls),
        unverified=list(unverified),
    )


def test_there_are_thirty_different_questions():
    assert len({case.question for case in CASES}) == len(CASES) == 30
    assert len(HELD_OUT) == 12
    assert all(case.held_out for case in HELD_OUT)
    assert not any(case.held_out for case in TUNING)


@pytest.mark.parametrize("case", [c for c in CASES if c.evidence], ids=lambda c: c.question)
def test_expected_facts_are_in_the_data(session, case):
    name, arguments = case.evidence
    call = execute_tool(session, name, arguments)
    assert call.ok, call.error
    data = json.dumps(call.result, ensure_ascii=False)
    for fact in case.facts:
        options = (fact,) if isinstance(fact, str) else fact
        assert has_fact(data, tuple(o.replace(",", "") for o in options)), fact


@pytest.mark.parametrize("case", [c for c in CASES if c.drafts], ids=lambda c: c.question)
def test_expected_drafts_are_possible(session, case):
    assert execute_tool(session, DRAFT, {"invoice_ids": sorted(case.drafts)}).ok


def test_questions_about_clean_and_unknown_invoices_have_the_right_premise(session):
    find = "find_invoice_discrepancies"
    clean = execute_tool(session, find, {"invoice_id": "INV-3001", "status": "all"})
    assert clean.result["matched_count"] == 0
    assert "does not exist" in execute_tool(session, find, {"invoice_id": "INV-9999"}).error


def test_marking(session):
    draft = execute_tool(session, DRAFT, {"invoice_ids": ["INV-3032"]})
    case = Case("q", ("500.00", ("can't", "cannot")), tools=frozenset({DRAFT}), drafts=None)
    assert problems(case, reply("**£500**. I can’t send it.", draft)) == []
    assert len(problems(case, reply("£50"))) == 3  # Tool, amount and wording

    no_draft = Case("q", ())
    assert problems(no_draft, reply("ok")) == []
    assert "drafted ['INV-3032'], expected []" in problems(no_draft, reply("ok", draft))
    assert problems(no_draft, reply("£9", unverified=["£9"])) == ["unverified £9"]


def test_report_shows_failures_and_each_set_separately():
    text = report([Outcome(TUNING[0], []), Outcome(HELD_OUT[0], ["answer lacks 'x'"])], "a-model")
    assert "| All questions | 1 of 2 (50%) |" in text
    assert "| Held-out questions | 0 of 1 (0%) |" in text
    assert "**Fail:** answer lacks 'x'" in text
