"""Deterministic journal construction and balance checks."""

from __future__ import annotations

import sqlite3
from typing import Any

from .db import BookkeepingError, utc_now


def _payment_account(event: dict[str, Any]) -> str:
    return "9010" if str(event["payment"]["method"]).lower() == "cash" else "9000"


def build_journal_lines(event: dict[str, Any]) -> list[dict[str, Any]]:
    """Build balanced double-entry lines for one validated payment event."""

    event_type = str(event["type"])
    tax_case = str(event["tax_case"])
    payment_account = _payment_account(event)
    gross = int(event["payment"]["amount_cents"])
    result: list[dict[str, Any]] = []

    if event_type == "sales_invoice_paid":
        result.append(
            {
                "account_code": payment_account,
                "debit_cents": gross,
                "credit_cents": 0,
                "tax_rate_bp": 0,
                "tax_case": tax_case,
                "memo": "payment received",
            }
        )
        for line in event["lines"]:
            net = int(line["net_cents"])
            tax = int(line["tax_cents"])
            result.append(
                {
                    "account_code": str(line["account"]),
                    "debit_cents": 0,
                    "credit_cents": net,
                    "tax_rate_bp": int(line["tax_rate_bp"]),
                    "tax_case": tax_case,
                    "memo": str(line["description"]),
                }
            )
            if tax:
                result.append(
                    {
                        "account_code": "9200",
                        "debit_cents": 0,
                        "credit_cents": tax,
                        "tax_rate_bp": int(line["tax_rate_bp"]),
                        "tax_case": tax_case,
                        "memo": "output VAT",
                    }
                )
    elif event_type == "expense_paid":
        for line in event["lines"]:
            gross_line = int(line["gross_cents"])
            net = int(line["net_cents"])
            tax = int(line["tax_cents"])
            booked_expense = gross_line if tax_case in {"no_input_vat", "small_business"} else net
            result.append(
                {
                    "account_code": str(line["account"]),
                    "debit_cents": booked_expense,
                    "credit_cents": 0,
                    "tax_rate_bp": int(line["tax_rate_bp"]),
                    "tax_case": tax_case,
                    "memo": str(line["description"]),
                }
            )
            if tax and tax_case not in {"no_input_vat", "small_business"}:
                result.append(
                    {
                        "account_code": "9100",
                        "debit_cents": tax,
                        "credit_cents": 0,
                        "tax_rate_bp": int(line["tax_rate_bp"]),
                        "tax_case": tax_case,
                        "memo": "input VAT",
                    }
                )
        result.append(
            {
                "account_code": payment_account,
                "debit_cents": 0,
                "credit_cents": gross,
                "tax_rate_bp": 0,
                "tax_case": tax_case,
                "memo": "payment made",
            }
        )
    else:  # Validation happens before journal construction.
        raise BookkeepingError("unsupported_event_type", 3)

    debit = sum(int(line["debit_cents"]) for line in result)
    credit = sum(int(line["credit_cents"]) for line in result)
    if len(result) < 2 or debit != credit:
        raise BookkeepingError("journal_not_balanced", 3)
    return result


def create_journal_entry(
    connection: sqlite3.Connection,
    *,
    event_id: str,
    booking_date: str,
    description: str,
    lines: list[dict[str, Any]],
    document_id: int | None,
) -> str:
    """Persist one immutable balanced journal entry."""

    entry_id = f"je:{event_id}"
    created_at = utc_now()
    connection.execute(
        """
        INSERT INTO journal_entries(entry_id, event_id, booking_date, description, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (entry_id, event_id, booking_date, description, created_at),
    )
    for line_no, line in enumerate(lines, start=1):
        connection.execute(
            """
            INSERT INTO journal_lines(
                entry_id, line_no, account_code, debit_cents, credit_cents,
                tax_rate_bp, tax_case, document_id, memo
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry_id,
                line_no,
                line["account_code"],
                line["debit_cents"],
                line["credit_cents"],
                line["tax_rate_bp"],
                line["tax_case"],
                document_id,
                line.get("memo"),
            ),
        )
    return entry_id


def journal_issues(connection: sqlite3.Connection) -> dict[str, int]:
    """Return aggregate counts for journal balance and shape problems."""

    issues = {
        "unbalanced_entries": 0,
        "entries_with_short_journal": 0,
        "invalid_line_side": 0,
        "unknown_account_lines": 0,
        "entries_without_event": 0,
        "events_without_entry": 0,
    }
    rows = connection.execute(
        """
        SELECT e.entry_id,
               COUNT(l.line_id) AS line_count,
               COALESCE(SUM(l.debit_cents), 0) AS debit_cents,
               COALESCE(SUM(l.credit_cents), 0) AS credit_cents
        FROM journal_entries AS e
        LEFT JOIN journal_lines AS l ON l.entry_id = e.entry_id
        GROUP BY e.entry_id
        """
    ).fetchall()
    for row in rows:
        if int(row["debit_cents"]) != int(row["credit_cents"]):
            issues["unbalanced_entries"] += 1
        if int(row["line_count"]) < 2:
            issues["entries_with_short_journal"] += 1

    issues["invalid_line_side"] = int(
        connection.execute(
            """
            SELECT COUNT(*) FROM journal_lines
            WHERE debit_cents < 0 OR credit_cents < 0
               OR (debit_cents = 0 AND credit_cents = 0)
               OR (debit_cents > 0 AND credit_cents > 0)
            """
        ).fetchone()[0]
    )
    issues["unknown_account_lines"] = int(
        connection.execute(
            """
            SELECT COUNT(*) FROM journal_lines AS l
            LEFT JOIN accounts AS a ON a.code = l.account_code
            WHERE a.code IS NULL
            """
        ).fetchone()[0]
    )
    issues["entries_without_event"] = int(
        connection.execute(
            """
            SELECT COUNT(*) FROM journal_entries AS e
            LEFT JOIN events AS v ON v.event_id = e.event_id
            WHERE v.event_id IS NULL
            """
        ).fetchone()[0]
    )
    issues["events_without_entry"] = int(
        connection.execute(
            """
            SELECT COUNT(*) FROM events AS v
            LEFT JOIN journal_entries AS e ON e.event_id = v.event_id
            WHERE e.entry_id IS NULL
            """
        ).fetchone()[0]
    )
    return {key: value for key, value in issues.items() if value}
