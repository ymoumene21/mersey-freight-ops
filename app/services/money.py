"""Money helpers. Amounts are integer pence internally and Decimal pounds at the edges."""

from decimal import ROUND_HALF_UP, Decimal

PENNY = Decimal("0.01")


def to_pounds(pence: int) -> Decimal:
    return (Decimal(pence) / 100).quantize(PENNY)


def to_pence(pounds: Decimal) -> int:
    return int((pounds * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def format_gbp(pounds: Decimal) -> str:
    sign = "-" if pounds < 0 else ""
    return f"{sign}£{abs(pounds):,.2f}"


def percentage(part: int, whole: int) -> Decimal | None:
    """Percentage to one decimal place, or None when there is nothing to measure."""
    if not whole:
        return None
    return (Decimal(100 * part) / whole).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
