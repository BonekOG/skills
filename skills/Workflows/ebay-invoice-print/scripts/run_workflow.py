#!/usr/bin/env python3
"""Run the eBay invoice export, stamp purchase, and print workflow."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_PARTIAL = 3
EXIT_UNKNOWN = 4
EXIT_INTERNAL = 6


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


def _skill_script(env_name: str, skill_name: str, script_name: str) -> str:
    skill = os.environ.get(env_name)
    if skill:
        return str(Path(skill).expanduser() / "scripts" / script_name)
    root = Path(os.environ.get("CODEX_HOME", "~/.codex")).expanduser()
    return str(root / "skills" / skill_name / "scripts" / script_name)


def _default_bookkeeping_db() -> str:
    return os.environ.get("BOOKKEEPING_DB", "").strip()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Export eBay invoices, buy Internetmarke stamps, print both, and book into the EÜR journal."
    )
    parser.add_argument(
        "--export-script",
        default=_skill_script(
            "EBAY_INVOICE_EXPORT_SKILL",
            "ebay-invoice-export",
            "export_paid_invoices.py",
        ),
    )
    parser.add_argument(
        "--internetmarke-script",
        default=_skill_script(
            "INTERNETMARKE_SKILL", "internetmarke", "internetmarke.py"
        ),
    )
    parser.add_argument(
        "--print-script",
        default=_skill_script(
            "PRINT_DOCUMENTS_SKILL", "print-documents", "print_documents.py"
        ),
    )
    parser.add_argument(
        "--root",
        default=os.environ.get(
            "EBAY_INVOICE_OUTPUT_ROOT", "~/Documents/eBay-Rechnungen"
        ),
        help="parent directory for invoice run directories",
    )
    parser.add_argument(
        "--printer",
        default=os.environ.get("EBAY_INVOICE_PRINTER", ""),
        help="printer name; defaults to the system default",
    )
    parser.add_argument(
        "--lookback-days",
        type=int,
        default=_env_int("EBAY_INVOICE_LOOKBACK_DAYS", 90),
    )
    parser.add_argument(
        "--work-dir",
        default="",
        help="directory for generated stamp jobs; defaults to a temp directory",
    )
    parser.add_argument("--dry-run", action="store_true", help="plan the export without buying or printing")
    parser.add_argument("--mock", action="store_true", help="use mock stamp purchases")
    parser.add_argument("--no-print", action="store_true", help="stop after buying stamps")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true", help="emit aggregate JSON")
    # Hidden for manual diagnostics only: this mode bypasses the privacy filter.
    output.add_argument(
        "--debug-json",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    return parser


def _default_printer() -> str:
    try:
        completed = subprocess.run(
            ["lpstat", "-d"], capture_output=True, text=True, check=False
        )
    except OSError:
        return ""
    line = completed.stdout.strip()
    if completed.returncode == 0 and ":" in line:
        return line.split(":", 1)[1].strip()
    try:
        completed = subprocess.run(
            ["lpstat", "-e"], capture_output=True, text=True, check=False
        )
    except OSError:
        return ""
    queues = [item.strip() for item in completed.stdout.splitlines() if item.strip()]
    return queues[0] if len(queues) == 1 else ""


def _run(script: Path, arguments: list[str]) -> tuple[int, dict[str, Any], str]:
    completed = subprocess.run(
        [sys.executable, str(script), *arguments],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        payload = {"ok": False, "error": "Schritt lieferte kein JSON"}
    if not isinstance(payload, dict):
        payload = {"ok": False, "error": "Schritt lieferte kein JSON-Objekt"}
    return completed.returncode, payload, completed.stderr.strip()


def _count(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(value, 0)
    if isinstance(value, (list, tuple, set, dict)):
        return len(value)
    return 0


def _public_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Return only the data-safe fields intended for workflow callers."""

    public: dict[str, Any] = {
        "ok": bool(payload.get("ok")),
        "stage": str(payload.get("stage") or "setup"),
        "dry_run": bool(payload.get("dry_run")),
        "message": str(payload.get("message") or ""),
    }
    error_code = str(payload.get("error_code") or "").strip()
    if error_code:
        public["error_code"] = error_code
    for key in ("root", "printer", "work_dir"):
        value = payload.get(key)
        if value is not None:
            public[key] = str(value)

    export = payload.get("export")
    if isinstance(export, dict):
        for key in ("created", "existing", "skipped", "errors"):
            public[key] = _count(export.get(key))

    dirs = payload.get("dirs")
    if isinstance(dirs, list):
        public["dirs"] = [str(item) for item in dirs]

    stamps = payload.get("stamps")
    if isinstance(stamps, dict):
        public["stamps"] = {
            "jobs": _count(stamps.get("jobs")),
            "purchased_eur": str(stamps.get("purchased_eur") or "0.00"),
            "warnings_count": _count(stamps.get("warnings")),
        }
        stamp_dirs = stamps.get("stamp_dirs")
        if isinstance(stamp_dirs, list):
            public["stamp_dirs"] = [str(item) for item in stamp_dirs]

    printing = payload.get("printing")
    if isinstance(printing, dict):
        public_printing: dict[str, Any] = {}
        for section_name in ("invoices", "stamps"):
            section = printing.get(section_name)
            if isinstance(section, dict):
                public_printing[section_name] = {
                    key: _count(section.get(key))
                    for key in ("count", "printed", "skipped", "failed")
                }
        public_printing["failed"] = _count(printing.get("failed"))
        public["printing"] = public_printing
    bookkeeping = payload.get("bookkeeping")
    if isinstance(bookkeeping, dict):
        public["bookkeeping"] = {
            key: _count(bookkeeping.get(key))
            for key in ("event_count", "imported", "duplicates", "error_count")
        }
    return public


def _print_directory(
    script: Path, directory: Path, printer: str, *, no_state: bool
) -> dict[str, Any]:
    arguments = ["--directory", str(directory), "--summary-json"]
    if printer:
        arguments.extend(["--printer", printer])
    if no_state:
        arguments.append("--no-state")
    code, payload, stderr = _run(script, arguments)
    return {
        "directory": str(directory),
        "exit_code": code,
        "result": payload,
        "stderr": stderr,
    }


def _bookkeeping_import(
    script: Path, *, config: str, db: Path | None, event_file: str
) -> tuple[dict[str, Any], int]:
    empty = {
        "ok": True,
        "event_count": 0,
        "imported": 0,
        "duplicates": 0,
        "error_count": 0,
    }
    if not event_file:
        return empty, EXIT_OK
    arguments = ["import-events"]
    if config:
        arguments.extend(["--config", config])
    if db is not None:
        arguments.extend(["--db", str(db)])
    arguments.extend([event_file, "--json"])
    code, payload, stderr = _run(
        script,
        arguments,
    )
    imported = _count(payload.get("imported"))
    duplicates = _count(payload.get("duplicates"))
    summary = {
        "ok": bool(payload.get("ok")) and code == EXIT_OK,
        "event_count": _count(payload.get("event_count")) or imported + duplicates,
        "imported": imported,
        "duplicates": duplicates,
        "error_count": _count(payload.get("errors")),
    }
    return summary, EXIT_OK if summary["ok"] else EXIT_PARTIAL


def run(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    export_script = Path(args.export_script).expanduser().resolve()
    stamp_script = Path(args.internetmarke_script).expanduser().resolve()
    print_script = Path(args.print_script).expanduser().resolve()
    bookkeeping_script = Path(
        _skill_script("BOOKKEEPER_SKILL", "bookkeeper", "bookkeeping.py")
    ).expanduser().resolve()
    bookkeeping_db_value = _default_bookkeeping_db()
    bookkeeping_db = (
        Path(bookkeeping_db_value).expanduser() if bookkeeping_db_value else None
    )
    bookkeeping_config = os.environ.get("BOOKKEEPING_CONFIG", "").strip()
    bookkeeping_enabled = not args.dry_run and not args.mock
    required = [("Export-Skript", export_script)]
    if not args.dry_run or not args.mock:
        required.append(("Internetmarke-Skript", stamp_script))
    if not args.dry_run and not args.no_print:
        required.append(("Druck-Skript", print_script))
    if bookkeeping_enabled:
        required.append(("Buchhaltungs-Skript", bookkeeping_script))
    for label, script in required:
        if not script.is_file():
            return {
                "ok": False,
                "stage": "setup",
                "dry_run": bool(args.dry_run),
                "error_code": "required-script-missing",
                "message": f"{label} fehlt (Exit {EXIT_CONFIG}).",
            }, EXIT_CONFIG

    root = Path(args.root).expanduser().resolve()
    work_dir = (
        Path(args.work_dir).expanduser().resolve()
        if args.work_dir
        else Path(tempfile.mkdtemp(prefix="ebay-invoice-print-"))
    )
    try:
        work_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return {
            "ok": False,
            "stage": "check-output",
            "dry_run": bool(args.dry_run),
            "root": str(root),
            "error_code": "work-dir-unavailable",
            "message": f"Arbeitsverzeichnis nicht verfügbar (Exit {EXIT_CONFIG}).",
        }, EXIT_CONFIG
    printer = args.printer.strip() or _default_printer()
    result: dict[str, Any] = {
        "ok": False,
        "stage": "check-export",
        "dry_run": bool(args.dry_run),
        "root": str(root),
        "printer": printer or "default",
        "work_dir": str(work_dir),
    }
    booking_events_path = work_dir / "booking-events.jsonl" if bookkeeping_enabled else None

    code, check, stderr = _run(export_script, ["--check-config", "--debug-json"])
    result["export_check"] = check
    if code != EXIT_OK:
        return {
            **result,
            "stage": "check-export",
            "error_code": "export-check-failed",
            "message": f"Export-Prüfung fehlgeschlagen (Exit {code}).",
        }, EXIT_CONFIG

    if not args.mock:
        code, check, stderr = _run(
            stamp_script, ["setup", "--online", "--json"]
        )
        result["stamp_check"] = check
        stamp_ready = check.get("ready")
        if stamp_ready is None:
            stamp_ready = check.get("live_purchase_ready")
        if code != EXIT_OK or not stamp_ready:
            return {
                **result,
                "stage": "check-stamps",
                "error_code": (
                    "stamp-check-failed"
                    if code != EXIT_OK
                    else "live-purchase-not-ready"
                ),
                "message": f"Briefmarken-Prüfung fehlgeschlagen (Exit {code if code != EXIT_OK else EXIT_CONFIG}).",
            }, EXIT_CONFIG

    export_arguments = [
        "--lookback-days",
        str(args.lookback_days),
        "--output-root",
        str(root),
        "--buy-stamps",
        "--internetmarke-script",
        str(stamp_script),
        "--stamp-work-dir",
        str(work_dir / "stamps"),
        "--debug-json",
    ]
    if booking_events_path is not None:
        export_arguments.extend(["--booking-events", str(booking_events_path)])
    if args.dry_run:
        export_arguments.append("--dry-run")
    if args.mock:
        export_arguments.append("--mock-stamps")
    code, export, stderr = _run(export_script, export_arguments)
    result["export"] = export
    if code != EXIT_OK:
        if bookkeeping_enabled:
            event_file = str(export.get("booking_events") or "").strip()
            summary, bookkeeping_code = _bookkeeping_import(
                bookkeeping_script,
                config=bookkeeping_config,
                db=bookkeeping_db,
                event_file=event_file,
            )
            result["bookkeeping"] = summary
            if bookkeeping_code != EXIT_OK:
                result["bookkeeping_error"] = True
        public_code = code if code in {
            EXIT_PARTIAL,
            EXIT_CONFIG,
            EXIT_UNKNOWN,
            EXIT_INTERNAL,
        } else EXIT_CONFIG
        return {
            **result,
            "stage": "export",
            "error_code": "export-failed",
            "message": f"Export fehlgeschlagen (Exit {public_code}).",
        }, public_code

    if args.dry_run:
        result["ok"] = True
        result["stage"] = "export-dry-run"
        result["message"] = "Nur Exportplan; keine Briefmarken und kein Druck"
        return result, EXIT_OK

    dirs = [Path(item) for item in (export.get("dirs") or []) if item]
    if not dirs:
        created = export.get("created") or []
        if created:
            output_dir = str(export.get("output_dir") or "").strip()
            if not output_dir:
                return {
                    **result,
                    "stage": "directories",
                    "error_code": "export-directory-missing",
                    "message": f"Exportverzeichnis fehlt (Exit {EXIT_CONFIG}).",
                }, EXIT_CONFIG
            dirs = [Path(output_dir)]
        else:
            prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            dirs = sorted(
                (path for path in root.glob(f"{prefix}_*") if path.is_dir()),
                key=lambda path: path.name,
            )
    result["dirs"] = [str(path) for path in dirs]
    if not dirs:
        result["ok"] = True
        result["stage"] = "done"
        result["message"] = "Keine Rechnungen für den aktuellen Tag"
        return result, EXIT_OK

    stamp_result = export.get("stamps") or {}
    result["stamps"] = stamp_result

    if args.no_print:
        if bookkeeping_enabled:
            summary, bookkeeping_code = _bookkeeping_import(
                bookkeeping_script,
                config=bookkeeping_config,
                db=bookkeeping_db,
                event_file=str(export.get("booking_events") or "").strip(),
            )
            result["bookkeeping"] = summary
        else:
            bookkeeping_code = EXIT_OK
        if bookkeeping_code != EXIT_OK:
            result["ok"] = False
            result["stage"] = "bookkeeping"
            result["error_code"] = "bookkeeping-failed"
            result["message"] = "Buchhaltungsimport fehlgeschlagen."
            return result, bookkeeping_code
        result["ok"] = True
        result["stage"] = "stamps"
        result["message"] = "Briefmarken fertig; Druck übersprungen"
        return result, EXIT_OK

    printing: dict[str, Any] = {
        "invoices": {"count": 0, "printed": 0, "skipped": 0, "failed": 0},
        "stamps": {"count": 0, "printed": 0, "skipped": 0, "failed": 0},
        "failed": 0,
    }

    def add_print_counts(section_name: str, item: dict[str, Any]) -> None:
        section = printing[section_name]
        payload = item.get("result")
        if not isinstance(payload, dict):
            payload = {}
        section["count"] += _count(payload.get("count"))
        section["printed"] += _count(payload.get("printed"))
        section["skipped"] += _count(payload.get("already_printed"))
        section["failed"] += _count(payload.get("failed"))

    for directory in dirs:
        item = _print_directory(print_script, directory, printer, no_state=True)
        add_print_counts("invoices", item)
        if item["exit_code"] != EXIT_OK:
            printing["failed"] += 1
    for directory in stamp_result.get("stamp_dirs") or []:
        item = _print_directory(print_script, Path(directory), printer, no_state=False)
        add_print_counts("stamps", item)
        if item["exit_code"] != EXIT_OK:
            printing["failed"] += 1
    result["printing"] = printing
    print_code = EXIT_OK if printing["failed"] == 0 else EXIT_PARTIAL
    result["ok"] = print_code == EXIT_OK
    result["stage"] = "done" if print_code == EXIT_OK else "print"
    result["message"] = (
        "Fertig"
        if print_code == EXIT_OK
        else f"{printing['failed']} Druckverzeichnis(se) mit Fehlern"
    )
    if print_code != EXIT_OK:
        result["error_code"] = "print-failed"
    if bookkeeping_enabled:
        summary, bookkeeping_code = _bookkeeping_import(
            bookkeeping_script,
            config=bookkeeping_config,
            db=bookkeeping_db,
            event_file=str(export.get("booking_events") or "").strip(),
        )
        result["bookkeeping"] = summary
    else:
        bookkeeping_code = EXIT_OK
    if bookkeeping_code != EXIT_OK:
        result["ok"] = False
        result["stage"] = "bookkeeping"
        result["error_code"] = "bookkeeping-failed"
        result["message"] = "Buchhaltungsimport fehlgeschlagen."
        return result, bookkeeping_code
    return result, print_code


def _emit(payload: dict[str, Any], json_mode: bool) -> None:
    if json_mode:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return
    if payload.get("error_code"):
        print(f"FEHLERCODE: {payload['error_code']}")
    if payload.get("created") is not None:
        print(
            f"Export: {payload.get('created', 0)} erstellt, "
            f"{payload.get('existing', 0)} vorhanden, "
            f"{payload.get('skipped', 0)} übersprungen, "
            f"{payload.get('errors', 0)} Fehler"
        )
    stamps = payload.get("stamps") or {}
    if stamps.get("jobs") is not None:
        print(
            f"{stamps.get('jobs', 0)} Briefmarkenauftrag/Aufträge, "
            f"{stamps.get('purchased_eur', '0.00')} EUR neu gekauft"
        )
    printing = payload.get("printing") or {}
    if printing:
        invoices = printing.get("invoices") or {}
        stamp_sheets = printing.get("stamps") or {}
        print(
            f"Druck: {invoices.get('printed', 0)} Rechnung(en), "
            f"{stamp_sheets.get('printed', 0)} Markenbogen, "
            f"{invoices.get('skipped', 0) + stamp_sheets.get('skipped', 0)} übersprungen, "
            f"{printing.get('failed', 0)} Verzeichnisfehler"
        )
    bookkeeping = payload.get("bookkeeping") or {}
    if bookkeeping:
        print(
            f"Buchhaltung: {bookkeeping.get('imported', 0)} neu, "
            f"{bookkeeping.get('duplicates', 0)} bereits vorhanden, "
            f"{bookkeeping.get('error_count', 0)} Fehler"
        )
    if payload.get("message"):
        print(payload["message"])


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        payload, code = run(args)
    except Exception as exc:  # noqa: BLE001 - mapped to a stable exit code
        payload = {
            "ok": False,
            "stage": "internal",
            "dry_run": bool(args.dry_run),
            "error_code": "unexpected-error",
            "message": f"Unerwarteter interner Fehler (Exit {EXIT_INTERNAL}).",
        }
        if args.debug_json:
            payload["debug_error"] = f"{type(exc).__name__}: {exc}"
        code = EXIT_INTERNAL
    public_payload = payload if args.debug_json else _public_payload(payload)
    _emit(public_payload, args.json or args.debug_json)
    return code


if __name__ == "__main__":
    sys.exit(main())
