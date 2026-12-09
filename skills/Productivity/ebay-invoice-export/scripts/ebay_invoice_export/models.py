"""Order data and the invoice payload built from it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .money import percent_from_bp, tax_from_gross
from .errors import ValidationError

SMALL_BUSINESS_NOTE = "Gem\u00e4\u00df \u00a7 19 UStG wird keine Umsatzsteuer berechnet."


@dataclass(frozen=True)
class Address:
    name: str = ""
    street: str = ""
    postal_code: str = ""
    city: str = ""
    country: str = ""


@dataclass(frozen=True)
class OrderLine:
    title: str
    quantity: int
    gross_cents: int


@dataclass(frozen=True)
class SaleOrder:
    order_id: str
    created_at: datetime
    buyer: Address
    lines: tuple[OrderLine, ...]
    shipping_gross_cents: int
    currency: str
    reported_total_gross_cents: int | None = None
    discount_gross_cents: int = 0

    @property
    def gross_cents(self) -> int:
        return (
            sum(line.gross_cents for line in self.lines)
            + self.shipping_gross_cents
            + self.discount_gross_cents
        )


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_iso8601(value: str) -> datetime:
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def seller_issues(seller) -> list[str]:
    issues = []
    for label, value in (
        ("Name", seller.name),
        ("Stra\u00dfe", seller.street),
        ("Postleitzahl", seller.postal_code),
        ("Ort", seller.city),
    ):
        if not str(value).strip():
            issues.append(f"Verk\u00e4ufer: {label} fehlt")
    if not (seller.tax_id or seller.vat_id):
        issues.append("Verk\u00e4ufer: Steuernummer oder USt-IdNr. fehlt")
    return issues


def order_issues(order: SaleOrder) -> list[str]:
    issues: list[str] = []
    if not order.order_id:
        issues.append("Bestellnummer fehlt")
    if not order.buyer.name:
        issues.append("K\u00e4ufername fehlt")
    if not order.buyer.street or not order.buyer.postal_code or not order.buyer.city:
        issues.append("K\u00e4uferanschrift unvollst\u00e4ndig")
    if not order.lines:
        issues.append("Bestellung enth\u00e4lt keine Positionen")
    for line in order.lines:
        if line.quantity < 1:
            issues.append(f"Ung\u00fcltige Menge f\u00fcr {line.title!r}")
        if line.gross_cents < 0:
            issues.append(f"Negativer Betrag f\u00fcr {line.title!r}")
    if order.gross_cents <= 0:
        issues.append("Gesamtbetrag ist nicht positiv")
    if (
        order.reported_total_gross_cents is not None
        and order.reported_total_gross_cents != order.gross_cents
    ):
        issues.append(
            "Summe der Positionen passt nicht zum Gesamtbetrag der Bestellung "
            f"({order.gross_cents} != {order.reported_total_gross_cents})"
        )
    return issues


def _text_fits_pdf(value: str) -> bool:
    try:
        value.encode("cp1252")
    except UnicodeEncodeError:
        return False
    return True


def build_invoice_payload(
    order: SaleOrder,
    seller,
    invoice_number: str,
    invoice_date: str,
    small_business: bool,
    tax_rate_bp: int,
) -> dict[str, Any]:
    issues = seller_issues(seller) + order_issues(order)
    if issues:
        raise ValidationError("Rechnung kann nicht erstellt werden", issues)

    rate = 0 if small_business else tax_rate_bp
    lines: list[dict[str, Any]] = []
    for position, item in enumerate(order.lines, start=1):
        net, tax = tax_from_gross(item.gross_cents, rate)
        unit = round(item.gross_cents / item.quantity) if item.quantity else 0
        lines.append(
            {
                "position": position,
                "description": item.title,
                "quantity": item.quantity,
                "unit_gross_cents": int(unit),
                "gross_cents": item.gross_cents,
                "tax_rate_bp": rate,
                "net_cents": net,
                "tax_cents": tax,
            }
        )
    if order.shipping_gross_cents:
        net, tax = tax_from_gross(order.shipping_gross_cents, rate)
        lines.append(
            {
                "position": len(lines) + 1,
                "description": "Versandkosten",
                "quantity": 1,
                "unit_gross_cents": order.shipping_gross_cents,
                "gross_cents": order.shipping_gross_cents,
                "tax_rate_bp": rate,
                "net_cents": net,
                "tax_cents": tax,
            }
        )
    if order.discount_gross_cents:
        net, tax = tax_from_gross(order.discount_gross_cents, rate)
        lines.append(
            {
                "position": len(lines) + 1,
                "description": "Rabatt",
                "quantity": 1,
                "unit_gross_cents": order.discount_gross_cents,
                "gross_cents": order.discount_gross_cents,
                "tax_rate_bp": rate,
                "net_cents": net,
                "tax_cents": tax,
            }
        )

    for line in lines:
        for value in (line["description"],):
            if not _text_fits_pdf(str(value)):
                raise ValidationError(
                    "Rechnung enth\u00e4lt Zeichen, die der PDF-Renderer nicht darstellen kann",
                    [f"Position: {value!r}"],
                )

    return {
        "document_type": "invoice",
        "invoice_number": invoice_number,
        "invoice_date": invoice_date,
        "service_date": order.created_at.date().isoformat(),
        "order_id": order.order_id,
        "order_date": order.created_at.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "currency": "EUR",
        "seller": {
            "name": seller.name,
            "street": seller.street,
            "postal_code": seller.postal_code,
            "city": seller.city,
            "country": seller.country,
            "email": seller.email,
            "phone": seller.phone,
            "tax_id": seller.tax_id,
            "vat_id": seller.vat_id,
            "tax_identifier": seller.tax_identifier(),
            "bank_name": seller.bank_name,
            "iban": seller.iban,
            "bic": seller.bic,
            "bank_line": seller.bank_line(),
        },
        "buyer": {
            "name": order.buyer.name,
            "street": order.buyer.street,
            "postal_code": order.buyer.postal_code,
            "city": order.buyer.city,
            "country": order.buyer.country,
        },
        "lines": lines,
        "totals": {
            "net_cents": sum(line["net_cents"] for line in lines),
            "tax_cents": sum(line["tax_cents"] for line in lines),
            "gross_cents": sum(line["gross_cents"] for line in lines),
        },
        "tax_summary": [
            {
                "rate_bp": rate,
                "rate_percent": percent_from_bp(rate),
                "net_cents": sum(line["net_cents"] for line in lines),
                "tax_cents": sum(line["tax_cents"] for line in lines),
            }
        ],
        "tax_note": SMALL_BUSINESS_NOTE if small_business else "",
        "notes": ["Betrag dankend erhalten."],
    }
