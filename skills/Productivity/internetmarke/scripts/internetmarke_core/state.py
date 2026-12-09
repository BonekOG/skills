"""Local sheet index, job state, and pending-purchase journal."""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .errors import ConfigError, PendingPurchaseError, ValidationError

STATE_VERSION = 2


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def empty_state() -> dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "sheets": [],
        "jobs": {},
        "pending": None,
        "catalog": None,
    }


class FileLock:
    """Best-effort exclusive lock; the skill is normally a single local process."""

    def __init__(self, path: Path, timeout: float = 8.0):
        self.path = path
        self.timeout = timeout
        self._handle: Any = None

    def __enter__(self) -> "FileLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = self.path.open("a+", encoding="utf-8")
        try:
            import fcntl
        except ImportError:
            return self
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    self._handle.close()
                    raise ConfigError("Eine andere Internetmarke-Ausführung hält die Sperre")
                time.sleep(0.1)

    def __exit__(self, *exc_info: Any) -> None:
        if self._handle is None:
            return
        try:
            import fcntl
        except ImportError:
            self._handle.close()
            return
        try:
            fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
        finally:
            self._handle.close()


class StateStore:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.path = data_dir / "state.json"

    def load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return empty_state()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"Zustandsdatei kann nicht gelesen werden: {exc}") from exc
        if not isinstance(data, dict):
            raise ConfigError("Zustandsdatei hat ein unerwartetes Format")
        state = empty_state()
        state.update(data)
        if not isinstance(state.get("sheets"), list):
            state["sheets"] = []
        if not isinstance(state.get("jobs"), dict):
            state["jobs"] = {}
        if state.get("pending") is not None and not isinstance(state["pending"], dict):
            state["pending"] = None
        if state.get("catalog") is not None and not isinstance(state["catalog"], dict):
            state["catalog"] = None
        state["version"] = STATE_VERSION
        return state

    def save(self, state: dict[str, Any]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        state["version"] = STATE_VERSION
        target = self.path
        temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        try:
            temporary.write_text(
                json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            os.chmod(temporary, 0o600)
            os.replace(temporary, target)
        except OSError as exc:
            raise ConfigError(f"Zustandsdatei kann nicht geschrieben werden: {exc}") from exc
        finally:
            if temporary.exists():
                temporary.unlink(missing_ok=True)

    def lock(self) -> FileLock:
        return FileLock(self.data_dir / ".lock")


def output_pdf_path(output_dir: Path, sheet_id: str) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M%S")
    return output_dir / f"internetmarke-{stamp}-{sheet_id}.pdf"


def ensure_no_pending(state: dict[str, Any]) -> None:
    pending = state.get("pending")
    if not pending:
        return
    raise PendingPurchaseError(
        f"Ein früherer Kauf ist ungeklärt ({pending.get('state')}, "
        f"{pending.get('shop_order_id', 'ohne shopOrderId')}). "
        "Erst 'pending' prüfen und 'recover' oder 'clear-pending --confirm' ausführen."
    )


def record_catalog(
    state: dict[str, Any],
    *,
    page_format_id: int,
    columns: int,
    rows: int,
    unit_price_cents: int,
) -> None:
    state["catalog"] = {
        "page_format_id": page_format_id,
        "columns": columns,
        "rows": rows,
        "unit_price_cents": unit_price_cents,
        "fetched_at": utc_now(),
    }


def iter_chunks(entries: list[dict[str, Any]], size: int) -> Iterator[list[dict[str, Any]]]:
    if size < 1:
        raise ValidationError("Die Bogenkapazität muss mindestens 1 sein")
    for index in range(0, len(entries), size):
        yield entries[index : index + size]


def start_job(
    state: dict[str, Any],
    *,
    job_id: str,
    count: int,
    expected_sheets: int,
) -> dict[str, Any]:
    job = {
        "id": job_id,
        "created_at": utc_now(),
        "count": count,
        "expected_sheets": expected_sheets,
        "sheet_ids": [],
        "total_cents": 0,
        "status": "partial",
    }
    state.setdefault("jobs", {})[job_id] = job
    return job


def update_job_with_sheet(
    state: dict[str, Any],
    *,
    job_id: str,
    sheet_id: str,
    total_cents: int,
) -> dict[str, Any]:
    jobs = state.setdefault("jobs", {})
    job = jobs.get(job_id)
    if not isinstance(job, dict):
        job = start_job(
            state,
            job_id=job_id,
            count=0,
            expected_sheets=1,
        )
    sheet_ids = job.get("sheet_ids")
    if not isinstance(sheet_ids, list):
        sheet_ids = []
    if sheet_id not in sheet_ids:
        sheet_ids.append(sheet_id)
    job["sheet_ids"] = sheet_ids
    job["total_cents"] = int(job.get("total_cents", 0)) + total_cents
    job["total_eur"] = f"{job['total_cents'] / 100:.2f}"
    expected = max(1, int(job.get("expected_sheets", 1)))
    job["status"] = "complete" if len(sheet_ids) >= expected else "partial"
    return job


def job_sheets(state: dict[str, Any], job_id: str) -> list[dict[str, Any]]:
    job = state.get("jobs", {}).get(job_id)
    if not isinstance(job, dict):
        return []
    by_id = {str(sheet.get("id")): sheet for sheet in state.get("sheets", [])}
    return [by_id[item] for item in job.get("sheet_ids", []) if item in by_id]
