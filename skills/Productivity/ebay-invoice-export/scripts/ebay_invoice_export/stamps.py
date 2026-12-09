#!/usr/bin/env python3
"""Buy Internetmarke stamps for exported eBay invoice directories."""

from __future__ import annotations

import argparse
import json
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import subprocess
import sys
from pathlib import Path
from typing import Any

EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_UNKNOWN = 4
EXIT_INTERNAL = 6
STAMP_JOB_NAME = "internetmarke-job.json"
UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build and buy Internetmarke jobs for exported eBay invoices."
    )
    parser.add_argument(
        "--directory",
        action="append",
        default=[],
        help="invoice directory to stamp; repeat for several directories",
    )
    parser.add_argument("--work-dir", required=True, help="directory for generated job files")
    parser.add_argument(
        "--internetmarke",
        required=True,
        help="path to internetmarke.py",
    )
    parser.add_argument(
        "--stamp-dirs-file",
        default="",
        help="write the stamp output directories to this file, one per line",
    )
    parser.add_argument("--mock", action="store_true", help="pass --mock to every purchase")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="prepare and plan the jobs without buying or writing PDFs",
    )
    output = parser.add_mutually_exclusive_group()
    output.add_argument(
        "--summary-json",
        action="store_true",
        help="emit a privacy-safe aggregate JSON object",
    )
    output.add_argument(
        "--json",
        action="store_true",
        help="emit the full diagnostic JSON object, including personal data",
    )
    return parser


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _country(value: Any) -> str:
    code = str(value or "").strip().upper()
    return "DEU" if code in {"DE", "DEU"} else code


def _address(raw: Any, label: str) -> tuple[dict[str, str] | None, str]:
    if not isinstance(raw, dict):
        return None, f"{label} fehlt"
    name = _text(raw.get("name"))
    street = _text(raw.get("street", raw.get("addressLine1", raw.get("address_line1"))))
    postal_code = _text(raw.get("postal_code", raw.get("postalCode")))
    city = _text(raw.get("city"))
    country = _country(raw.get("country"))
    if not name:
        return None, "Name fehlt"
    if len(name) > 50:
        return None, "Name ist länger als 50 Zeichen"
    if not street:
        return None, "Straße fehlt"
    if len(street) > 50:
        return None, "Straße ist länger als 50 Zeichen"
    if not city:
        return None, "Ort fehlt"
    if len(city) > 40:
        return None, "Ort ist länger als 40 Zeichen"
    if country != "DEU":
        return None, f"Land {country or 'fehlt'} ist kein nationaler Großbrief"
    if not (len(postal_code) == 5 and postal_code.isdigit()):
        return None, "Postleitzahl ist nicht fünfstellig"
    return (
        {
            "name": name,
            "street": street,
            "postal_code": postal_code,
            "city": city,
            "country": "DEU",
        },
        "",
    )


def _job_file(directory: Path) -> dict[str, Any]:
    path = directory / STAMP_JOB_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(f"{STAMP_JOB_NAME} fehlt") from exc
    except OSError as exc:
        raise ValueError(f"{STAMP_JOB_NAME} nicht lesbar: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"{STAMP_JOB_NAME} ist ungültig: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{STAMP_JOB_NAME} muss ein JSON-Objekt enthalten")
    return data


def _job_for_directory(directory: Path) -> tuple[dict[str, Any] | None, list[dict[str, str]], str]:
    data = _job_file(directory)
    sender, reason = _address(data.get("sender"), "Verkäufer")
    if sender is None:
        return None, [], f"Verkäuferanschrift: {reason}"
    addresses = data.get("recipients")
    if not isinstance(addresses, list) or not addresses:
        return None, [], "Job enthält keine Empfänger"
    recipients: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []
    for item in addresses:
        if not isinstance(item, dict):
            skipped.append({"directory": str(directory), "reason": "Empfängereintrag ist ungültig"})
            continue
        reference = _text(item.get("reference"))
        recipient, reason = _address(item, "Käufer")
        if recipient is None:
            skipped.append(
                {
                    "directory": str(directory),
                    "reference": reference,
                    "reason": reason,
                }
            )
            continue
        recipient["reference"] = reference or directory.name
        recipients.append(recipient)
    if not recipients:
        return None, skipped, "Keine inländische Empfängeranschrift verwendbar"
    job: dict[str, Any] = {"sender": sender, "recipients": recipients}
    if data.get("job_id"):
        job["job_id"] = str(data["job_id"])
    return job, skipped, ""


def _job_name(directory: Path, index: int) -> str:
    stem = UNSAFE.sub("_", directory.name).strip("_") or f"rechnungen-{index}"
    return f"{stem}.job.json"


def _run_internetmarke(
    script: Path, arguments: list[str]
) -> tuple[int, dict[str, Any], str]:
    completed = subprocess.run(
        [sys.executable, str(script), *arguments],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        payload = {"ok": False, "error": "Internetmarke lieferte kein JSON"}
    if not isinstance(payload, dict):
        payload = {"ok": False, "error": "Internetmarke lieferte kein JSON-Objekt"}
    return completed.returncode, payload, completed.stderr.strip()


def _cents(payload: dict[str, Any], cents_key: str = "total_cents", eur_key: str = "total_eur") -> int:
    """Read an amount from either the full or the privacy-safe schema.

    internetmarke.py >= 0.1.1 emits only ``total_eur`` in its public JSON;
    older copies emitted ``total_cents``. Accept both.
    """
    value = payload.get(cents_key)
    if isinstance(value, int) and not isinstance(value, bool):
        return max(value, 0)
    text = str(payload.get(eur_key) or "").strip().replace(",", ".")
    if not text:
        return 0
    try:
        return max(int((Decimal(text) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)), 0)
    except (InvalidOperation, ValueError):
        return 0


def _sheet_output_dir(sheet: Any) -> str:
    if not isinstance(sheet, dict):
        return ""
    if sheet.get("output_dir"):
        return str(sheet["output_dir"])
    pdf_path = str(sheet.get("pdf_path") or "").strip()
    return str(Path(pdf_path).parent) if pdf_path else ""


def _live_ready(check: dict[str, Any]) -> bool:
    if "live_purchase_ready" in check:
        return bool(check.get("live_purchase_ready"))
    # internetmarke.py >= 0.1.1: setup always requires the purchase ack, so
    # "ready" already means "live purchase allowed".
    issues = check.get("issues") or []
    return bool(check.get("ready")) and "live_purchase_ack_missing" not in issues


def _failure(payload: dict[str, Any], code: int) -> str:
    error = str(payload.get("error") or "").strip()
    issues = payload.get("issues")
    if not error and isinstance(issues, list):
        error = "; ".join(str(issue) for issue in issues if str(issue).strip())
    return error or f"Internetmarke exit {code}"


def _purchase(
    script: Path,
    job_path: Path,
    plan: dict[str, Any],
    *,
    mock: bool,
) -> tuple[int, dict[str, Any], str]:
    # The plan may use the cached sheet format; the live format can fit fewer
    # labels and need more sheets for the same recipients. The planned total in
    # euro is the real cap, so leave the sheet cap wide enough for 500 labels.
    max_sheets = 500
    total_eur = str(plan.get("total_eur") or "0.00")
    arguments = [
        "run",
        str(job_path),
        "--json",
        "--max-sheets",
        str(max_sheets),
        "--max-purchase-eur",
        total_eur,
    ]
    if mock:
        arguments.append("--mock")
    return _run_internetmarke(script, arguments)


def _write_job(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def run(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    directories = [Path(item).expanduser().resolve() for item in args.directory]
    if not directories:
        return {"ok": False, "error": "--directory fehlt"}, EXIT_CONFIG
    for directory in directories:
        if not directory.is_dir():
            return {
                "ok": False,
                "error": f"Verzeichnis fehlt: {directory}",
            }, EXIT_CONFIG
    script = Path(args.internetmarke).expanduser().resolve()
    if not script.is_file():
        return {
            "ok": False,
            "error": f"Internetmarke-Skript fehlt: {script}",
        }, EXIT_CONFIG

    work_dir = Path(args.work_dir).expanduser().resolve()
    try:
        work_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {
            "ok": False,
            "error": f"Arbeitsverzeichnis nicht anlegbar: {exc}",
        }, EXIT_CONFIG

    jobs: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    for index, directory in enumerate(directories, start=1):
        try:
            payload, skipped_here, reason = _job_for_directory(directory)
        except ValueError as exc:
            warnings.append({"directory": str(directory), "reason": str(exc)})
            continue
        skipped.extend(skipped_here)
        if payload is None:
            warnings.append({"directory": str(directory), "reason": reason})
            continue
        if skipped_here:
            job_path = work_dir / _job_name(directory, index)
            try:
                _write_job(job_path, payload)
            except OSError as exc:
                return {
                    "ok": False,
                    "jobs": jobs,
                    "skipped": skipped,
                    "warnings": warnings,
                    "error": f"Job-Datei nicht schreibbar: {exc}",
                }, EXIT_CONFIG
        else:
            job_path = directory / STAMP_JOB_NAME
        jobs.append(
            {
                "directory": str(directory),
                "source_job": str(directory / STAMP_JOB_NAME),
                "job_file": str(job_path),
                "recipients": len(payload["recipients"]),
            }
        )

    result: dict[str, Any] = {
        "ok": True,
        "dry_run": bool(args.dry_run),
        "jobs": jobs,
        "skipped": skipped,
        "warnings": warnings,
        "stamp_dirs": [],
        "planned_eur": "0.00",
        "purchased_eur": "0.00",
    }
    if not jobs:
        result["message"] = "Kein Briefmarkenauftrag vorbereitet"
        return result, EXIT_OK

    if not args.mock:
        code, check, stderr = _run_internetmarke(script, ["setup", "--json"])
        if code != EXIT_OK or not _live_ready(check):
            return {
                **result,
                "ok": False,
                "error": _failure(check, code) if code != EXIT_OK else (
                    "Live-Kauf ist nicht freigegeben; Internetmarke-Setup prüfen"
                ),
                "stderr": stderr,
            }, EXIT_CONFIG

    stamp_dirs: list[str] = []
    planned_cents = 0
    purchased_cents = 0
    for job in jobs:
        job_path = Path(job["job_file"])
        code, plan, stderr = _run_internetmarke(
            script,
            [
                "run",
                str(job_path),
                "--json",
                "--dry-run",
                "--max-sheets",
                "500",
                "--max-purchase-eur",
                "100000",
            ],
        )
        if code != EXIT_OK:
            return {
                **result,
                "ok": False,
                "jobs": jobs,
                "stamp_dirs": stamp_dirs,
                "planned_eur": f"{planned_cents / 100:.2f}",
                "error": _failure(plan, code),
                "stderr": stderr,
            }, code if code in {EXIT_CONFIG, EXIT_UNKNOWN, EXIT_INTERNAL} else EXIT_CONFIG
        planned_cents += _cents(plan)
        job["planned_sheets"] = len(plan.get("sheets") or [])
        job["planned_eur"] = str(plan.get("total_eur") or "0.00")
        job["status"] = "planned"
        if args.dry_run:
            continue
        code, bought, stderr = _purchase(
            script, job_path, plan, mock=args.mock
        )
        if code != EXIT_OK:
            job["status"] = "unknown" if code == EXIT_UNKNOWN else "failed"
            return {
                **result,
                "ok": False,
                "jobs": jobs,
                "stamp_dirs": stamp_dirs,
                "planned_eur": f"{planned_cents / 100:.2f}",
                "purchased_eur": f"{purchased_cents / 100:.2f}",
                "error": _failure(bought, code),
                "stderr": stderr,
            }, code if code in {EXIT_CONFIG, EXIT_UNKNOWN, EXIT_INTERNAL} else EXIT_CONFIG
        duplicate = bool(bought.get("duplicate"))
        job["status"] = "duplicate" if duplicate else "bought"
        job["sheets"] = bought.get("sheets") or []
        job["duplicate"] = duplicate
        if bought.get("job_id"):
            job["job_id"] = str(bought["job_id"])
        bought_cents = _cents(bought)
        job["purchased_cents"] = 0 if duplicate else bought_cents
        if not duplicate:
            purchased_cents += bought_cents
        output_dir = ""
        for sheet in job.get("sheets", []):
            output_dir = _sheet_output_dir(sheet)
            if output_dir:
                break
        if not output_dir:
            output_dir = str(plan.get("output_dir") or "").strip()
        if output_dir:
            resolved = str(Path(output_dir).resolve())
            if resolved not in stamp_dirs:
                stamp_dirs.append(resolved)

    result["stamp_dirs"] = stamp_dirs
    result["planned_eur"] = f"{planned_cents / 100:.2f}"
    result["purchased_eur"] = f"{purchased_cents / 100:.2f}"
    result["message"] = (
        f"{len(jobs)} Auftrag/Aufträge vorbereitet, "
        f"{purchased_cents / 100:.2f} EUR neu gekauft"
    )
    if args.stamp_dirs_file and stamp_dirs:
        path = Path(args.stamp_dirs_file).expanduser().resolve()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("\n".join(stamp_dirs) + "\n", encoding="utf-8")
        except OSError as exc:
            return {
                **result,
                "ok": False,
                "error": f"Briefmarkenverzeichnisse nicht schreibbar: {exc}",
            }, EXIT_CONFIG
    return result, EXIT_OK


def _emit(payload: dict[str, Any], json_mode: bool) -> None:
    if json_mode:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return
    if payload.get("error"):
        print(f"FEHLER: {payload['error']}")
    for job in payload.get("jobs", []):
        print(
            f"{job.get('directory')}: {job.get('recipients')} Empfänger, "
            f"{job.get('status', 'offen')}, {job.get('planned_eur', '')} EUR"
        )
    for warning in payload.get("warnings", []):
        print(f"HINWEIS {warning.get('directory')}: {warning.get('reason')}")
    for item in payload.get("skipped", []):
        print(
            f"ÜBERSPRUNGEN {item.get('reference', '')}: {item.get('reason', '')}"
        )


def _count(value: Any) -> int:
    return len(value) if isinstance(value, list) else 0


def _summary_payload(payload: dict[str, Any], exit_code: int) -> dict[str, Any]:
    stamp_dirs = payload.get("stamp_dirs")
    return {
        "ok": bool(payload.get("ok")),
        "exit_code": exit_code,
        "dry_run": bool(payload.get("dry_run", False)),
        "job_count": _count(payload.get("jobs")),
        "purchased_eur": str(payload.get("purchased_eur") or "0.00"),
        "stamp_dirs": [
            str(item) for item in stamp_dirs if isinstance(item, str)
        ]
        if isinstance(stamp_dirs, list)
        else [],
        "warning_count": _count(payload.get("warnings")),
        "skipped_count": _count(payload.get("skipped")),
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
        f"stamps: jobs={summary['job_count']}, "
        f"purchased_eur={summary['purchased_eur']}, "
        f"warnings={summary['warning_count']}, "
        f"skipped={summary['skipped_count']}"
    )
    for directory in summary["stamp_dirs"]:
        print(f"stamp_dir: {directory}")


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        payload, code = run(args)
    except Exception as exc:  # noqa: BLE001 - mapped to a stable exit code
        payload = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        code = EXIT_INTERNAL
    if args.json:
        _emit(payload, True)
    else:
        _emit_summary(payload, code, args.summary_json)
    return code


if __name__ == "__main__":
    sys.exit(main())
