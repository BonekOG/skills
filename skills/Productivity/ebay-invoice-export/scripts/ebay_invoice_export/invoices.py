"""Turn invoiceable eBay orders into PDFs inside a new directory."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import store
from .config import AppConfig
from .ebay import EbayOrders, is_invoiceable, map_order, skip_reason
from .errors import ValidationError
from .models import build_invoice_payload, utc_now
from .pdf import render_invoice

UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def run_directory(root: Path, now: datetime) -> Path:
    stamp = now.strftime("%Y-%m-%d_%H%M%S")
    candidate = root / stamp
    counter = 2
    while candidate.exists():
        candidate = root / f"{stamp}-{counter}"
        counter += 1
    return candidate


def file_name(number: str) -> str:
    cleaned = UNSAFE.sub("_", number).strip("_")
    return f"{cleaned or 'rechnung'}.pdf"


def export(
    config: AppConfig,
    *,
    lookback_days: int,
    dry_run: bool,
    log=lambda message: None,
) -> dict[str, Any]:
    now = utc_now()
    since = now - timedelta(days=lookback_days)
    raw_orders = EbayOrders(config).fetch(since, now)

    state = store.load(config.data_dir, config.invoice.start_number)
    skipped: list[dict[str, str]] = []
    eligible = []
    for raw in raw_orders:
        if is_invoiceable(raw):
            eligible.append(map_order(raw))
        else:
            skipped.append(
                {
                    "order_id": str(raw.get("orderId") or ""),
                    "reason": skip_reason(raw),
                }
            )
    eligible.sort(key=lambda order: (order.created_at, order.order_id))

    output_dir = run_directory(config.output_root, now)
    created: list[dict[str, str]] = []
    existing: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []

    if not dry_run:
        output_dir.mkdir(parents=True, exist_ok=False)

    for order in eligible:
        known = store.known(state, order.order_id)
        if known:
            existing.append(
                {
                    "order_id": order.order_id,
                    "invoice_number": str(known.get("number", "")),
                    "file": str(known.get("file", "")),
                }
            )
            continue
        number = str(int(state["next_number"]))
        try:
            payload = build_invoice_payload(
                order,
                config.seller,
                number,
                now.date().isoformat(),
                config.invoice.small_business,
                config.invoice.tax_rate_bp,
            )
        except ValidationError as exc:
            errors.append({"order_id": order.order_id, "message": str(exc)})
            continue
        name = file_name(number)
        state["next_number"] = int(state["next_number"]) + 1
        if not dry_run:
            try:
                render_invoice(payload, output_dir / name)
            except OSError as exc:
                state["next_number"] = int(state["next_number"]) - 1
                errors.append({"order_id": order.order_id, "message": f"PDF nicht schreibbar: {exc}"})
                continue
            store.remember(state, order.order_id, number, name)
            store.save(config.data_dir, state)
        created.append(
            {
                "order_id": order.order_id,
                "invoice_number": number,
                "file": name,
                "buyer": order.buyer.name,
                "gross": f"{order.gross_cents / 100:.2f}",
            }
        )
        log(f"{number}: {order.order_id} {order.buyer.name}")

    if not dry_run and not created:
        try:
            output_dir.rmdir()
        except OSError:
            pass
        output_dir = None  # type: ignore[assignment]

    return {
        "ok": not errors,
        "dry_run": dry_run,
        "output_dir": str(output_dir) if output_dir else None,
        "lookback_days": lookback_days,
        "fetched": len(raw_orders),
        "created": created,
        "existing": existing,
        "skipped": skipped,
        "errors": errors,
    }
