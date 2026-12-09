"""SQLite storage, schema validation, and audit-chain support."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator


SCHEMA_VERSION = 1
# Additive migrations: version 2 stages bank/PayPal/eBay payment exports.
STAGING_SCHEMA_VERSION = 2
GENESIS_HASH = "0" * 64


class BookkeepingError(Exception):
    """An expected, sanitized command failure."""

    def __init__(self, code: str, exit_code: int = 3) -> None:
        super().__init__(code)
        self.code = code
        self.exit_code = exit_code


DEFAULT_ACCOUNTS: tuple[tuple[str, str, str, str, int], ...] = (
    ("4000", "Revenue, 19 %", "revenue", "revenue_19", 4000),
    ("4010", "Revenue, 7 %", "revenue", "revenue_7", 4010),
    ("4020", "Tax-free revenue", "revenue", "revenue_tax_free", 4020),
    ("4030", "Revenue under § 19 UStG", "revenue", "revenue_small_business", 4030),
    ("4100", "Goods purchased", "expense", "cogs", 4100),
    ("4200", "Subcontractor services", "expense", "services", 4200),
    ("4300", "Postage and shipping", "expense", "postage", 4300),
    ("4400", "Sales-platform fees", "expense", "fees", 4400),
    ("4500", "Office supplies", "expense", "office", 4500),
    ("4600", "Software and IT", "expense", "software", 4600),
    ("4700", "Advertising", "expense", "advertising", 4700),
    ("4800", "Travel", "expense", "travel", 4800),
    ("4900", "Other operating expenses", "expense", "other_expense", 4900),
    ("9000", "Bank", "asset", "asset", 9000),
    ("9010", "Cash", "asset", "asset", 9010),
    ("9100", "Input VAT", "vat_input", "vat_input", 9100),
    ("9200", "Output VAT", "vat_output", "vat_output", 9200),
)


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    euer_group TEXT NOT NULL,
    sort_order INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS parties (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role TEXT NOT NULL,
    name TEXT NOT NULL,
    street TEXT NOT NULL,
    postal_code TEXT NOT NULL,
    city TEXT NOT NULL,
    country TEXT NOT NULL,
    vat_id TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    number TEXT NOT NULL,
    document_date TEXT NOT NULL,
    service_date TEXT,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    original_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    type TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS journal_entries (
    entry_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE REFERENCES events(event_id),
    booking_date TEXT NOT NULL,
    description TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS journal_lines (
    line_id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id TEXT NOT NULL REFERENCES journal_entries(entry_id),
    line_no INTEGER NOT NULL,
    account_code TEXT NOT NULL REFERENCES accounts(code),
    debit_cents INTEGER NOT NULL,
    credit_cents INTEGER NOT NULL,
    tax_rate_bp INTEGER NOT NULL,
    tax_case TEXT NOT NULL,
    document_id INTEGER REFERENCES documents(id),
    memo TEXT,
    UNIQUE(entry_id, line_no),
    CHECK(debit_cents >= 0 AND credit_cents >= 0),
    CHECK(
        (debit_cents > 0 AND credit_cents = 0)
        OR (credit_cents > 0 AND debit_cents = 0)
    )
);

CREATE TABLE IF NOT EXISTS audit_log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    action TEXT NOT NULL,
    entity TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    data_sha256 TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    row_hash TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_occurred_at ON events(occurred_at);
CREATE INDEX IF NOT EXISTS idx_journal_entries_booking_date ON journal_entries(booking_date);
CREATE INDEX IF NOT EXISTS idx_journal_lines_entry_id ON journal_lines(entry_id);
CREATE INDEX IF NOT EXISTS idx_journal_lines_account_code ON journal_lines(account_code);
CREATE INDEX IF NOT EXISTS idx_audit_log_entity ON audit_log(entity, entity_id);

CREATE TRIGGER IF NOT EXISTS journal_entries_no_update
BEFORE UPDATE ON journal_entries
BEGIN
    SELECT RAISE(ABORT, 'journal_entries are immutable');
END;

CREATE TRIGGER IF NOT EXISTS journal_entries_no_delete
BEFORE DELETE ON journal_entries
BEGIN
    SELECT RAISE(ABORT, 'journal_entries are immutable');
END;

CREATE TRIGGER IF NOT EXISTS journal_lines_no_update
BEFORE UPDATE ON journal_lines
BEGIN
    SELECT RAISE(ABORT, 'journal_lines are immutable');
END;

CREATE TRIGGER IF NOT EXISTS journal_lines_no_delete
BEFORE DELETE ON journal_lines
BEGIN
    SELECT RAISE(ABORT, 'journal_lines are immutable');
END;

CREATE TRIGGER IF NOT EXISTS audit_log_no_update
BEFORE UPDATE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is immutable');
END;

CREATE TRIGGER IF NOT EXISTS audit_log_no_delete
BEFORE DELETE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is immutable');
END;

CREATE TRIGGER IF NOT EXISTS events_no_update
BEFORE UPDATE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are immutable');
END;

CREATE TRIGGER IF NOT EXISTS events_no_delete
BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are immutable');
END;

CREATE TRIGGER IF NOT EXISTS documents_no_update
BEFORE UPDATE ON documents
BEGIN
    SELECT RAISE(ABORT, 'documents are immutable');
END;

CREATE TRIGGER IF NOT EXISTS documents_no_delete
BEFORE DELETE ON documents
BEGIN
    SELECT RAISE(ABORT, 'documents are immutable');
END;
"""


STAGING_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS payment_transactions (
    tx_key TEXT PRIMARY KEY,
    payment_account TEXT NOT NULL,
    booking_date TEXT NOT NULL,
    amount_cents INTEGER NOT NULL,
    counterparty TEXT NOT NULL,
    description TEXT NOT NULL,
    source_status TEXT NOT NULL,
    source_format TEXT NOT NULL,
    source_file_sha256 TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    CHECK(amount_cents <> 0)
);

CREATE INDEX IF NOT EXISTS idx_payment_transactions_date
    ON payment_transactions(payment_account, booking_date);

CREATE TRIGGER IF NOT EXISTS payment_transactions_no_update
BEFORE UPDATE ON payment_transactions
BEGIN
    SELECT RAISE(ABORT, 'payment_transactions are immutable');
END;

CREATE TRIGGER IF NOT EXISTS payment_transactions_no_delete
BEFORE DELETE ON payment_transactions
BEGIN
    SELECT RAISE(ABORT, 'payment_transactions are immutable');
END;
"""

STAGING_TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "payment_transactions": (
        "tx_key",
        "payment_account",
        "booking_date",
        "amount_cents",
        "counterparty",
        "description",
        "source_status",
        "source_format",
        "source_file_sha256",
        "imported_at",
    ),
}


TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "schema_migrations": ("version", "applied_at"),
    "settings": ("key", "value"),
    "accounts": ("code", "name", "kind", "euer_group", "sort_order"),
    "parties": (
        "id",
        "role",
        "name",
        "street",
        "postal_code",
        "city",
        "country",
        "vat_id",
        "created_at",
    ),
    "documents": (
        "id",
        "kind",
        "number",
        "document_date",
        "service_date",
        "source",
        "source_id",
        "original_path",
        "sha256",
        "created_at",
    ),
    "events": (
        "event_id",
        "idempotency_key",
        "type",
        "occurred_at",
        "source",
        "source_id",
        "payload_json",
        "payload_sha256",
        "imported_at",
    ),
    "journal_entries": (
        "entry_id",
        "event_id",
        "booking_date",
        "description",
        "created_at",
    ),
    "journal_lines": (
        "line_id",
        "entry_id",
        "line_no",
        "account_code",
        "debit_cents",
        "credit_cents",
        "tax_rate_bp",
        "tax_case",
        "document_id",
        "memo",
    ),
    "audit_log": (
        "seq",
        "at",
        "action",
        "entity",
        "entity_id",
        "data_sha256",
        "prev_hash",
        "row_hash",
    ),
}

IMMUTABLE_TABLES = (
    "journal_entries",
    "journal_lines",
    "audit_log",
    "events",
    "documents",
)


def utc_now() -> str:
    """Return a second-precision UTC ISO-8601 timestamp."""

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def canonical_json(value: object) -> str:
    """Serialize JSON canonically for hashes and persisted event payloads."""

    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def sha256_text(value: str) -> str:
    """Hash UTF-8 text."""

    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def sha256_json(value: object) -> str:
    """Hash a value using canonical UTF-8 JSON."""

    return sha256_text(canonical_json(value))


def connect_database(path: str | Path, *, create_parent: bool = False) -> sqlite3.Connection:
    """Open a database with the package's SQLite safety settings."""

    path_value = str(path)
    if path_value != ":memory:":
        db_path = Path(path_value)
        if create_parent:
            db_path.parent.mkdir(parents=True, exist_ok=True)
        if not create_parent and not db_path.exists():
            raise BookkeepingError("database_not_found", 2)
    connection = sqlite3.connect(path_value, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 30000")
    return connection


@contextmanager
def transaction(connection: sqlite3.Connection) -> Iterator[None]:
    """Run a write transaction and always release the SQLite lock."""

    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        connection.rollback()
        raise
    else:
        connection.commit()


def initialize_database(
    path: str | Path,
    *,
    company_name: str | None = None,
    street: str | None = None,
    postal_code: str | None = None,
    city: str | None = None,
    country: str | None = None,
    tax_id: str | None = None,
    vat_id: str | None = None,
    fiscal_year: int | None = None,
    small_business: bool | None = None,
) -> dict[str, int | str | bool]:
    """Create or migrate the schema and install the default chart of accounts."""

    connection = connect_database(path, create_parent=True)
    try:
        connection.executescript(SCHEMA_SQL)
        settings_updates = {
            "company_name": company_name,
            "company_street": street,
            "company_postal_code": postal_code,
            "company_city": city,
            "company_country": country,
            "tax_id": tax_id,
            "vat_id": vat_id,
            "fiscal_year": str(fiscal_year) if fiscal_year is not None else None,
            "small_business": (
                "1" if small_business else "0" if small_business is not None else None
            ),
        }
        with transaction(connection):
            connection.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (SCHEMA_VERSION, utc_now()),
            )
            for account in DEFAULT_ACCOUNTS:
                connection.execute(
                    """
                    INSERT INTO accounts(code, name, kind, euer_group, sort_order)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(code) DO NOTHING
                    """,
                    account,
                )
            current_year = str(datetime.now(timezone.utc).year)
            defaults = {
                "company_name": "",
                "company_street": "",
                "company_postal_code": "",
                "company_city": "",
                "company_country": "DE",
                "tax_id": "",
                "vat_id": "",
                "fiscal_year": current_year,
                "small_business": "0",
            }
            for key, default in defaults.items():
                connection.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    (key, default),
                )
                value = settings_updates.get(key)
                if value is not None:
                    connection.execute(
                        "UPDATE settings SET value = ? WHERE key = ?",
                        (value, key),
                    )
            settings = {
                row["key"]: row["value"]
                for row in connection.execute("SELECT key, value FROM settings ORDER BY key")
            }
            audit_data = {
                "schema_version": SCHEMA_VERSION,
                "accounts": [account[0] for account in DEFAULT_ACCOUNTS],
                "settings": settings,
            }
            append_audit(
                connection,
                action="init_database",
                entity="database",
                entity_id=Path(str(path)).name or ":memory:",
                data_sha256=sha256_json(audit_data),
            )
        validate_schema(connection)
        return {
            "schema_version": SCHEMA_VERSION,
            "accounts": len(DEFAULT_ACCOUNTS),
            "company_name": settings.get("company_name", ""),
            "fiscal_year": int(settings.get("fiscal_year", current_year)),
            "small_business": settings.get("small_business") == "1",
        }
    finally:
        connection.close()


def _table_columns(connection: sqlite3.Connection, table: str) -> tuple[str, ...]:
    rows = connection.execute(f'PRAGMA table_info("{table}")').fetchall()
    return tuple(row["name"] for row in rows)


def validate_schema(connection: sqlite3.Connection) -> None:
    """Validate the stable schema, migration marker, and immutable tables."""

    try:
        for table, expected in TABLE_COLUMNS.items():
            actual = _table_columns(connection, table)
            if actual != expected:
                raise BookkeepingError("schema_mismatch", 2)

        trigger_rows = connection.execute(
            "SELECT name, tbl_name FROM sqlite_master WHERE type = 'trigger'"
        ).fetchall()
        triggers = {(row["tbl_name"], row["name"]) for row in trigger_rows}
        for table in IMMUTABLE_TABLES:
            if (table, f"{table}_no_update") not in triggers:
                raise BookkeepingError("schema_trigger_missing", 2)
            if (table, f"{table}_no_delete") not in triggers:
                raise BookkeepingError("schema_trigger_missing", 2)

        migration = connection.execute(
            "SELECT 1 FROM schema_migrations WHERE version = ?", (SCHEMA_VERSION,)
        ).fetchone()
        if migration is None:
            raise BookkeepingError("schema_version_mismatch", 2)

        account_codes = {
            row["code"] for row in connection.execute("SELECT code FROM accounts")
        }
        expected_codes = {account[0] for account in DEFAULT_ACCOUNTS}
        if not expected_codes.issubset(account_codes):
            raise BookkeepingError("accounts_incomplete", 2)

        if has_staging_schema(connection):
            for table, expected in STAGING_TABLE_COLUMNS.items():
                if _table_columns(connection, table) != expected:
                    raise BookkeepingError("schema_mismatch", 2)
            if ("payment_transactions", "payment_transactions_no_update") not in triggers or (
                "payment_transactions",
                "payment_transactions_no_delete",
            ) not in triggers:
                raise BookkeepingError("schema_trigger_missing", 2)

        integrity = connection.execute("PRAGMA integrity_check").fetchone()
        if integrity is None or integrity[0] != "ok":
            raise BookkeepingError("integrity_check_failed", 2)
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise BookkeepingError("foreign_key_check_failed", 2)
    except sqlite3.DatabaseError as exc:
        raise BookkeepingError("schema_invalid", 2) from exc


def has_staging_schema(connection: sqlite3.Connection) -> bool:
    """Return whether the additive payment-staging migration was applied."""

    return (
        connection.execute(
            "SELECT 1 FROM schema_migrations WHERE version = ?", (STAGING_SCHEMA_VERSION,)
        ).fetchone()
        is not None
    )


def schema_versions(connection: sqlite3.Connection) -> list[int]:
    """Return applied schema migration versions in ascending order."""

    return [
        int(row[0])
        for row in connection.execute("SELECT version FROM schema_migrations ORDER BY version")
    ]


def ensure_staging_schema(connection: sqlite3.Connection) -> bool:
    """Apply the additive payment-staging migration once; return True if applied now.

    Only new tables are created. Existing rows are never touched, so the
    journal, events and audit chain stay byte-identical.
    """

    if has_staging_schema(connection):
        return False
    with transaction(connection):
        for statement in _split_sql(STAGING_SCHEMA_SQL):
            connection.execute(statement)
        connection.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (STAGING_SCHEMA_VERSION, utc_now()),
        )
        append_audit(
            connection,
            action="migrate_schema",
            entity="database",
            entity_id=f"schema-{STAGING_SCHEMA_VERSION}",
            data_sha256=sha256_text(STAGING_SCHEMA_SQL),
        )
    return True


def _split_sql(script: str) -> list[str]:
    statements: list[str] = []
    buffer = ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            if buffer.strip():
                statements.append(buffer.strip())
            buffer = ""
    if buffer.strip():
        statements.append(buffer.strip())
    return statements


def get_settings(connection: sqlite3.Connection) -> dict[str, str]:
    """Read all settings as strings."""

    return {
        row["key"]: row["value"]
        for row in connection.execute("SELECT key, value FROM settings ORDER BY key")
    }


def audit_row_payload(row: sqlite3.Row | dict[str, object]) -> dict[str, object]:
    """Select the fields covered by an audit row hash."""

    values = dict(row)
    return {
        "seq": values["seq"],
        "at": values["at"],
        "action": values["action"],
        "entity": values["entity"],
        "entity_id": values["entity_id"],
        "data_sha256": values["data_sha256"],
        "prev_hash": values["prev_hash"],
    }


def append_audit(
    connection: sqlite3.Connection,
    *,
    action: str,
    entity: str,
    entity_id: str,
    data_sha256: str,
) -> None:
    """Append one audit row and link it to the previous row's hash."""

    previous = connection.execute(
        "SELECT seq, row_hash FROM audit_log ORDER BY seq DESC LIMIT 1"
    ).fetchone()
    seq = int(previous["seq"]) + 1 if previous else 1
    prev_hash = str(previous["row_hash"]) if previous else GENESIS_HASH
    row: dict[str, object] = {
        "seq": seq,
        "at": utc_now(),
        "action": action,
        "entity": entity,
        "entity_id": entity_id,
        "data_sha256": data_sha256,
        "prev_hash": prev_hash,
    }
    row_hash = sha256_json(row)
    connection.execute(
        """
        INSERT INTO audit_log
            (seq, at, action, entity, entity_id, data_sha256, prev_hash, row_hash)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            row["seq"],
            row["at"],
            row["action"],
            row["entity"],
            row["entity_id"],
            row["data_sha256"],
            row["prev_hash"],
            row_hash,
        ),
    )


def audit_chain_issues(connection: sqlite3.Connection) -> dict[str, int]:
    """Return aggregate counts for audit-chain problems."""

    issues = {"audit_sequence": 0, "audit_previous_hash": 0, "audit_row_hash": 0}
    previous_hash = GENESIS_HASH
    expected_seq = 1
    rows = connection.execute("SELECT * FROM audit_log ORDER BY seq").fetchall()
    for row in rows:
        if int(row["seq"]) != expected_seq:
            issues["audit_sequence"] += 1
        if str(row["prev_hash"]) != previous_hash:
            issues["audit_previous_hash"] += 1
        if sha256_json(audit_row_payload(row)) != str(row["row_hash"]):
            issues["audit_row_hash"] += 1
        previous_hash = str(row["row_hash"])
        expected_seq += 1
    return {key: value for key, value in issues.items() if value}


def audit_event_issues(connection: sqlite3.Connection) -> dict[str, int]:
    """Return aggregate counts for import-audit and event mismatches."""

    missing = 0
    mismatched = 0
    audit_rows = connection.execute(
        """
        SELECT a.entity_id, a.data_sha256, e.payload_sha256
        FROM audit_log AS a
        LEFT JOIN events AS e ON e.event_id = a.entity_id
        WHERE a.action = 'import_event' AND a.entity = 'event'
        """
    ).fetchall()
    for row in audit_rows:
        if row["payload_sha256"] is None:
            missing += 1
        elif str(row["data_sha256"]) != str(row["payload_sha256"]):
            mismatched += 1
    missing += int(
        connection.execute(
            """
            SELECT COUNT(*) FROM events AS e
            LEFT JOIN audit_log AS a
              ON a.action = 'import_event' AND a.entity = 'event'
             AND a.entity_id = e.event_id
            WHERE a.seq IS NULL
            """
        ).fetchone()[0]
    )
    issues: dict[str, int] = {}
    if missing:
        issues["audit_event_missing"] = missing
    if mismatched:
        issues["audit_event_data_mismatch"] = mismatched
    return issues


def database_summary(connection: sqlite3.Connection) -> dict[str, int]:
    """Return aggregate row counts without exposing bookkeeping contents."""

    return {
        "accounts": int(connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]),
        "events": int(connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]),
        "journal_entries": int(
            connection.execute("SELECT COUNT(*) FROM journal_entries").fetchone()[0]
        ),
        "journal_lines": int(
            connection.execute("SELECT COUNT(*) FROM journal_lines").fetchone()[0]
        ),
        "audit_rows": int(connection.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]),
    }
