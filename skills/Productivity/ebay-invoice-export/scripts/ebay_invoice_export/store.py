"""Local invoice state: the next number and which orders were invoiced."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .errors import ConfigError

STATE_NAME = "state.json"


def state_path(data_dir: Path) -> Path:
    return Path(data_dir) / STATE_NAME


def load(data_dir: Path, start_number: int) -> dict[str, Any]:
    path = state_path(data_dir)
    if not path.is_file():
        return {"next_number": int(start_number), "orders": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Zustandsdatei ist unlesbar: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"Zustandsdatei ist ung\u00fcltig: {path}")
    data.setdefault("next_number", int(start_number))
    orders = data.get("orders")
    data["orders"] = orders if isinstance(orders, dict) else {}
    return data


def save(data_dir: Path, state: dict[str, Any]) -> Path:
    path = state_path(data_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(temp, path)
    except OSError as exc:
        raise ConfigError(f"Zustandsdatei nicht schreibbar: {path}: {exc}") from exc
    return path


def known(state: dict[str, Any], order_id: str) -> dict[str, str] | None:
    entry = state.get("orders", {}).get(order_id)
    return entry if isinstance(entry, dict) else None


def remember(state: dict[str, Any], order_id: str, number: str, file_name: str) -> None:
    state["orders"][order_id] = {"number": number, "file": file_name}
