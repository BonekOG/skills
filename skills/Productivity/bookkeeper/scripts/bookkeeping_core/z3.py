"""GDPdU/GoBD Z3 audit package export."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import shutil
import sqlite3
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path, PurePosixPath
from typing import Any

from .db import BookkeepingError, get_settings


DTD_FILE_NAME = "gdpdu-01-08-2002.dtd"
INDEX_FILE_NAME = "index.xml"
MANIFEST_FILE_NAME = "manifest.json"
MANIFEST_SCHEMA = "bookkeeper.z3.manifest.v1"
MISSING_DTD_WARNING = "official_dtd_missing"


@dataclass(frozen=True)
class Column:
    """One exported CSV column and its GDPdU datatype."""

    name: str
    description: str
    datatype: str = "text"
    value_kind: str = "text"
    accuracy: int = 2


@dataclass(frozen=True)
class ForeignKey:
    """A column reference to another exported table."""

    column: str
    references: str


@dataclass(frozen=True)
class Table:
    """Definition for one GDPdU VariableLength CSV table."""

    filename: str
    name: str
    description: str
    primary_keys: tuple[str, ...]
    columns: tuple[Column, ...]
    foreign_keys: tuple[ForeignKey, ...] = ()


TABLES: tuple[Table, ...] = (
    Table(
        filename="belege.csv",
        name="belege",
        description="Belege und Quelldokumente",
        primary_keys=("beleg_id",),
        columns=(
            Column("beleg_id", "Stabile Beleg-ID"),
            Column("belegnummer", "Belegnummer"),
            Column("belegart", "Belegart"),
            Column("belegdatum", "Belegdatum", "date"),
            Column("leistungsdatum", "Leistungsdatum", "date"),
            Column("geschaeftspartner_rolle", "Rolle des Geschäftspartners"),
            Column("geschaeftspartner_name", "Name des Geschäftspartners"),
            Column("strasse", "Straße"),
            Column("postleitzahl", "Postleitzahl"),
            Column("ort", "Ort"),
            Column("land", "Ländercode"),
            Column("ust_id", "USt-IdNr. des Geschäftspartners"),
            Column("dateiname", "Dateiname des Quelldokuments"),
            Column("sha256", "SHA-256 des Quelldokuments"),
            Column("quelle", "Herkunftssystem"),
            Column("quellen_id", "ID im Herkunftssystem"),
            Column("erstellt_am", "Importzeitpunkt UTC"),
        ),
    ),
    Table(
        filename="konten.csv",
        name="konten",
        description="Kontenplan",
        primary_keys=("konto_id",),
        columns=(
            Column("konto_id", "Stabile Konto-ID"),
            Column("kontonummer", "Kontonummer"),
            Column("kontobezeichnung", "Kontobezeichnung"),
            Column("kontotyp", "Kontentyp"),
            Column("euer_gruppe", "EÜR-Gruppe"),
        ),
    ),
    Table(
        filename="buchungen.csv",
        name="buchungen",
        description="Buchungen aus dem unveränderlichen Journal",
        primary_keys=("buchung_id",),
        columns=(
            Column("buchung_id", "Journal-ID"),
            Column("event_id", "Ereignis-ID"),
            Column("buchungsdatum", "Buchungsdatum", "date"),
            Column("geschaeftsfall", "Geschäftsfall"),
            Column("quelle", "Herkunftssystem"),
            Column("quellen_id", "ID im Herkunftssystem"),
            Column("waehrung", "Währung"),
            Column("betrag_netto", "Nettobetrag in EUR", "numeric", "money"),
            Column("ust_betrag", "Umsatzsteuerbetrag in EUR", "numeric", "money"),
            Column("betrag_brutto", "Bruttobetrag in EUR", "numeric", "money"),
            Column("steuerfall", "Steuerfall"),
            Column("importiert_am", "Importzeitpunkt UTC"),
        ),
    ),
    Table(
        filename="buchungszeilen.csv",
        name="buchungszeilen",
        description="Soll- und Haben-Zeilen der Buchungen",
        primary_keys=("buchungszeile_id",),
        columns=(
            Column("buchungszeile_id", "Stabile Buchungszeilen-ID"),
            Column("buchung_id", "Journal-ID"),
            Column("position", "Zeilennummer", "numeric", "integer", 0),
            Column("konto_id", "Stabile Konto-ID"),
            Column("soll_haben", "Soll- oder Haben-Kennzeichen"),
            Column("betrag_netto", "Zeilenbetrag netto in EUR", "numeric", "money"),
            Column(
                "ust_satz_prozent",
                "Umsatzsteuersatz in Prozent",
                "numeric",
                "basis_points",
            ),
            Column("ust_betrag", "Umsatzsteuerbetrag in EUR", "numeric", "money"),
            Column("betrag_brutto", "Zeilenbetrag brutto in EUR", "numeric", "money"),
            Column("beschreibung", "Buchungsbeschreibung"),
        ),
        foreign_keys=(
            ForeignKey("buchung_id", "buchungen"),
            ForeignKey("konto_id", "konten"),
        ),
    ),
    Table(
        filename="beleg_buchung.csv",
        name="beleg_buchung",
        description="Zuordnung von Belegen zu Buchungen",
        primary_keys=("beleg_id", "buchung_id"),
        columns=(
            Column("beleg_id", "Stabile Beleg-ID"),
            Column("buchung_id", "Journal-ID"),
            Column("zuordnung_typ", "Typ der Belegzuordnung"),
        ),
        foreign_keys=(
            ForeignKey("beleg_id", "belege"),
            ForeignKey("buchung_id", "buchungen"),
        ),
    ),
    Table(
        filename="stammdaten.csv",
        name="stammdaten",
        description="Anwendungseinstellungen und Stammdaten",
        primary_keys=("stammdaten_id",),
        columns=(
            Column("stammdaten_id", "Stabile Stammdaten-ID"),
            Column("kategorie", "Stammdatenkategorie"),
            Column("schluessel", "Einstellungsschlüssel"),
            Column("wert", "Einstellungswert"),
            Column("wert_typ", "Werttyp"),
            Column("gueltig_ab", "Gültig ab", "date"),
        ),
    ),
)


def _year_bounds(year: int) -> tuple[str, str]:
    if isinstance(year, bool) or not isinstance(year, int) or not 1 <= year <= 9999:
        raise BookkeepingError("invalid_export_year", 2)
    return f"{year:04d}-01-01", f"{year + 1:04d}-01-01"


def _document_filename(original_path: object) -> str:
    value = str(original_path or "").replace("\\", "/")
    return PurePosixPath(value).name


def _package_document_name(document_id: object, original_path: object) -> str:
    name = _document_filename(original_path)
    if not name:
        return ""
    return f"belege/document-{document_id}__{name}"


def _event_totals(
    payload_json: object, journal_lines: Sequence[sqlite3.Row]
) -> tuple[int, int, int, str]:
    """Return net, VAT, gross cents and tax case without floating-point arithmetic."""

    try:
        payload = json.loads(str(payload_json))
        event_lines = payload["lines"]
        net_cents = sum(int(line["net_cents"]) for line in event_lines)
        tax_cents = sum(int(line["tax_cents"]) for line in event_lines)
        gross_cents = sum(int(line["gross_cents"]) for line in event_lines)
        tax_case = str(payload["tax_case"])
        if net_cents < 0 or tax_cents < 0 or gross_cents != net_cents + tax_cents:
            raise ValueError
        return net_cents, tax_cents, gross_cents, tax_case
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        debits = sum(int(line["debit_cents"]) for line in journal_lines)
        credits = sum(int(line["credit_cents"]) for line in journal_lines)
        gross_cents = max(debits, credits)
        net_cents = sum(
            int(line["debit_cents"] or line["credit_cents"])
            for line in journal_lines
            if str(line["account_kind"]) in {"revenue", "expense"}
        )
        tax_cents = sum(
            int(line["debit_cents"] or line["credit_cents"])
            for line in journal_lines
            if str(line["account_kind"]) in {"vat_input", "vat_output"}
        )
        tax_case = str(journal_lines[0]["tax_case"]) if journal_lines else ""
        return net_cents, tax_cents, gross_cents, tax_case


def _table_rows(
    connection: sqlite3.Connection, year: int
) -> dict[str, list[dict[str, Any]]]:
    start, end = _year_bounds(year)

    documents = connection.execute(
        """
        SELECT d.id,
               d.number AS belegnummer,
               d.kind AS belegart,
               d.document_date AS belegdatum,
               d.service_date AS leistungsdatum,
               d.original_path AS originalpfad,
               d.sha256 AS sha256,
               d.source AS quelle,
               d.source_id AS quellen_id,
               d.created_at AS erstellt_am,
               ev.payload_json AS payload_json
        FROM documents AS d
        JOIN journal_lines AS jl ON jl.document_id = d.id
        JOIN journal_entries AS je ON je.entry_id = jl.entry_id
        JOIN events AS ev ON ev.event_id = je.event_id
        WHERE je.booking_date >= ? AND je.booking_date < ?
        GROUP BY d.id
        ORDER BY d.document_date, d.id
        """,
        (start, end),
    ).fetchall()
    accounts = connection.execute(
        """
        SELECT code, name, kind, euer_group
        FROM accounts
        ORDER BY sort_order, code
        """
    ).fetchall()
    journal_lines = connection.execute(
        """
        SELECT jl.line_id,
               jl.entry_id,
               jl.line_no,
               jl.account_code,
               a.kind AS account_kind,
               jl.debit_cents,
               jl.credit_cents,
               jl.tax_rate_bp,
               jl.tax_case,
               jl.document_id,
               jl.memo
        FROM journal_lines AS jl
        JOIN journal_entries AS je ON je.entry_id = jl.entry_id
        JOIN accounts AS a ON a.code = jl.account_code
        WHERE je.booking_date >= ? AND je.booking_date < ?
        ORDER BY je.booking_date, jl.entry_id, jl.line_no
        """,
        (start, end),
    ).fetchall()
    lines_by_entry: dict[str, list[sqlite3.Row]] = {}
    for line in journal_lines:
        lines_by_entry.setdefault(str(line["entry_id"]), []).append(line)

    entries = connection.execute(
        """
        SELECT je.entry_id AS buchung_id,
               je.event_id,
               je.booking_date AS buchungsdatum,
               je.description AS geschaeftsfall,
               ev.source AS quelle,
               ev.source_id AS quellen_id,
               ev.payload_json,
               ev.imported_at AS importiert_am
        FROM journal_entries AS je
        JOIN events AS ev ON ev.event_id = je.event_id
        WHERE je.booking_date >= ? AND je.booking_date < ?
        ORDER BY je.booking_date, je.entry_id
        """,
        (start, end),
    ).fetchall()
    settings = get_settings(connection)

    belege = []
    for row in documents:
        try:
            payload = json.loads(str(row["payload_json"] or "{}"))
        except (TypeError, ValueError, json.JSONDecodeError):
            payload = {}
        counterparty = payload.get("counterparty") if isinstance(payload, dict) else {}
        if not isinstance(counterparty, dict):
            counterparty = {}
        package_name = _package_document_name(row["id"], row["originalpfad"])
        source_path = str(row["originalpfad"] or "")
        if not source_path or not Path(source_path).is_file():
            package_name = ""
        belege.append(
            {
                "beleg_id": f"document:{row['id']}",
                "belegnummer": row["belegnummer"],
                "belegart": row["belegart"],
                "belegdatum": row["belegdatum"],
                "leistungsdatum": row["leistungsdatum"] or "",
                "geschaeftspartner_rolle": str(counterparty.get("role") or ""),
                "geschaeftspartner_name": str(counterparty.get("name") or ""),
                "strasse": str(counterparty.get("street") or ""),
                "postleitzahl": str(counterparty.get("postal_code") or ""),
                "ort": str(counterparty.get("city") or ""),
                "land": str(counterparty.get("country") or ""),
                "ust_id": str(counterparty.get("vat_id") or ""),
                "dateiname": package_name,
                "sha256": row["sha256"],
                "quelle": row["quelle"],
                "quellen_id": row["quellen_id"],
                "erstellt_am": row["erstellt_am"],
                "_source_path": source_path,
            }
        )
    konten = [
        {
            "konto_id": f"account:{row['code']}",
            "kontonummer": row["code"],
            "kontobezeichnung": row["name"],
            "kontotyp": row["kind"],
            "euer_gruppe": row["euer_group"],
        }
        for row in accounts
    ]

    buchungen: list[dict[str, Any]] = []
    for row in entries:
        entry_id = str(row["buchung_id"])
        entry_lines = lines_by_entry.get(entry_id, [])
        net_cents, tax_cents, gross_cents, tax_case = _event_totals(
            row["payload_json"], entry_lines
        )
        buchungen.append(
            {
                "buchung_id": entry_id,
                "event_id": row["event_id"],
                "buchungsdatum": row["buchungsdatum"],
                "geschaeftsfall": row["geschaeftsfall"],
                "quelle": row["quelle"],
                "quellen_id": row["quellen_id"],
                "waehrung": "EUR",
                "betrag_netto": net_cents,
                "ust_betrag": tax_cents,
                "betrag_brutto": gross_cents,
                "steuerfall": tax_case,
                "importiert_am": row["importiert_am"],
            }
        )

    buchungszeilen: list[dict[str, Any]] = []
    document_entries: set[tuple[str, str]] = set()
    for row in journal_lines:
        booked_cents = int(row["debit_cents"] or row["credit_cents"])
        is_vat = str(row["account_kind"]) in {"vat_input", "vat_output"}
        net_cents = 0 if is_vat else booked_cents
        tax_cents = booked_cents if is_vat else 0
        buchungszeilen.append(
            {
                "buchungszeile_id": f"journal-line:{row['line_id']}",
                "buchung_id": row["entry_id"],
                "position": int(row["line_no"]),
                "konto_id": f"account:{row['account_code']}",
                "soll_haben": "S" if int(row["debit_cents"]) > 0 else "H",
                "betrag_netto": net_cents,
                "ust_satz_prozent": int(row["tax_rate_bp"]),
                "ust_betrag": tax_cents,
                "betrag_brutto": net_cents + tax_cents,
                "beschreibung": row["memo"] or "",
            }
        )
        if row["document_id"] is not None:
            document_entries.add(
                (f"document:{row['document_id']}", str(row["entry_id"]))
            )

    stammdaten = []
    for key, value in settings.items():
        if key.startswith("company_") or key in {"tax_id", "vat_id"}:
            category = "unternehmen"
        elif key in {"fiscal_year", "small_business"}:
            category = "export"
        else:
            category = "einstellung"
        stammdaten.append(
            {
                "stammdaten_id": f"setting:{key}",
                "kategorie": category,
                "schluessel": key,
                "wert": value,
                "wert_typ": (
                    "boolean"
                    if key == "small_business"
                    else "integer"
                    if key == "fiscal_year"
                    else "text"
                ),
                "gueltig_ab": f"{year:04d}-01-01",
            }
        )

    return {
        "belege.csv": belege,
        "konten.csv": konten,
        "buchungen.csv": buchungen,
        "buchungszeilen.csv": buchungszeilen,
        "beleg_buchung.csv": [
            {
                "beleg_id": beleg_id,
                "buchung_id": buchung_id,
                "zuordnung_typ": "source_document",
            }
            for beleg_id, buchung_id in sorted(document_entries)
        ],
        "stammdaten.csv": stammdaten,
    }


def _format_decimal(value: object, scale: int) -> str:
    decimal_value = Decimal(int(value)) / (Decimal(10) ** scale)
    return format(decimal_value, ".2f").replace(".", ",")


def _format_cell(value: object, column: Column) -> str:
    if value is None:
        return ""
    if column.datatype == "date":
        text = str(value)
        if not text:
            return ""
        try:
            parsed = datetime.strptime(text, "%Y-%m-%d")
        except ValueError:
            return text
        return parsed.strftime("%Y-%m-%d")
    if column.value_kind == "money":
        return _format_decimal(value, 2)
    if column.value_kind == "basis_points":
        return _format_decimal(value, 2)
    return str(value)


def _write_csv(path: Path, table: Table, rows: Iterable[Mapping[str, object]]) -> None:
    output = io.StringIO(newline="")
    writer = csv.writer(
        output,
        delimiter=";",
        quotechar='"',
        quoting=csv.QUOTE_MINIMAL,
        lineterminator="\r\n",
    )
    writer.writerow(column.name for column in table.columns)
    for row in rows:
        writer.writerow(
            _format_cell(row.get(column.name), column)
            for column in table.columns
        )
    path.write_bytes(output.getvalue().encode("utf-8"))


def _append_type(parent: ET.Element, column: Column) -> None:
    if column.datatype == "date":
        date_element = ET.SubElement(parent, "Date")
        ET.SubElement(date_element, "Format").text = "YYYY-MM-DD"
    elif column.datatype == "numeric":
        numeric_element = ET.SubElement(parent, "Numeric")
        ET.SubElement(numeric_element, "Accuracy").text = str(column.accuracy)
    else:
        ET.SubElement(parent, "AlphaNumeric")


def _index_root(year: int, settings: Mapping[str, str]) -> ET.Element:
    root = ET.Element("DataSet")
    ET.SubElement(root, "Version").text = f"{year:04d}.1"
    company_name = settings.get("company_name", "").strip()
    if company_name:
        data_supplier = ET.SubElement(root, "DataSupplier")
        ET.SubElement(data_supplier, "Name").text = company_name
        location = " ".join(
            part
            for part in (
                settings.get("company_postal_code", "").strip(),
                settings.get("company_city", "").strip(),
            )
            if part
        )
        if settings.get("company_country", "").strip():
            location = f"{location}, {settings['company_country'].strip()}" if location else settings["company_country"].strip()
        ET.SubElement(data_supplier, "Location").text = location
        ET.SubElement(data_supplier, "Comment").text = f"EUR Z3 export, tax year {year:04d}"
    media = ET.SubElement(root, "Media")
    ET.SubElement(media, "Name").text = f"Z3-Geschäftsjahr-{year:04d}"

    for table in TABLES:
        table_element = ET.SubElement(media, "Table")
        ET.SubElement(table_element, "URL").text = table.filename
        ET.SubElement(table_element, "Name").text = table.name
        ET.SubElement(table_element, "Description").text = table.description
        ET.SubElement(table_element, "UTF8")
        ET.SubElement(table_element, "DecimalSymbol").text = ","
        ET.SubElement(table_element, "DigitGroupingSymbol").text = "."
        range_element = ET.SubElement(table_element, "Range")
        ET.SubElement(range_element, "From").text = "2"

        variable_length = ET.SubElement(table_element, "VariableLength")
        ET.SubElement(variable_length, "ColumnDelimiter").text = ";"
        ET.SubElement(variable_length, "RecordDelimiter").text = "__GDPDU_CRLF__"
        ET.SubElement(variable_length, "TextEncapsulator").text = '"'

        columns_by_name = {column.name: column for column in table.columns}
        for key_name in table.primary_keys:
            key_element = ET.SubElement(variable_length, "VariablePrimaryKey")
            column = columns_by_name[key_name]
            ET.SubElement(key_element, "Name").text = column.name
            ET.SubElement(key_element, "Description").text = column.description
            _append_type(key_element, column)

        for column in table.columns:
            if column.name in table.primary_keys:
                continue
            column_element = ET.SubElement(variable_length, "VariableColumn")
            ET.SubElement(column_element, "Name").text = column.name
            ET.SubElement(column_element, "Description").text = column.description
            _append_type(column_element, column)

        for foreign_key in table.foreign_keys:
            foreign_key_element = ET.SubElement(variable_length, "ForeignKey")
            ET.SubElement(foreign_key_element, "Name").text = foreign_key.column
            ET.SubElement(foreign_key_element, "References").text = foreign_key.references

    return root


def _write_index(path: Path, year: int, settings: Mapping[str, str]) -> None:
    root = _index_root(year, settings)
    ET.indent(root, space="  ")
    xml_body = ET.tostring(root, encoding="unicode", short_empty_elements=True)
    xml_body = xml_body.replace("__GDPDU_CRLF__", "&#13;&#10;")
    document = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<!DOCTYPE DataSet SYSTEM "{DTD_FILE_NAME}">\n'
        f"{xml_body}\n"
    )
    path.write_bytes(document.encode("utf-8"))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_documents(
    stage: Path, rows: Sequence[dict[str, Any]]
) -> tuple[list[str], int, int, list[str]]:
    """Copy linked source documents without opening or decoding them."""

    copied: list[str] = []
    missing = 0
    warnings: set[str] = set()
    for row in rows:
        source = str(row.pop("_source_path", "") or "")
        relative = str(row.get("dateiname") or "")
        if not source:
            continue
        if not relative:
            missing += 1
            warnings.add("document_missing")
            continue
        source_path = Path(source)
        if not source_path.is_file():
            missing += 1
            row["dateiname"] = ""
            warnings.add("document_missing")
            continue
        target = stage / relative
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source_path, target)
        except OSError:
            missing += 1
            row["dateiname"] = ""
            warnings.add("document_unreadable")
            continue
        expected = str(row.get("sha256") or "").lower()
        if expected and _sha256(target) != expected:
            target.unlink(missing_ok=True)
            missing += 1
            row["dateiname"] = ""
            warnings.add("document_hash_mismatch")
            continue
        copied.append(relative)
    return copied, len(copied), missing, sorted(warnings)


def _normalized_generated_at(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc).replace(microsecond=0)
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc).replace(microsecond=0)
    return value.astimezone(timezone.utc).replace(microsecond=0)


def _write_manifest(
    path: Path,
    *,
    year: int,
    generated_at: datetime,
    files: Sequence[str],
    dtd_included: bool,
    warning_codes: Sequence[str],
) -> None:
    messages = {
        MISSING_DTD_WARNING: (
            "The official gdpdu-01-08-2002.dtd was not supplied; "
            "the package is incomplete for an audit handover."
        ),
        "document_missing": "A linked source document was missing or unavailable.",
        "document_unreadable": "A linked source document could not be copied.",
        "document_hash_mismatch": (
            "A linked source document did not match its recorded SHA-256 and was omitted."
        ),
    }
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "year": year,
        "generated_at": generated_at.isoformat().replace("+00:00", "Z"),
        "ok": not warning_codes,
        "dtd_included": dtd_included,
        "files": {name: _sha256(path.parent / name) for name in files},
        "warnings": [
            {
                "code": code,
                "message": messages.get(code, code),
            }
            for code in warning_codes
        ],
    }
    path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _stage_package(
    stage: Path,
    *,
    connection: sqlite3.Connection,
    year: int,
    dtd: Path | None,
    generated_at: datetime,
) -> tuple[list[str], int, bool, list[str], int, int]:
    rows_by_file = _table_rows(connection, year)
    tables_by_file = {table.filename: table for table in TABLES}
    file_names: list[str] = []

    document_files, documents_included, documents_missing, document_warnings = _copy_documents(
        stage, rows_by_file["belege.csv"]
    )

    for table in TABLES:
        _write_csv(stage / table.filename, table, rows_by_file[table.filename])
        file_names.append(table.filename)
    _write_index(stage / INDEX_FILE_NAME, year, get_settings(connection))
    file_names.append(INDEX_FILE_NAME)

    dtd_included = dtd is not None
    if dtd is not None:
        try:
            shutil.copyfile(dtd, stage / DTD_FILE_NAME)
        except OSError as exc:
            raise BookkeepingError("dtd_read_failed", 2) from exc
        file_names.append(DTD_FILE_NAME)

    file_names.extend(document_files)
    file_names.sort()
    warning_codes = [] if dtd_included else [MISSING_DTD_WARNING]
    warning_codes.extend(document_warnings)
    _write_manifest(
        stage / MANIFEST_FILE_NAME,
        year=year,
        generated_at=generated_at,
        files=file_names,
        dtd_included=dtd_included,
        warning_codes=warning_codes,
    )

    expected_files = set(tables_by_file)
    if set(rows_by_file) != expected_files:
        raise BookkeepingError("z3_table_mismatch", 6)
    row_count = sum(len(rows_by_file[table.filename]) for table in TABLES)
    return (
        file_names,
        row_count,
        dtd_included and not document_warnings,
        warning_codes,
        documents_included,
        documents_missing,
    )


def _publish_zip(stage: Path, output: Path, file_names: Sequence[str]) -> None:
    handle, temporary_name = tempfile.mkstemp(
        prefix=f".{output.name}.", suffix=".tmp", dir=output.parent
    )
    os.close(handle)
    temporary_path = Path(temporary_name)
    try:
        with zipfile.ZipFile(
            temporary_path, mode="w", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            for name in [*file_names, MANIFEST_FILE_NAME]:
                archive.write(stage / name, arcname=name)
        os.replace(temporary_path, output)
    finally:
        temporary_path.unlink(missing_ok=True)


def export_package(
    conn: sqlite3.Connection,
    *,
    year: int,
    output: Path,
    dtd: Path | None = None,
    generated_at: datetime | None = None,
) -> dict[str, Any]:
    """Write a privacy-safe GDPdU/GoBD audit package and return aggregate metadata."""

    _year_bounds(year)
    target = Path(output)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise BookkeepingError("z3_output_exists", 2)
    if dtd is not None and not dtd.is_file():
        raise BookkeepingError("dtd_not_found", 2)

    generated = _normalized_generated_at(generated_at)
    stage = Path(tempfile.mkdtemp(prefix=f".{target.name}.", dir=target.parent))
    try:
        (
            file_names,
            row_count,
            handover_ready,
            warning_codes,
            documents_included,
            documents_missing,
        ) = _stage_package(
            stage,
            connection=conn,
            year=year,
            dtd=dtd,
            generated_at=generated,
        )
        is_zip = target.suffix.lower() == ".zip"
        if is_zip:
            _publish_zip(stage, target, file_names)
            manifest_path = f"{target}!/{MANIFEST_FILE_NAME}"
        else:
            os.replace(stage, target)
            manifest_path = str(target / MANIFEST_FILE_NAME)

        return {
            "ok": handover_ready,
            "year": year,
            "output": str(target),
            "table_count": len(TABLES),
            "row_count": row_count,
            "dtd_included": MISSING_DTD_WARNING not in warning_codes,
            "documents_included": documents_included,
            "documents_missing": documents_missing,
            "manifest_path": manifest_path,
            "warning_codes": warning_codes,
            "files": [name for name in file_names if not name.startswith("belege/")],
        }
    finally:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
