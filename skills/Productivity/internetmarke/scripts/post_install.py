#!/usr/bin/env python3
"""Create the configuration files during installation without buying postage."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_DIR / "scripts"))

from internetmarke_core.config import bootstrap_files, load_config, validate_config  # noqa: E402
from internetmarke_core.errors import ConfigError  # noqa: E402

ISSUE_CODES = {
    "Internetmarke-Zugangsdaten fehlen": "credentials_missing",
    "Live-Postkauf ist nicht freigegeben": "live_purchase_ack_missing",
    "storage.data_dir ist nicht beschreibbar": "data_dir_not_writable",
    "storage.output_dir ist nicht beschreibbar": "output_dir_not_writable",
}


def _issue_codes(issues: list[str]) -> list[str]:
    return [
        next(
            (
                code
                for prefix, code in ISSUE_CODES.items()
                if issue.startswith(prefix)
            ),
            "configuration_invalid",
        )
        for issue in issues
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Set up the Internetmarke Großbrief skill.")
    parser.add_argument("--config", default=None)
    parser.add_argument("--non-interactive", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--summary-json", action="store_true")
    args = parser.parse_args(argv)
    try:
        bootstrap_files(args.config)
        config = load_config(args.config)
    except ConfigError:
        payload = {
            "ok": True,
            "command": "setup",
            "ready": False,
            "skipped": True,
            "issues": ["configuration_invalid"],
        }
    else:
        issues = _issue_codes(
            validate_config(config, require_purchase_ack=False)
        )
        payload = {
            "ok": True,
            "command": "setup",
            "ready": not issues,
            "issues": issues,
        }
    if args.json or args.summary_json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print("Konfiguration: bereit" if payload["ready"] else "Konfiguration: prüfen")
        for issue in payload["issues"]:
            print(f"- {issue}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
