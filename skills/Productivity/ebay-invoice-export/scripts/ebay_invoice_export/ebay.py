"""eBay Sell Fulfillment API: fetch orders and map the invoiceable ones."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from . import auth
from .config import AppConfig
from .errors import AuthenticationError, ProviderHttpError
from .http import request
from .models import Address, OrderLine, SaleOrder, parse_iso8601
from .money import to_cents

INVOICEABLE_FULFILLMENT = {"NOT_STARTED", "IN_PROGRESS"}
PAGE_SIZE = 100


def is_invoiceable(raw: dict[str, Any]) -> bool:
    """Only explicitly paid orders that are not shipped yet."""
    cancel_state = str((raw.get("cancelStatus") or {}).get("cancelState") or "").upper()
    if cancel_state in {"CANCELED", "CANCELLED"}:
        return False
    payment = str(raw.get("orderPaymentStatus") or "").upper()
    fulfillment = str(raw.get("orderFulfillmentStatus") or "").upper()
    return payment == "PAID" and fulfillment in INVOICEABLE_FULFILLMENT


def skip_reason(raw: dict[str, Any]) -> str:
    cancel_state = str((raw.get("cancelStatus") or {}).get("cancelState") or "").upper()
    if cancel_state in {"CANCELED", "CANCELLED"}:
        return "cancelled"
    payment = str(raw.get("orderPaymentStatus") or "").upper()
    if payment != "PAID":
        return "unpaid" if payment in {"", "NOT_PAID"} else payment.lower()
    fulfillment = str(raw.get("orderFulfillmentStatus") or "").upper()
    return "shipped" if fulfillment not in INVOICEABLE_FULFILLMENT else "unknown"


def _flatten_address(address: dict[str, Any]) -> dict[str, Any]:
    """eBay nests the postal fields under contactAddress; lift them up."""
    nested = address.get("contactAddress")
    if not isinstance(nested, dict):
        return dict(address)
    merged = dict(nested)
    merged.update(
        {key: value for key, value in address.items() if key != "contactAddress" and value not in (None, "")}
    )
    return merged


def _address(raw: dict[str, Any]) -> Address:
    ship_to: dict[str, Any] = {}
    instructions = raw.get("fulfillmentStartInstructions") or []
    if instructions and isinstance(instructions, list):
        ship_to = (instructions[0].get("shippingStep") or {}).get("shipTo") or {}
    registration = (raw.get("buyer") or {}).get("buyerRegistrationAddress") or {}
    merged = _flatten_address(registration)
    merged.update({key: value for key, value in ship_to.items() if value not in (None, "")})
    street = " ".join(
        part
        for part in (
            str(merged.get("addressLine1", "")).strip(),
            str(merged.get("addressLine2", "")).strip(),
        )
        if part
    )
    return Address(
        name=str(merged.get("fullName", "")).strip(),
        street=street,
        postal_code=str(merged.get("postalCode", "")).strip(),
        city=str(merged.get("city", "")).strip(),
        country=str(merged.get("countryCode", "")).strip().upper(),
    )


def _cents(value: Any) -> int:
    return to_cents(str(value)) if value not in (None, "") else 0


def map_order(raw: dict[str, Any]) -> SaleOrder:
    pricing = raw.get("pricingSummary") or {}
    total = pricing.get("total") or {}
    delivery = pricing.get("deliveryCost") or {}
    if delivery.get("value") not in (None, ""):
        shipping = _cents(delivery.get("value"))
    else:
        shipping = sum(
            _cents(((item.get("deliveryCost") or {}).get("shippingCost") or {}).get("value"))
            for item in raw.get("lineItems") or []
        )
    lines = tuple(
        OrderLine(
            title=str(item.get("title") or "").strip(),
            quantity=int(item.get("quantity") or 0),
            gross_cents=_cents((item.get("lineItemCost") or {}).get("value")),
        )
        for item in raw.get("lineItems") or []
    )
    reported = total.get("value")
    discount = _cents((pricing.get("priceDiscount") or {}).get("value"))
    return SaleOrder(
        order_id=str(raw.get("orderId") or "").strip(),
        created_at=parse_iso8601(str(raw.get("creationDate", ""))),
        buyer=_address(raw),
        lines=lines,
        shipping_gross_cents=shipping,
        currency=str(total.get("currency") or "EUR"),
        reported_total_gross_cents=_cents(reported) if reported not in (None, "") else None,
        discount_gross_cents=discount,
    )


class EbayOrders:
    def __init__(self, config: AppConfig):
        self.config = config

    def access_token(self) -> str:
        store = auth.read_store(self.config)
        token = str(store.get("access_token") or "")
        expires = str(store.get("expires_at") or "")
        if token and expires:
            try:
                if datetime.fromisoformat(expires) > datetime.now(timezone.utc) + timedelta(
                    seconds=60
                ):
                    return token
            except ValueError:
                pass
        return auth.refresh_access_token(self.config)

    def fetch(self, since: datetime, until: datetime) -> list[dict[str, Any]]:
        token = self.access_token()
        # eBay rejects creationdate filters whose end lies in the future, so keep
        # a margin and drop sub-second precision.
        safe_until = min(until, datetime.now(timezone.utc) - timedelta(seconds=5))
        safe_until = safe_until.replace(microsecond=0)
        window = (
            f"creationdate:[{since.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z')}"
            f"..{safe_until.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z')}]"
        )
        orders: list[dict[str, Any]] = []
        offset = 0
        while True:
            url = (
                f"{self.config.ebay.api_base}/sell/fulfillment/v1/order"
                f"?filter={window}&limit={PAGE_SIZE}&offset={offset}"
            )
            try:
                response = request(
                    "GET",
                    url,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "X-EBAY-C-MARKETPLACE-ID": self.config.ebay.marketplace_id,
                        "Accept": "application/json",
                    },
                    timeout=self.config.ebay.timeout_seconds,
                )
            except ProviderHttpError as exc:
                if exc.status in {401, 403}:
                    raise AuthenticationError(
                        "eBay hat den Zugriff abgelehnt; mit --login neu autorisieren"
                    ) from exc
                raise
            batch = response.json().get("orders") or []
            orders.extend(batch)
            if len(batch) < PAGE_SIZE:
                break
            offset += PAGE_SIZE
        return orders
