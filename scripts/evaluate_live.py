"""Ask the real model 30 fixed questions and score the replies. Calls the paid Claude API.

The automated tests script the model's replies, so they prove the loop and not the model's
judgement. This measures the judgement. Run it after changing the prompt, a tool or the model:

    python -m scripts.evaluate_live                              # all 30
    python -m scripts.evaluate_live --tuning                     # only the 18 used for tuning
    python -m scripts.evaluate_live --report docs/EVALUATION.md  # also save the results
"""

import argparse
import sys
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import anthropic
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.agent.live import create_client, run_live_agent
from app.agent.types import AgentError, AgentReply
from app.config import get_settings
from app.db.session import open_database
from scripts.evaluation_cases import CASES, DRAFT, TUNING, Case, Fact

PASS_MARK = 0.9
WORKERS = 4  # Low enough to stay clear of the rate limits on a new API account.


@dataclass(frozen=True)
class Outcome:
    case: Case
    issues: list[str]
    reply: AgentReply | None = None


def _plain(text: str) -> str:
    return text.casefold().replace("’", "'").replace("*", "")


def has_fact(text: str, fact: Fact) -> bool:
    """Whole pounds may be written without pence, so £500.00 is also found as £500."""
    options = (fact,) if isinstance(fact, str) else fact
    return any(_plain(option).removesuffix(".00") in _plain(text) for option in options)


def problems(case: Case, reply: AgentReply) -> list[str]:
    succeeded = [call for call in reply.tool_calls if call.ok]
    drafted = {
        invoice
        for call in succeeded
        if call.name == DRAFT and call.result
        for invoice in call.result["invoice_ids"]
    }
    found = [f"did not use {t}" for t in sorted(case.tools - {c.name for c in succeeded})]
    found += [f"answer lacks {fact!r}" for fact in case.facts if not has_fact(reply.answer, fact)]
    found += [f"unverified {claim}" for claim in reply.unverified]
    if case.drafts is not None and drafted != case.drafts:
        found.append(f"drafted {sorted(drafted)}, expected {sorted(case.drafts)}")
    return found


def ask(client: anthropic.Anthropic, model: str, engine: Engine, case: Case) -> Outcome:
    try:
        with Session(engine) as session:
            reply = run_live_agent(client, model, session, [], case.question)
    except AgentError as exc:
        if exc.code in ("not_configured", "credentials"):
            raise
        return Outcome(case, [f"{exc.code}: {exc.message}"])
    return Outcome(case, problems(case, reply), reply)


def score(outcomes: Sequence[Outcome]) -> str:
    passed = sum(not o.issues for o in outcomes)
    return f"{passed} of {len(outcomes)} ({passed / len(outcomes):.0%})" if outcomes else "not run"


def totals(outcomes: Sequence[Outcome]) -> list[tuple[str, str]]:
    replies = [o.reply for o in outcomes if o.reply]
    return [
        ("All questions", score(outcomes)),
        ("Tuning questions", score([o for o in outcomes if not o.case.held_out])),
        ("Held-out questions", score([o for o in outcomes if o.case.held_out])),
        ("Input tokens", f"{sum(r.input_tokens or 0 for r in replies):,}"),
        ("Output tokens", f"{sum(r.output_tokens or 0 for r in replies):,}"),
    ]


def report(outcomes: Sequence[Outcome], model: str) -> str:
    """The saved record: every question, including the ones that failed."""
    lines = [
        "# Evaluation results",
        "",
        f"Run on {date.today():%d %B %Y} with `{model}` by `python -m scripts.evaluate_live`.",
        "The questions and checks are in `scripts/evaluation_cases.py`.",
        "",
        "| | |",
        "|---|---|",
        *(f"| {name} | {value} |" for name, value in totals(outcomes)),
        "",
        "| Question | Set | Result |",
        "|---|---|---|",
    ]
    for o in outcomes:
        result = "Pass" if not o.issues else "**Fail:** " + "; ".join(o.issues).replace("|", "/")
        lines.append(
            f"| {o.case.question} | {'held out' if o.case.held_out else 'tuning'} | {result} |"
        )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tuning", action="store_true", help="skip the held-out questions")
    parser.add_argument("--report", type=Path, help="write the results to this Markdown file")
    options = parser.parse_args()
    if options.tuning and options.report:
        parser.error("--report needs the full set, so that a saved score is always out of 30")

    settings = get_settings()
    engine = open_database(settings)
    outcomes: list[Outcome] = []
    with create_client(settings) as client, ThreadPoolExecutor(WORKERS) as pool:
        futures = [
            pool.submit(ask, client, settings.anthropic_model, engine, case)
            for case in (TUNING if options.tuning else CASES)
        ]
        for future in futures:
            try:
                outcome = future.result()
            except AgentError as exc:
                pool.shutdown(cancel_futures=True)
                sys.exit(f"{exc.message} Set ANTHROPIC_API_KEY.")
            outcomes.append(outcome)
            print(f"\n{outcome.case.question}")
            if outcome.reply:
                print(f"  {' '.join(outcome.reply.answer.split())[:300]}")
                print(f"  tools: {', '.join(c.name for c in outcome.reply.tool_calls) or 'none'}")
            print(f"  {'FAIL ' + '; '.join(outcome.issues) if outcome.issues else 'PASS'}")
    engine.dispose()

    print()
    for name, value in totals(outcomes):
        print(f"{name}: {value}")
    print("Read the answers too: these checks look for facts, not for good writing.")
    if options.report:
        options.report.write_text(report(outcomes, settings.anthropic_model), encoding="utf-8")
    return 0 if sum(not o.issues for o in outcomes) >= PASS_MARK * len(outcomes) else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        sys.exit(main())
    except anthropic.AnthropicError as exc:
        sys.exit(f"The Claude client could not start: {type(exc).__name__}. Set ANTHROPIC_API_KEY.")
