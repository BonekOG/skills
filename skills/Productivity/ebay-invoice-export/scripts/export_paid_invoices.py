#!/usr/bin/env python3
"""Export paid, not-yet-shipped eBay orders as invoice PDFs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from ebay_invoice_export import auth
from ebay_invoice_export.config import (
    bootstrap_files,
    load_config,
    resolve_config_path,
    validate_config,
)
from ebay_invoice_export.errors import ConfigError
from ebay_invoice_export.invoices import export

EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_PARTIAL = 3
EXIT_INTERNAL = 6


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
    parser.add_argument("--json", action="store_true", help="emit one JSON object")
    return parser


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


def _log(json_mode: bool):
    return lambda message: print(message, file=sys.stderr) if json_mode else print(message)


def _probe(data_dir: Path) -> None:
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        probe = data_dir / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise ConfigError(f"Zustandsverzeichnis nicht beschreibbar: {exc}") from exc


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
                echo=_log(args.json),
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
            echo=_log(args.json),
        )

    lookback = args.lookback_days or config.ebay.lookback_days
    if lookback < 1:
        raise ConfigError("--lookback-days muss mindestens 1 sein")

    result = export(
        config,
        lookback_days=lookback,
        dry_run=args.dry_run,
        log=_log(args.json),
    )
    return result, EXIT_OK if result["ok"] else EXIT_PARTIAL


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        payload, code = run(args)
    except Exception as exc:  # noqa: BLE001 - mapped to stable exit codes
        name = type(exc).__name__
        if name in {"ConfigError", "ValidationError", "AuthenticationError", "ValueError"}:
            payload, code = {"ok": False, "error": str(exc)}, EXIT_CONFIG
        else:
            payload, code = {"ok": False, "error": f"{name}: {exc}"}, EXIT_INTERNAL
    _emit(payload, args.json)
    return code


if __name__ == "__main__":
    sys.exit(main())
