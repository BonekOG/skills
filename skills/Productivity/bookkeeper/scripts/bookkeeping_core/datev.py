"""DATEV EXTF Buchungsstapel export (format 700, category 21, version 13).

Layout follows the EXTF files sevDesk exports (header line with 31 fields,
column-name line with 125 columns, Windows-1252, ``;`` separated, text fields
in double quotes, amounts unsigned with a decimal comma and the side in
``Soll-/Haben-Kennzeichen``). The chart is SKR04 with four-digit accounts.

Only cash-basis entries without VAT lines are exported, which matches the
configured Kleinunternehmer setting (§ 19 UStG): the BU key stays empty. An
entry with input or output VAT stops the export instead of guessing a key.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import sqlite3
import tomllib
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .db import BookkeepingError, get_settings


DATEV_COLUMNS: tuple[str, ...] = (
    "Umsatz", "Soll-/Haben-Kennzeichen", "WKZ Umsatz", "Kurs", "Basisumsatz",
    "WKZ Basisumsatz", "Konto", "Gegenkonto (ohne BU-Schlüssel)", "BU-Schlüssel",
    "Belegdatum", "Belegfeld 1", "Belegfeld 2", "Skonto", "Buchungstext", "Postensperre",
    "Diverse Adressnummer", "Geschäftspartnerbank", "Sachverhalt", "Zinssperre",
    "Beleglink",
    *(f"Beleginfo-{kind} {n}" for n in range(1, 9) for kind in ("Art", "Inhalt")),
    "KOST1-Kostenstelle", "KOST2-Kostenstelle", "KOST-Menge",
    "EU-Mitgliedstaat u. UStID (Bestimmung)", "EU-Steuersatz (Bestimmung)",
    "Abw. Versteuerungsart", "Sachverhalt L+L", "Funktionsergänzung L+L",
    "BU 49 Hauptfunktiontyp", "BU 49 Hauptfunktionsnummer", "BU 49 Funktionsergänzung",
    *(f"Zusatzinformation - {kind} {n}" for n in range(1, 21) for kind in ("Art", "Inhalt")),
    "Stück", "Gewicht", "Zahlweise", "Forderungsart", "Veranlagungsjahr",
    "Zugeordnete Fälligkeit", "Skontotyp", "Auftragsnummer", "Buchungstyp",
    "USt-Schlüssel (Anzahlungen)", "EU-Mitgliedstaat (Anzahlungen)",
    "Sachverhalt L+L (Anzahlungen)", "EU-Steuersatz (Anzahlungen)",
    "Erlöskonto (Anzahlungen)", "Herkunft-Kz", "Leerfeld", "KOST-Datum",
    "SEPA-Mandatsreferenz", "Skontosperre", "Gesellschaftername", "Beteiligtennummer",
    "Identifikationsnummer", "Zeichnernummer", "Postensperre bis",
    "Bezeichnung SoBil-Sachverhalt", "Kennzeichen SoBil-Buchung", "Festschreibung",
    "Leistungsdatum", "Datum Zuord. Steuerperiode", "Fälligkeit", "Generalumkehr",
    "Steuersatz", "Land", "Abrechnungsreferenz", "BVV-Position (Betriebsvermögensvergleich)",
    "EU-Mitgliedstaat u. UStID (Ursprung)", "EU-Steuersatz (Ursprung)",
    "Abw. Skontokonto",
)
assert len(DATEV_COLUMNS) == 125

COL = {name: index for index, name in enumerate(DATEV_COLUMNS)}
TEXT_COLUMNS = {
    COL["Soll-/Haben-Kennzeichen"], COL["WKZ Umsatz"], COL["Belegfeld 1"],
    COL["Belegfeld 2"], COL["Buchungstext"],
}
HEADER_FIELDS = 31

# Internal account -> SKR04. Overridable in [bookkeeping.datev.accounts].
DEFAULT_ACCOUNT_MAP: dict[str, str] = {
    "4000": "4400",  # Erlöse 19 % USt
    "4010": "4300",  # Erlöse 7 % USt
    "4020": "4100",  # Steuerfreie Umsätze
    "4030": "4185",  # Erlöse als Kleinunternehmer i. S. d. § 19 Abs. 1 UStG
    "4100": "5200",  # Wareneingang
    "4200": "5900",  # Fremdleistungen
    "4300": "6800",  # Porto
    "4400": "6770",  # Verkaufsprovisionen (eBay-Gebühren)
    "4500": "6815",  # Bürobedarf
    "4600": "6837",  # Aufwendungen für die Überlassung von Software
    "4700": "6600",  # Werbekosten
    "4800": "6650",  # Reisekosten
    "4900": "6300",  # Sonstige betriebliche Aufwendungen
}
# Payment method in the event -> SKR04 money account (sevDesk layout).
DEFAULT_PAYMENT_ACCOUNTS: dict[str, str] = {
    "bank": "1800",
    "ebay": "1802",
    "paypal": "1805",
    "cash": "1600",
    "internetmarke": "1460",  # Portokasse top-up; confirm with the tax adviser
}
FALLBACK_PAYMENT_ACCOUNT = "1460"  # Geldtransit
_BELEGFELD_ALLOWED = re.compile(r"[^A-Za-z0-9$&%*+\-/]")


def load_datev_settings(config_path: Path | None) -> dict[str, Any]:
    """Read optional ``[bookkeeping.datev]`` settings; missing file is fine."""

    settings: dict[str, Any] = {
        "berater": 0,
        "mandant": 0,
        "skr": "04",
        "accounts": dict(DEFAULT_ACCOUNT_MAP),
        "payment_accounts": dict(DEFAULT_PAYMENT_ACCOUNTS),
    }
    if config_path is None or not config_path.is_file():
        return settings
    try:
        with config_path.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise BookkeepingError("config_invalid", 2) from exc
    table = (data.get("bookkeeping") or {}).get("datev") or {}
    if not isinstance(table, dict):
        raise BookkeepingError("config_invalid", 2)
    for key in ("berater", "mandant"):
        if key in table:
            settings[key] = _int_setting(table[key])
    if "skr" in table:
        settings["skr"] = str(table["skr"]).zfill(2)
    for key in ("accounts", "payment_accounts"):
        override = table.get(key) or {}
        if not isinstance(override, dict):
            raise BookkeepingError("config_invalid", 2)
        settings[key].update({str(k): str(v) for k, v in override.items()})
    return settings


def _int_setting(value: object) -> int:
    try:
        number = int(str(value))
    except ValueError as exc:
        raise BookkeepingError("config_invalid", 2) from exc
    if number < 0:
        raise BookkeepingError("config_invalid", 2)
    return number


def _amount(cents: int) -> str:
    return f"{cents // 100},{cents % 100:02d}"


def _ddmm(iso: str) -> str:
    return f"{iso[8:10]}{iso[5:7]}"


def _ddmmyyyy(iso: str) -> str:
    return f"{iso[8:10]}{iso[5:7]}{iso[0:4]}"


def _quote(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _event_payload(connection: sqlite3.Connection, event_id: str) -> dict[str, Any]:
    row = connection.execute(
        "SELECT payload_json FROM events WHERE event_id = ?", (event_id,)
    ).fetchone()
    try:
        return json.loads(row["payload_json"]) if row else {}
    except (TypeError, ValueError):
        return {}


def build_rows(
    connection: sqlite3.Connection,
    *,
    start: str,
    end: str,
    settings: dict[str, Any],
) -> list[list[str]]:
    """Return EXTF data rows (already formatted) for entries in [start, end]."""

    accounts: dict[str, str] = settings["accounts"]
    payment_accounts: dict[str, str] = settings["payment_accounts"]
    entries = connection.execute(
        """
        SELECT je.entry_id, je.event_id, je.booking_date, ev.type
        FROM journal_entries AS je JOIN events AS ev ON ev.event_id = je.event_id
        WHERE je.booking_date >= ? AND je.booking_date <= ?
        ORDER BY je.booking_date, ev.imported_at, je.entry_id
        """,
        (start, end),
    ).fetchall()
    rows: list[list[str]] = []
    for entry in entries:
        payload = _event_payload(connection, str(entry["event_id"]))
        storno = entry["type"] == "reversal"
        if storno:
            payload = _event_payload(connection, str(payload.get("reverses_event_id") or ""))
        lines = connection.execute(
            """
            SELECT jl.account_code, jl.debit_cents, jl.credit_cents, a.kind,
                   d.number AS document_number, d.service_date
            FROM journal_lines AS jl
            JOIN accounts AS a ON a.code = jl.account_code
            LEFT JOIN documents AS d ON d.id = jl.document_id
            WHERE jl.entry_id = ? ORDER BY jl.line_no
            """,
            (entry["entry_id"],),
        ).fetchall()
        if any(line["kind"] in {"vat_input", "vat_output"} for line in lines):
            raise BookkeepingError("datev_vat_lines_not_supported", 3)
        method = str((payload.get("payment") or {}).get("method") or "").lower()
        money_account = payment_accounts.get(method, FALLBACK_PAYMENT_ACCOUNT)
        counterparty = str((payload.get("counterparty") or {}).get("name") or "")
        for line in lines:
            if line["kind"] not in {"revenue", "expense"}:
                continue
            code = str(line["account_code"])
            if code not in accounts:
                raise BookkeepingError("datev_account_unmapped", 3)
            credit = int(line["credit_cents"])
            debit = int(line["debit_cents"])
            # Money account is "Konto"; it is debited when the counter line is credited.
            side = "S" if credit > 0 else "H"
            fields = [""] * len(DATEV_COLUMNS)
            fields[COL["Umsatz"]] = _amount(credit or debit)
            fields[COL["Soll-/Haben-Kennzeichen"]] = side
            fields[COL["WKZ Umsatz"]] = "EUR"
            fields[COL["Konto"]] = money_account
            fields[COL["Gegenkonto (ohne BU-Schlüssel)"]] = accounts[code]
            fields[COL["Belegdatum"]] = _ddmm(str(entry["booking_date"]))
            number = _BELEGFELD_ALLOWED.sub("-", str(line["document_number"] or ""))[:36]
            fields[COL["Belegfeld 1"]] = number
            text = ("Storno " if storno else "") + (counterparty or str(line["document_number"] or ""))
            fields[COL["Buchungstext"]] = text[:60]
            fields[COL["Festschreibung"]] = "0"
            service = str(line["service_date"] or "")
            if service:
                fields[COL["Leistungsdatum"]] = _ddmmyyyy(service)
            rows.append(fields)
    return rows


def render_extf(
    rows: Iterable[list[str]],
    *,
    start: str,
    end: str,
    fiscal_year_start: str,
    settings: dict[str, Any],
    created_at: datetime | None = None,
    title: str = "",
) -> bytes:
    created = (created_at or datetime.now(timezone.utc)).strftime("%Y%m%d%H%M%S%f")[:17]
    compact = lambda iso: iso.replace("-", "")  # noqa: E731
    header = [
        _quote("EXTF"), "700", "21", _quote("Buchungsstapel"), "13", created, "",
        _quote(""), _quote(""), _quote(""), str(settings["berater"]), str(settings["mandant"]),
        compact(fiscal_year_start), "4", compact(start), compact(end), _quote(title[:30]),
        _quote(""), "1", "0", "0", _quote("EUR"), "", _quote(""), "", "",
        _quote(str(settings["skr"])), "", "", "", _quote(""),
    ]
    assert len(header) == HEADER_FIELDS
    lines = [";".join(header), ";".join(DATEV_COLUMNS)]
    for fields in rows:
        lines.append(
            ";".join(
                _quote(value) if index in TEXT_COLUMNS and value != "" else value
                for index, value in enumerate(fields)
            )
        )
    text = "\r\n".join(lines) + "\r\n"
    return text.encode("cp1252", errors="replace")


def export_extf(
    connection: sqlite3.Connection,
    *,
    year: int,
    output: Path,
    settings: dict[str, Any],
    start: str | None = None,
    end: str | None = None,
) -> dict[str, Any]:
    """Write one EXTF Buchungsstapel file and return aggregate metadata."""

    start = start or f"{year:04d}-01-01"
    end = end or f"{year:04d}-12-31"
    try:
        start_date, end_date = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError as exc:
        raise BookkeepingError("invalid_date_range", 2) from exc
    if start_date.year != year or end_date.year != year or end_date < start_date:
        raise BookkeepingError("invalid_date_range", 2)
    target = Path(output)
    if target.is_dir():
        target = target / f"EXTF_Buchungsstapel_{start.replace('-', '')}_bis_{end.replace('-', '')}.csv"
    if target.exists():
        raise BookkeepingError("datev_output_exists", 2)
    db_settings = get_settings(connection)
    if db_settings.get("small_business") != "1":
        raise BookkeepingError("datev_export_requires_small_business", 2)
    rows = build_rows(connection, start=start, end=end, settings=settings)
    data = render_extf(
        rows,
        start=start,
        end=end,
        fiscal_year_start=f"{year:04d}-01-01",
        settings=settings,
        title=f"Buchungsstapel {year}",
    )
    issues = validate_extf(data, small_business=True)
    if issues:
        raise BookkeepingError("datev_validation_failed", 3)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
    return {"ok": True, "status": "written", "output": str(target), "rows": len(rows), "year": year}


# --------------------------------------------------------------------------
# structural validation (used for our output and, locally, the sevDesk files)


def _normalized(name: str) -> str:
    return re.sub(r"[^0-9a-z]", "", name.lower().replace("ä", "a").replace("ö", "o").replace("ü", "u").replace("ß", "ss"))


def validate_extf(data: bytes, *, small_business: bool = True) -> dict[str, int]:
    """Return issue counts for an EXTF Buchungsstapel; empty dict means valid."""

    issues: dict[str, int] = {}

    def add(code: str) -> None:
        issues[code] = issues.get(code, 0) + 1

    try:
        text = data.decode("cp1252")
    except UnicodeDecodeError:
        return {"encoding_not_cp1252": 1}
    records = list(csv.reader(io.StringIO(text, newline=""), delimiter=";", quotechar='"'))
    records = [record for record in records if record]
    if len(records) < 2:
        return {"missing_header": 1}
    header, columns, data_rows = records[0], records[1], records[2:]
    if len(header) != HEADER_FIELDS:
        add("header_field_count")
    expected_header = {0: "EXTF", 1: "700", 2: "21", 3: "Buchungsstapel", 4: "13", 13: "4"}
    for index, value in expected_header.items():
        if index >= len(header) or header[index] != value:
            add("header_value")
    for index in (12, 14, 15):
        if index >= len(header) or not re.fullmatch(r"\d{8}", header[index]):
            add("header_date")
    if len(columns) != len(DATEV_COLUMNS):
        add("column_count")
    else:
        for actual, expected in zip(columns, DATEV_COLUMNS):
            if _normalized(actual) != _normalized(expected):
                add("column_name")
    for row in data_rows:
        if len(row) != len(DATEV_COLUMNS):
            add("row_field_count")
            continue
        if not re.fullmatch(r"\d+,\d{2}", row[COL["Umsatz"]]) or row[COL["Umsatz"]] in {"0,00"}:
            add("amount_format")
        if row[COL["Soll-/Haben-Kennzeichen"]] not in {"S", "H"}:
            add("side")
        for column in ("Konto", "Gegenkonto (ohne BU-Schlüssel)"):
            if not re.fullmatch(r"\d{1,9}", row[COL[column]]):
                add("account_format")
        if not re.fullmatch(r"\d{4}", row[COL["Belegdatum"]]):
            add("belegdatum_format")
        if len(row[COL["Belegfeld 1"]]) > 36:
            add("belegfeld1_length")
        if len(row[COL["Buchungstext"]]) > 60:
            add("buchungstext_length")
        if row[COL["Festschreibung"]] not in {"", "0", "1"}:
            add("festschreibung")
        if row[COL["Leistungsdatum"]] and not re.fullmatch(r"\d{8}", row[COL["Leistungsdatum"]]):
            add("leistungsdatum_format")
        if small_business and row[COL["BU-Schlüssel"]]:
            add("bu_key_with_small_business")
    return issues
