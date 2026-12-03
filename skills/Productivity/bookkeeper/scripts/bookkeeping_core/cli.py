"""Command-line interface for the EÜR bookkeeping core."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Sequence

from .db import (
    BookkeepingError,
    audit_event_issues,
    audit_chain_issues,
    connect_database,
    database_summary,
    initialize_database,
    sha256_json,
    validate_schema,
)
from .config import load_config
from .euer import build_report, write_report
from .events import import_event_files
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
    return parser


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
    finally:
        connection.close()
    return {"ok": True, "status": "ok", "schema_version": 1, **summary}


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
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
