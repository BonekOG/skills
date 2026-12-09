"""Turn invoiceable eBay orders into PDFs inside a new directory."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import booking_events, store
from .config import AppConfig
from .ebay import EbayOrders, is_invoiceable, map_order, skip_reason
from .errors import ValidationError
from .models import build_invoice_payload, utc_now
from .pdf import render_invoice

UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
STAMP_JOB_NAME = "internetmarke-job.json"


def _address_dict(address) -> dict[str, str]:
    return {
        "name": address.name,
        "street": address.street,
        "postal_code": address.postal_code,
        "city": address.city,
        "country": address.country,
    }


def write_stamp_job(
    output_dir: Path,
    seller,
    created: list[dict[str, Any]],
) -> Path:
    """Write the Internetmarke job template for the stamp step."""
    path = output_dir / STAMP_JOB_NAME
    payload = {
        "sender": {
            "name": seller.name,
            "street": seller.street,
            "postal_code": seller.postal_code,
            "city": seller.city,
            "country": seller.country,
        },
        "recipients": [
            {
                "name": item["buyer_address"]["name"],
                "street": item["buyer_address"]["street"],
                "postal_code": item["buyer_address"]["postal_code"],
                "city": item["buyer_address"]["city"],
                "country": item["buyer_address"]["country"],
                "reference": " / ".join(
                    part
                    for part in (
                        f"Rechnung {item['invoice_number']}"
                        if item["invoice_number"]
                        else "",
                        f"Bestellung {item['order_id']}" if item["order_id"] else "",
                    )
                    if part
                )
                or item["file"],
            }
            for item in created
        ],
    }
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    except OSError:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise
    return path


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
    booking_events_path: Path | None = None,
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
    created: list[dict[str, Any]] = []
    existing: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    stamp_job: Path | None = None
    booking_path: Path | None = None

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
                pdf_path = output_dir / name
                render_invoice(payload, pdf_path)
            except OSError as exc:
                state["next_number"] = int(state["next_number"]) - 1
                errors.append({"order_id": order.order_id, "message": f"PDF nicht schreibbar: {exc}"})
                continue
            if booking_events_path is not None:
                event = booking_events.sales_event(payload, pdf_path=pdf_path)
                try:
                    booking_events.append_jsonl(booking_events_path, [event])
                except OSError:
                    pdf_path.unlink(missing_ok=True)
                    state["next_number"] = int(state["next_number"]) - 1
                    errors.append(
                        {
                            "order_id": order.order_id,
                            "message": "Buchungsereignis nicht schreibbar",
                        }
                    )
                    continue
                booking_path = Path(booking_events_path).expanduser().resolve()
            store.remember(state, order.order_id, number, name)
            store.save(config.data_dir, state)
        created.append(
            {
                "order_id": order.order_id,
                "invoice_number": number,
                "file": name,
                "buyer": order.buyer.name,
                "buyer_address": _address_dict(order.buyer),
                "gross": f"{order.gross_cents / 100:.2f}",
                "items": [line.title for line in order.lines],
                "output_dir": str(output_dir),
            }
        )
        log("Invoice PDF created")

    if not dry_run and created:
        try:
            stamp_job = write_stamp_job(output_dir, config.seller, created)
        except OSError as exc:
            errors.append(
                {
                    "order_id": "",
                    "message": f"Internetmarke-Job nicht schreibbar: {exc}",
                }
            )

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
        "stamp_job": str(stamp_job) if stamp_job else None,
        "booking_events": str(booking_path) if booking_path else None,
        "created": created,
        "existing": existing,
        "skipped": skipped,
        "errors": errors,
    }
