"""Checks that the amounts and record IDs in an answer came from this reply's tool calls.

This catches invented figures. It does not prove that the surrounding sentence is right.
"""

import re
from decimal import Decimal

from app.agent.tools import ToolCall

_AMOUNT = re.compile(r"£\s?(\d+(?:,\d{3})*(?:\.\d+)?)")
# In tool results money is either a "..._gbp" field or text with a pound sign. Other numbers, such
# as counts, dates and the digits of an ID, must not vouch for an amount.
_AMOUNT_FIELD = re.compile(r'_gbp": "?-?(\d+(?:\.\d+)?)')
_RECORD_ID = re.compile(r"\b(?:INV|PO|SUP|DEL)-\d+\b")


def _decimal(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


def unverified_claims(answer: str, calls: list[ToolCall]) -> list[str]:
    results = "\n".join(call.content() for call in calls)
    known = {_decimal(n) for n in _AMOUNT.findall(results) + _AMOUNT_FIELD.findall(results)}
    # The threshold the user asked for is not in the result, but it was applied as a filter.
    known |= {Decimal(str(t)) for c in calls if c.ok and (t := c.input.get("more_than_gbp"))}
    known_ids = set(_RECORD_ID.findall(results))
    amounts = [m.group(0) for m in _AMOUNT.finditer(answer) if _decimal(m.group(1)) not in known]
    ids = [record for record in _RECORD_ID.findall(answer) if record not in known_ids]
    return list(dict.fromkeys(amounts + ids))
