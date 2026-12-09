#!/usr/bin/env python3
"""Run the eBay invoice export, stamp purchase, print and bookkeeping workflow.

Safety model (2026-12 rework):

* A per-directory ledger in the workflow state directory records, for every
  invoice directory this workflow created, whether its stamps were bought and
  whether its invoices and stamp sheets were printed. A later run on the same
  day only touches what is still open, so nothing is printed or bought twice.
* An unclear stamp purchase (internetmarke exit 4) is recorded as ``unknown``
  and blocks every further run until someone has checked the Portokasse and
  resolved it with ``--resolve-stamp DIR --stamp-status bought|missing``.
* A file lock prevents two schedulers from running the workflow at once.
* Booking events go to a persistent outbox (``booking-events/pending``) and are
  moved to ``booking-events/imported`` only after a successful import, so a
  failed import is retried on the next run instead of being lost in $TMPDIR.
* ``--simulate`` rehearses the full daily flow in a sandbox: real eBay read,
  sandbox invoice numbers, forced mock stamps (the live Internetmarke client
  refuses to start), print ``--dry-run`` and a sandbox journal.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_PARTIAL = 3
EXIT_UNKNOWN = 4
EXIT_INTERNAL = 6

LEDGER_NAME = "ledger.json"
LOCK_NAME = "workflow.lock"
STAMP_DONE = {"bought", "duplicate", "not_applicable"}
STAMP_RETRY = {"missing", "failed"}
DEFAULT_STATE_DIR = "~/.local/share/ebay-invoice-print"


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


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Export eBay invoices, buy Internetmarke stamps, print both, and book into the EÜR journal."
    )
    parser.add_argument(
        "--export-script",
        default=_skill_script(
            "EBAY_INVOICE_EXPORT_SKILL", "ebay-invoice-export", "export_paid_invoices.py"
        ),
    )
    parser.add_argument(
        "--internetmarke-script",
        default=_skill_script("INTERNETMARKE_SKILL", "internetmarke", "internetmarke.py"),
    )
    parser.add_argument(
        "--print-script",
        default=_skill_script("PRINT_DOCUMENTS_SKILL", "print-documents", "print_documents.py"),
    )
    parser.add_argument(
        "--bookkeeping-script",
        default=_skill_script("BOOKKEEPER_SKILL", "bookkeeper", "bookkeeping.py"),
    )
    parser.add_argument(
        "--root",
        default=os.environ.get("EBAY_INVOICE_OUTPUT_ROOT", "~/Documents/eBay-Rechnungen"),
        help="parent directory for invoice run directories",
    )
    parser.add_argument(
        "--printer",
        default=os.environ.get("EBAY_INVOICE_PRINTER", ""),
        help="printer name; defaults to the system default",
    )
    parser.add_argument(
        "--lookback-days", type=int, default=_env_int("EBAY_INVOICE_LOOKBACK_DAYS", 90)
    )
    parser.add_argument(
        "--state-dir",
        default=os.environ.get("EBAY_INVOICE_PRINT_STATE_DIR", DEFAULT_STATE_DIR),
        help=(
            "persistent workflow state: ledger, lock, booking-event outbox, "
            f"run work dirs (default {DEFAULT_STATE_DIR})"
        ),
    )
    parser.add_argument(
        "--work-dir",
        default="",
        help="directory for generated stamp jobs; defaults to <state-dir>/runs/<timestamp>",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="plan the export only (read-only eBay call); no state, stamps, print or booking",
    )
    parser.add_argument(
        "--simulate",
        action="store_true",
        help=(
            "rehearse the full flow in a sandbox: real eBay read, sandbox invoice "
            "numbers, forced mock stamps, print --dry-run, sandbox journal"
        ),
    )
    parser.add_argument(
        "--sandbox",
        default="",
        help="sandbox directory for --simulate (default <state-dir>/simulate/<date>)",
    )
    parser.add_argument("--mock", action="store_true", help="use mock stamp purchases")
    parser.add_argument("--no-print", action="store_true", help="stop after buying stamps")
    parser.add_argument(
        "--resolve-stamp",
        default="",
        metavar="DIR",
        help="after checking the Portokasse, resolve an unclear stamp purchase for DIR",
    )
    parser.add_argument(
        "--stamp-status",
        choices=("bought", "missing"),
        default="",
        help="with --resolve-stamp: bought = sheet exists, missing = nothing was charged",
    )
    parser.add_argument("--confirm", action="store_true", help="confirm --resolve-stamp")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true", help="emit aggregate JSON")
    output.add_argument(
        "--summary-json", action="store_true", help="alias for --json"
    )
    # Hidden for manual diagnostics only: this mode bypasses the privacy filter.
    output.add_argument("--debug-json", action="store_true", help=argparse.SUPPRESS)
    return parser


# --------------------------------------------------------------------------
# small helpers


def _default_printer() -> str:
    try:
        completed = subprocess.run(["lpstat", "-d"], capture_output=True, text=True, check=False)
    except OSError:
        return ""
    line = completed.stdout.strip()
    if completed.returncode == 0 and ":" in line:
        return line.split(":", 1)[1].strip()
    try:
        completed = subprocess.run(["lpstat", "-e"], capture_output=True, text=True, check=False)
    except OSError:
        return ""
    queues = [item.strip() for item in completed.stdout.splitlines() if item.strip()]
    return queues[0] if len(queues) == 1 else ""


def _run(
    script: Path, arguments: list[str], env: dict[str, str] | None = None
) -> tuple[int, dict[str, Any], str]:
    completed = subprocess.run(
        [sys.executable, str(script), *arguments],
        capture_output=True,
        text=True,
        check=False,
        env=env,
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


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


# --------------------------------------------------------------------------
# ledger


def _load_ledger(state_dir: Path) -> dict[str, Any]:
    path = state_dir / LEDGER_NAME
    if not path.is_file():
        return {"schema": 1, "dirs": {}, "orders": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise ValueError("ledger schema unsupported")
    data.setdefault("dirs", {})
    data.setdefault("orders", {})
    return data


def _save_ledger(state_dir: Path, ledger: dict[str, Any]) -> None:
    ledger["updated_at"] = _now()
    _write_json(state_dir / LEDGER_NAME, ledger)


def _unclear_stamps(ledger: dict[str, Any]) -> list[str]:
    return sorted(
        name
        for name, entry in ledger["dirs"].items()
        if isinstance(entry, dict) and entry.get("stamp_status") == "unknown"
    )


def _record_export(ledger: dict[str, Any], export: dict[str, Any], simulated: bool) -> None:
    created = export.get("created") or []
    output_dir = str(export.get("output_dir") or "").strip()
    if not created or not output_dir:
        return
    entry = ledger["dirs"].setdefault(
        output_dir,
        {
            "created_at": _now(),
            "orders": [],
            "stamp_status": "missing",
            "stamp_sheets": [],
            "invoice_print": "pending",
            "stamp_print": "pending",
        },
    )
    if simulated:
        entry["simulated"] = True
    for item in created:
        if not isinstance(item, dict):
            continue
        order_id = str(item.get("order_id") or "")
        if not order_id:
            continue
        if order_id not in entry["orders"]:
            entry["orders"].append(order_id)
        ledger["orders"][order_id] = {
            "invoice_number": str(item.get("invoice_number") or ""),
            "dir": output_dir,
            "items": [str(title) for title in item.get("items") or []],
            "recorded_at": _now(),
        }


def _record_stamps(ledger: dict[str, Any], stamps: dict[str, Any], export_code: int) -> None:
    for job in stamps.get("jobs") or []:
        if not isinstance(job, dict):
            continue
        directory = str(job.get("directory") or "")
        entry = ledger["dirs"].get(directory)
        if not isinstance(entry, dict):
            continue
        status = str(job.get("status") or "")
        if status in {"bought", "duplicate"}:
            entry["stamp_status"] = status
            entry["stamp_job_id"] = str(job.get("job_id") or "")
            entry["stamp_sheets"] = [
                str(sheet.get("pdf_path"))
                for sheet in job.get("sheets") or []
                if isinstance(sheet, dict) and sheet.get("pdf_path")
            ]
            entry["stamp_cents"] = int(job.get("purchased_cents") or 0)
            entry["stamp_at"] = _now()
        elif status == "unknown" or (status == "planned" and export_code == EXIT_UNKNOWN):
            entry["stamp_status"] = "unknown"
            entry["stamp_at"] = _now()
        elif status == "failed":
            entry["stamp_status"] = "failed"
    for warning in stamps.get("warnings") or []:
        if not isinstance(warning, dict):
            continue
        entry = ledger["dirs"].get(str(warning.get("directory") or ""))
        if isinstance(entry, dict) and entry.get("stamp_status") == "missing":
            reason = str(warning.get("reason") or "")
            if reason.startswith("Keine inländische"):
                # Only foreign recipients: no national Großbrief possible.
                entry["stamp_status"] = "not_applicable"
            else:
                # e.g. job file missing: retry on the next run.
                entry["stamp_status"] = "failed"


# --------------------------------------------------------------------------
# booking-event outbox


def _outbox(state_dir: Path) -> tuple[Path, Path]:
    pending = state_dir / "booking-events" / "pending"
    imported = state_dir / "booking-events" / "imported"
    pending.mkdir(parents=True, exist_ok=True)
    imported.mkdir(parents=True, exist_ok=True)
    return pending, imported


def _known_event_ids(state_dir: Path) -> set[str]:
    ids: set[str] = set()
    for folder in _outbox(state_dir):
        for path in folder.glob("*.jsonl"):
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, dict) and event.get("event_id"):
                    ids.add(str(event["event_id"]))
    return ids


def _migrate_tmp_events(state_dir: Path) -> dict[str, int]:
    """Move booking JSONL left in $TMPDIR work dirs into the persistent outbox.

    Events are de-duplicated by event_id; the source files are kept (they are
    temp files the OS deletes anyway) and a marker avoids re-scanning them.
    """
    pending, _ = _outbox(state_dir)
    tmp_root = Path(os.environ.get("TMPDIR") or "/tmp")
    sources = sorted(tmp_root.glob("ebay-invoice-print-*/booking-events.jsonl"))
    known = _known_event_ids(state_dir)
    moved = 0
    duplicates = 0
    lines: list[str] = []
    for source in sources:
        try:
            raw = source.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in raw:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            event_id = str(event.get("event_id") or "") if isinstance(event, dict) else ""
            if not event_id:
                continue
            if event_id in known:
                duplicates += 1
                continue
            known.add(event_id)
            lines.append(json.dumps(event, ensure_ascii=False, sort_keys=True))
            moved += 1
    if lines:
        target = pending / f"migrated-tmp-{datetime.now().strftime('%Y%m%d-%H%M%S')}.jsonl"
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    return {"sources": len(sources), "migrated": moved, "duplicates": duplicates}


def _bookkeeping_args(config: str, db: Path | None) -> list[str]:
    arguments: list[str] = []
    if config:
        arguments.extend(["--config", config])
    if db is not None:
        arguments.extend(["--db", str(db)])
    return arguments


def _bookkeeping_import(
    script: Path, state_dir: Path, *, config: str, db: Path | None
) -> tuple[dict[str, Any], int]:
    pending, imported_dir = _outbox(state_dir)
    files = sorted(path for path in pending.glob("*.jsonl") if path.stat().st_size > 0)
    summary = {"ok": True, "files": len(files), "event_count": 0, "imported": 0, "duplicates": 0, "error_count": 0}
    if not files:
        return summary, EXIT_OK
    code, payload, _stderr = _run(
        script,
        ["import-events", *_bookkeeping_args(config, db), *[str(path) for path in files], "--json"],
    )
    imported = _count(payload.get("imported"))
    duplicates = _count(payload.get("duplicates"))
    summary.update(
        {
            "ok": bool(payload.get("ok")) and code == EXIT_OK,
            "event_count": _count(payload.get("event_count")) or imported + duplicates,
            "imported": imported,
            "duplicates": duplicates,
            "error_count": _count(payload.get("errors")),
        }
    )
    if summary["ok"]:
        for path in files:
            target = imported_dir / path.name
            counter = 2
            while target.exists():
                target = imported_dir / f"{path.stem}-{counter}{path.suffix}"
                counter += 1
            os.replace(path, target)
        return summary, EXIT_OK
    if payload.get("error_code") or payload.get("error"):
        summary["error_code"] = str(payload.get("error_code") or payload.get("error"))
    return summary, EXIT_PARTIAL


# --------------------------------------------------------------------------
# printing


def _print(
    script: Path,
    directory: Path,
    printer: str,
    *,
    state_file: Path | None,
    only: list[str] | None = None,
    dry_run: bool,
) -> dict[str, Any]:
    # --json is understood by every print_documents.py version; --summary-json
    # only by >= the bookkeeper branch (the cause of the 2026-12-04/07 failures).
    arguments = ["--directory", str(directory), "--json"]
    if printer:
        arguments.extend(["--printer", printer])
    if state_file is not None:
        arguments.extend(["--state-file", str(state_file)])
    for name in only or []:
        arguments.extend(["--only", name])
    if dry_run:
        arguments.append("--dry-run")
    code, payload, _stderr = _run(script, arguments)
    return {"exit_code": code, "result": payload}


def _print_open_work(
    ledger: dict[str, Any],
    script: Path,
    state_dir: Path,
    printer: str,
    *,
    dry_run: bool,
) -> dict[str, Any]:
    printing: dict[str, Any] = {
        "invoices": {"count": 0, "printed": 0, "skipped": 0, "failed": 0},
        "stamps": {"count": 0, "printed": 0, "skipped": 0, "failed": 0},
        "failed": 0,
        "dry_run": dry_run,
    }
    print_state = state_dir / "print-state"

    def add(section_name: str, item: dict[str, Any]) -> bool:
        section = printing[section_name]
        payload = item.get("result") if isinstance(item.get("result"), dict) else {}
        section["count"] += _count(payload.get("count"))
        section["printed"] += _count(payload.get("printed"))
        if dry_run:
            # print --dry-run reports planned files as count - already_printed.
            section["printed"] += max(
                _count(payload.get("count")) - _count(payload.get("already_printed")) - _count(payload.get("failed")),
                0,
            )
        section["skipped"] += _count(payload.get("already_printed"))
        section["failed"] += _count(payload.get("failed"))
        ok = item.get("exit_code") == EXIT_OK
        if not ok:
            printing["failed"] += 1
        return ok

    for name, entry in sorted(ledger["dirs"].items()):
        if not isinstance(entry, dict):
            continue
        directory = Path(name)
        stamp_ready = entry.get("stamp_status") in STAMP_DONE
        # Invoices go out together with their stamps; an open or unclear stamp
        # keeps the invoice back so the parcel is never half-done.
        if entry.get("invoice_print") != "done" and stamp_ready:
            item = _print(
                script,
                directory,
                printer,
                state_file=print_state / f"invoices-{directory.name}.json",
                dry_run=dry_run,
            )
            if add("invoices", item):
                entry["invoice_print"] = "done"
                entry["invoice_printed_at"] = _now()
                if dry_run:
                    entry["invoice_print_simulated"] = True
        sheets = [Path(path) for path in entry.get("stamp_sheets") or []]
        if entry.get("stamp_print") != "done" and stamp_ready and sheets:
            by_dir: dict[Path, list[str]] = {}
            for sheet in sheets:
                by_dir.setdefault(sheet.parent, []).append(sheet.name)
            all_ok = True
            for sheet_dir, names in by_dir.items():
                item = _print(
                    script,
                    sheet_dir,
                    printer,
                    state_file=None,  # shared .print-state.json of the sheet folder
                    only=names,
                    dry_run=dry_run,
                )
                all_ok = add("stamps", item) and all_ok
            if all_ok:
                entry["stamp_print"] = "done"
                entry["stamp_printed_at"] = _now()
                if dry_run:
                    entry["stamp_print_simulated"] = True
        elif entry.get("stamp_print") != "done" and entry.get("stamp_status") == "not_applicable":
            entry["stamp_print"] = "done"
    return printing


# --------------------------------------------------------------------------
# public payload


def _public_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Return only the data-safe fields intended for workflow callers."""

    public: dict[str, Any] = {
        "ok": bool(payload.get("ok")),
        "stage": str(payload.get("stage") or "setup"),
        "dry_run": bool(payload.get("dry_run")),
        "simulate": bool(payload.get("simulate")),
        "message": str(payload.get("message") or ""),
    }
    for key in ("error_code", "export_error_code"):
        value = str(payload.get(key) or "").strip()
        if value:
            public[key] = value
    for key in ("root", "printer", "work_dir", "state_dir", "sandbox"):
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
                    key: _count(section.get(key)) for key in ("count", "printed", "skipped", "failed")
                }
        public_printing["failed"] = _count(printing.get("failed"))
        public_printing["dry_run"] = bool(printing.get("dry_run"))
        public["printing"] = public_printing
    bookkeeping = payload.get("bookkeeping")
    if isinstance(bookkeeping, dict):
        public["bookkeeping"] = {
            key: _count(bookkeeping.get(key))
            for key in ("files", "event_count", "imported", "duplicates", "error_count")
        }
    migration = payload.get("migration")
    if isinstance(migration, dict):
        public["migration"] = {key: _count(migration.get(key)) for key in ("sources", "migrated", "duplicates")}
    ledger = payload.get("ledger")
    if isinstance(ledger, dict):
        public["ledger"] = {key: _count(ledger.get(key)) for key in ledger}
    return public


def _ledger_counts(ledger: dict[str, Any]) -> dict[str, int]:
    dirs = [entry for entry in ledger["dirs"].values() if isinstance(entry, dict)]
    return {
        "dirs": len(dirs),
        "stamp_open": sum(1 for entry in dirs if entry.get("stamp_status") in STAMP_RETRY),
        "stamp_unclear": sum(1 for entry in dirs if entry.get("stamp_status") == "unknown"),
        "invoice_print_open": sum(1 for entry in dirs if entry.get("invoice_print") != "done"),
        "stamp_print_open": sum(1 for entry in dirs if entry.get("stamp_print") != "done"),
    }


# --------------------------------------------------------------------------
# main flow


def _resolve_stamp(args: argparse.Namespace, state_dir: Path) -> tuple[dict[str, Any], int]:
    if not args.stamp_status or not args.confirm:
        return {
            "ok": False,
            "stage": "resolve",
            "error_code": "resolve-needs-status-and-confirm",
            "message": "--resolve-stamp braucht --stamp-status bought|missing und --confirm; vorher Portokasse prüfen.",
        }, EXIT_CONFIG
    ledger = _load_ledger(state_dir)
    key = str(Path(args.resolve_stamp).expanduser())
    entry = ledger["dirs"].get(key)
    if not isinstance(entry, dict):
        return {"ok": False, "stage": "resolve", "error_code": "dir-not-in-ledger", "message": "Verzeichnis nicht im Ledger."}, EXIT_CONFIG
    entry["stamp_status"] = "bought" if args.stamp_status == "bought" else "missing"
    entry["stamp_resolved_at"] = _now()
    _save_ledger(state_dir, ledger)
    return {"ok": True, "stage": "resolve", "message": f"Briefmarkenstatus auf {entry['stamp_status']} gesetzt."}, EXIT_OK


def _prepare_sandbox(args: argparse.Namespace, state_dir: Path) -> dict[str, Any]:
    sandbox = (
        Path(args.sandbox).expanduser()
        if args.sandbox
        else state_dir / "simulate" / datetime.now().strftime("%Y-%m-%d")
    ).resolve()
    sandbox.mkdir(parents=True, exist_ok=True)
    os.chmod(sandbox, 0o700)
    export_data = sandbox / "ebay-invoice-export"
    stamp_data = sandbox / "internetmarke"
    for real, target in (
        (Path("~/.local/share/ebay-invoice-export/state.json").expanduser(), export_data / "state.json"),
        (Path("~/.local/share/internetmarke/state.json").expanduser(), stamp_data / "state.json"),
    ):
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists() and real.is_file():
            shutil.copy2(real, target)
    return {
        "sandbox": sandbox,
        "state_dir": sandbox / "workflow",
        "root": sandbox / "eBay-Rechnungen",
        "export_data": export_data,
        "stamp_data": stamp_data,
        "stamp_output": sandbox / "Briefmarken",
        "db": sandbox / "bookkeeping.sqlite3",
        "token_store": Path("~/.local/share/ebay-invoice-export/.tokens/ebay.json").expanduser(),
    }


def run(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    if args.simulate and args.dry_run:
        return {"ok": False, "stage": "setup", "error_code": "simulate-and-dry-run", "message": "--simulate und --dry-run nicht kombinieren."}, EXIT_CONFIG
    export_script = Path(args.export_script).expanduser().resolve()
    stamp_script = Path(args.internetmarke_script).expanduser().resolve()
    print_script = Path(args.print_script).expanduser().resolve()
    bookkeeping_script = Path(args.bookkeeping_script).expanduser().resolve()
    state_dir = Path(args.state_dir).expanduser().resolve()

    if args.resolve_stamp:
        return _resolve_stamp(args, state_dir)

    simulate = bool(args.simulate)
    mock = bool(args.mock) or simulate
    sandbox: dict[str, Any] | None = _prepare_sandbox(args, state_dir) if simulate else None
    if sandbox is not None:
        state_dir = sandbox["state_dir"]
        # Every child process inherits these. FORCE_MOCK makes the live
        # Internetmarke client refuse to start, whatever else goes wrong.
        os.environ["INTERNETMARKE_FORCE_MOCK"] = "1"
        os.environ["INTERNETMARKE_OUTPUT_DIR"] = str(sandbox["stamp_output"])
        os.environ["INTERNETMARKE_DATA_DIR"] = str(sandbox["stamp_data"])
        os.environ["EBAY_INVOICE_EXPORT_TOKEN_STORE"] = str(sandbox["token_store"])
    bookkeeping_db_value = os.environ.get("BOOKKEEPING_DB", "").strip()
    bookkeeping_db = Path(bookkeeping_db_value).expanduser() if bookkeeping_db_value else None
    if sandbox is not None:
        bookkeeping_db = sandbox["db"]
    bookkeeping_config = os.environ.get("BOOKKEEPING_CONFIG", "").strip()
    bookkeeping_enabled = not args.dry_run and (not args.mock or simulate)

    required = [("Export-Skript", export_script)]
    if not args.dry_run:
        required.append(("Internetmarke-Skript", stamp_script))
    if not args.dry_run and not args.no_print:
        required.append(("Druck-Skript", print_script))
    if bookkeeping_enabled:
        required.append(("Buchhaltungs-Skript", bookkeeping_script))
    for label, script in required:
        if not script.is_file():
            return {"ok": False, "stage": "setup", "dry_run": bool(args.dry_run), "simulate": simulate, "error_code": "required-script-missing", "message": f"{label} fehlt (Exit {EXIT_CONFIG})."}, EXIT_CONFIG

    root = (sandbox["root"] if sandbox else Path(args.root).expanduser()).resolve()
    printer = args.printer.strip() or _default_printer()
    result: dict[str, Any] = {
        "ok": False,
        "stage": "check-export",
        "dry_run": bool(args.dry_run),
        "simulate": simulate,
        "root": str(root),
        "printer": printer or "default",
        "state_dir": str(state_dir),
    }
    if sandbox is not None:
        result["sandbox"] = str(sandbox["sandbox"])

    export_data_args = ["--data-dir", str(sandbox["export_data"])] if sandbox else []
    stamp_data_args = ["--data-dir", str(sandbox["stamp_data"])] if sandbox else []

    # Plan-only dry run: a single read-only eBay call, nothing else.
    if args.dry_run:
        code, check, _ = _run(export_script, ["--check-config", "--no-authorize", "--debug-json"])
        result["export_check"] = check
        if code != EXIT_OK:
            return {**result, "error_code": "export-check-failed", "message": f"Export-Prüfung fehlgeschlagen (Exit {code})."}, EXIT_CONFIG
        code, export, _ = _run(
            export_script,
            ["--dry-run", "--no-authorize", "--lookback-days", str(args.lookback_days), "--output-root", str(root), "--debug-json"],
        )
        result["export"] = export
        if code != EXIT_OK:
            return {**result, "stage": "export", "error_code": "export-failed", "export_error_code": str(export.get("error_code") or ""), "message": f"Export fehlgeschlagen (Exit {code})."}, code if code in {EXIT_PARTIAL, EXIT_CONFIG, EXIT_UNKNOWN, EXIT_INTERNAL} else EXIT_CONFIG
        return {**result, "ok": True, "stage": "export-dry-run", "message": "Nur Exportplan; keine Briefmarken und kein Druck"}, EXIT_OK

    # ---- real or simulated run: lock first --------------------------------
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_handle = open(state_dir / LOCK_NAME, "a+")
    try:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return {**result, "stage": "lock", "error_code": "workflow-already-running", "message": "Ein anderer Lauf ist aktiv; nichts getan."}, EXIT_CONFIG
    try:
        return _locked_run(
            args, result, state_dir, sandbox, root, printer, mock, simulate,
            export_script, stamp_script, print_script, bookkeeping_script,
            bookkeeping_enabled, bookkeeping_config, bookkeeping_db,
            export_data_args, stamp_data_args,
        )
    finally:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
        lock_handle.close()


def _locked_run(
    args, result, state_dir, sandbox, root, printer, mock, simulate,
    export_script, stamp_script, print_script, bookkeeping_script,
    bookkeeping_enabled, bookkeeping_config, bookkeeping_db,
    export_data_args, stamp_data_args,
) -> tuple[dict[str, Any], int]:
    ledger = _load_ledger(state_dir)
    if not simulate:
        result["migration"] = _migrate_tmp_events(state_dir)

    # 1. Unclear purchases block everything.
    unclear = _unclear_stamps(ledger)
    if unclear:
        result["ledger"] = _ledger_counts(ledger)
        return {**result, "stage": "check-stamps", "error_code": "stamp-purchase-unclear", "message": "Ein Briefmarkenkauf ist ungeklärt: erst Portokasse prüfen, dann --resolve-stamp. Nichts gekauft oder gedruckt."}, EXIT_UNKNOWN
    code, pending, _ = _run(stamp_script, ["pending", "--json", *stamp_data_args])
    if code != EXIT_OK or pending.get("pending"):
        return {**result, "stage": "check-stamps", "error_code": "stamp-purchase-unclear" if pending.get("pending") else "stamp-pending-check-failed", "message": "Internetmarke meldet einen offenen/ungeklärten Kauf oder ist nicht prüfbar; nichts gekauft."}, EXIT_UNKNOWN if pending.get("pending") else EXIT_CONFIG

    # 2. Bookkeeping must be ready before money is spent.
    if bookkeeping_enabled:
        if simulate and not Path(bookkeeping_db).exists():
            _run(bookkeeping_script, ["init", *_bookkeeping_args(bookkeeping_config, bookkeeping_db), "--json"])
        code, check, _ = _run(bookkeeping_script, ["check", *_bookkeeping_args(bookkeeping_config, bookkeeping_db), "--json"])
        if code != EXIT_OK:
            return {**result, "stage": "check-bookkeeping", "error_code": "bookkeeping-not-ready", "message": f"Buchhaltung nicht bereit ({check.get('error') or check.get('error_code') or code}); einmal bookkeeping.py init ausführen."}, EXIT_CONFIG

    # 3. Export and stamp checks.
    code, check, _ = _run(export_script, ["--check-config", "--no-authorize", "--debug-json", *export_data_args])
    result["export_check"] = check
    if code != EXIT_OK:
        auth_state = str((check.get("authorization") or {}).get("state") or "")
        return {**result, "stage": "check-export", "error_code": "ebay-login-required" if auth_state in {"invalid", "missing"} else "export-check-failed", "message": f"Export-Prüfung fehlgeschlagen (Exit {code})."}, EXIT_CONFIG
    if not mock:
        code, check, _ = _run(stamp_script, ["setup", "--online", "--json"])
        result["stamp_check"] = check
        stamp_ready = check.get("ready")
        if stamp_ready is None:
            stamp_ready = check.get("live_purchase_ready")
        if code != EXIT_OK or not stamp_ready:
            return {**result, "stage": "check-stamps", "error_code": "stamp-check-failed" if code != EXIT_OK else "live-purchase-not-ready", "message": "Briefmarken-Prüfung fehlgeschlagen."}, EXIT_CONFIG

    # 4. Export + stamps (only new invoices and explicit retries).
    run_stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    work_dir = Path(args.work_dir).expanduser().resolve() if args.work_dir else state_dir / "runs" / run_stamp
    work_dir.mkdir(parents=True, exist_ok=True)
    result["work_dir"] = str(work_dir)
    pending_dir, _ = _outbox(state_dir)
    booking_file = pending_dir / f"run-{run_stamp}.jsonl"
    retry_dirs = sorted(
        name
        for name, entry in ledger["dirs"].items()
        if isinstance(entry, dict) and entry.get("stamp_status") in STAMP_RETRY and Path(name).is_dir()
    )
    export_arguments = [
        "--lookback-days", str(args.lookback_days),
        "--output-root", str(root),
        "--buy-stamps",
        "--internetmarke-script", str(stamp_script),
        "--stamp-work-dir", str(work_dir / "stamps"),
        "--no-authorize",
        "--debug-json",
        *export_data_args,
    ]
    for directory in retry_dirs:
        export_arguments.extend(["--stamp-directory", directory])
    if bookkeeping_enabled:
        export_arguments.extend(["--booking-events", str(booking_file)])
    if mock:
        export_arguments.append("--mock-stamps")
    if simulate:
        export_arguments.append("--book-mock")
    code, export, _ = _run(export_script, export_arguments)
    result["export"] = export
    _record_export(ledger, export, simulate)
    stamp_result = export.get("stamps") if isinstance(export.get("stamps"), dict) else {}
    if stamp_result:
        result["stamps"] = stamp_result
        _record_stamps(ledger, stamp_result, code)
    elif code == EXIT_UNKNOWN:
        # No job detail: mark every open directory unclear, to be safe.
        for entry in ledger["dirs"].values():
            if isinstance(entry, dict) and entry.get("stamp_status") in STAMP_RETRY:
                entry["stamp_status"] = "unknown"
    _save_ledger(state_dir, ledger)
    result["dirs"] = sorted(ledger["dirs"].keys())
    if code != EXIT_OK:
        public_code = code if code in {EXIT_PARTIAL, EXIT_CONFIG, EXIT_UNKNOWN, EXIT_INTERNAL} else EXIT_CONFIG
        error_code = "stamp-purchase-unclear" if code == EXIT_UNKNOWN else "export-failed"
        export_error = str(export.get("error_code") or "")
        if export_error == "ebay_authentication":
            error_code = "ebay-login-required"
        if bookkeeping_enabled and code != EXIT_UNKNOWN:
            summary, _ = _bookkeeping_import(bookkeeping_script, state_dir, config=bookkeeping_config, db=bookkeeping_db)
            result["bookkeeping"] = summary
        result["ledger"] = _ledger_counts(ledger)
        return {**result, "stage": "export", "error_code": error_code, "export_error_code": export_error, "message": f"Export/Briefmarken fehlgeschlagen (Exit {public_code})."}, public_code

    # 5. Print whatever is open in the ledger (new and earlier failed work).
    print_code = EXIT_OK
    if not args.no_print:
        printing = _print_open_work(ledger, print_script, state_dir, printer, dry_run=simulate)
        _save_ledger(state_dir, ledger)
        result["printing"] = printing
        print_code = EXIT_OK if printing["failed"] == 0 else EXIT_PARTIAL

    # 6. Book everything in the outbox (new and earlier failed imports).
    bookkeeping_code = EXIT_OK
    if bookkeeping_enabled:
        summary, bookkeeping_code = _bookkeeping_import(bookkeeping_script, state_dir, config=bookkeeping_config, db=bookkeeping_db)
        result["bookkeeping"] = summary
    result["ledger"] = _ledger_counts(ledger)
    if bookkeeping_code != EXIT_OK:
        return {**result, "ok": False, "stage": "bookkeeping", "error_code": "bookkeeping-failed", "message": "Buchhaltungsimport fehlgeschlagen; Ereignisse bleiben im Postausgang."}, bookkeeping_code
    if print_code != EXIT_OK:
        return {**result, "ok": False, "stage": "print", "error_code": "print-failed", "message": f"{result['printing']['failed']} Druckauftrag/-aufträge mit Fehlern"}, print_code
    created = _count(export.get("created"))
    message = "Simulation fertig" if simulate else "Fertig"
    if args.no_print:
        message = "Briefmarken fertig; Druck übersprungen"
    elif not created:
        message += "; keine neuen Rechnungen"
    return {**result, "ok": True, "stage": "done", "message": message}, EXIT_OK


def _emit(payload: dict[str, Any], json_mode: bool) -> None:
    if json_mode:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return
    if payload.get("error_code"):
        print(f"FEHLERCODE: {payload['error_code']}")
    if payload.get("created") is not None:
        print(
            f"Export: {payload.get('created', 0)} erstellt, {payload.get('existing', 0)} vorhanden, "
            f"{payload.get('skipped', 0)} übersprungen, {payload.get('errors', 0)} Fehler"
        )
    stamps = payload.get("stamps") or {}
    if stamps.get("jobs") is not None:
        print(f"{stamps.get('jobs', 0)} Briefmarkenauftrag/Aufträge, {stamps.get('purchased_eur', '0.00')} EUR neu gekauft")
    printing = payload.get("printing") or {}
    if printing:
        invoices = printing.get("invoices") or {}
        stamp_sheets = printing.get("stamps") or {}
        print(
            f"Druck{' (Simulation)' if printing.get('dry_run') else ''}: {invoices.get('printed', 0)} Rechnung(en), "
            f"{stamp_sheets.get('printed', 0)} Markenbogen, "
            f"{invoices.get('skipped', 0) + stamp_sheets.get('skipped', 0)} übersprungen, "
            f"{printing.get('failed', 0)} Fehler"
        )
    bookkeeping = payload.get("bookkeeping") or {}
    if bookkeeping:
        print(f"Buchhaltung: {bookkeeping.get('imported', 0)} neu, {bookkeeping.get('duplicates', 0)} bereits vorhanden, {bookkeeping.get('error_count', 0)} Fehler")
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
            "simulate": bool(args.simulate),
            "error_code": "unexpected-error",
            "message": f"Unerwarteter interner Fehler (Exit {EXIT_INTERNAL}).",
        }
        if args.debug_json:
            payload["debug_error"] = f"{type(exc).__name__}: {exc}"
        code = EXIT_INTERNAL
    public_payload = payload if args.debug_json else _public_payload(payload)
    _emit(public_payload, args.json or args.summary_json or args.debug_json)
    return code


if __name__ == "__main__":
    sys.exit(main())
