"""Idempotent staging of bank, PayPal and eBay payment exports.

The importer reads the transaction CSV that sevDesk writes per payment account
(``Konten/<account>/transactions.csv``): UTF-8 with one or more byte-order
marks, ``;`` separated, every field quoted, columns ``Status; Name;
Beschreibung; Bezahldatum; Betrag`` plus an empty trailing field, German dates
(``DD.MM.YYYY``) and German amounts (``-1.234,56``).

Rows are only *staged* in ``payment_transactions``. Nothing is booked until a
person runs ``book-transaction`` for one staged row. Re-importing the same or
an overlapping export is idempotent: every row gets a stable key derived from
the payment account, date, amount, counterparty, description and the row's
occurrence number among identical rows in the same file. The source status
(``offen``/``Gebucht``/``Privat``) is stored but not part of the key, so a later
export with changed sevDesk status does not duplicate rows.
"""

from __future__ import annotations

import csv
import hashlib
import io
import os
import sqlite3
import uuid
from datetime import date
from pathlib import Path
from typing import Any

from .db import (
    BookkeepingError,
    append_audit,
    canonical_json,
    ensure_staging_schema,
    sha256_json,
    transaction,
    utc_now,
)
from .events import EXPENSE_ACCOUNTS, EVENT_SCHEMA, import_event


SEVDESK_FORMAT = "sevdesk-transactions-v1"
SEVDESK_COLUMNS = ("Status", "Name", "Beschreibung", "Bezahldatum", "Betrag")
PAYMENT_ACCOUNTS = ("bank", "paypal", "ebay", "cash")


class PaymentImportError(BookkeepingError):
    def __init__(self, code: str) -> None:
        super().__init__(code, 3)


def parse_german_amount(value: str) -> int:
    """Parse ``-1.234,56`` into signed integer cents without floats."""

    text = value.strip().replace("\u00a0", "").replace(" ", "")
    if not text:
        raise PaymentImportError("invalid_amount")
    sign = -1 if text.startswith("-") else 1
    text = text.lstrip("+-")
    if "," in text:
        whole, _, fraction = text.rpartition(",")
    else:
        whole, fraction = text, "00"
    whole = whole.replace(".", "")
    if not whole.isdigit() or not fraction.isdigit() or len(fraction) > 2:
        raise PaymentImportError("invalid_amount")
    return sign * (int(whole) * 100 + int(fraction.ljust(2, "0")))


def parse_german_date(value: str) -> str:
    try:
        day, month, year = value.strip().split(".")
        return date(int(year), int(month), int(day)).isoformat()
    except (ValueError, TypeError) as exc:
        raise PaymentImportError("invalid_date") from exc


def read_sevdesk_csv(path: Path) -> tuple[list[dict[str, Any]], str]:
    """Return parsed rows and the SHA-256 of the source file (read-only)."""

    raw = path.read_bytes()
    file_sha256 = hashlib.sha256(raw).hexdigest()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PaymentImportError("csv_encoding_unsupported") from exc
    text = text.lstrip("\ufeff")
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=";", quotechar='"')
    try:
        header = next(reader)
    except StopIteration as exc:
        raise PaymentImportError("csv_empty") from exc
    if tuple(column.strip() for column in header[: len(SEVDESK_COLUMNS)]) != SEVDESK_COLUMNS:
        raise PaymentImportError("csv_header_unrecognized")
    rows: list[dict[str, Any]] = []
    for record in reader:
        if not any(field.strip() for field in record):
            continue
        if len(record) < len(SEVDESK_COLUMNS):
            raise PaymentImportError("csv_row_too_short")
        status, name, description, paid, amount = (field.strip() for field in record[:5])
        cents = parse_german_amount(amount)
        if cents == 0:
            continue
        rows.append(
            {
                "source_status": status,
                "counterparty": name,
                "description": description,
                "booking_date": parse_german_date(paid),
                "amount_cents": cents,
            }
        )
    return rows, file_sha256


def transaction_key(payment_account: str, row: dict[str, Any], occurrence: int) -> str:
    return sha256_json(
        {
            "account": payment_account,
            "date": row["booking_date"],
            "amount_cents": row["amount_cents"],
            "counterparty": row["counterparty"],
            "description": row["description"],
            "occurrence": occurrence,
        }
    )


def import_payment_csv(
    connection: sqlite3.Connection, path: Path, *, payment_account: str
) -> dict[str, Any]:
    """Stage all rows of one export; return aggregate counts only."""

    if payment_account not in PAYMENT_ACCOUNTS:
        raise PaymentImportError("invalid_payment_account")
    rows, file_sha256 = read_sevdesk_csv(path)
    ensure_staging_schema(connection)
    seen: dict[tuple[Any, ...], int] = {}
    staged = 0
    duplicates = 0
    with transaction(connection):
        now = utc_now()
        for row in rows:
            identity = (
                row["booking_date"],
                row["amount_cents"],
                row["counterparty"],
                row["description"],
            )
            occurrence = seen.get(identity, 0) + 1
            seen[identity] = occurrence
            key = transaction_key(payment_account, row, occurrence)
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO payment_transactions(
                    tx_key, payment_account, booking_date, amount_cents, counterparty,
                    description, source_status, source_format, source_file_sha256, imported_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    key,
                    payment_account,
                    row["booking_date"],
                    row["amount_cents"],
                    row["counterparty"],
                    row["description"],
                    row["source_status"],
                    SEVDESK_FORMAT,
                    file_sha256,
                    now,
                ),
            )
            if cursor.rowcount:
                staged += 1
            else:
                duplicates += 1
        if staged:
            append_audit(
                connection,
                action="stage_payments",
                entity="payment_file",
                entity_id=file_sha256,
                data_sha256=sha256_json({"account": payment_account, "staged": staged}),
            )
    return {
        "payment_account": payment_account,
        "rows": len(rows),
        "staged": staged,
        "duplicates": duplicates,
    }


def list_transactions(
    connection: sqlite3.Connection,
    *,
    payment_account: str | None = None,
    unbooked_only: bool = False,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Return staged rows for local review, newest first."""

    ensure_staging_schema(connection)
    clauses = []
    params: list[Any] = []
    if payment_account:
        clauses.append("t.payment_account = ?")
        params.append(payment_account)
    if unbooked_only:
        clauses.append("e.event_id IS NULL")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = connection.execute(
        f"""
        SELECT t.tx_key, t.payment_account, t.booking_date, t.amount_cents, t.counterparty,
               t.description, t.source_status, e.event_id
        FROM payment_transactions AS t
        LEFT JOIN events AS e ON e.idempotency_key = 'payment-tx:' || t.tx_key
        {where}
        ORDER BY t.booking_date DESC, t.tx_key
        LIMIT ?
        """,
        (*params, max(1, min(limit, 10_000))),
    ).fetchall()
    return [dict(row) for row in rows]


def build_transaction_expense(
    row: sqlite3.Row | dict[str, Any],
    *,
    expense_account: str,
    description: str,
    document_file: Path | None,
) -> dict[str, Any]:
    """Turn one outgoing staged payment into an ``expense_paid`` event."""

    amount = int(row["amount_cents"])
    if amount >= 0:
        raise PaymentImportError("transaction_not_outgoing")
    if expense_account not in EXPENSE_ACCOUNTS:
        raise PaymentImportError("invalid_expense_account")
    tx_key = str(row["tx_key"])
    if document_file is not None:
        try:
            data = document_file.read_bytes()
        except OSError as exc:
            raise PaymentImportError("document_unreadable") from exc
        document = {
            "kind": "receipt",
            "number": f"TX-{tx_key[:12]}",
            "date": str(row["booking_date"]),
            "file": str(document_file),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
    else:
        raise PaymentImportError("document_required")
    cents = -amount
    return {
        "schema": EVENT_SCHEMA,
        "event_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"payment-tx:{tx_key}")),
        "type": "expense_paid",
        "occurred_at": utc_now(),
        "source": f"payment-csv:{row['payment_account']}",
        "source_id": tx_key,
        "idempotency_key": f"payment-tx:{tx_key}",
        "currency": "EUR",
        "counterparty": {"role": "supplier", "name": str(row["counterparty"]) or "unbekannt"},
        "document": document,
        "payment": {
            "method": str(row["payment_account"]),
            "paid_at": str(row["booking_date"]),
            "amount_cents": cents,
        },
        "tax_case": "no_input_vat",
        "lines": [
            {
                "description": description or str(row["description"]) or "Zahlung",
                "quantity": 1,
                "gross_cents": cents,
                "net_cents": cents,
                "tax_cents": 0,
                "tax_rate_bp": 0,
                "account": expense_account,
            }
        ],
    }


def book_transaction(
    connection: sqlite3.Connection,
    tx_key: str,
    *,
    expense_account: str,
    description: str = "",
    document_file: Path | None = None,
    evidence_dir: Path | None = None,
) -> dict[str, Any]:
    """Explicitly book one staged outgoing payment (idempotent per row).

    Without a receipt file the staged payment line itself is the evidence: it
    is written once as a small private JSON record under ``evidence_dir`` and
    referenced by hash like any other document.
    """

    ensure_staging_schema(connection)
    rows = connection.execute(
        "SELECT * FROM payment_transactions WHERE tx_key LIKE ? || '%'", (tx_key,)
    ).fetchall()
    if len(tx_key) < 12 or not rows:
        raise PaymentImportError("transaction_not_found")
    if len(rows) > 1:
        raise PaymentImportError("transaction_key_ambiguous")
    row = rows[0]
    booked = connection.execute(
        "SELECT event_id FROM events WHERE idempotency_key = ?",
        (f"payment-tx:{row['tx_key']}",),
    ).fetchone()
    if booked is not None:
        return {"status": "duplicate", "event_id": str(booked["event_id"]), "tx_key": row["tx_key"]}
    if document_file is None:
        if evidence_dir is None:
            raise PaymentImportError("document_required")
        document_file = write_transaction_evidence(row, evidence_dir)
    event = build_transaction_expense(
        row, expense_account=expense_account, description=description, document_file=document_file
    )
    status = import_event(connection, event)
    return {"status": status, "event_id": event["event_id"], "tx_key": row["tx_key"]}


def write_transaction_evidence(row: sqlite3.Row | dict[str, Any], evidence_dir: Path) -> Path:
    """Write the staged payment row as a deterministic private evidence file."""

    record = {
        key: row[key]
        for key in (
            "tx_key",
            "payment_account",
            "booking_date",
            "amount_cents",
            "counterparty",
            "description",
            "source_status",
            "source_format",
            "source_file_sha256",
        )
    }
    evidence_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = evidence_dir / f"payment-tx-{str(row['tx_key'])[:16]}.json"
    payload = (canonical_json(record) + "\n").encode("utf-8")
    if target.exists():
        if target.read_bytes() != payload:
            raise PaymentImportError("evidence_conflict")
        return target
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(payload)
    return target
