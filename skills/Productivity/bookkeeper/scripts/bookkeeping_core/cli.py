"""Command-line interface for the EÜR bookkeeping core."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import date
from pathlib import Path
from typing import Any, Sequence

from .db import (
    BookkeepingError,
    audit_event_issues,
    audit_chain_issues,
    connect_database,
    database_summary,
    initialize_database,
    schema_versions,
    sha256_json,
    validate_schema,
)
from .backup import DEFAULT_PASSPHRASE_ENV, create_backup, read_passphrase, restore_backup
from .config import load_config, resolve_config_path
from .datev import export_extf, load_datev_settings, validate_extf
from .euer import build_report, write_report
from .events import EventValidationError, import_event_files, reversal_issues, reverse_event
from .payments import PAYMENT_ACCOUNTS, book_transaction, import_payment_csv, list_transactions
from .ledger import journal_issues
from .z3 import export_package


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise BookkeepingError("invalid_arguments", 2)


def _add_common_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", default=None, help="central invoice/bookkeeping profile")
    parser.add_argument("--db", default=None, help="override the SQLite database path")
    parser.add_argument("--json", dest="json_output", action="store_true", help="Print aggregate JSON")


def build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        prog="bookkeeping.py",
        description="Cash-basis EÜR bookkeeping with immutable journal entries.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser("init", help="Create the database and default accounts")
    _add_common_options(init_parser)

    check_parser = subparsers.add_parser("check", help="Validate database and schema")
    _add_common_options(check_parser)

    import_parser = subparsers.add_parser(
        "import-events", help="Import one or more JSON or JSONL event files"
    )
    _add_common_options(import_parser)
    import_parser.add_argument("files", nargs="+")

    euer_parser = subparsers.add_parser("euer", help="Write a cash-basis EÜR report")
    _add_common_options(euer_parser)
    euer_parser.add_argument("--year", required=True, type=int)
    euer_parser.add_argument("--format", choices=("csv", "json", "html"), default="csv")
    euer_parser.add_argument("--output", required=True)

    verify_parser = subparsers.add_parser("verify", help="Verify journal and audit invariants")
    _add_common_options(verify_parser)

    z3_parser = subparsers.add_parser("z3", help="Write a GDPdU/GoBD audit package")
    _add_common_options(z3_parser)
    z3_parser.add_argument("--year", required=True, type=int)
    z3_parser.add_argument("--output", required=True)
    z3_parser.add_argument("--dtd")

    reverse_parser = subparsers.add_parser(
        "reverse", help="Book a storno that references and mirrors one event"
    )
    _add_common_options(reverse_parser)
    reverse_parser.add_argument("event_id")
    reverse_parser.add_argument("--reason", required=True)
    reverse_parser.add_argument("--date", help="storno booking date, default today")

    correct_parser = subparsers.add_parser(
        "correct", help="Storno one event and import its replacement in one transaction"
    )
    _add_common_options(correct_parser)
    correct_parser.add_argument("event_id")
    correct_parser.add_argument("--reason", required=True)
    correct_parser.add_argument("--file", required=True, help="replacement event JSON")
    correct_parser.add_argument("--date", help="storno booking date, default today")

    csv_parser = subparsers.add_parser(
        "import-csv", help="Stage bank/PayPal/eBay payment exports (no booking)"
    )
    _add_common_options(csv_parser)
    csv_parser.add_argument("--account", required=True, choices=PAYMENT_ACCOUNTS)
    csv_parser.add_argument("files", nargs="+")

    tx_parser = subparsers.add_parser("transactions", help="List staged payment rows")
    _add_common_options(tx_parser)
    tx_parser.add_argument("--account", choices=PAYMENT_ACCOUNTS)
    tx_parser.add_argument("--unbooked", action="store_true")
    tx_parser.add_argument("--limit", type=int, default=200)

    book_parser = subparsers.add_parser(
        "book-transaction", help="Explicitly book one staged outgoing payment as an expense"
    )
    _add_common_options(book_parser)
    book_parser.add_argument("tx_key", help="full key or a unique prefix of at least 12 chars")
    book_parser.add_argument("--expense-account", required=True)
    book_parser.add_argument("--description", default="")
    book_parser.add_argument("--document", help="receipt file; default: the payment line")

    datev_parser = subparsers.add_parser(
        "datev-export", help="Write a DATEV EXTF Buchungsstapel for the tax adviser"
    )
    _add_common_options(datev_parser)
    datev_parser.add_argument("--year", required=True, type=int)
    datev_parser.add_argument("--output", required=True, help="file or existing directory")
    datev_parser.add_argument("--from", dest="date_from")
    datev_parser.add_argument("--to", dest="date_to")

    datev_check = subparsers.add_parser(
        "datev-validate", help="Check the structure of an EXTF file (counts only)"
    )
    datev_check.add_argument("files", nargs="+")
    datev_check.add_argument("--json", dest="json_output", action="store_true")
    datev_check.add_argument("--allow-bu-keys", action="store_true")

    backup_parser = subparsers.add_parser("backup", help="Write an encrypted, verified backup")
    _add_common_options(backup_parser)
    backup_parser.add_argument("--output-dir", required=True)
    backup_parser.add_argument("--include-documents", action="store_true")
    _add_passphrase_options(backup_parser)

    restore_parser = subparsers.add_parser(
        "restore", help="Decrypt, verify and restore a backup to a new path"
    )
    restore_parser.add_argument("--input", required=True)
    restore_parser.add_argument("--target", required=True)
    restore_parser.add_argument("--documents-dir")
    restore_parser.add_argument("--json", dest="json_output", action="store_true")
    _add_passphrase_options(restore_parser)
    return parser


def _add_passphrase_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--passphrase-env",
        default=DEFAULT_PASSPHRASE_ENV,
        help="environment variable holding the passphrase",
    )
    group.add_argument("--keychain-service", help="macOS Keychain generic-password service")


def _emit(payload: dict[str, Any], *, as_json: bool, error: bool = False) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    elif error:
        print(f"error: {payload.get('error', 'failed')}", file=sys.stderr)


def _validation_year(year: int) -> int:
    if year < 1000 or year > 9999:
        raise BookkeepingError("invalid_year", 2)
    return year


def _open_validated_database(path: str) -> sqlite3.Connection:
    connection = connect_database(path)
    try:
        validate_schema(connection)
    except BaseException:
        connection.close()
        raise
    return connection


def _database_path(args: argparse.Namespace) -> Path:
    if args.db:
        return Path(args.db).expanduser()
    return load_config(args.config).database


def _command_init(args: argparse.Namespace) -> dict[str, Any]:
    config = load_config(args.config, database_override=args.db)
    _validation_year(config.fiscal_year)
    result = initialize_database(
        config.database,
        company_name=config.company_name,
        street=config.street,
        postal_code=config.postal_code,
        city=config.city,
        country=config.country,
        tax_id=config.tax_id,
        vat_id=config.vat_id,
        fiscal_year=config.fiscal_year,
        small_business=config.small_business,
    )
    return {
        "ok": True,
        "status": "initialized",
        "config_path": str(config.path),
        **result,
    }


def _command_check(args: argparse.Namespace) -> dict[str, Any]:
    connection = _open_validated_database(str(_database_path(args)))
    try:
        summary = database_summary(connection)
        versions = schema_versions(connection)
    finally:
        connection.close()
    return {
        "ok": True,
        "status": "ok",
        "schema_version": 1,
        "schema_versions": versions,
        **summary,
    }


def _command_import(args: argparse.Namespace) -> dict[str, Any]:
    connection = _open_validated_database(str(_database_path(args)))
    try:
        counts = import_event_files(connection, args.files)
    finally:
        connection.close()
    status = "ok" if not counts["errors"] else "partial"
    return {"ok": not counts["errors"], "status": status, **counts}


def _command_euer(args: argparse.Namespace) -> dict[str, Any]:
    year = _validation_year(args.year)
    connection = _open_validated_database(str(_database_path(args)))
    try:
        report = build_report(connection, year)
    finally:
        connection.close()
    write_report(report, args.format, args.output)
    return {
        "ok": True,
        "status": "written",
        "year": year,
        "format": args.format,
        "revenue_cents": report["revenue_cents"],
        "expenses_cents": report["expenses_cents"],
        "profit_cents": report["profit_cents"],
    }


def _payload_issues(connection: sqlite3.Connection) -> dict[str, int]:
    invalid = 0
    for row in connection.execute("SELECT payload_json, payload_sha256 FROM events"):
        try:
            value = json.loads(row["payload_json"])
        except (json.JSONDecodeError, TypeError):
            invalid += 1
            continue
        if sha256_json(value) != str(row["payload_sha256"]):
            invalid += 1
    return {"invalid_event_payloads": invalid} if invalid else {}


def _command_verify(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    connection = _open_validated_database(str(_database_path(args)))
    try:
        issues = {
            **journal_issues(connection),
            **audit_chain_issues(connection),
            **audit_event_issues(connection),
            **_payload_issues(connection),
            **reversal_issues(connection),
        }
        unreferenced_documents = int(
            connection.execute(
                """
                SELECT COUNT(*) FROM documents AS d
                LEFT JOIN journal_lines AS jl ON jl.document_id = d.id
                WHERE jl.document_id IS NULL
                """
            ).fetchone()[0]
        )
        if unreferenced_documents:
            issues["unreferenced_documents"] = unreferenced_documents
    finally:
        connection.close()
    checks = {
        "schema": True,
        "journal_balance": not any(key.startswith("unbalanced") for key in issues),
        "audit_hash_chain": not any(key.startswith("audit_") for key in issues),
        "invariants": not issues,
    }
    ok = not issues
    return (
        {
            "ok": ok,
            "status": "ok" if ok else "failed",
            "checks": checks,
            "issue_counts": issues,
        },
        0 if ok else 3,
    )


def _command_z3(args: argparse.Namespace) -> dict[str, Any]:
    year = _validation_year(args.year)
    connection = _open_validated_database(str(_database_path(args)))
    try:
        return export_package(
            connection,
            year=year,
            output=Path(args.output),
            dtd=Path(args.dtd) if args.dtd else None,
        )
    finally:
        connection.close()


def _today() -> str:
    return date.today().isoformat()


def _event_error(exc: EventValidationError) -> BookkeepingError:
    return BookkeepingError(exc.code, 3)


def _command_reverse(args: argparse.Namespace, replacement: object | None = None) -> dict[str, Any]:
    connection = _open_validated_database(str(_database_path(args)))
    try:
        result = reverse_event(
            connection,
            args.event_id,
            booking_date=args.date or _today(),
            reason=args.reason,
            replacement=replacement,
        )
    except EventValidationError as exc:
        raise _event_error(exc) from None
    finally:
        connection.close()
    return {"ok": True, **result}


def _command_correct(args: argparse.Namespace) -> dict[str, Any]:
    try:
        replacement = json.loads(Path(args.file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise BookkeepingError("replacement_unreadable", 3) from None
    return _command_reverse(args, replacement)


def _command_import_csv(args: argparse.Namespace) -> dict[str, Any]:
    connection = _open_validated_database(str(_database_path(args)))
    totals = {"files": 0, "rows": 0, "staged": 0, "duplicates": 0}
    try:
        for value in args.files:
            result = import_payment_csv(connection, Path(value), payment_account=args.account)
            totals["files"] += 1
            for key in ("rows", "staged", "duplicates"):
                totals[key] += int(result[key])
    finally:
        connection.close()
    return {"ok": True, "status": "staged", "payment_account": args.account, **totals}


def _command_transactions(args: argparse.Namespace) -> dict[str, Any]:
    connection = _open_validated_database(str(_database_path(args)))
    try:
        rows = list_transactions(
            connection,
            payment_account=args.account,
            unbooked_only=args.unbooked,
            limit=args.limit,
        )
    finally:
        connection.close()
    return {"ok": True, "status": "ok", "count": len(rows), "transactions": rows}


def _command_book_transaction(args: argparse.Namespace) -> dict[str, Any]:
    database = _database_path(args)
    connection = _open_validated_database(str(database))
    try:
        result = book_transaction(
            connection,
            args.tx_key,
            expense_account=args.expense_account,
            description=args.description,
            document_file=Path(args.document).expanduser() if args.document else None,
            evidence_dir=Path(database).expanduser().resolve().parent / "belege",
        )
    except EventValidationError as exc:
        raise _event_error(exc) from None
    finally:
        connection.close()
    return {"ok": True, **result}


def _command_datev_export(args: argparse.Namespace) -> dict[str, Any]:
    year = _validation_year(args.year)
    settings = load_datev_settings(resolve_config_path(args.config))
    connection = _open_validated_database(str(_database_path(args)))
    try:
        return export_extf(
            connection,
            year=year,
            output=Path(args.output).expanduser(),
            settings=settings,
            start=args.date_from,
            end=args.date_to,
        )
    finally:
        connection.close()


def _command_datev_validate(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    results = []
    for value in args.files:
        data = Path(value).read_bytes()
        issues = validate_extf(data, small_business=not args.allow_bu_keys)
        rows = max(len([line for line in data.splitlines() if line.strip()]) - 2, 0)
        results.append({"file": Path(value).name, "rows": rows, "issue_counts": issues})
    ok = all(not item["issue_counts"] for item in results)
    return {"ok": ok, "status": "ok" if ok else "failed", "files": results}, 0 if ok else 3


def _command_backup(args: argparse.Namespace) -> dict[str, Any]:
    passphrase = read_passphrase(env_name=args.passphrase_env, keychain_service=args.keychain_service)
    return create_backup(
        Path(_database_path(args)).expanduser(),
        Path(args.output_dir).expanduser(),
        passphrase=passphrase,
        include_documents=args.include_documents,
    )


def _command_restore(args: argparse.Namespace) -> dict[str, Any]:
    passphrase = read_passphrase(env_name=args.passphrase_env, keychain_service=args.keychain_service)
    return restore_backup(
        Path(args.input).expanduser(),
        Path(args.target).expanduser(),
        passphrase=passphrase,
        documents_dir=Path(args.documents_dir).expanduser() if args.documents_dir else None,
    )


def _run(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    if args.command == "init":
        return _command_init(args), 0
    if args.command == "check":
        return _command_check(args), 0
    if args.command == "import-events":
        result = _command_import(args)
        return result, 0 if result["ok"] else 3
    if args.command == "euer":
        return _command_euer(args), 0
    if args.command == "verify":
        return _command_verify(args)
    if args.command == "z3":
        result = _command_z3(args)
        return result, 0 if result.get("ok") else 3
    simple = {
        "reverse": _command_reverse,
        "correct": _command_correct,
        "import-csv": _command_import_csv,
        "transactions": _command_transactions,
        "book-transaction": _command_book_transaction,
        "datev-export": _command_datev_export,
        "backup": _command_backup,
        "restore": _command_restore,
    }
    if args.command in simple:
        return simple[args.command](args), 0
    if args.command == "datev-validate":
        return _command_datev_validate(args)
    raise BookkeepingError("invalid_arguments", 2)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line and return a documented exit code."""

    parser = build_parser()
    args: argparse.Namespace | None = None
    try:
        args = parser.parse_args(argv)
        result, exit_code = _run(args)
    except BookkeepingError as exc:
        result = {"ok": False, "status": "error", "error": exc.code}
        exit_code = exc.exit_code
    except sqlite3.DatabaseError:
        result = {"ok": False, "status": "error", "error": "database_error"}
        exit_code = 2
    except OSError:
        result = {"ok": False, "status": "error", "error": "filesystem_error"}
        exit_code = 2
    except Exception:
        result = {"ok": False, "status": "error", "error": "internal_error"}
        exit_code = 6

    as_json = bool(getattr(args, "json_output", False))
    if args is not None and args.command == "euer" and args.output == "-":
        as_json = False
    _emit(result, as_json=as_json, error=exit_code != 0)
    suppress_status = args is not None and getattr(args, "output", None) == "-"
    if not as_json and exit_code == 0 and args is not None and not suppress_status:
        if args.command == "init":
            print(
                f"initialized schema {result['schema_version']} with {result['accounts']} accounts"
            )
        elif args.command == "check":
            print(f"ok: schema {result['schema_version']}, events {result['events']}")
        elif args.command == "import-events":
            print(
                f"imported {result['imported']}, duplicates {result['duplicates']}, "
                f"errors {len(result['errors'])}"
            )
        elif args.command == "euer":
            print(f"EÜR {result['year']} written as {result['format']}")
        elif args.command == "verify":
            print("ok: journal and audit invariants verified")
        elif args.command == "z3":
            warning = " (official DTD missing)" if not result["dtd_included"] else ""
            print(f"Z3 package written with {result['row_count']} rows{warning}")
        elif args.command in {"reverse", "correct", "book-transaction"}:
            print(f"{result['status']}")
        elif args.command == "import-csv":
            print(
                f"staged {result['staged']}, duplicates {result['duplicates']} "
                f"from {result['files']} file(s)"
            )
        elif args.command == "transactions":
            for row in result["transactions"]:
                state = "booked" if row["event_id"] else "open"
                print(
                    f"{row['tx_key'][:16]}  {row['booking_date']}  {row['amount_cents']:>9}  "
                    f"{row['payment_account']:<6}  {state:<6}  {row['counterparty'][:30]}"
                )
        elif args.command == "datev-export":
            print(f"EXTF written with {result['rows']} rows: {result['output']}")
        elif args.command == "datev-validate":
            print("ok: EXTF structure valid")
        elif args.command == "backup":
            print(f"backup written: {result['output']}")
        elif args.command == "restore":
            print(f"restored and verified: {result['target']}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
