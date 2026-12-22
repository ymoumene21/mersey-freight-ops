import json

import httpx2
import pytest

from app.agent.grounding import unverified_claims
from app.agent.live import MAX_MODEL_CALLS, TIME_BUDGET_SECONDS, run_live_agent
from app.agent.tools import TOOLS, execute_tool
from app.agent.types import AgentError, Turn
from tests.conftest import FakeClaude, api_message, text, tool_use

LATENESS = tool_use("query_operations", {"operation": "supplier_lateness"})


def ask(fake, session, message="Which supplier is late most often?", history=()):
    return run_live_agent(fake.client, "claude-opus-5-6", session, list(history), message)


# --- Tools ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("tool", TOOLS.values(), ids=TOOLS)
def test_tool_schemas_meet_strict_mode_rules(tool):
    schema = tool.definition["input_schema"]
    assert tool.definition["strict"] is True
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])

    def keywords(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key != "properties":
                    yield key
                yield from keywords(value)

    unsupported = {"minimum", "maximum", "maxItems", "pattern", "oneOf", "exclusiveMinimum"}
    assert not unsupported & set(keywords(schema))


def test_tool_runs_against_the_database(session):
    call = execute_tool(
        session, "find_invoice_discrepancies", {"supplier": "halewood", "invoice_id": None}
    )
    assert call.ok
    assert call.result["matched_count"] == 5
    assert call.result["items"][0]["financial_difference_gbp"] == "28070.00"  # Text, not float


@pytest.mark.parametrize(
    ("name", "arguments", "message"),
    [
        ("drop_tables", {}, "Unknown tool"),
        ("query_operations", {"operation": "DELETE FROM invoices"}, "Invalid input"),
        ("query_operations", {"operation": "supplier_spend", "sql": "SELECT 1"}, "Extra inputs"),
        ("query_operations", {"operation": "supplier_spend", "limit": 10_000}, "less than"),
        ("query_operations", {"operation": "invoice_details"}, "needs an invoice_id"),
        (
            "query_operations",
            {"operation": "discrepancy_impact", "invoice_id": "INV-3032"},
            "cannot be limited to one invoice",
        ),
        ("find_invoice_discrepancies", {"invoice_id": "INV-9999"}, "does not exist"),
        (
            "query_operations",
            {"operation": "supplier_spend", "date_from": "2026-02-01", "date_to": "2026-01-01"},
            "must not be after",
        ),
        ("find_invoice_discrepancies", {"supplier": "x'; DROP TABLE invoices;--"}, "not match"),
        ("find_invoice_discrepancies", {"more_than_gbp": -1}, "greater than or equal"),
        ("draft_supplier_email", {"invoice_ids": []}, "at least 1"),
        ("draft_supplier_email", "INV-3010", "Invalid input"),
    ],
)
def test_bad_tool_input_becomes_a_readable_error(session, name, arguments, message):
    call = execute_tool(session, name, arguments)
    assert not call.ok
    assert call.result is None
    assert message in call.error


def test_unexpected_tool_failure_hides_the_details(session, monkeypatch):
    def explode(*_):
        raise RuntimeError("secret path C:/internal")

    monkeypatch.setattr(TOOLS["query_operations"], "handler", explode)
    call = execute_tool(session, "query_operations", {"operation": "supplier_spend"})
    assert not call.ok
    assert "secret" not in call.error


# --- Live loop -----------------------------------------------------------------------------------


def test_agent_executes_the_chosen_tool_and_returns_its_result_to_the_model(session):
    fake = FakeClaude.script(
        api_message("tool_use", LATENESS),
        api_message("end_turn", text("Halewood Haulage Partners, 4 of 6.")),
    )
    reply = ask(fake, session)
    assert reply.mode == "live"
    assert reply.answer.startswith("Halewood")
    assert [c.name for c in reply.tool_calls] == ["query_operations"]
    assert (reply.input_tokens, reply.output_tokens) == (20, 10)

    first, second = fake.requests
    assert {t["name"] for t in first["tools"]} == set(TOOLS)
    assert first["tool_choice"] == {"type": "auto"}
    [result] = second["messages"][-1]["content"]
    assert result["tool_use_id"] == "toolu_1"
    assert not result["is_error"]
    assert json.loads(result["content"])["rows"][0]["late_deliveries"] == 4


def test_agent_chains_tools(session):
    fake = FakeClaude.script(
        api_message(
            "tool_use", tool_use("query_operations", {"operation": "supplier_discrepancy_ranking"})
        ),
        api_message("tool_use", tool_use("find_invoice_discrepancies", {"supplier": "SUP-04"})),
        api_message("tool_use", tool_use("draft_supplier_email", {"invoice_ids": ["INV-3053"]})),
        api_message("end_turn", text("Draft ready for INV-3053.")),
    )
    reply = ask(fake, session)
    assert [c.ok for c in reply.tool_calls] == [True, True, True]
    assert reply.tool_calls[-1].result["status"] == "draft_not_sent"


def test_parallel_results_go_back_in_one_message(session):
    fake = FakeClaude.script(
        api_message(
            "tool_use",
            tool_use("query_operations", {"operation": "supplier_lateness"}, "a"),
            tool_use("query_operations", {"operation": "nonsense"}, "b"),
        ),
        api_message("end_turn", text("Done.")),
    )
    ask(fake, session)
    results = fake.requests[1]["messages"][-1]["content"]
    assert [(r["tool_use_id"], r["is_error"]) for r in results] == [("a", False), ("b", True)]


def test_loop_is_bounded_and_the_last_call_must_answer(session):
    fake = FakeClaude(
        lambda index: (
            api_message("tool_use", LATENESS)
            if index < MAX_MODEL_CALLS - 1
            else api_message("end_turn", text("Best effort."))
        )
    )
    assert ask(fake, session).answer == "Best effort."
    choices = [r["tool_choice"]["type"] for r in fake.requests]
    assert choices == ["auto"] * (MAX_MODEL_CALLS - 1) + ["none"]


def test_model_that_never_answers_is_stopped(session):
    fake = FakeClaude(lambda _: api_message("tool_use", LATENESS))
    with pytest.raises(AgentError) as error:
        ask(fake, session)
    assert error.value.code == "no_answer"
    assert len(fake.requests) == MAX_MODEL_CALLS


def test_slow_replies_cannot_exceed_the_time_budget(session, monkeypatch):
    now = 0.0
    monkeypatch.setattr("app.agent.live.time.monotonic", lambda: now)

    def slow(_):
        nonlocal now
        now += TIME_BUDGET_SECONDS / 2
        return api_message("tool_use", LATENESS)

    fake = FakeClaude(slow)
    with pytest.raises(AgentError) as error:
        ask(fake, session)
    assert error.value.code == "timeout"
    assert len(fake.requests) == 2


def test_schema_failure_is_discarded_and_retried(session):
    fake = FakeClaude.script(
        api_message("schema_enforcement_failed", LATENESS),
        api_message("end_turn", text("Hello.")),
    )
    assert ask(fake, session).tool_calls == []
    assert fake.requests[0]["messages"] == fake.requests[1]["messages"]


def test_history_is_sent_before_the_new_message(session):
    fake = FakeClaude.script(api_message("end_turn", text("Yes.")))
    history = [Turn(role="user", content="Hi"), Turn(role="assistant", content="Hello")]
    ask(fake, session, "Thanks", history)
    assert [m["content"] for m in fake.requests[0]["messages"]] == ["Hi", "Hello", "Thanks"]


def test_invented_figures_are_reported(session):
    fake = FakeClaude.script(
        api_message("tool_use", tool_use("query_operations", {"operation": "discrepancy_impact"})),
        api_message("end_turn", text("£43,978.85 is outstanding, and £99,999.00 on INV-9999.")),
    )
    assert ask(fake, session).unverified == ["£99,999.00", "INV-9999"]


def test_an_invented_figure_does_not_become_trusted_by_repetition(session):
    fake = FakeClaude.script(api_message("end_turn", text("Yes, £99,999.00.")))
    history = [Turn(role="user", content="Total?"), Turn(role="assistant", content="£99,999.00")]
    assert ask(fake, session, "Is it £99,999.00?", history).unverified == ["£99,999.00"]


def test_grounding_accepts_equivalent_formats(session):
    calls = [
        execute_tool(
            session,
            "find_invoice_discrepancies",
            {"invoice_id": "INV-3032", "more_than_gbp": 500},
        )
    ]
    assert unverified_claims("£1,155 on INV-3032 is above £500", calls) == []
    assert unverified_claims("£1,155.01", calls) == ["£1,155.01"]
    # Digits from an ID, a date and a count are in the result, but none of them is an amount.
    assert unverified_claims("£3,032, £2,026 and £1", calls) == ["£3,032", "£2,026", "£1"]


def api_error(status):
    body = {"type": "error", "error": {"type": "x", "message": "internal detail"}}
    return httpx2.Response(status, json=body)


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (api_error(401), "credentials"),
        (api_error(429), "rate_limited"),
        (api_error(500), "api_error"),
        (api_message("refusal"), "refused"),
        (api_message("max_tokens", text("Half an")), "too_long"),
        (api_message("end_turn"), "empty_answer"),
    ],
)
def test_api_failures_become_safe_errors(session, reply, code):
    with pytest.raises(AgentError) as error:
        ask(FakeClaude.script(reply), session)
    assert error.value.code == code
    assert "internal detail" not in error.value.message


@pytest.mark.parametrize(
    ("failure", "code"),
    [(httpx2.ConnectError("no route"), "unreachable"), (httpx2.ReadTimeout("slow"), "timeout")],
)
def test_network_failures(session, failure, code):
    def fail(_):
        raise failure

    with pytest.raises(AgentError) as error:
        ask(FakeClaude(fail), session)
    assert error.value.code == code
