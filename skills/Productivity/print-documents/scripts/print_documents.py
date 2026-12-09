#!/usr/bin/env python3
"""Print matching files from one local directory through a configured printer."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_PARTIAL = 3
STATE_NAME = ".print-state.json"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Print documents from a directory with a local printer command."
    )
    parser.add_argument("--directory", required=True, help="directory to print from")
    parser.add_argument("--printer", default="", help="CUPS or system printer name")
    parser.add_argument(
        "--command",
        default="",
        help="shell-free command template with {file} and optional {printer}",
    )
    parser.add_argument(
        "--extensions",
        default="pdf",
        help="comma-separated extensions to print (default: pdf)",
    )
    parser.add_argument("--recursive", action="store_true", help="include subdirectories")
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        help="print only this file (relative to --directory); repeat for several",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=120,
        help="seconds to wait for each print command (default: 120)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.5,
        help="seconds between print commands (default: 0.5)",
    )
    parser.add_argument("--state-file", help="print-state path; defaults inside the directory")
    parser.add_argument("--no-state", action="store_true", help="do not persist print status")
    parser.add_argument("--reprint", action="store_true", help="print successful files again")
    parser.add_argument(
        "--reprint-unknown",
        action="store_true",
        help="retry jobs whose previous outcome is unknown or interrupted",
    )
    parser.add_argument("--dry-run", action="store_true", help="show the plan without printing")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true", help="emit aggregate JSON")
    output.add_argument(
        "--summary-json",
        action="store_true",
        help="emit aggregate JSON without document names or hashes",
    )
    # Hidden for manual diagnostics only: this mode includes document identifiers.
    output.add_argument(
        "--debug-json",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    return parser


def _extensions(value: str) -> set[str]:
    result: set[str] = set()
    for part in value.split(","):
        normalized = part.strip().lower().lstrip(".")
        if not normalized or not normalized.replace("-", "").isalnum():
            raise ValueError(f"Invalid extension: {part!r}")
        result.add("." + normalized)
    if not result:
        raise ValueError("--extensions must contain at least one extension")
    return result


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"schemaVersion": 1, "jobs": {}}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read print state {path}: {exc}") from exc
    if not isinstance(state, dict) or state.get("schemaVersion") != 1:
        raise ValueError(f"Unsupported print state in {path}")
    jobs = state.get("jobs")
    if not isinstance(jobs, dict):
        raise ValueError(f"Invalid jobs map in {path}")
    return state


def _save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _collect(directory: Path, extensions: set[str], recursive: bool) -> list[Path]:
    paths = directory.rglob("*") if recursive else directory.glob("*")
    files: list[Path] = []
    for path in paths:
        if path.name.startswith(".") or path.is_symlink() or not path.is_file():
            continue
        if path.suffix.lower() in extensions:
            files.append(path)
    return sorted(files, key=lambda path: path.relative_to(directory).as_posix().casefold())


def _template(args: argparse.Namespace) -> str:
    if args.command:
        template = args.command
    else:
        lp = shutil.which("lp")
        if lp is None:
            raise ValueError("No lp command found; pass --command for this system")
        template = "lp -d {printer} {file}" if args.printer else "lp {file}"
    if "{file}" not in template:
        raise ValueError("--command must contain the {file} placeholder")
    if args.printer and "{printer}" not in template:
        raise ValueError("--printer was provided, but --command does not contain {printer}")
    if "{printer}" in template and not args.printer:
        raise ValueError("--command uses {printer}, but --printer is empty")
    try:
        parts = shlex.split(template, posix=os.name != "nt")
    except ValueError as exc:
        raise ValueError(f"Invalid --command template: {exc}") from exc
    if not parts:
        raise ValueError("Print command template is empty")
    return template


def _command(template: str, printer: str, path: Path) -> list[str]:
    parts = shlex.split(template, posix=os.name != "nt")
    if not parts:
        raise ValueError("Print command template is empty")
    return [
        part.replace("{printer}", printer).replace("{file}", str(path))
        for part in parts
    ]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _summary_payload(args: argparse.Namespace, payload: dict[str, Any]) -> dict[str, Any]:
    directory = payload.get("directory")
    if not directory:
        directory = str(Path(args.directory).expanduser().resolve())
    summary: dict[str, Any] = {
        "ok": bool(payload.get("ok")),
        "dry_run": bool(payload.get("dry_run", args.dry_run)),
        "directory": str(directory),
        "printer": str(payload.get("printer") or args.printer.strip() or "default"),
        "count": int(payload.get("count") or 0),
        "printed": int(payload.get("printed") or 0),
        "already_printed": int(payload.get("already_printed") or 0),
        "failed": int(payload.get("failed") or 0),
    }
    error_code = str(payload.get("error_code") or "").strip()
    if error_code:
        summary["error_code"] = error_code
    return summary


def _emit(payload: dict[str, Any], json_mode: bool) -> None:
    if json_mode:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return
    print(
        "Print directory: "
        f"{payload.get('count', 0)} selected, "
        f"{payload.get('printed', 0)} printed, "
        f"{payload.get('already_printed', 0)} already printed, "
        f"{payload.get('failed', 0)} failed"
    )
    if payload.get("directory"):
        print(f"Directory: {payload['directory']}")
    if payload.get("error_code"):
        print(f"Error code: {payload['error_code']}")


def _run(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    directory = Path(args.directory).expanduser().resolve()
    if not directory.is_dir():
        raise ValueError(f"Directory does not exist: {directory}")
    extensions = _extensions(args.extensions)
    if args.timeout < 1:
        raise ValueError("--timeout must be at least 1 second")
    if args.delay < 0:
        raise ValueError("--delay must not be negative")
    template = _template(args)
    state_path = (
        Path(args.state_file).expanduser().resolve()
        if args.state_file
        else directory / STATE_NAME
    )
    state = {"schemaVersion": 1, "jobs": {}} if args.no_state else _load_state(state_path)
    jobs = state["jobs"]
    documents = _collect(directory, extensions, args.recursive)
    if args.only:
        wanted = {Path(item).as_posix() for item in args.only}
        documents = [
            document
            for document in documents
            if document.relative_to(directory).as_posix() in wanted
        ]

    results: list[dict[str, Any]] = []
    printed = 0
    already_printed = 0
    failed = 0

    for index, document in enumerate(documents):
        relative = document.relative_to(directory).as_posix()
        digest = _sha256(document)
        previous = jobs.get(relative) if isinstance(jobs.get(relative), dict) else {}
        previous_status = str(previous.get("status") or "")
        same_document = previous.get("sha256") == digest
        result: dict[str, Any] = {
            "file": relative,
            "sha256": digest,
            "status": "PLANNED" if args.dry_run else "PENDING",
            "error": "",
        }

        if same_document and previous_status == "SUCCESS" and not args.reprint:
            result["status"] = "ALREADY_PRINTED"
            already_printed += 1
            results.append(result)
            continue
        if (
            same_document
            and previous_status in {"STARTED", "UNKNOWN"}
            and not args.reprint_unknown
        ):
            result["status"] = "UNKNOWN_SKIPPED"
            result["error"] = (
                "Previous print outcome is unknown or interrupted; inspect the printer "
                "queue before using --reprint-unknown"
            )
            failed += 1
            results.append(result)
            continue

        if args.dry_run:
            results.append(result)
            continue

        if not args.no_state:
            jobs[relative] = {
                "sha256": digest,
                "status": "STARTED",
                "started_at": _now(),
            }
            _save_state(state_path, state)

        try:
            completed = subprocess.run(
                _command(template, args.printer, document),
                capture_output=True,
                text=True,
                timeout=args.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            result["status"] = "UNKNOWN"
            result["error"] = f"Print command timed out after {args.timeout} seconds"
            failed += 1
            if not args.no_state:
                jobs[relative] = {
                    "sha256": digest,
                    "status": "UNKNOWN",
                    "updated_at": _now(),
                    "error": result["error"],
                }
                _save_state(state_path, state)
        except OSError as exc:
            result["status"] = "FAILED"
            result["error"] = str(exc)[:1000]
            failed += 1
            if not args.no_state:
                jobs[relative] = {
                    "sha256": digest,
                    "status": "FAILED",
                    "updated_at": _now(),
                    "error": result["error"],
                }
                _save_state(state_path, state)
        else:
            if completed.returncode == 0:
                result["status"] = "SUCCESS"
                printed += 1
                if not args.no_state:
                    jobs[relative] = {
                        "sha256": digest,
                        "status": "SUCCESS",
                        "printed_at": _now(),
                    }
                    _save_state(state_path, state)
            else:
                detail = (completed.stderr or completed.stdout or "").strip()
                result["status"] = "FAILED"
                result["error"] = (
                    f"Print command exited {completed.returncode}"
                    + (f": {detail[:800]}" if detail else "")
                )
                failed += 1
                if not args.no_state:
                    jobs[relative] = {
                        "sha256": digest,
                        "status": "FAILED",
                        "updated_at": _now(),
                        "error": result["error"],
                    }
                    _save_state(state_path, state)

        results.append(result)
        if args.delay and index < len(documents) - 1:
            time.sleep(args.delay)

    code = EXIT_OK if failed == 0 else EXIT_PARTIAL
    payload = {
        "ok": code == EXIT_OK,
        "error_code": "" if code == EXIT_OK else "print-partial",
        "dry_run": args.dry_run,
        "directory": str(directory),
        "printer": args.printer or "default",
        "command": template,
        "count": len(documents),
        "printed": printed,
        "already_printed": already_printed,
        "failed": failed,
        "results": results,
    }
    return payload, code


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        payload, code = _run(args)
    except ValueError as exc:
        payload = {
            "ok": False,
            "error_code": "invalid-configuration",
            "message": str(exc),
        }
        code = EXIT_CONFIG
    except Exception as exc:  # noqa: BLE001 - mapped to a stable exit code
        payload = {
            "ok": False,
            "error_code": "unexpected-error",
            "message": f"{type(exc).__name__}: {exc}",
        }
        code = EXIT_CONFIG
    if args.debug_json:
        _emit(payload, True)
    else:
        _emit(_summary_payload(args, payload), args.json or args.summary_json)
    return code


if __name__ == "__main__":
    sys.exit(main())
