"""Write private, idempotent bookkeeping events for the EÜR importer."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

SCHEMA = "bookkeeper.event.v1"
NAMESPACE = uuid.NAMESPACE_URL


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _digest(value: Any) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def _tax_case(payload: dict[str, Any]) -> str:
    if payload.get("tax_note"):
        return "small_business"
    rates = {
        int(line.get("tax_rate_bp") or 0)
        for line in payload.get("lines") or []
        if isinstance(line, dict)
    }
    if rates == {1900}:
        return "standard_19"
    if rates == {700}:
        return "standard_7"
    if not rates or rates == {0}:
        return "tax_free"
    return "standard"


def _revenue_account(tax_case: str) -> str:
    return {
        "small_business": "4030",
        "standard_19": "4000",
        "standard_7": "4010",
        "tax_free": "4020",
    }.get(tax_case, "4000")


def _tax_from_net(net_cents: int, rate_bp: int) -> int:
    # Mirrors bookkeeping_core.money.tax_from_net_cents (half-up).
    return int(
        (Decimal(net_cents) * Decimal(rate_bp) / Decimal(10000)).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
    )


def _fold_negative_lines(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge discount (negative) lines into their positive siblings.

    The bookkeeper importer only accepts positive line amounts, so an eBay
    order with a discount line could never be booked (invalid_money). Lines
    are grouped by tax rate and account; the group total stays exact.
    """
    if all(int(line.get("gross_cents") or 0) > 0 for line in lines):
        return lines
    groups: dict[tuple[int, str], dict[str, Any]] = {}
    for line in lines:
        key = (int(line.get("tax_rate_bp") or 0), str(line.get("account") or ""))
        group = groups.setdefault(
            key,
            {
                "descriptions": [],
                "quantity": 0,
                "gross_cents": 0,
                "tax_rate_bp": key[0],
                "account": key[1],
            },
        )
        group["descriptions"].append(str(line.get("description") or ""))
        group["gross_cents"] += int(line.get("gross_cents") or 0)
        if int(line.get("gross_cents") or 0) > 0:
            group["quantity"] += int(line.get("quantity") or 0)
    folded: list[dict[str, Any]] = []
    for group in groups.values():
        gross = group["gross_cents"]
        if gross <= 0:
            continue
        rate = group["tax_rate_bp"]
        net = gross
        if rate:
            base = int(
                (Decimal(gross) * Decimal(10000) / Decimal(10000 + rate)).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
            net = base
            for candidate in (base, base - 1, base + 1, base - 2, base + 2):
                if candidate + _tax_from_net(candidate, rate) == gross:
                    net = candidate
                    break
        folded.append(
            {
                "description": "; ".join(d for d in group["descriptions"] if d)[:500],
                "quantity": max(group["quantity"], 1),
                "gross_cents": gross,
                "net_cents": net,
                "tax_cents": _tax_from_net(net, rate) if rate else 0,
                "tax_rate_bp": rate,
                "account": group["account"],
            }
        )
    return folded


def sales_event(
    payload: dict[str, Any],
    *,
    pdf_path: Path,
    occurred_at: str | None = None,
) -> dict[str, Any]:
    """Build one event from the in-memory invoice payload.

    The caller keeps this object private. It is never part of the aggregate
    command output.
    """
    invoice_number = str(payload.get("invoice_number") or "")
    order_id = str(payload.get("order_id") or "")
    tax_case = _tax_case(payload)
    account = _revenue_account(tax_case)
    lines = []
    for line in payload.get("lines") or []:
        if not isinstance(line, dict):
            continue
        lines.append(
            {
                "description": str(line.get("description") or ""),
                "quantity": int(line.get("quantity") or 0),
                "gross_cents": int(line.get("gross_cents") or 0),
                "net_cents": int(line.get("net_cents") or 0),
                "tax_cents": int(line.get("tax_cents") or 0),
                "tax_rate_bp": int(line.get("tax_rate_bp") or 0),
                "account": account,
            }
        )
    lines = _fold_negative_lines(lines)
    totals = payload.get("totals") or {}
    gross_cents = int(totals.get("gross_cents") or 0)
    when = occurred_at or _now()
    event = {
        "schema": SCHEMA,
        "event_id": str(uuid.uuid5(NAMESPACE, f"ebay-invoice:{order_id}")),
        "type": "sales_invoice_paid",
        "occurred_at": when,
        "source": "ebay-invoice-export",
        "source_id": order_id,
        "idempotency_key": f"ebay-invoice:{order_id}",
        "currency": "EUR",
        "counterparty": {
            "role": "customer",
            **(payload.get("buyer") or {}),
        },
        "document": {
            "kind": "sales_invoice",
            "number": invoice_number,
            "date": str(payload.get("invoice_date") or ""),
            "service_date": str(payload.get("service_date") or ""),
            "file": str(pdf_path),
            "sha256": _file_digest(pdf_path),
        },
        "payment": {
            "method": "ebay",
            "paid_at": str(payload.get("invoice_date") or ""),
            "amount_cents": gross_cents,
        },
        "tax_case": tax_case,
        "lines": lines,
        "metadata": {
            "invoice_number": invoice_number,
            "source_payload_sha256": _digest(payload),
        },
    }
    return event


def _eur_to_cents(value: Any) -> int:
    text = str(value or "0").strip().replace(",", ".")
    try:
        amount = Decimal(text) * 100
    except (InvalidOperation, ValueError):
        return 0
    return int(amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def stamp_events(job: dict[str, Any], *, occurred_at: str | None = None) -> list[dict[str, Any]]:
    """Build one expense event per purchased stamp sheet."""
    total_cents = int(job.get("purchased_cents") or 0)
    if total_cents <= 0 or job.get("status") == "duplicate":
        return []
    job_file = Path(str(job.get("job_file") or ""))
    source_id = job_file.stem or "internetmarke"
    when = occurred_at or _now()
    sheets = [
        item
        for item in job.get("sheets") or []
        if isinstance(item, dict) and item.get("pdf_path")
    ]
    if not sheets:
        sheets = [{}]
    events: list[dict[str, Any]] = []
    for index, sheet in enumerate(sheets, start=1):
        cents = _eur_to_cents(sheet.get("total_eur"))
        if cents <= 0 and len(sheets) == 1:
            cents = total_cents
        if cents <= 0:
            continue
        sheet_id = str(sheet.get("sheet_id") or f"{source_id}-{index}")
        pdf_path = Path(str(sheet.get("pdf_path") or ""))
        pdf_sha256 = _file_digest(pdf_path) if str(pdf_path) else ""
        events.append(
            {
                "schema": SCHEMA,
                "event_id": str(uuid.uuid5(NAMESPACE, f"internetmarke:{source_id}:{sheet_id}")),
                "type": "expense_paid",
                "occurred_at": when,
                "source": "ebay-invoice-export",
                "source_id": source_id,
                "idempotency_key": f"internetmarke:{source_id}:{sheet_id}",
                "currency": "EUR",
                "counterparty": {"role": "supplier", "name": "Deutsche Post"},
                "document": {
                    "kind": "receipt",
                    "number": sheet_id,
                    "date": when[:10],
                    "service_date": "",
                    "file": str(pdf_path) if pdf_sha256 else "",
                    "sha256": pdf_sha256,
                },
                "payment": {
                    "method": "internetmarke",
                    "paid_at": when[:10],
                    "amount_cents": cents,
                },
                "tax_case": "no_input_vat",
                "lines": [
                    {
                        "description": "Deutsche Post Internetmarke",
                        "quantity": 1,
                        "gross_cents": cents,
                        "net_cents": cents,
                        "tax_cents": 0,
                        "tax_rate_bp": 0,
                        "account": "4300",
                    }
                ],
                "metadata": {"job_file": job_file.name, "sheet": sheet_id},
            }
        )
    return events


def stamp_event(job: dict[str, Any], *, occurred_at: str | None = None) -> dict[str, Any] | None:
    """Compatibility helper returning the first purchased sheet event."""
    events = stamp_events(job, occurred_at=occurred_at)
    return events[0] if events else None


def append_jsonl(path: Path, events: list[dict[str, Any]]) -> None:
    """Append events as JSONL with restrictive permissions."""
    if not events:
        return
    path = path.expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
        for event in events:
            handle.write(
                json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n"
            )
