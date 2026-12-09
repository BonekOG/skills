#!/usr/bin/env python3
"""Export paid, not-yet-shipped eBay orders as invoice PDFs."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ebay_invoice_export import auth
from ebay_invoice_export.booking_events import append_jsonl, stamp_events
from ebay_invoice_export.config import (
    bootstrap_files,
    load_config,
    resolve_config_path,
    validate_config,
)
from ebay_invoice_export.errors import (
    ConfigError,
    ProviderHttpError,
    TransientProviderError,
)
from ebay_invoice_export.invoices import export
from ebay_invoice_export.stamps import run as run_stamps

EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_PARTIAL = 3
EXIT_UNKNOWN = 4
EXIT_INTERNAL = 6


def _default_internetmarke_script() -> str:
    skill = os.environ.get("INTERNETMARKE_SKILL")
    if skill:
        return str(Path(skill).expanduser() / "scripts" / "internetmarke.py")
    root = Path(os.environ.get("CODEX_HOME", "~/.codex")).expanduser()
    return str(root / "skills" / "internetmarke" / "scripts" / "internetmarke.py")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Invoice paid eBay orders that are not shipped yet."
    )
    parser.add_argument("--config", default=None, help="alternate configuration path")
    parser.add_argument("--data-dir", default=None, help="alternate state directory")
    parser.add_argument("--output-root", default=None, help="parent directory for the new run directory")
    parser.add_argument("--lookback-days", type=int, default=None, help="creation-date window")
    parser.add_argument("--dry-run", action="store_true", help="report eligible orders without writing")
    parser.add_argument("--init-config", action="store_true", help="create config.toml and .env")
    parser.add_argument("--check-config", action="store_true", help="validate setup and authorization")
    parser.add_argument("--login", action="store_true", help="authorize the seller account once")
    parser.add_argument("--code", default="", help="authorization code or full redirect URL")
    parser.add_argument("--login-port", type=int, default=auth.DEFAULT_PORT)
    parser.add_argument("--login-http", action="store_true", help="listen on http instead of https")
    parser.add_argument("--no-authorize", action="store_true", help="never start the login automatically")
    parser.add_argument(
        "--buy-stamps",
        action="store_true",
        help="buy Internetmarke stamps for the exported invoices",
    )
    parser.add_argument(
        "--internetmarke-script",
        default=_default_internetmarke_script(),
        help="path to internetmarke.py",
    )
    parser.add_argument(
        "--stamp-work-dir",
        default="",
        help="directory for generated stamp jobs; defaults to a temp directory",
    )
    parser.add_argument(
        "--stamp-directory",
        action="append",
        default=[],
        help=(
            "earlier invoice directory whose stamps are still missing; repeat "
            "for several. Without it only this run's new directory is stamped."
        ),
    )
    parser.add_argument(
        "--mock-stamps",
        action="store_true",
        help="rehearse stamp purchases without buying at DHL",
    )
    parser.add_argument(
        "--summary-json",
        action="store_true",
        help="emit a privacy-safe aggregate JSON object",
    )
    parser.add_argument(
        "--booking-events",
        default="",
        help="private JSONL handoff for the bookkeeper importer",
    )
    parser.add_argument(
        "--book-mock",
        action="store_true",
        help=(
            "write booking events for a mock rehearsal too (only into a "
            "sandbox journal)"
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit aggregate JSON (alias for --summary-json)",
    )
    parser.add_argument(
        "--debug-json",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    return parser


def _count(value: Any) -> int:
    return len(value) if isinstance(value, (dict, list)) else 0


def _paths(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if isinstance(item, str)]


def _summary_payload(payload: dict[str, Any], exit_code: int) -> dict[str, Any]:
    stamp_payload = payload.get("stamps")
    stamps: dict[str, Any] | None = None
    if isinstance(stamp_payload, dict):
        stamps = {
            "ok": bool(stamp_payload.get("ok")),
            "job_count": _count(stamp_payload.get("jobs")),
            "purchased_eur": str(stamp_payload.get("purchased_eur") or "0.00"),
            "stamp_dirs": _paths(stamp_payload.get("stamp_dirs")),
            "warning_count": _count(stamp_payload.get("warnings")),
            "skipped_count": _count(stamp_payload.get("skipped")),
        }
    output_dir = payload.get("output_dir")
    return {
        "ok": bool(payload.get("ok")),
        "exit_code": exit_code,
        "dry_run": bool(payload.get("dry_run", False)),
        "created_count": _count(payload.get("created")),
        "existing_count": _count(payload.get("existing")),
        "skipped_count": _count(payload.get("skipped")),
        "error_count": _count(payload.get("errors")),
        "output_dir": str(output_dir) if output_dir else None,
        "dirs": _paths(payload.get("dirs")),
        "stamps": stamps,
        **(
            {"error_code": str(payload["error_code"])}
            if payload.get("error_code")
            else {}
        ),
    }


def _emit_summary(payload: dict[str, Any], exit_code: int, json_mode: bool) -> None:
    summary = _summary_payload(payload, exit_code)
    if json_mode:
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
        return
    print(f"ok: {str(summary['ok']).lower()}")
    print(f"exit_code: {summary['exit_code']}")
    print(f"dry_run: {str(summary['dry_run']).lower()}")
    print(
        f"invoices: created={summary['created_count']}, "
        f"existing={summary['existing_count']}, "
        f"skipped={summary['skipped_count']}, "
        f"errors={summary['error_count']}"
    )
    if summary["output_dir"]:
        print(f"output_dir: {summary['output_dir']}")
    for directory in summary["dirs"]:
        print(f"dir: {directory}")
    stamps = summary["stamps"]
    if stamps is not None:
        print(
            f"stamps: jobs={stamps['job_count']}, "
            f"purchased_eur={stamps['purchased_eur']}, "
            f"warnings={stamps['warning_count']}, "
            f"skipped={stamps['skipped_count']}"
        )
        for directory in stamps["stamp_dirs"]:
            print(f"stamp_dir: {directory}")


def _emit(payload: dict[str, Any], json_mode: bool) -> None:
    if json_mode:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return
    if payload.get("check") == "init-config":
        for name, path in sorted(payload.get("created", {}).items()):
            print(f"created {name}: {path}")
        print(payload.get("message", ""))
        return
    if payload.get("check") == "config":
        print(f"config: {payload.get('config_path')}")
        print(f"authorization: {payload.get('authorization', {}).get('state')}")
        for issue in payload.get("issues", []):
            print(f"- {issue}")
        return
    created = payload.get("created", [])
    print(
        f"{len(created)} invoice(s) created, "
        f"{len(payload.get('existing', []))} already invoiced, "
        f"{len(payload.get('skipped', []))} skipped, "
        f"{len(payload.get('errors', []))} error(s)"
    )
    if payload.get("output_dir"):
        print(f"Output: {payload['output_dir']}")
    for item in created:
        print(f"  {item['invoice_number']}  {item['order_id']}  {item.get('buyer', '')}")
    for item in payload.get("errors", []):
        print(f"ERROR {item.get('order_id', '')}: {item.get('message', '')}")
    stamps = payload.get("stamps")
    if isinstance(stamps, dict):
        jobs = stamps.get("jobs") or []
        print(
            f"stamps: {len(jobs)} job(s), "
            f"{stamps.get('purchased_eur', '0.00')} EUR newly bought"
        )
        for warning in stamps.get("warnings", []):
            print(f"STAMP WARNING {warning.get('directory', '')}: {warning.get('reason', '')}")
        for item in stamps.get("skipped", []):
            print(f"STAMP SKIPPED {item.get('reference', '')}: {item.get('reason', '')}")


def _log(json_mode: bool):
    if json_mode:
        return lambda message: print(message, file=sys.stderr)
    return lambda message: None


def _probe(data_dir: Path) -> None:
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        probe = data_dir / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise ConfigError(f"Zustandsverzeichnis nicht beschreibbar: {exc}") from exc


def _stamp_directories(result: dict[str, Any], retry: list[str]) -> list[Path]:
    """Directories to stamp: this run's new invoices plus explicit retries.

    The old fallback stamped every directory of the current UTC day when no
    invoice was new. That relied solely on the Internetmarke job hash to avoid
    a second purchase; the caller now names retry directories explicitly.
    """
    directories: list[Path] = []
    created = result.get("created") or []
    output_dir = str(result.get("output_dir") or "").strip()
    if created and output_dir:
        directories.append(Path(output_dir))
    for item in retry:
        path = Path(item).expanduser()
        if path.is_dir() and path not in directories:
            directories.append(path)
    return directories


def _buy_stamps(config, result: dict[str, Any], args) -> tuple[dict[str, Any], int]:
    directories = _stamp_directories(result, list(args.stamp_directory or []))
    result["dirs"] = [str(path) for path in directories]
    if not directories:
        return {
            "ok": True,
            "jobs": [],
            "skipped": [],
            "warnings": [],
            "stamp_dirs": [],
            "message": "Keine neuen Rechnungen ohne Briefmarke",
        }, EXIT_OK
    work_dir = (
        Path(args.stamp_work_dir).expanduser()
        if args.stamp_work_dir
        else Path(tempfile.mkdtemp(prefix="ebay-stamps-"))
    )
    return run_stamps(
        SimpleNamespace(
            directory=[str(path) for path in directories],
            work_dir=str(work_dir),
            internetmarke=args.internetmarke_script,
            stamp_dirs_file="",
            mock=bool(args.mock_stamps),
            dry_run=False,
            json=True,
        )
    )


def _append_stamp_bookings(path: str, stamp_result: dict[str, Any]) -> str | None:
    if not path or not stamp_result:
        return None
    events = []
    for job in stamp_result.get("jobs") or []:
        if isinstance(job, dict):
            events.extend(stamp_events(job))
    if not events:
        return None
    target = Path(path).expanduser().resolve()
    append_jsonl(target, events)
    return str(target)


def run(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    if args.init_config:
        created = bootstrap_files(args.config)
        config_path = resolve_config_path(args.config)
        return (
            {
                "ok": True,
                "check": "init-config",
                "config_path": str(config_path),
                "env_path": str(config_path.parent / ".env"),
                "created": created,
                "message": (
                    "Fill the shop fields and the eBay credentials, then run "
                    "--login and --check-config."
                ),
            },
            EXIT_OK,
        )

    config = load_config(
        args.config,
        Path(args.data_dir).expanduser() if args.data_dir else None,
        Path(args.output_root).expanduser() if args.output_root else None,
    )

    if args.login or args.code:
        if args.code:
            token = auth.exchange_code(config, auth.extract_code(args.code))
            payload = {
                "ok": True,
                "authorized": True,
                "token_store": str(auth.token_store_path(config)),
                "refresh_token": f"{token[:4]}\u2026{token[-4:]}",
            }
        else:
            payload = auth.run_authorization(
                config,
                port=args.login_port,
                tls=not args.login_http,
                echo=_log(bool(args.debug_json)),
            )
        return payload, EXIT_OK

    issues = validate_config(config)
    authorization = auth.status(config) if not issues else {"state": "missing_credentials"}

    if args.check_config:
        if not issues:
            _probe(config.data_dir)
        authorized = authorization.get("state") in {"ok", "unverified"}
        return (
            {
                "ok": not issues and authorized,
                "check": "config",
                "config_path": str(config.config_path),
                "data_dir": str(config.data_dir),
                "output_root": str(config.output_root),
                "authorization": authorization,
                "issues": issues,
            },
            EXIT_OK if not issues and authorized else EXIT_CONFIG,
        )

    if issues:
        raise ConfigError("Konfiguration ist unvollst\u00e4ndig: " + "; ".join(issues))

    if authorization.get("state") != "ok":
        if args.no_authorize or not sys.stdin.isatty():
            raise ConfigError(
                "eBay-Autorisierung fehlt oder ist abgelaufen; einmalig --login ausf\u00fchren"
            )
        auth.run_authorization(
            config,
            port=args.login_port,
            tls=not args.login_http,
            echo=_log(bool(args.debug_json)),
        )

    lookback = args.lookback_days or config.ebay.lookback_days
    if lookback < 1:
        raise ConfigError("--lookback-days muss mindestens 1 sein")

    result = export(
        config,
        lookback_days=lookback,
        dry_run=args.dry_run,
        booking_events_path=(
            Path(args.booking_events).expanduser()
            if args.booking_events
            and not args.dry_run
            and (not args.mock_stamps or args.book_mock)
            else None
        ),
        log=_log(bool(args.debug_json)),
    )
    partial = not result["ok"]
    if partial and not (result.get("created") or args.stamp_directory):
        return result, EXIT_PARTIAL
    # A single bad order must not keep the stamps of the good ones back.
    if args.buy_stamps and not args.dry_run:
        stamp_result, stamp_code = _buy_stamps(config, result, args)
        result["stamps"] = stamp_result
        if args.booking_events and (not args.mock_stamps or args.book_mock):
            try:
                booked = _append_stamp_bookings(args.booking_events, stamp_result)
                if booked:
                    result["booking_events"] = booked
            except OSError:
                result["booking_events_error"] = True
                result["ok"] = False
                return result, EXIT_PARTIAL
        if stamp_code != EXIT_OK:
            result["ok"] = False
            return result, stamp_code
    if partial:
        result["ok"] = False
        return result, EXIT_PARTIAL
    return result, EXIT_OK


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        payload, code = run(args)
    except Exception as exc:  # noqa: BLE001 - mapped to stable exit codes
        name = type(exc).__name__
        if name in {"ConfigError", "ValidationError", "AuthenticationError", "ValueError"}:
            payload, code = {"ok": False, "error": str(exc)}, EXIT_CONFIG
            if name == "AuthenticationError":
                payload["error_code"] = "ebay_authentication"
        elif isinstance(exc, ProviderHttpError):
            # Keep exit 6 for compatibility, but name the eBay error so a
            # failed run is diagnosable without a debugger (2026-12-07).
            payload, code = {
                "ok": False,
                "error": f"{name}: {exc}",
                "error_code": exc.error_code,
            }, EXIT_INTERNAL
        elif isinstance(exc, TransientProviderError):
            payload, code = {
                "ok": False,
                "error": f"{name}: {exc}",
                "error_code": "ebay_network",
            }, EXIT_INTERNAL
        else:
            payload, code = {"ok": False, "error": f"{name}: {exc}"}, EXIT_INTERNAL
    if args.debug_json:
        _emit(payload, True)
    else:
        _emit_summary(payload, code, args.json or args.summary_json)
    return code


if __name__ == "__main__":
    sys.exit(main())
