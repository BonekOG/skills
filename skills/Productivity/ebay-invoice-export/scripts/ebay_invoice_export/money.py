"""Integer-cent money and German gross-to-net tax arithmetic."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

ONE = Decimal("1")
CENT = Decimal("0.01")


def to_cents(value: Decimal | str | int | float) -> int:
    """Convert a decimal amount to integer cents using half-up rounding."""
    if isinstance(value, int):
        return value * 100
    amount = Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)
    return int((amount * 100).to_integral_value(rounding=ROUND_HALF_UP))


def parse_eur(value: str | int | Decimal) -> int:
    """Parse a user-facing EUR amount into cents."""
    text = str(value).strip().replace("EUR", "").replace("€", "").replace(" ", "")
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".")
    elif "," in text:
        text = text.replace(",", ".")
    elif text.count(".") > 1:
        text = text.replace(".", "")
    return to_cents(text)


def cents_to_eur(cents: int) -> Decimal:
    return (Decimal(cents) / 100).quantize(CENT)


def format_eur(cents: int) -> str:
    """Format cents as a German EUR amount, e.g. 1.234,56 EUR."""
    negative = cents < 0
    cents = abs(cents)
    euros, rest = divmod(cents, 100)
    groups = f"{euros:,}".replace(",", ".")
    sign = "-" if negative else ""
    return f"{sign}{groups},{rest:02d} EUR"


def format_eur_number(cents: int) -> str:
    """Format cents without currency for CSV exports."""
    return f"{Decimal(cents) / 100:.2f}"


def tax_from_gross(gross_cents: int, rate_bp: int) -> tuple[int, int]:
    """Split a gross amount into net and tax for a rate in basis points.

    1900 bp means 19 %. The result is rounded to whole cents; net + tax always
    equals the input gross amount.
    """
    if rate_bp < 0:
        raise ValueError("tax rate must not be negative")
    if rate_bp == 0:
        return gross_cents, 0
    denominator = 10000 + rate_bp
    net = int(
        (Decimal(gross_cents) * Decimal(10000) / Decimal(denominator)).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
    )
    return net, gross_cents - net


def percent_from_bp(rate_bp: int) -> str:
    """Render 1900 bp as 19 or 700 bp as 7."""
    value = Decimal(rate_bp) / 100
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return text or "0"
