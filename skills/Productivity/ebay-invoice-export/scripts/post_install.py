#!/usr/bin/env python3
"""Create the setup files after installation and check the seller token."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_DIR / "scripts"))

from ebay_invoice_export import auth  # noqa: E402
from ebay_invoice_export.config import bootstrap_files, load_config  # noqa: E402
from ebay_invoice_export.errors import ConfigError  # noqa: E402

EXIT_OK = 0
EXIT_NEEDS_AUTHORIZATION = 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Set up and check the eBay login.")
    parser.add_argument("--config", default=None)
    parser.add_argument("--non-interactive", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    def emit(payload: dict) -> int:
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        else:
            print(payload.get("message", ""))
        return EXIT_OK if payload.get("ok") else EXIT_NEEDS_AUTHORIZATION

    created = bootstrap_files(args.config)
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        return emit({"ok": True, "skipped": True, "created": created, "message": str(exc)})

    if not config.secrets.ebay_ready():
        return emit(
            {
                "ok": True,
                "skipped": True,
                "created": created,
                "message": (
                    "eBay credentials missing; fill EBAY_CLIENT_ID and "
                    f"EBAY_CLIENT_SECRET in {config.root / '.env'}, then run --login"
                ),
            }
        )

    state = auth.status(config)
    if state.get("state") in {"ok", "unverified"}:
        return emit(
            {
                "ok": True,
                "authorized": state.get("state") == "ok",
                "authorization": state,
                "created": created,
                "message": "eBay login is present and accepted",
            }
        )
    if args.non_interactive:
        return emit(
            {
                "ok": False,
                "authorized": False,
                "authorization": state,
                "created": created,
                "message": "eBay login missing; run the exporter with --login",
            }
        )

    try:
        result = auth.run_authorization(config, echo=print)
    except Exception as exc:  # noqa: BLE001 - reported instead of crashing the installer
        return emit({"ok": False, "authorized": False, "message": f"login failed: {exc}"})
    return emit(
        {
            "ok": True,
            "authorized": True,
            "token_store": result.get("token_store"),
            "created": created,
            "message": "eBay login stored",
        }
    )


if __name__ == "__main__":
    sys.exit(main())
