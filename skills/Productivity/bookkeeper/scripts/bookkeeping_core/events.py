"""Validation and idempotent import of bookkeeping events."""

from __future__ import annotations

import json
import math
import sqlite3
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .db import (
    BookkeepingError,
    append_audit,
    canonical_json,
    sha256_json,
    transaction,
    utc_now,
)
from .ledger import build_journal_lines, create_journal_entry
from .money import tax_from_net_cents


EVENT_SCHEMA = "bookkeeper.event.v1"
LEGACY_EVENT_SCHEMA = "euer-bookkeeping.event.v1"
REVENUE_ACCOUNT_BY_CASE = {
    "standard_19": "4000",
    "standard_7": "4010",
    "small_business": "4030",
    "tax_free": "4020",
}
EXPENSE_ACCOUNTS = {"4100", "4200", "4300", "4400", "4500", "4600", "4700", "4800", "4900"}


class EventValidationError(ValueError):
    """A sanitized event-validation failure identified by a stable code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _string(mapping: dict[str, Any], key: str, code: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise EventValidationError(code)
    return value.strip()


def _optional_string(mapping: dict[str, Any], key: str) -> str | None:
    value = mapping.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise EventValidationError("invalid_counterparty")
    return value.strip() or None


def _mapping(value: object, code: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise EventValidationError(code)
    return value


def _cents(mapping: dict[str, Any], key: str, *, allow_zero: bool = True) -> int:
    value = mapping.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise EventValidationError("invalid_money")
    if value < 0 or (not allow_zero and value == 0):
        raise EventValidationError("invalid_money")
    return value


def _iso_date(value: object, code: str) -> str:
    if not isinstance(value, str):
        raise EventValidationError(code)
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise EventValidationError(code) from exc
    if parsed.isoformat() != value:
        raise EventValidationError(code)
    return value


def _utc_timestamp(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise EventValidationError("invalid_occurred_at")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise EventValidationError("invalid_occurred_at") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise EventValidationError("invalid_occurred_at")
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _validate_quantity(line: dict[str, Any]) -> None:
    quantity = line.get("quantity", 1)
    if isinstance(quantity, bool) or not isinstance(quantity, (int, float)):
        raise EventValidationError("invalid_quantity")
    if isinstance(quantity, float) and not math.isfinite(quantity):
        raise EventValidationError("invalid_quantity")
    if quantity <= 0:
        raise EventValidationError("invalid_quantity")


def _validate_line_tax(tax_case: str, rate: int) -> None:
    if rate < 0 or rate > 10_000:
        raise EventValidationError("invalid_tax_rate")
    if tax_case == "standard_19" and rate != 1900:
        raise EventValidationError("invalid_tax_rate")
    if tax_case == "standard_7" and rate != 700:
        raise EventValidationError("invalid_tax_rate")
    if tax_case in {"small_business", "tax_free"} and rate != 0:
        raise EventValidationError("invalid_tax_rate")
    if tax_case == "standard" and rate <= 0:
        raise EventValidationError("invalid_tax_rate")


def _revenue_account_for_line(tax_case: str, rate: int) -> str:
    if tax_case != "standard":
        return REVENUE_ACCOUNT_BY_CASE[tax_case]
    return "4010" if rate == 700 else "4000"


def _validate_event(raw: object) -> dict[str, Any]:
    event = _mapping(raw, "invalid_event")
    if event.get("schema") not in {EVENT_SCHEMA, LEGACY_EVENT_SCHEMA}:
        raise EventValidationError("unsupported_event_schema")
    event_id = _string(event, "event_id", "invalid_event_id")
    idempotency_key = _string(event, "idempotency_key", "invalid_idempotency_key")
    event_type = _string(event, "type", "invalid_event_type")
    if event_type not in {"sales_invoice_paid", "expense_paid"}:
        raise EventValidationError("unsupported_event_type")
    occurred_at = _utc_timestamp(event.get("occurred_at"))
    source = _string(event, "source", "invalid_source")
    source_id = _string(event, "source_id", "invalid_source_id")
    if event.get("currency") != "EUR":
        raise EventValidationError("unsupported_currency")

    tax_case = _string(event, "tax_case", "invalid_tax_case")
    allowed_cases = (
        {"standard", "standard_19", "standard_7", "small_business", "tax_free"}
        if event_type == "sales_invoice_paid"
        else {"standard_19", "standard_7", "no_input_vat"}
    )
    if tax_case not in allowed_cases:
        raise EventValidationError("invalid_tax_case")

    counterparty = _mapping(event.get("counterparty"), "invalid_counterparty")
    expected_role = "customer" if event_type == "sales_invoice_paid" else "supplier"
    if counterparty.get("role") != expected_role:
        raise EventValidationError("invalid_counterparty_role")
    party = {
        "role": expected_role,
        "name": _string(counterparty, "name", "invalid_counterparty"),
        "street": "",
        "postal_code": "",
        "city": "",
        "country": "",
        "vat_id": _optional_string(counterparty, "vat_id"),
    }
    address_fields = ("street", "postal_code", "city", "country")
    if expected_role == "customer":
        for field in address_fields:
            party[field] = _string(counterparty, field, "invalid_counterparty")
        if len(party["country"]) != 2:
            raise EventValidationError("invalid_counterparty")
    else:
        for field in address_fields:
            value = counterparty.get(field, "")
            if value is None:
                value = ""
            if not isinstance(value, str):
                raise EventValidationError("invalid_counterparty")
            party[field] = value.strip()
        if party["country"] and len(party["country"]) != 2:
            raise EventValidationError("invalid_counterparty")

    document = _mapping(event.get("document"), "invalid_document")
    document_kind = _string(document, "kind", "invalid_document")
    allowed_documents = (
        {"sales_invoice"} if event_type == "sales_invoice_paid" else {"purchase_invoice", "receipt"}
    )
    if document_kind not in allowed_documents:
        raise EventValidationError("invalid_document_kind")
    document_data = {
        "kind": document_kind,
        "number": _string(document, "number", "invalid_document"),
        "document_date": _iso_date(document.get("date"), "invalid_document_date"),
        "service_date": (
            _iso_date(document.get("service_date"), "invalid_service_date")
            if document.get("service_date") not in {None, ""}
            else None
        ),
        "file": _string(document, "file", "invalid_document_file"),
        "sha256": _string(document, "sha256", "invalid_document_sha256").lower(),
    }
    if len(document_data["sha256"]) != 64 or any(
        character not in "0123456789abcdef" for character in document_data["sha256"]
    ):
        raise EventValidationError("invalid_document_sha256")

    payment = _mapping(event.get("payment"), "invalid_payment")
    payment_data = {
        "method": _string(payment, "method", "invalid_payment"),
        "paid_at": _iso_date(payment.get("paid_at"), "invalid_payment_date"),
        "amount_cents": _cents(payment, "amount_cents", allow_zero=False),
    }

    lines_value = event.get("lines")
    if not isinstance(lines_value, list) or not lines_value:
        raise EventValidationError("invalid_lines")
    lines: list[dict[str, Any]] = []
    for raw_line in lines_value:
        line = _mapping(raw_line, "invalid_line")
        _validate_quantity(line)
        description = _string(line, "description", "invalid_line_description")
        gross = _cents(line, "gross_cents", allow_zero=False)
        net = _cents(line, "net_cents", allow_zero=False)
        tax = _cents(line, "tax_cents")
        rate = _cents(line, "tax_rate_bp")
        account = _string(line, "account", "invalid_account")
        _validate_line_tax(tax_case, rate)
        if gross != net + tax:
            raise EventValidationError("line_total_mismatch")
        if tax != tax_from_net_cents(net, rate):
            raise EventValidationError("tax_arithmetic_mismatch")
        if event_type == "sales_invoice_paid":
            if account != _revenue_account_for_line(tax_case, rate):
                raise EventValidationError("invalid_account_for_tax_case")
        elif account not in EXPENSE_ACCOUNTS:
            raise EventValidationError("invalid_expense_account")
        lines.append(
            {
                "description": description,
                "gross_cents": gross,
                "net_cents": net,
                "tax_cents": tax,
                "tax_rate_bp": rate,
                "account": account,
            }
        )
    if sum(line["gross_cents"] for line in lines) != payment_data["amount_cents"]:
        raise EventValidationError("payment_total_mismatch")

    return {
        "event": event,
        "event_id": event_id,
        "idempotency_key": idempotency_key,
        "type": event_type,
        "occurred_at": occurred_at,
        "source": source,
        "source_id": source_id,
        "tax_case": tax_case,
        "party": party,
        "document": document_data,
        "payment": payment_data,
        "lines": lines,
    }


def _store_party(connection: sqlite3.Connection, party: dict[str, Any], created_at: str) -> int:
    row = connection.execute(
        """
        SELECT id FROM parties
        WHERE role = ? AND name = ? AND street = ? AND postal_code = ? AND city = ?
          AND country = ? AND COALESCE(vat_id, '') = COALESCE(?, '')
        ORDER BY id LIMIT 1
        """,
        (
            party["role"],
            party["name"],
            party["street"],
            party["postal_code"],
            party["city"],
            party["country"],
            party["vat_id"],
        ),
    ).fetchone()
    if row is not None:
        return int(row["id"])
    cursor = connection.execute(
        """
        INSERT INTO parties(role, name, street, postal_code, city, country, vat_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            party["role"],
            party["name"],
            party["street"],
            party["postal_code"],
            party["city"],
            party["country"],
            party["vat_id"],
            created_at,
        ),
    )
    return int(cursor.lastrowid)


def _store_document(
    connection: sqlite3.Connection,
    document: dict[str, Any],
    *,
    source: str,
    source_id: str,
    created_at: str,
) -> int:
    row = connection.execute(
        """
        SELECT id FROM documents
        WHERE kind = ? AND number = ? AND document_date = ? AND source = ?
          AND source_id = ? AND sha256 = ?
        ORDER BY id LIMIT 1
        """,
        (
            document["kind"],
            document["number"],
            document["document_date"],
            source,
            source_id,
            document["sha256"],
        ),
    ).fetchone()
    if row is not None:
        return int(row["id"])
    cursor = connection.execute(
        """
        INSERT INTO documents(
            kind, number, document_date, service_date, source, source_id,
            original_path, sha256, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            document["kind"],
            document["number"],
            document["document_date"],
            document["service_date"],
            source,
            source_id,
            document["file"],
            document["sha256"],
            created_at,
        ),
    )
    return int(cursor.lastrowid)


def _insert_validated(
    connection: sqlite3.Connection, validated: dict[str, Any], payload_json: str, payload_sha256: str
) -> None:
    """Insert one validated payment event inside the caller's transaction."""

    created_at = utc_now()
    _store_party(connection, validated["party"], created_at)
    document_id = _store_document(
        connection,
        validated["document"],
        source=validated["source"],
        source_id=validated["source_id"],
        created_at=created_at,
    )
    _insert_event_row(connection, validated, payload_json, payload_sha256, created_at)
    journal_lines = build_journal_lines(
        {
            "type": validated["type"],
            "tax_case": validated["tax_case"],
            "payment": validated["payment"],
            "lines": validated["lines"],
        }
    )
    create_journal_entry(
        connection,
        event_id=validated["event_id"],
        booking_date=validated["payment"]["paid_at"],
        description=f"{validated['type']} {validated['document']['number']}",
        lines=journal_lines,
        document_id=document_id,
    )
    append_audit(
        connection,
        action="import_event",
        entity="event",
        entity_id=validated["event_id"],
        data_sha256=payload_sha256,
    )


def _insert_event_row(
    connection: sqlite3.Connection,
    validated: dict[str, Any],
    payload_json: str,
    payload_sha256: str,
    created_at: str,
) -> None:
    connection.execute(
        """
        INSERT INTO events(
            event_id, idempotency_key, type, occurred_at, source, source_id,
            payload_json, payload_sha256, imported_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            validated["event_id"],
            validated["idempotency_key"],
            validated["type"],
            validated["occurred_at"],
            validated["source"],
            validated["source_id"],
            payload_json,
            payload_sha256,
            created_at,
        ),
    )


def _existing_status(
    connection: sqlite3.Connection, validated: dict[str, Any], payload_sha256: str
) -> str | None:
    existing = connection.execute(
        "SELECT event_id, payload_sha256 FROM events WHERE idempotency_key = ?",
        (validated["idempotency_key"],),
    ).fetchone()
    if existing is not None:
        if str(existing["payload_sha256"]) != payload_sha256:
            raise EventValidationError("idempotency_payload_conflict")
        return "duplicate"
    if connection.execute(
        "SELECT 1 FROM events WHERE event_id = ?", (validated["event_id"],)
    ).fetchone():
        raise EventValidationError("event_id_conflict")
    return None


def _import_in_transaction(connection: sqlite3.Connection, raw_event: object) -> str:
    event = _mapping(raw_event, "invalid_event")
    if event.get("type") == REVERSAL_TYPE:
        validated = _validate_reversal(event)
    else:
        validated = _validate_event(event)
        corrects = _corrects_event_id(event)
        if corrects is not None:
            validated["corrects_event_id"] = corrects
    payload_json = canonical_json(event)
    payload_sha256 = sha256_json(event)
    status = _existing_status(connection, validated, payload_sha256)
    if status is not None:
        return status
    if validated["type"] == REVERSAL_TYPE:
        _insert_reversal(connection, validated, payload_json, payload_sha256)
    else:
        if "corrects_event_id" in validated:
            _require_reversed(connection, validated["corrects_event_id"])
        _insert_validated(connection, validated, payload_json, payload_sha256)
    return "imported"


def import_event(connection: sqlite3.Connection, raw_event: object) -> str:
    """Import one event in a single transaction and return imported/duplicate."""

    with transaction(connection):
        return _import_in_transaction(connection, raw_event)


# --------------------------------------------------------------------------
# storno (reversal) and correction
#
# A reversal is its own immutable event that references the original event by
# ID and books the mirror image of the original journal lines (debit and credit
# swapped) on the reversal date. A correction is a reversal plus a replacement
# event whose payload carries ``corrects_event_id``; both are written in one
# transaction. Existing rows are never updated or deleted.


REVERSAL_TYPE = "reversal"
REVERSAL_SOURCE = "bookkeeper"


def _corrects_event_id(event: dict[str, Any]) -> str | None:
    value = event.get("corrects_event_id")
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise EventValidationError("invalid_corrects_event_id")
    return value.strip()


def _validate_reversal(event: dict[str, Any]) -> dict[str, Any]:
    if event.get("schema") != EVENT_SCHEMA:
        raise EventValidationError("unsupported_event_schema")
    original = _string(event, "reverses_event_id", "invalid_reverses_event_id")
    expected_key = f"reversal:{original}"
    if event.get("idempotency_key") != expected_key:
        raise EventValidationError("invalid_idempotency_key")
    return {
        "event": event,
        "event_id": _string(event, "event_id", "invalid_event_id"),
        "idempotency_key": expected_key,
        "type": REVERSAL_TYPE,
        "occurred_at": _utc_timestamp(event.get("occurred_at")),
        "source": _string(event, "source", "invalid_source"),
        "source_id": original,
        "reverses_event_id": original,
        "booking_date": _iso_date(event.get("booking_date"), "invalid_booking_date"),
        "reason": _string(event, "reason", "invalid_reason"),
    }


def _reversal_of(connection: sqlite3.Connection, event_id: str) -> str | None:
    row = connection.execute(
        "SELECT event_id FROM events WHERE idempotency_key = ?", (f"reversal:{event_id}",)
    ).fetchone()
    return str(row["event_id"]) if row else None


def _require_reversed(connection: sqlite3.Connection, original_id: str) -> None:
    if _reversal_of(connection, original_id) is None:
        raise EventValidationError("correction_without_reversal")


def _insert_reversal(
    connection: sqlite3.Connection,
    validated: dict[str, Any],
    payload_json: str,
    payload_sha256: str,
) -> None:
    original_id = validated["reverses_event_id"]
    original = connection.execute(
        "SELECT event_id, type FROM events WHERE event_id = ?", (original_id,)
    ).fetchone()
    if original is None:
        raise EventValidationError("reversal_target_not_found")
    if str(original["type"]) == REVERSAL_TYPE:
        raise EventValidationError("reversal_of_reversal")
    entry = connection.execute(
        "SELECT entry_id, booking_date FROM journal_entries WHERE event_id = ?",
        (original_id,),
    ).fetchone()
    if entry is None:
        raise EventValidationError("reversal_target_without_entry")
    if validated["booking_date"] < str(entry["booking_date"]):
        raise EventValidationError("reversal_before_original")
    lines = connection.execute(
        """
        SELECT account_code, debit_cents, credit_cents, tax_rate_bp, tax_case,
               document_id, memo
        FROM journal_lines WHERE entry_id = ? ORDER BY line_no
        """,
        (entry["entry_id"],),
    ).fetchall()
    created_at = utc_now()
    _insert_event_row(connection, validated, payload_json, payload_sha256, created_at)
    document_ids = {line["document_id"] for line in lines}
    create_journal_entry(
        connection,
        event_id=validated["event_id"],
        booking_date=validated["booking_date"],
        description=f"Storno {original_id}",
        lines=mirror_lines(lines),
        document_id=next(iter(document_ids)) if len(document_ids) == 1 else None,
    )
    append_audit(
        connection,
        action="import_event",
        entity="event",
        entity_id=validated["event_id"],
        data_sha256=payload_sha256,
    )


def mirror_lines(lines: Iterable[sqlite3.Row | dict[str, Any]]) -> list[dict[str, Any]]:
    """Return journal lines with debit and credit swapped (the storno image)."""

    mirrored = []
    for line in lines:
        mirrored.append(
            {
                "account_code": str(line["account_code"]),
                "debit_cents": int(line["credit_cents"]),
                "credit_cents": int(line["debit_cents"]),
                "tax_rate_bp": int(line["tax_rate_bp"]),
                "tax_case": str(line["tax_case"]),
                "memo": f"Storno: {line['memo'] or ''}".strip(),
            }
        )
    return mirrored


def build_reversal(original_event_id: str, *, booking_date: str, reason: str) -> dict[str, Any]:
    """Build the deterministic reversal event for one original event."""

    return {
        "schema": EVENT_SCHEMA,
        "event_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"bookkeeper-reversal:{original_event_id}")),
        "type": REVERSAL_TYPE,
        "occurred_at": utc_now(),
        "source": REVERSAL_SOURCE,
        "idempotency_key": f"reversal:{original_event_id}",
        "reverses_event_id": original_event_id,
        "booking_date": booking_date,
        "reason": reason,
    }


def reverse_event(
    connection: sqlite3.Connection,
    original_event_id: str,
    *,
    booking_date: str,
    reason: str,
    replacement: object | None = None,
) -> dict[str, Any]:
    """Write a storno and optionally a replacement event in one transaction."""

    if not reason.strip():
        raise EventValidationError("invalid_reason")
    with transaction(connection):
        existing = _reversal_of(connection, original_event_id)
        if existing is not None and replacement is None:
            return {"status": "duplicate", "reversal_event_id": existing}
        if existing is None:
            reversal = build_reversal(
                original_event_id, booking_date=booking_date, reason=reason.strip()
            )
            _import_in_transaction(connection, reversal)
            existing = str(reversal["event_id"])
        result: dict[str, Any] = {"status": "reversed", "reversal_event_id": existing}
        if replacement is not None:
            replacement_event = _mapping(replacement, "invalid_event")
            if replacement_event.get("type") == REVERSAL_TYPE:
                raise EventValidationError("invalid_correction")
            if _corrects_event_id(replacement_event) != original_event_id:
                raise EventValidationError("correction_reference_mismatch")
            status = _import_in_transaction(connection, replacement_event)
            result["replacement_event_id"] = str(replacement_event.get("event_id"))
            result["replacement_status"] = status
            result["status"] = "corrected"
    return result


def reversal_issues(connection: sqlite3.Connection) -> dict[str, int]:
    """Count reversals that do not mirror their original or point nowhere."""

    issues = {"reversal_target_missing": 0, "reversal_mismatch": 0, "correction_unreversed": 0}
    rows = connection.execute(
        "SELECT event_id, payload_json FROM events WHERE type = ?", (REVERSAL_TYPE,)
    ).fetchall()
    for row in rows:
        try:
            original_id = str(json.loads(row["payload_json"])["reverses_event_id"])
        except (KeyError, TypeError, ValueError):
            issues["reversal_target_missing"] += 1
            continue
        original = _entry_lines(connection, original_id)
        reversal = _entry_lines(connection, str(row["event_id"]))
        if original is None:
            issues["reversal_target_missing"] += 1
            continue
        expected = [
            (line["account_code"], line["credit_cents"], line["debit_cents"]) for line in original
        ]
        actual = [
            (line["account_code"], line["debit_cents"], line["credit_cents"])
            for line in reversal or []
        ]
        if expected != actual:
            issues["reversal_mismatch"] += 1
    for row in connection.execute("SELECT payload_json FROM events WHERE type <> ?", (REVERSAL_TYPE,)):
        try:
            corrects = json.loads(row["payload_json"]).get("corrects_event_id")
        except (TypeError, ValueError, AttributeError):
            continue
        if corrects and _reversal_of(connection, str(corrects)) is None:
            issues["correction_unreversed"] += 1
    return {key: value for key, value in issues.items() if value}


def _entry_lines(connection: sqlite3.Connection, event_id: str) -> list[sqlite3.Row] | None:
    entry = connection.execute(
        "SELECT entry_id FROM journal_entries WHERE event_id = ?", (event_id,)
    ).fetchone()
    if entry is None:
        return None
    return connection.execute(
        """
        SELECT account_code, debit_cents, credit_cents FROM journal_lines
        WHERE entry_id = ? ORDER BY line_no
        """,
        (entry["entry_id"],),
    ).fetchall()


def _records_from_file(path: Path) -> Iterable[tuple[int, object, str | None]]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        yield 1, None, "file_read_error"
        return
    if not text.strip():
        yield 1, None, "empty_file"
        return

    suffix = path.suffix.lower()
    if suffix in {".jsonl", ".ndjson"}:
        for line_number, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                yield line_number, json.loads(line), None
            except (json.JSONDecodeError, ValueError):
                yield line_number, None, "invalid_json"
        return

    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        combined: list[tuple[int, object, str | None]] = []
        for line_number, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                combined.append((line_number, json.loads(line), None))
            except (json.JSONDecodeError, ValueError):
                combined.append((line_number, None, "invalid_json"))
        yield from combined
        return

    if isinstance(parsed, list):
        for index, item in enumerate(parsed, start=1):
            yield index, item, None
    else:
        yield 1, parsed, None


def import_event_files(connection: sqlite3.Connection, paths: list[str]) -> dict[str, Any]:
    """Import all records and return only aggregate counts and error codes."""

    imported = 0
    duplicates = 0
    errors: list[dict[str, object]] = []
    for file_index, path_value in enumerate(paths, start=1):
        path = Path(path_value)
        for record_number, raw_event, parse_error in _records_from_file(path):
            if parse_error is not None:
                errors.append(
                    {"file": file_index, "record": record_number, "error": parse_error}
                )
                continue
            try:
                result = import_event(connection, raw_event)
            except EventValidationError as exc:
                errors.append(
                    {"file": file_index, "record": record_number, "error": exc.code}
                )
            except sqlite3.DatabaseError:
                raise BookkeepingError("database_write_failed", 6) from None
            else:
                if result == "imported":
                    imported += 1
                else:
                    duplicates += 1
    return {"imported": imported, "duplicates": duplicates, "errors": errors}
