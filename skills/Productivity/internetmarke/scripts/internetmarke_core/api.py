"""Internetmarke REST adapter and tolerant catalog parsing.

Contract: DHL Internetmarke v1.30,
https://developer.dhl.com/api-reference/deutsche-post-internetmarke-post-parcel-germany
Page formats and prices are account-specific, so the live catalog decides both
and `page-formats` prints it. The API promises no idempotency, so duplicate
protection is the local pending record in state.py.
"""

from __future__ import annotations

import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Iterable

from .config import AppConfig, InternetmarkeSettings, Secrets, force_mock
from .errors import (
    AuthenticationError,
    ConfigError,
    ProviderError,
    PurchaseUnknownError,
    ValidationError,
)
from .http import download_pdf, form_encode, json_bytes, request


@dataclass(frozen=True)
class PageFormat:
    id: int
    name: str
    page_type: str
    address_possible: bool
    columns: int
    rows: int

    @property
    def capacity(self) -> int:
        return self.columns * self.rows

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "page_type": self.page_type,
            "address_possible": self.address_possible,
            "columns": self.columns,
            "rows": self.rows,
            "capacity": self.capacity,
        }


@dataclass(frozen=True)
class CatalogInfo:
    page_formats: tuple[PageFormat, ...]
    product_prices: dict[int, int] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)

    def page_format(self, page_format_id: int) -> PageFormat:
        for item in self.page_formats:
            if item.id == page_format_id:
                return item
        available = ", ".join(str(item.id) for item in self.page_formats) or "keine"
        raise ValidationError(
            f"page_format_id {page_format_id} ist im Katalog nicht vorhanden; "
            f"verfügbar: {available}"
        )


def select_page_format(formats: Iterable[PageFormat]) -> PageFormat:
    """Pick the full A4 sheet layout used for a stamp block."""
    available = [item for item in formats if item.capacity > 0]
    if not available:
        raise ValidationError("Der Internetmarke-Katalog enthält kein nutzbares Bogenformat")
    addressable = [item for item in available if item.address_possible]
    pool = addressable or available
    preferred = [item for item in pool if item.id == 1]
    if preferred:
        return preferred[0]
    regular = [item for item in pool if item.page_type.upper() == "REGULARPAGE"]
    ranked = regular or pool
    return sorted(ranked, key=lambda item: (-item.capacity, item.id))[0]


@dataclass(frozen=True)
class CheckoutResult:
    link: str
    manifest_link: str
    wallet_balance_cents: int | None
    shop_order_id: str
    pdf_bytes: bytes | None
    raw: dict[str, Any]


class InternetmarkeClient:
    def __init__(self, config: AppConfig):
        if force_mock():
            raise ConfigError(
                "INTERNETMARKE_FORCE_MOCK ist gesetzt; der Live-Client ist gesperrt"
            )
        self.config = config
        self.settings: InternetmarkeSettings = config.internetmarke
        self.secrets: Secrets = config.secrets
        self._token: str | None = None

    def _authenticate(self) -> str:
        if self._token:
            return self._token
        if not self.secrets.credentials_ready():
            raise AuthenticationError("Internetmarke-Zugangsdaten fehlen")
        fields = {
            "grant_type": "client_credentials",
            "client_id": self.secrets.client_id,
            "client_secret": self.secrets.client_secret,
            "username": self.secrets.username,
            "password": self.secrets.password,
        }
        try:
            response = request(
                "POST",
                f"{self.settings.base_url}/user",
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                },
                data=form_encode(fields),
                timeout=self.settings.timeout_seconds,
                retries=0,
            )
        except ProviderError as exc:
            if exc.status in {401, 403}:
                raise AuthenticationError(
                    "Portokassen-Login abgelehnt. Häufigste Ursache: Die "
                    "Geschäftsanwendung ist in der Portokasse noch nicht freigegeben. "
                    "Anmelden unter https://portokasse.deutschepost.de/portokasse/ "
                    "und unter 'Meine Daten -> Geschäftsanwendungen' freigeben."
                ) from exc
            if exc.status == 400:
                raise AuthenticationError(
                    "Die Portokasse hat die Zugangsdaten oder die Anfrage abgelehnt. "
                    "Prüfe Client-ID, Client-Secret, Benutzername und Passwort."
                ) from exc
            raise
        try:
            data = response.json()
        except ProviderError as exc:
            raise AuthenticationError("Internetmarke-Token-Antwort ist kein JSON") from exc
        token = data.get("access_token") if isinstance(data, dict) else None
        if not token:
            raise AuthenticationError("Internetmarke-Token-Antwort enthält kein access_token")
        self._token = str(token)
        return self._token

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._authenticate()}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def catalog(self, types: Iterable[str] = ("PAGE_FORMATS",)) -> CatalogInfo:
        query = urllib.parse.urlencode([("types", item) for item in types])
        response = request(
            "GET",
            f"{self.settings.base_url}/app/catalog?{query}",
            headers=self._headers(),
            timeout=self.settings.timeout_seconds,
            retries=2,
        )
        try:
            raw = response.json()
        except ProviderError as exc:
            raise ProviderError(
                response.status,
                "Internetmarke-Katalog ist kein JSON",
                body=response.text,
            ) from exc
        if not isinstance(raw, dict):
            raise ProviderError(response.status, "Internetmarke-Katalog hat ein unerwartetes Format")
        formats = tuple(_parse_page_formats(raw))
        prices = _parse_product_prices(raw)
        return CatalogInfo(page_formats=formats, product_prices=prices, raw=raw)

    def page_formats(self) -> tuple[PageFormat, ...]:
        return self.catalog(("PAGE_FORMATS",)).page_formats

    def create_cart(self, request_id: str) -> str:
        response = request(
            "POST",
            f"{self.settings.base_url}/app/shoppingcart",
            headers={
                **self._headers(),
                "X-Request-ID": request_id,
            },
            data=b"{}",
            timeout=self.settings.timeout_seconds,
            retries=0,
        )
        try:
            data = response.json()
        except ProviderError as exc:
            raise ProviderError(
                response.status,
                "Internetmarke-Warenkorb lieferte kein JSON",
                body=response.text,
            ) from exc
        shop_order_id = data.get("shopOrderId") if isinstance(data, dict) else None
        if not shop_order_id:
            raise ProviderError(
                response.status,
                "Internetmarke-Warenkorb enthält keine shopOrderId",
                body=response.text,
            )
        return str(shop_order_id)

    def checkout(
        self,
        *,
        shop_order_id: str,
        request_id: str,
        page_format_id: int,
        positions: list[dict[str, Any]],
        total_cents: int,
    ) -> CheckoutResult:
        payload = {
            "type": "AppShoppingCartPDFRequest",
            "shopOrderId": shop_order_id,
            "pageFormatId": page_format_id,
            "positions": positions,
            "total": total_cents,
            "createManifest": True,
            "dpi": "DPI300",
        }
        response = request(
            "POST",
            f"{self.settings.base_url}/app/shoppingcart/pdf?directCheckout=true",
            headers={
                **self._headers(),
                "Accept": "application/json, application/pdf",
                "X-Request-ID": request_id,
                "X-Idempotency-Key": request_id,
            },
            data=json_bytes(payload),
            timeout=self.settings.timeout_seconds,
            retries=0,
        )
        if response.body.startswith(b"%PDF"):
            return CheckoutResult(
                link="",
                manifest_link="",
                wallet_balance_cents=None,
                shop_order_id=shop_order_id,
                pdf_bytes=response.body,
                raw={},
            )
        try:
            data = response.json()
        except ProviderError as exc:
            raise PurchaseUnknownError(
                "Internetmarke-Checkout lieferte weder PDF noch JSON; der Kauf kann "
                "bereits ausgeführt worden sein"
            ) from exc
        if not isinstance(data, dict):
            raise PurchaseUnknownError(
                "Internetmarke-Checkout hat ein unerwartetes Format; der Kauf kann "
                "bereits ausgeführt worden sein"
            )
        link = data.get("link")
        if not isinstance(link, str) or not link:
            raise PurchaseUnknownError(
                "Internetmarke-Checkout enthält keinen PDF-Link; der Kauf kann "
                "bereits ausgeführt worden sein"
            )
        cart = data.get("shoppingCart") if isinstance(data.get("shoppingCart"), dict) else {}
        external_id = str(cart.get("shopOrderId") or data.get("shopOrderId") or shop_order_id)
        return CheckoutResult(
            link=link,
            manifest_link=str(data.get("manifestLink") or ""),
            wallet_balance_cents=_parse_optional_cents(
                data.get("walletBallance", data.get("walletBalance"))
            ),
            shop_order_id=external_id,
            pdf_bytes=None,
            raw=data,
        )

    def download(self, result: CheckoutResult) -> bytes:
        if result.pdf_bytes is not None:
            return result.pdf_bytes
        return download_pdf(
            result.link,
            timeout=self.settings.timeout_seconds,
            retries=2,
        )


def _dict_values(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, dict):
        return []
    result: list[dict[str, Any]] = [value]
    for item in value.values():
        if isinstance(item, dict):
            result.extend(_dict_values(item))
        elif isinstance(item, list):
            for entry in item:
                result.extend(_dict_values(entry))
    return result


def _find_list(payload: Any, keys: set[str]) -> list[Any]:
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key in keys and isinstance(value, list):
                return value
        for value in payload.values():
            found = _find_list(value, keys)
            if found:
                return found
    elif isinstance(payload, list):
        for item in payload:
            found = _find_list(item, keys)
            if found:
                return found
    return []


def _int_at(payload: Any, keys: tuple[str, ...]) -> int:
    if isinstance(payload, dict):
        for key in keys:
            if key in payload:
                try:
                    return int(payload[key])
                except (TypeError, ValueError):
                    pass
    return 0


def _parse_page_formats(payload: dict[str, Any]) -> list[PageFormat]:
    raw_formats = _find_list(payload, {"pageFormats", "page_formats", "formats"})
    formats: list[PageFormat] = []
    for entry in raw_formats:
        if not isinstance(entry, dict):
            continue
        format_id = _int_at(entry, ("id", "pageFormatId", "page_format_id"))
        if format_id < 1:
            continue
        layout = entry.get("pageLayout") or entry.get("page_layout") or {}
        if not isinstance(layout, dict):
            layout = {}
        count = layout.get("labelCount") or layout.get("label_count") or {}
        if not isinstance(count, dict):
            count = {}
        columns = _int_at(count, ("labelX", "label_x", "columns", "x"))
        rows = _int_at(count, ("labelY", "label_y", "rows", "y"))
        if columns < 1 or rows < 1:
            continue
        formats.append(
            PageFormat(
                id=format_id,
                name=str(entry.get("name") or entry.get("description") or f"Format {format_id}"),
                page_type=str(entry.get("pageType") or entry.get("page_type") or ""),
                address_possible=bool(
                    entry.get("isAddressPossible", entry.get("is_address_possible", True))
                ),
                columns=columns,
                rows=rows,
            )
        )
    return formats


def _parse_optional_cents(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(round(value))
    text = str(value).strip().replace("EUR", "").replace("€", "").strip()
    if not text:
        return None
    text = text.replace(".", "").replace(",", ".") if "," in text else text
    try:
        return int(round(float(text) * 100))
    except ValueError:
        return None


def _parse_product_prices(payload: dict[str, Any]) -> dict[int, int]:
    products = _find_list(
        payload,
        {"products", "productList", "product_list", "contractProducts", "contract_products"},
    )
    prices: dict[int, int] = {}
    for entry in products:
        if not isinstance(entry, dict):
            continue
        code = _int_at(entry, ("productCode", "product_code", "id"))
        if code < 1:
            continue
        candidates = [
            entry.get("price"),
            entry.get("unitPrice"),
            entry.get("unit_price"),
            entry.get("grossPrice"),
            entry.get("gross_price"),
            entry.get("priceInCents"),
        ]
        for candidate in candidates:
            cents = _price_candidate(candidate)
            if cents is not None and cents > 0:
                prices[code] = cents
                break
    return prices


def _price_candidate(value: Any) -> int | None:
    if isinstance(value, dict):
        for key in ("value", "amount", "price", "gross", "unitPrice", "priceInCents"):
            if key in value:
                parsed = _price_candidate(value[key])
                if parsed is not None:
                    return parsed
        return None
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(round(value * 100)) if value < 100 else int(round(value))
    text = str(value).strip().replace("EUR", "").replace("€", "").strip()
    if not text:
        return None
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        number = float(text)
    except ValueError:
        return None
    return int(round(number * 100)) if number < 100 else int(round(number))
