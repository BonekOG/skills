"""Integer-cent money helpers for the EÜR bookkeeping package."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


class MoneyError(ValueError):
    """Raised when a monetary value cannot be represented safely."""


def require_cents(value: object, *, allow_zero: bool = True) -> int:
    """Return an integer cent value and reject booleans and fractional values."""

    if isinstance(value, bool) or not isinstance(value, int):
        raise MoneyError("expected integer cents")
    if value < 0 or (not allow_zero and value == 0):
        raise MoneyError("invalid cent amount")
    return value


def decimal_to_cents(value: object) -> int:
    """Convert a decimal EUR value to cents using half-up rounding."""

    try:
        decimal = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise MoneyError("invalid monetary value") from exc
    if not decimal.is_finite():
        raise MoneyError("invalid monetary value")
    return int((decimal * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def cents_to_decimal(cents: int) -> Decimal:
    """Return cents as a Decimal amount in EUR."""

    return Decimal(require_cents(cents)) / Decimal(100)


def tax_from_net_cents(net_cents: int, rate_bp: int) -> int:
    """Calculate VAT cents on a net amount using half-up cent rounding."""

    require_cents(net_cents)
    if isinstance(rate_bp, bool) or not isinstance(rate_bp, int) or rate_bp < 0:
        raise MoneyError("invalid tax rate")
    tax = (Decimal(net_cents) * Decimal(rate_bp) / Decimal(10_000)).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP
    )
    return int(tax)


def format_eur(cents: int) -> str:
    """Format cents as a plain EUR decimal string without using floats."""

    if isinstance(cents, bool) or not isinstance(cents, int):
        raise MoneyError("expected integer cents")
    amount = cents
    sign = "-" if amount < 0 else ""
    amount = abs(amount)
    return f"{sign}{amount // 100}.{amount % 100:02d}"
