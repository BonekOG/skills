"""JSON-driven Internetmarke purchase and PDF download workflow."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

from .api import CheckoutResult, InternetmarkeClient, PageFormat, select_page_format
from .config import (
    DEFAULT_COLUMNS,
    DEFAULT_ROWS,
    Address,
    AppConfig,
    bootstrap_files,
    load_config,
    normalize_recipient,
    normalize_sender,
    validate_config,
)
from .errors import (
    AuthenticationError,
    ConfigError,
    PendingPurchaseError,
    ProviderError,
    PurchaseUnknownError,
    SkillError,
    TransientError,
    ValidationError,
)
from .layout import plan_sheet
from .pdf import render_mock_sheet
from .state import (
    StateStore,
    ensure_no_pending,
    job_sheets,
    iter_chunks,
    new_id,
    output_pdf_path,
    record_catalog,
    start_job,
    update_job_with_sheet,
    utc_now,
)

EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_UNKNOWN = 4
EXIT_INTERNAL = 6
MUTATING_COMMANDS = {"run", "recover", "clear-pending", "forget-job"}


def _add_runtime_options(parser: argparse.ArgumentParser, *, suppress: bool) -> None:
    default: Any = argparse.SUPPRESS if suppress else None
    parser.add_argument("--config", default=default, help="alternativer Konfigurationspfad")
    parser.add_argument("--data-dir", default=default, help="alternatives Zustandsverzeichnis")
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS if suppress else False,
        help="ein datensparsames JSON-Objekt ausgeben (Alias für --summary-json)",
    )
    parser.add_argument(
        "--summary-json",
        action="store_true",
        default=argparse.SUPPRESS if suppress else False,
        dest="summary_json",
        help="nur Status, IDs, Zähler, EUR-Beträge, PDF-Pfade und Fehlercodes ausgeben",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS if suppress else False,
        help="Plan anzeigen, ohne Zustand, API oder Ausgabe zu verändern",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        default=argparse.SUPPRESS if suppress else False,
        help="Kauf durch ein lokales Mock-PDF ersetzen",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="internetmarke.py",
        description="Großbrief-Briefmarken aus einer JSON-Datei kaufen und als PDF speichern.",
        epilog=(
            "Ein Auftrag ist ein Sender und 1 bis 500 Empfänger, aus einer JSON-Datei "
            "oder aus --sender und --recipient; je Bogen entsteht eine PDF in "
            "storage.output_dir. Exit-Codes: 0 ok, 2 Eingabe oder Konfiguration, "
            "4 Kauf ungeklärt, 6 interner Fehler."
        ),
    )
    _add_runtime_options(parser, suppress=False)
    sub = parser.add_subparsers(dest="command")

    setup = sub.add_parser(
        "setup", help="Dateien anlegen und prüfen, ob der Kauf laufen kann"
    )
    _add_runtime_options(setup, suppress=True)
    setup.add_argument("--online", action="store_true", help="DHL-Login prüfen")

    run_cmd = sub.add_parser("run", help="Auftrag kaufen und PDFs speichern")
    _add_runtime_options(run_cmd, suppress=True)
    run_cmd.add_argument(
        "job",
        nargs="?",
        default=None,
        metavar="JOB",
        help="JSON-Datei mit sender und recipients",
    )
    run_cmd.add_argument(
        "--sender",
        default=None,
        help="'Name, Straße, PLZ Stadt' statt einer JSON-Datei",
    )
    run_cmd.add_argument(
        "--recipient",
        action="append",
        default=None,
        dest="recipients",
        metavar="ADRESSE",
        help="'Name, Straße, PLZ Stadt'; für jeden Empfänger wiederholen",
    )
    run_cmd.add_argument(
        "--max-sheets",
        type=int,
        default=10,
        dest="max_sheets",
        help="höchstens so viele Bogen (Standard: 10)",
    )
    run_cmd.add_argument(
        "--product-code",
        type=int,
        default=None,
        dest="product_code",
        help="Produktcode (Standard: 21, Großbrief)",
    )
    run_cmd.add_argument(
        "--unit-price-cents",
        type=int,
        default=None,
        dest="unit_price_cents",
        help="Preis je Marke in Cent (Standard: 180)",
    )
    run_cmd.add_argument(
        "--max-purchase-eur",
        type=float,
        default=None,
        dest="max_purchase_eur",
        help="Obergrenze in EUR (Standard: 30)",
    )

    for name, help_text in (
        ("status", "Zustand, Aufträge und offene Käufe anzeigen"),
        ("list", "gespeicherte Bogen auflisten"),
        ("pending", "offenen Kauf anzeigen"),
        ("page-formats", "verfügbare Bogenformate anzeigen"),
    ):
        command = sub.add_parser(name, help=help_text)
        _add_runtime_options(command, suppress=True)

    recover = sub.add_parser("recover", help="PDF eines offenen Kaufs nachladen")
    _add_runtime_options(recover, suppress=True)

    clear = sub.add_parser("clear-pending", help="offenen Kauf nach Prüfung freigeben")
    _add_runtime_options(clear, suppress=True)
    clear.add_argument("--confirm", action="store_true")

    forget = sub.add_parser("forget-job", help="unvollständigen Auftrag nach Prüfung entfernen")
    _add_runtime_options(forget, suppress=True)
    forget.add_argument("job_id")
    forget.add_argument("--confirm", action="store_true")
    return parser


SUMMARY_COMMANDS = {
    "setup",
    "run",
    "status",
    "list",
    "pending",
    "page-formats",
    "recover",
    "clear-pending",
    "forget-job",
}
STABLE_ERROR_CODES = {
    "authentication_error",
    "config_error",
    "internal",
    "pending_purchase",
    "provider_error",
    "purchase_unknown",
    "setup_incomplete",
    "transient",
    "validation_error",
}
SETUP_ISSUE_CODES = {
    "configuration_invalid",
    "credentials_missing",
    "data_dir_not_writable",
    "live_purchase_ack_missing",
    "output_dir_not_writable",
    "provider_authentication_failed",
    "provider_request_failed",
}
PENDING_STATES = {"DOWNLOAD_PENDING", "SENDING", "UNKNOWN"}


def _safe_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if number >= 0 else None


def _safe_eur_from_cents(value: Any) -> str | None:
    cents = _safe_int(value)
    return f"{cents / 100:.2f}" if cents is not None else None


def _safe_public_sheet(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    result: dict[str, Any] = {}
    sheet_id = value.get("sheet_id") or value.get("id")
    if sheet_id not in (None, ""):
        result["sheet_id"] = str(sheet_id)
    job_id = value.get("job_id")
    if job_id not in (None, ""):
        result["job_id"] = str(job_id)
    count = _safe_int(value.get("count"))
    if count is not None:
        result["count"] = count
    total_eur = value.get("total_eur")
    if not isinstance(total_eur, str):
        total_eur = _safe_eur_from_cents(value.get("total_cents"))
    if total_eur:
        result["total_eur"] = total_eur
    pdf_path = value.get("pdf_path")
    if isinstance(pdf_path, str) and pdf_path:
        result["pdf_path"] = pdf_path
    return result


def _public_pending_fields(pending: Any) -> dict[str, Any]:
    if not isinstance(pending, dict):
        return {"pending": False}
    result: dict[str, Any] = {"pending": True}
    state_value = pending.get("state")
    if state_value in PENDING_STATES:
        result["status"] = state_value
    for source, target in (
        ("job_id", "job_id"),
        ("sheet_id", "sheet_id"),
        ("shop_order_id", "shop_order_id"),
    ):
        value = pending.get(source)
        if value not in (None, ""):
            result[target] = str(value)
    count = _safe_int(pending.get("count"))
    if count is not None:
        result["count"] = count
    total_eur = pending.get("total_eur")
    if not isinstance(total_eur, str):
        total_eur = _safe_eur_from_cents(pending.get("total_cents"))
    if total_eur:
        result["total_eur"] = total_eur
    return result


def _public_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Reduce every CLI result to the documented, non-sensitive summary schema."""
    ok = bool(payload.get("ok"))
    command = payload.get("command")
    result: dict[str, Any] = {"ok": ok}
    if command in SUMMARY_COMMANDS:
        result["command"] = command
    if command == "setup":
        result["ready"] = ok
        result["issues"] = [
            issue
            for issue in payload.get("issues", [])
            if issue in SETUP_ISSUE_CODES
        ]
        if not ok:
            result["error_code"] = "setup_incomplete"
        return result
    if not ok:
        error_code = payload.get("code")
        result["error_code"] = (
            error_code if error_code in STABLE_ERROR_CODES else "internal"
        )
        return result

    if command == "run":
        if payload.get("dry_run"):
            result["dry_run"] = True
        if payload.get("duplicate"):
            result["duplicate"] = True
        job_id = payload.get("job_id")
        if job_id not in (None, ""):
            result["job_id"] = str(job_id)
        count = _safe_int(payload.get("count"))
        if count is not None:
            result["count"] = count
        total_eur = payload.get("total_eur")
        if not isinstance(total_eur, str):
            total_eur = _safe_eur_from_cents(payload.get("total_cents"))
        if total_eur:
            result["total_eur"] = total_eur
        sheets = payload.get("sheets")
        if isinstance(sheets, list):
            result["sheets"] = [
                summary for item in sheets if (summary := _safe_public_sheet(item))
            ]
        return result
    if command == "recover":
        if payload.get("dry_run"):
            result["dry_run"] = True
        if "pending" in payload:
            pending_fields = _public_pending_fields(payload.get("pending"))
            if payload.get("sheet"):
                pending_fields["pending"] = False
                pending_fields["status"] = "COMPLETE"
            result.update(pending_fields)
        sheet = _safe_public_sheet(payload.get("sheet"))
        if sheet:
            result["sheets"] = [sheet]
        return result
    if command in {"status", "list", "pending", "page-formats"}:
        if command == "status":
            for key in ("jobs", "sheets"):
                value = _safe_int(payload.get(key))
                if value is not None:
                    result[key] = value
            result.update(_public_pending_fields(payload.get("pending")))
        elif command == "list":
            sheets = payload.get("sheets")
            if isinstance(sheets, list):
                result["sheets"] = [
                    summary for item in sheets if (summary := _safe_public_sheet(item))
                ]
        elif command == "pending":
            result.update(_public_pending_fields(payload.get("pending")))
        else:
            page_formats = payload.get("page_formats")
            if isinstance(page_formats, list):
                result["page_formats"] = [
                    {
                        key: item.get(key)
                        for key in (
                            "id",
                            "columns",
                            "rows",
                            "capacity",
                            "address_possible",
                            "selected",
                        )
                        if key in item
                    }
                    for item in page_formats
                    if isinstance(item, dict)
                ]
        return result
    if command == "clear-pending":
        result["cleared"] = bool(payload.get("cleared"))
        return result
    if command == "forget-job":
        job_id = payload.get("forgotten")
        if job_id not in (None, ""):
            result["job_id"] = str(job_id)
        return result
    return result


def _print_pending_summary(payload: dict[str, Any]) -> None:
    if not payload.get("pending"):
        print("Kein offener Kauf")
        return
    print("Offener Kauf: ja")
    for key, label in (
        ("status", "Status"),
        ("job_id", "Auftrag"),
        ("sheet_id", "Bogen"),
        ("shop_order_id", "Shop-Order-ID"),
        ("count", "Marken"),
        ("total_eur", "Summe (EUR)"),
    ):
        if key in payload:
            print(f"{label}: {payload[key]}")


def _emit(payload: dict[str, Any], json_mode: bool) -> None:
    summary = _public_payload(payload)
    if json_mode:
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
        return
    command = summary.get("command")
    if command == "setup":
        print("Konfiguration: bereit" if summary.get("ready") else "Konfiguration: prüfen")
        for issue in summary.get("issues", []):
            print(f"- {issue}")
        return
    if not summary.get("ok"):
        print(f"FEHLER: {summary.get('error_code', 'internal')}")
        return
    if command == "status":
        print(f"Offene Käufe: {'ja' if summary.get('pending') else 'nein'}")
        print(
            f"Aufträge: {summary.get('jobs', 0)}; "
            f"Bogen: {summary.get('sheets', 0)}"
        )
        if summary.get("pending"):
            _print_pending_summary(summary)
        return
    if command == "list":
        sheets = summary.get("sheets", [])
        print(f"{len(sheets)} Bogen")
        for sheet in sheets:
            print(
                f"  {sheet.get('sheet_id')}  {sheet.get('count')} Marken  "
                f"{sheet.get('total_eur')}  {sheet.get('pdf_path')}"
            )
        return
    if command == "page-formats":
        for item in summary.get("page_formats", []):
            marker = " *" if item.get("selected") else ""
            print(
                f"  {item.get('id')}: {item.get('columns')}x{item.get('rows')}="
                f"{item.get('capacity')} Adresse={item.get('address_possible')}{marker}"
            )
        return
    if command == "pending":
        _print_pending_summary(summary)
        return
    if command in {"run", "recover"}:
        if command == "recover" and summary.get("pending"):
            _print_pending_summary(summary)
        if summary.get("job_id"):
            print(f"Auftrag: {summary['job_id']}")
        if summary.get("count") is not None:
            print(f"Marken: {summary['count']}")
        if summary.get("total_eur"):
            print(f"Summe (EUR): {summary['total_eur']}")
        for sheet in summary.get("sheets", []):
            if sheet.get("pdf_path"):
                print(f"PDF: {sheet['pdf_path']}")
        return
    if command == "clear-pending":
        print("Offener Kauf lokal freigegeben" if summary.get("cleared") else "Kein offener Kauf")
        return
    if command == "forget-job":
        print("Auftragsstatus entfernt")


def _load(args: argparse.Namespace) -> AppConfig:
    config = load_config(
        args.config,
        Path(args.data_dir).expanduser() if getattr(args, "data_dir", None) else None,
    )
    if getattr(args, "mock", False):
        config = replace(
            config,
            internetmarke=replace(config.internetmarke, mode="mock"),
        )
    return config


def _apply_purchase_options(config: AppConfig, args: argparse.Namespace) -> AppConfig:
    settings = config.internetmarke
    if getattr(args, "product_code", None) is not None:
        settings = replace(settings, product_code=int(args.product_code))
    if getattr(args, "unit_price_cents", None) is not None:
        settings = replace(settings, unit_price_cents=int(args.unit_price_cents))
    if getattr(args, "max_purchase_eur", None) is not None:
        settings = replace(settings, max_purchase_eur=float(args.max_purchase_eur))
    return replace(config, internetmarke=settings)


def _check_setup(
    config: AppConfig, online: bool, *, require_purchase_ack: bool = False
) -> tuple[dict[str, Any], int]:
    issue_codes = {
        "Internetmarke-Zugangsdaten fehlen": "credentials_missing",
        "Live-Postkauf ist nicht freigegeben": "live_purchase_ack_missing",
        "storage.data_dir ist nicht beschreibbar": "data_dir_not_writable",
        "storage.output_dir ist nicht beschreibbar": "output_dir_not_writable",
    }
    issues = [
        next(
            (
                code
                for prefix, code in issue_codes.items()
                if issue.startswith(prefix)
            ),
            "configuration_invalid",
        )
        for issue in validate_config(
            config, require_purchase_ack=require_purchase_ack
        )
    ]
    payload: dict[str, Any] = {
        "ok": not issues,
        "command": "setup",
        "issues": issues,
    }
    if online and config.secrets.credentials_ready():
        try:
            catalog = InternetmarkeClient(config).catalog(("PAGE_FORMATS",))
            page_format = select_page_format(catalog.page_formats)
            if page_format.id < 1:
                issues.append("configuration_invalid")
        except AuthenticationError:
            issues.append("provider_authentication_failed")
        except (ProviderError, TransientError):
            issues.append("provider_request_failed")
        except (SkillError, OSError):
            issues.append("configuration_invalid")
    elif online:
        issues.append("credentials_missing")
    payload["issues"] = issues
    payload["ok"] = not issues
    return payload, EXIT_OK if not issues else EXIT_CONFIG


def _resolve_layout(
    config: AppConfig,
    state: dict[str, Any],
    client: InternetmarkeClient | None,
) -> tuple[int, int, int, int, PageFormat | None, list[str]]:
    notes: list[str] = []
    if config.mode == "live" and client is not None:
        catalog = client.catalog(("PAGE_FORMATS",))
        page_format = select_page_format(catalog.page_formats)
        price = config.internetmarke.unit_price_cents
        record_catalog(
            state,
            page_format_id=page_format.id,
            columns=page_format.columns,
            rows=page_format.rows,
            unit_price_cents=price,
        )
        notes.append(
            f"Bogenformat {page_format.id}: {page_format.name} "
            f"({page_format.columns}x{page_format.rows})"
        )
        return (
            page_format.id,
            page_format.columns,
            page_format.rows,
            price,
            page_format,
            notes,
        )
    cached = state.get("catalog") if isinstance(state.get("catalog"), dict) else {}
    columns = int(cached.get("columns") or DEFAULT_COLUMNS)
    rows = int(cached.get("rows") or DEFAULT_ROWS)
    price = config.internetmarke.unit_price_cents
    page_format_id = int(cached.get("page_format_id") or 1)
    notes.append("Bogenformat aus lokalem Zustand" if cached else "Standardbogen 2x5")
    return page_format_id, columns, rows, price, None, notes


def _parse_output_dir(config: AppConfig, *, dry_run: bool) -> Path:
    output_dir = config.output_dir.expanduser().resolve()
    if dry_run:
        if output_dir.exists() and not output_dir.is_dir():
            raise ConfigError(f"Ausgabeziel ist kein Verzeichnis: {output_dir}")
        return output_dir
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        probe = output_dir / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise ConfigError(f"Ausgabeziel ist nicht beschreibbar: {exc}") from exc
    return output_dir


def _raw_address(raw: Any, label: str) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ValidationError(f"{label} muss ein JSON-Objekt sein")
    street = raw.get("street", raw.get("addressLine1", raw.get("address_line1", "")))
    postal = raw.get("postal_code", raw.get("postalCode", ""))
    country = raw.get("country", "DEU")
    return {
        "name": str(raw.get("name", "")),
        "street": str(street),
        "postal_code": str(postal),
        "city": str(raw.get("city", "")),
        "country": str(country),
    }


def _parse_job(path: Path) -> tuple[str, Address, list[dict[str, Any]], dict[str, Any]]:
    try:
        raw_bytes = path.expanduser().read_bytes()
    except OSError as exc:
        raise ConfigError(f"JSON-Datei kann nicht gelesen werden: {exc}") from exc
    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValidationError(f"JSON-Datei ist ungültig: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValidationError("JSON-Datei muss ein Objekt enthalten")
    return _job_from_payload(payload)


def _address_from_text(raw: str, label: str) -> dict[str, str]:
    parts = [item.strip() for item in raw.split(",")]
    if len(parts) == 3:
        name, street, tail = parts
        match = re.match(r"^(\d{5})\s+(.+)$", tail)
        if not match:
            raise ValidationError(
                f"{label}: 'Name, Straße, PLZ Stadt' erwartet, z. B. '10115 Berlin'"
            )
        postal_code, city = match.group(1), match.group(2)
    elif len(parts) == 4:
        name, street, postal_code, city = parts
    else:
        raise ValidationError(
            f"{label}: 'Name, Straße, PLZ Stadt' oder 'Name, Straße, PLZ, Stadt' erwartet"
        )
    return {
        "name": name,
        "street": street,
        "postal_code": postal_code,
        "city": city,
        "country": "DEU",
    }


def _job_from_payload(
    payload: dict[str, Any],
) -> tuple[str, Address, list[dict[str, Any]], dict[str, Any]]:
    sender_raw = _raw_address(payload.get("sender"), "sender")
    try:
        sender = normalize_sender(
            sender_raw["name"],
            sender_raw["street"],
            sender_raw["postal_code"],
            sender_raw["city"],
            sender_raw["country"],
        )
    except ValidationError as exc:
        raise ValidationError(f"sender: {exc}") from exc
    recipients_raw = payload.get("recipients")
    if not isinstance(recipients_raw, list) or not recipients_raw:
        raise ValidationError("recipients muss eine nicht leere Liste sein")
    if len(recipients_raw) > 500:
        raise ValidationError("recipients darf höchstens 500 Einträge enthalten")
    recipients: list[dict[str, Any]] = []
    for index, item in enumerate(recipients_raw, start=1):
        data = _raw_address(item, f"recipients[{index - 1}]")
        try:
            address = normalize_recipient(
                data["name"],
                data["street"],
                data["postal_code"],
                data["city"],
                data["country"],
            )
        except ValidationError as exc:
            raise ValidationError(f"recipients[{index - 1}]: {exc}") from exc
        entry = {
            "name": address.name,
            "street": address.street,
            "postal_code": address.postal_code,
            "city": address.city,
            "country": address.country,
        }
        if isinstance(item, dict):
            reference = item.get("reference")
            if reference not in (None, ""):
                entry["reference"] = str(reference).strip()
        recipients.append(entry)
    explicit = payload.get("job_id")
    if explicit is not None and str(explicit).strip():
        job_id = str(explicit).strip()
        if len(job_id) > 120:
            raise ValidationError("job_id ist länger als 120 Zeichen")
    else:
        canonical = json.dumps(
            {"sender": payload.get("sender"), "recipients": recipients_raw},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        job_id = "job-" + hashlib.sha256(canonical).hexdigest()[:16]
    return job_id, sender, recipients, payload


def _load_job(
    args: argparse.Namespace,
) -> tuple[str, Address, list[dict[str, Any]], dict[str, Any]]:
    recipients = args.recipients or []
    if args.job and (args.sender or recipients):
        raise ConfigError("JOB-Datei nicht mit --sender oder --recipient kombinieren")
    if args.job:
        return _parse_job(Path(args.job))
    if not args.sender or not recipients:
        raise ConfigError(
            "JOB-Datei angeben oder --sender und mindestens ein --recipient"
        )
    payload = {
        "sender": _address_from_text(args.sender, "sender"),
        "recipients": [
            _address_from_text(text, f"recipient {index}")
            for index, text in enumerate(recipients, start=1)
        ],
    }
    return _job_from_payload(payload)


def _positions(
    config: AppConfig,
    sender: Address,
    chunk: list[dict[str, Any]],
    columns: int,
    rows: int,
) -> tuple[list[dict[str, Any]], Any]:
    plan = plan_sheet(len(chunk), columns, rows)
    positions: list[dict[str, Any]] = []
    for entry, slot in zip(chunk, plan.slots):
        positions.append(
            {
                "positionType": "AppShoppingCartPDFPosition",
                "productCode": config.internetmarke.product_code,
                "voucherLayout": "ADDRESS_ZONE",
                "address": {
                    "sender": sender.as_api(),
                    "receiver": {
                        "name": entry["name"],
                        "addressLine1": entry["street"],
                        "postalCode": entry["postal_code"],
                        "city": entry["city"],
                        "country": entry["country"],
                    },
                },
                "position": slot.as_api(),
            }
        )
    return positions, plan


def _sheet_record(
    *,
    sheet_id: str,
    job_id: str,
    output_dir: Path,
    pdf_path: Path,
    pdf_bytes: bytes,
    chunk: list[dict[str, Any]],
    page_format_id: int,
    columns: int,
    rows: int,
    total_cents: int,
    shop_order_id: str,
    request_id: str,
    mode: str,
) -> dict[str, Any]:
    return {
        "id": sheet_id,
        "job_id": job_id,
        "created_at": utc_now(),
        "mode": mode,
        "page_format_id": page_format_id,
        "columns": columns,
        "rows": rows,
        "capacity": columns * rows,
        "count": len(chunk),
        "total_cents": total_cents,
        "total_eur": f"{total_cents / 100:.2f}",
        "shop_order_id": shop_order_id,
        "request_id": request_id,
        "output_dir": str(output_dir),
        "pdf_path": str(pdf_path),
        "pdf_sha256": hashlib.sha256(pdf_bytes).hexdigest(),
        "pdf_size": len(pdf_bytes),
        "recipients": chunk,
    }


def _write_pdf(output_dir: Path, pdf_bytes: bytes, sheet_id: str) -> Path:
    if not pdf_bytes.startswith(b"%PDF"):
        raise ValidationError("Der erzeugte oder geladene Inhalt ist kein PDF")
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConfigError(f"Ausgabeziel kann nicht angelegt werden: {exc}") from exc
    target = output_pdf_path(output_dir, sheet_id)
    temporary = output_dir / f".{target.name}.{new_id('tmp')}.part"
    try:
        temporary.write_bytes(pdf_bytes)
        temporary.replace(target)
    except OSError as exc:
        raise ConfigError(f"PDF kann nicht gespeichert werden: {exc}") from exc
    finally:
        temporary.unlink(missing_ok=True)
    return target


def _finalize_sheet(
    config: AppConfig,
    store: StateStore,
    state: dict[str, Any],
    *,
    sheet_id: str,
    job_id: str,
    chunk: list[dict[str, Any]],
    pdf_bytes: bytes,
    page_format_id: int,
    columns: int,
    rows: int,
    total_cents: int,
    shop_order_id: str,
    request_id: str,
    mode: str,
    output_dir: Path,
) -> dict[str, Any]:
    pdf_path = _write_pdf(output_dir, pdf_bytes, sheet_id)
    sheet = _sheet_record(
        sheet_id=sheet_id,
        job_id=job_id,
        output_dir=output_dir,
        pdf_path=pdf_path,
        pdf_bytes=pdf_bytes,
        chunk=chunk,
        page_format_id=page_format_id,
        columns=columns,
        rows=rows,
        total_cents=total_cents,
        shop_order_id=shop_order_id,
        request_id=request_id,
        mode=mode,
    )
    state.setdefault("sheets", []).append(sheet)
    update_job_with_sheet(
        state,
        job_id=job_id,
        sheet_id=sheet_id,
        total_cents=total_cents,
    )
    state["pending"] = None
    store.save(state)
    return sheet


def _mock_purchase(
    config: AppConfig,
    store: StateStore,
    state: dict[str, Any],
    job_id: str,
    sender: Address,
    chunk: list[dict[str, Any]],
    *,
    page_format_id: int,
    columns: int,
    rows: int,
    price_cents: int,
    output_dir: Path,
) -> dict[str, Any]:
    sheet_id = new_id("sheet")
    plan = plan_sheet(len(chunk), columns, rows)
    pdf_bytes = render_mock_sheet(
        recipients=chunk,
        plan=plan,
        sender=sender,
        product_name=config.internetmarke.product_name,
        price_cents=price_cents,
        page_format_id=page_format_id,
        sheet_id=sheet_id,
    )
    return _finalize_sheet(
        config,
        store,
        state,
        sheet_id=sheet_id,
        job_id=job_id,
        chunk=chunk,
        pdf_bytes=pdf_bytes,
        page_format_id=page_format_id,
        columns=columns,
        rows=rows,
        total_cents=len(chunk) * price_cents,
        shop_order_id=f"MOCK-{sheet_id}",
        request_id=f"MOCK-{sheet_id}",
        mode="mock",
        output_dir=output_dir,
    )


def _live_purchase(
    config: AppConfig,
    store: StateStore,
    state: dict[str, Any],
    client: InternetmarkeClient,
    job_id: str,
    sender: Address,
    chunk: list[dict[str, Any]],
    *,
    page_format_id: int,
    columns: int,
    rows: int,
    price_cents: int,
    output_dir: Path,
) -> dict[str, Any]:
    sheet_id = new_id("sheet")
    request_id = new_id("im")
    positions, plan = _positions(config, sender, chunk, columns, rows)
    total_cents = len(chunk) * price_cents
    pending = {
        "id": new_id("pending"),
        "state": "SENDING",
        "job_id": job_id,
        "sheet_id": sheet_id,
        "request_id": request_id,
        "shop_order_id": "",
        "created_at": utc_now(),
        "recipients": chunk,
        "output_dir": str(output_dir),
        "count": len(chunk),
        "total_cents": total_cents,
        "page_format_id": page_format_id,
        "columns": columns,
        "rows": rows,
        "price_cents": price_cents,
        "link": "",
        "manifest_link": "",
        "error": "",
    }
    state["pending"] = pending
    store.save(state)
    try:
        shop_order_id = client.create_cart(request_id)
        pending["shop_order_id"] = shop_order_id
        store.save(state)
    except (ProviderError, TransientError):
        state["pending"] = None
        store.save(state)
        raise
    try:
        result = client.checkout(
            shop_order_id=shop_order_id,
            request_id=request_id,
            page_format_id=page_format_id,
            positions=positions,
            total_cents=total_cents,
        )
    except PurchaseUnknownError as exc:
        pending["state"] = "UNKNOWN"
        pending["error"] = str(exc)
        store.save(state)
        raise
    except ProviderError as exc:
        if exc.status in {408, 409, 425, 429, 500, 502, 503, 504}:
            pending["state"] = "UNKNOWN"
            pending["error"] = str(exc)
            store.save(state)
            raise PurchaseUnknownError(
                f"Der Kauf für {len(chunk)} Marken ist ungeklärt: {exc}. "
                "Portokasse prüfen; nicht wiederholen."
            ) from exc
        state["pending"] = None
        store.save(state)
        if exc.status in {400, 422}:
            detail = f" Antwort: {exc.body}" if exc.body else ""
            raise ValidationError(
                "Internetmarke hat den Checkout abgelehnt. Prüfe product_code, "
                "unit_price_cents und die Adressfelder." + detail
            ) from exc
        raise
    except TransientError as exc:
        pending["state"] = "UNKNOWN"
        pending["error"] = str(exc)
        store.save(state)
        raise PurchaseUnknownError(
            f"Der Kauf für {len(chunk)} Marken ist ungeklärt: {exc}. "
            "Portokasse prüfen; nicht wiederholen."
        ) from exc

    pending["shop_order_id"] = result.shop_order_id
    pending["link"] = result.link
    pending["manifest_link"] = result.manifest_link
    if result.pdf_bytes is not None and not result.link:
        fallback = config.data_dir / f"pending-{pending['id']}.pdf"
        try:
            fallback.parent.mkdir(parents=True, exist_ok=True)
            fallback.write_bytes(result.pdf_bytes)
            pending["pdf_file"] = str(fallback)
        except OSError as exc:
            pending["error"] = f"Direktes PDF nicht zwischenspeicherbar: {exc}"
    pending["state"] = "DOWNLOAD_PENDING"
    store.save(state)
    try:
        pdf_bytes = client.download(result)
    except (ProviderError, TransientError) as exc:
        pending["error"] = str(exc)
        store.save(state)
        raise PurchaseUnknownError(
            f"Der Kauf wurde bestätigt, aber das PDF konnte nicht geladen werden: {exc}. "
            "Mit 'recover' erneut laden; nicht erneut kaufen."
        ) from exc
    return _finalize_sheet(
        config,
        store,
        state,
        sheet_id=sheet_id,
        job_id=job_id,
        chunk=chunk,
        pdf_bytes=pdf_bytes,
        page_format_id=page_format_id,
        columns=columns,
        rows=rows,
        total_cents=total_cents,
        shop_order_id=result.shop_order_id,
        request_id=request_id,
        mode="live",
        output_dir=output_dir,
    )


def _cmd_run(
    args: argparse.Namespace,
    config: AppConfig,
    store: StateStore,
    state: dict[str, Any],
) -> tuple[dict[str, Any], int]:
    if args.max_sheets < 1:
        raise ConfigError("--max-sheets muss mindestens 1 sein")
    config = _apply_purchase_options(config, args)
    job_id, sender, recipients, _payload = _load_job(args)
    if args.dry_run:
        (
            page_format_id,
            columns,
            rows,
            price_cents,
            _page_format,
            notes,
        ) = _resolve_layout(config, state, None)
        capacity = columns * rows
        chunks = list(iter_chunks(recipients, capacity))
        if len(chunks) > args.max_sheets:
            raise ConfigError(
                f"Der Auftrag benötigt {len(chunks)} Bogen, "
                f"--max-sheets erlaubt {args.max_sheets}"
            )
        total_cents = len(recipients) * price_cents
        if total_cents > round(config.internetmarke.max_purchase_eur * 100):
            raise ConfigError(
                f"Geplante Summe {total_cents / 100:.2f} EUR überschreitet "
                f"max_purchase_eur {config.internetmarke.max_purchase_eur:.2f} EUR"
            )
        planned = [
            {
                "index": index,
                "count": len(chunk),
                "positions": [
                    slot.as_api()
                    for slot in plan_sheet(len(chunk), columns, rows).slots
                ],
                "total_cents": len(chunk) * price_cents,
            }
            for index, chunk in enumerate(chunks, start=1)
        ]
        return {
            "ok": True,
            "command": "run",
            "dry_run": True,
            "job_id": job_id,
            "count": len(recipients),
            "capacity": capacity,
            "page_format_id": page_format_id,
            "output_dir": str(config.output_dir),
            "sheets": planned,
            "total_cents": total_cents,
            "total_eur": f"{total_cents / 100:.2f}",
            "notes": notes,
            "message": "Nur Plan; keine API, kein Zustandswechsel, keine Datei",
        }, EXIT_OK

    ensure_no_pending(state)
    existing = state.get("jobs", {}).get(job_id)
    if isinstance(existing, dict):
        sheets = job_sheets(state, job_id)
        if existing.get("status") == "complete" and len(sheets) == len(
            existing.get("sheet_ids", [])
        ):
            if all(Path(str(sheet.get("pdf_path"))).is_file() for sheet in sheets):
                return {
                    "ok": True,
                    "command": "run",
                    "duplicate": True,
                    "job_id": job_id,
                    "sheets": [_sheet_summary(sheet) for sheet in sheets],
                    "message": "Auftrag wurde bereits vollständig gekauft",
                }, EXIT_OK
        raise ConfigError(
            f"Auftrag {job_id} ist vorhanden, aber nicht vollständig. "
            "Mit list/pending prüfen; erst nach Klärung forget-job --confirm verwenden."
        )
    issues = validate_config(config)
    if issues:
        raise ConfigError("Vor dem Kauf prüfen: " + "; ".join(issues))
    output_dir = _parse_output_dir(config, dry_run=False)
    page_format_id, columns, rows, price_cents, _page_format, notes = _resolve_layout(
        config,
        state,
        InternetmarkeClient(config) if config.mode == "live" else None,
    )
    capacity = columns * rows
    chunks = list(iter_chunks(recipients, capacity))
    if len(chunks) > args.max_sheets:
        raise ConfigError(
            f"Der Auftrag benötigt {len(chunks)} Bogen, --max-sheets erlaubt {args.max_sheets}"
        )
    total_cents = sum(len(chunk) * price_cents for chunk in chunks)
    if total_cents > round(config.internetmarke.max_purchase_eur * 100):
        raise ConfigError(
            f"Geplante Summe {total_cents / 100:.2f} EUR überschreitet "
            f"max_purchase_eur {config.internetmarke.max_purchase_eur:.2f} EUR; "
            "es wurde nichts gekauft"
        )
    if config.mode == "live" and not config.secrets.live_ack_ready():
        raise AuthenticationError(
            "Live-Kauf nicht freigegeben: INTERNETMARKE_LIVE_PURCHASE_ACK=YES fehlt"
        )
    start_job(
        state,
        job_id=job_id,
        count=len(recipients),
        expected_sheets=len(chunks),
    )
    store.save(state)
    purchased: list[dict[str, Any]] = []
    client = InternetmarkeClient(config) if config.mode == "live" else None
    try:
        for chunk in chunks:
            if config.mode == "mock":
                sheet = _mock_purchase(
                    config,
                    store,
                    state,
                    job_id,
                    sender,
                    chunk,
                    page_format_id=page_format_id,
                    columns=columns,
                    rows=rows,
                    price_cents=price_cents,
                    output_dir=output_dir,
                )
            else:
                if client is None:
                    raise ConfigError("Live-Client fehlt")
                sheet = _live_purchase(
                    config,
                    store,
                    state,
                    client,
                    job_id,
                    sender,
                    chunk,
                    page_format_id=page_format_id,
                    columns=columns,
                    rows=rows,
                    price_cents=price_cents,
                    output_dir=output_dir,
                )
            purchased.append(sheet)
    except Exception:
        job = state.get("jobs", {}).get(job_id)
        if (
            isinstance(job, dict)
            and not job.get("sheet_ids")
            and not state.get("pending")
        ):
            state["jobs"].pop(job_id, None)
            store.save(state)
        raise
    total = sum(int(sheet["total_cents"]) for sheet in purchased)
    return {
        "ok": True,
        "command": "run",
        "mode": config.mode,
        "job_id": job_id,
        "count": len(recipients),
        "capacity": capacity,
        "output_dir": str(output_dir),
        "sheets": [_sheet_summary(sheet) for sheet in purchased],
        "total_cents": total,
        "total_eur": f"{total / 100:.2f}",
        "notes": notes,
        "message": f"{len(purchased)} Bogen gespeichert, {total / 100:.2f} EUR",
    }, EXIT_OK


def _sheet_summary(sheet: dict[str, Any]) -> dict[str, Any]:
    return {
        "sheet_id": sheet.get("id"),
        "job_id": sheet.get("job_id"),
        "count": sheet.get("count"),
        "total_eur": sheet.get("total_eur"),
        "pdf_path": sheet.get("pdf_path"),
    }


def _cmd_recover(
    args: argparse.Namespace,
    config: AppConfig,
    store: StateStore,
    state: dict[str, Any],
) -> tuple[dict[str, Any], int]:
    pending = state.get("pending")
    if not isinstance(pending, dict):
        return {"ok": True, "command": "recover", "message": "Kein offener Kauf"}, EXIT_OK
    if config.mode != "live":
        raise ConfigError("recover ist nur für Live-Käufe vorgesehen")
    if args.dry_run:
        return {
            "ok": True,
            "command": "recover",
            "dry_run": True,
            "pending": pending,
            "message": "Nur Plan; nichts geladen",
        }, EXIT_OK
    output_dir = _parse_output_dir(config, dry_run=False)
    link = str(pending.get("link") or "")
    fallback_file = Path(str(pending.get("pdf_file") or ""))
    if link:
        pdf_bytes = InternetmarkeClient(config).download(
            CheckoutResult(
                link=link,
                manifest_link=str(pending.get("manifest_link") or ""),
                wallet_balance_cents=None,
                shop_order_id=str(pending.get("shop_order_id") or ""),
                pdf_bytes=None,
                raw={},
            )
        )
    elif pending.get("pdf_file") and fallback_file.is_file():
        pdf_bytes = fallback_file.read_bytes()
    elif pending.get("state") == "DOWNLOAD_PENDING":
        raise ConfigError(
            "Der offene Kauf hat weder PDF-Link noch zwischengespeichertes PDF; "
            "im Portal prüfen"
        )
    else:
        raise ConfigError(
            "Für diesen ungeklärten Kauf gibt es keinen Link. Portokasse prüfen und "
            "gegebenenfalls 'clear-pending --confirm' ausführen."
        )
    sheet = _finalize_sheet(
        config,
        store,
        state,
        sheet_id=str(pending["sheet_id"]),
        job_id=str(pending.get("job_id") or ""),
        chunk=list(pending.get("recipients", [])),
        pdf_bytes=pdf_bytes,
        page_format_id=int(pending.get("page_format_id") or 1),
        columns=int(pending.get("columns") or DEFAULT_COLUMNS),
        rows=int(pending.get("rows") or DEFAULT_ROWS),
        total_cents=int(pending.get("total_cents") or 0),
        shop_order_id=str(pending.get("shop_order_id") or ""),
        request_id=str(pending.get("request_id") or ""),
        mode="live",
        output_dir=output_dir,
    )
    if pending.get("pdf_file"):
        try:
            fallback_file.unlink()
        except OSError:
            pass
    return {
        "ok": True,
        "command": "recover",
        "pending": pending,
        "sheet": _sheet_summary(sheet),
        "message": "Offener Kauf geladen und gespeichert",
    }, EXIT_OK


def _cmd_clear_pending(
    args: argparse.Namespace,
    config: AppConfig,
    store: StateStore,
    state: dict[str, Any],
) -> tuple[dict[str, Any], int]:
    pending = state.get("pending")
    if not pending:
        return {"ok": True, "command": "clear-pending", "message": "Kein offener Kauf"}, EXIT_OK
    if not args.confirm:
        raise ConfigError(
            "clear-pending löscht den lokalen Kaufblock. Erst Portokasse prüfen, "
            "dann mit --confirm wiederholen"
        )
    has_recoverable_sheet = bool(pending.get("link")) or (
        pending.get("pdf_file") and Path(str(pending["pdf_file"])).is_file()
    )
    if has_recoverable_sheet:
        raise ConfigError(
            "Für diesen Kauf liegt ein abrufbares PDF bereit. "
            "Erst 'recover' ausführen, damit die bezahlten Marken gespeichert werden"
        )
    state["pending"] = None
    store.save(state)
    return {
        "ok": True,
        "command": "clear-pending",
        "cleared": True,
        "message": "Offener Kauf lokal freigegeben; es wurde nichts gekauft oder erstattet",
    }, EXIT_OK


def _cmd_forget_job(
    args: argparse.Namespace,
    config: AppConfig,
    store: StateStore,
    state: dict[str, Any],
) -> tuple[dict[str, Any], int]:
    jobs = state.get("jobs", {})
    if args.job_id not in jobs:
        return {"ok": True, "command": "forget-job", "message": "Auftrag nicht gefunden"}, EXIT_OK
    if state.get("pending") and state["pending"].get("job_id") == args.job_id:
        raise ConfigError("Für diesen Auftrag ist noch ein Kauf offen; erst pending/recover klären")
    if not args.confirm:
        raise ConfigError(
            "forget-job entfernt nur den Auftragsstatus, keine PDFs. "
            "Erst list prüfen, dann mit --confirm wiederholen"
        )
    del jobs[args.job_id]
    store.save(state)
    return {
        "ok": True,
        "command": "forget-job",
        "forgotten": args.job_id,
        "message": "Auftragsstatus entfernt; PDFs und Bogen bleiben erhalten",
    }, EXIT_OK


def _cmd_status(config: AppConfig, state: dict[str, Any]) -> tuple[dict[str, Any], int]:
    return {
        "ok": True,
        "command": "status",
        "mode": config.mode,
        "jobs": len(state.get("jobs", {})),
        "sheets": len(state.get("sheets", [])),
        "pending": state.get("pending"),
        "output_dir": str(config.output_dir),
    }, EXIT_OK


def _cmd_list(config: AppConfig, state: dict[str, Any]) -> tuple[dict[str, Any], int]:
    return {
        "ok": True,
        "command": "list",
        "sheets": [_sheet_summary(item) for item in state.get("sheets", [])],
    }, EXIT_OK


def _cmd_page_formats(args: argparse.Namespace, config: AppConfig) -> tuple[dict[str, Any], int]:
    if args.dry_run:
        return {
            "ok": True,
            "command": "page-formats",
            "dry_run": True,
            "message": "Nur Konfiguration; Katalog nicht abgefragt",
        }, EXIT_OK
    if config.mode == "mock":
        return {
            "ok": True,
            "command": "page-formats",
            "mode": "mock",
            "page_formats": [
                {
                    "id": 1,
                    "name": "Standardbogen",
                    "columns": DEFAULT_COLUMNS,
                    "rows": DEFAULT_ROWS,
                    "capacity": DEFAULT_COLUMNS * DEFAULT_ROWS,
                    "address_possible": True,
                    "selected": True,
                }
            ],
        }, EXIT_OK
    formats = InternetmarkeClient(config).catalog(("PAGE_FORMATS",)).page_formats
    selected = select_page_format(formats)
    return {
        "ok": True,
        "command": "page-formats",
        "mode": config.mode,
        "page_formats": [
            {**item.as_dict(), "selected": item.id == selected.id}
            for item in formats
        ],
    }, EXIT_OK


def run(argv: list[str] | None = None) -> tuple[dict[str, Any], int]:
    args = build_parser().parse_args(argv)
    if args.command == "setup":
        created = bootstrap_files(args.config)
        payload, code = _check_setup(
            _load(args), args.online, require_purchase_ack=True
        )
        payload["created"] = created
        return payload, code
    if not args.command:
        raise ConfigError(
            "Befehl fehlt: run, setup, status, list, pending, recover, forget-job "
            "oder page-formats"
        )
    config = _load(args)
    store = StateStore(config.data_dir)
    if args.command in MUTATING_COMMANDS and not args.dry_run:
        with store.lock():
            state = store.load()
            return _dispatch(args, config, store, state)
    state = store.load()
    return _dispatch(args, config, store, state)


def _dispatch(
    args: argparse.Namespace,
    config: AppConfig,
    store: StateStore,
    state: dict[str, Any],
) -> tuple[dict[str, Any], int]:
    if args.command == "run":
        return _cmd_run(args, config, store, state)
    if args.command == "recover":
        return _cmd_recover(args, config, store, state)
    if args.command == "clear-pending":
        return _cmd_clear_pending(args, config, store, state)
    if args.command == "forget-job":
        return _cmd_forget_job(args, config, store, state)
    if args.command == "status":
        return _cmd_status(config, state)
    if args.command == "list":
        return _cmd_list(config, state)
    if args.command == "page-formats":
        return _cmd_page_formats(args, config)
    if args.command == "pending":
        pending = state.get("pending")
        return {
            "ok": True,
            "command": "pending",
            "pending": pending,
            "message": "Kein offener Kauf" if not pending else "Offener Kauf prüfen",
        }, EXIT_OK
    raise ConfigError(f"Unbekannter Befehl: {args.command}")


def main(argv: list[str] | None = None) -> int:
    raw_args = sys.argv[1:] if argv is None else argv
    json_mode = "--json" in raw_args or "--summary-json" in raw_args
    try:
        payload, code = run(raw_args)
    except PendingPurchaseError:
        payload, code = {"ok": False, "code": "pending_purchase"}, EXIT_CONFIG
    except PurchaseUnknownError:
        payload, code = {"ok": False, "code": "purchase_unknown"}, EXIT_UNKNOWN
    except AuthenticationError:
        payload, code = {"ok": False, "code": "authentication_error"}, EXIT_CONFIG
    except ValidationError:
        payload, code = {"ok": False, "code": "validation_error"}, EXIT_CONFIG
    except ConfigError:
        payload, code = {"ok": False, "code": "config_error"}, EXIT_CONFIG
    except ProviderError:
        payload, code = {"ok": False, "code": "provider_error"}, EXIT_CONFIG
    except TransientError:
        payload, code = {"ok": False, "code": "transient"}, EXIT_CONFIG
    except Exception:  # noqa: BLE001 - stable CLI boundary
        payload, code = {"ok": False, "code": "internal"}, EXIT_INTERNAL
    _emit(payload, json_mode)
    return code
