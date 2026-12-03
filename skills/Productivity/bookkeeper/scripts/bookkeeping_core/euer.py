"""Cash-basis EÜR aggregation and report rendering."""

from __future__ import annotations

import csv
import html
import io
import json
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Any

from .db import BookkeepingError, get_settings
from .money import format_eur


def _monthly_rows() -> dict[str, dict[str, int]]:
    return defaultdict(lambda: {"revenue_cents": 0, "expenses_cents": 0, "profit_cents": 0})


def build_report(connection: sqlite3.Connection, year: int) -> dict[str, Any]:
    """Build an integer-cent EÜR report from journal lines in one calendar year."""

    start = f"{year:04d}-01-01"
    end = f"{year + 1:04d}-01-01"
    rows = connection.execute(
        """
        SELECT substr(je.booking_date, 1, 7) AS month,
               a.code AS account_code,
               a.name AS account_name,
               a.euer_group AS euer_group,
               a.kind AS account_kind,
               SUM(jl.debit_cents) AS debit_cents,
               SUM(jl.credit_cents) AS credit_cents
        FROM journal_lines AS jl
        JOIN journal_entries AS je ON je.entry_id = jl.entry_id
        JOIN accounts AS a ON a.code = jl.account_code
        WHERE je.booking_date >= ? AND je.booking_date < ?
          AND a.kind IN ('revenue', 'expense')
        GROUP BY month, a.code, a.name, a.euer_group, a.kind
        ORDER BY a.sort_order, month
        """,
        (start, end),
    ).fetchall()

    groups: dict[str, dict[str, Any]] = {}
    accounts: dict[str, dict[str, Any]] = {}
    months = _monthly_rows()
    revenue_cents = 0
    expenses_cents = 0

    for row in rows:
        group_name = str(row["euer_group"])
        account_code = str(row["account_code"])
        account_name = str(row["account_name"])
        account_kind = str(row["account_kind"])
        month = str(row["month"])
        debit = int(row["debit_cents"] or 0)
        credit = int(row["credit_cents"] or 0)
        if account_kind == "revenue":
            amount = credit - debit
            revenue_cents += amount
            months[month]["revenue_cents"] += amount
        elif account_kind == "expense":
            amount = debit - credit
            expenses_cents += amount
            months[month]["expenses_cents"] += amount
        else:
            continue

        group = groups.setdefault(
            group_name,
            {
                "group": group_name,
                    "section": "revenue" if account_kind == "revenue" else "expenses",
                "total_cents": 0,
                "accounts": [],
            },
        )
        group["total_cents"] += amount
        account = accounts.setdefault(
            account_code,
            {
                "code": account_code,
                "name": account_name,
                "euer_group": group_name,
                "section": group["section"],
                "total_cents": 0,
                "months": [],
            },
        )
        account["total_cents"] += amount
        account["months"].append({"month": month, "amount_cents": amount})
        group["accounts"].append({"code": account_code, "amount_cents": amount, "month": month})

    # Fold repeating month/account rows into the stable report objects.
    for group in groups.values():
        collapsed: dict[str, dict[str, Any]] = {}
        for item in group["accounts"]:
            code = item["code"]
            entry = collapsed.setdefault(
                code,
                {
                    "code": code,
                    "name": accounts[code]["name"],
                    "total_cents": 0,
                    "months": [],
                },
            )
            entry["total_cents"] += item["amount_cents"]
            entry["months"].append(
                {"month": item["month"], "amount_cents": item["amount_cents"]}
            )
        group["accounts"] = list(collapsed.values())

    month_rows: list[dict[str, Any]] = []
    for month, amounts in sorted(months.items()):
        amounts["profit_cents"] = amounts["revenue_cents"] - amounts["expenses_cents"]
        month_rows.append({"month": month, **amounts})

    settings = get_settings(connection)
    return {
        "schema": "bookkeeper.euer.v1",
        "year": year,
        "currency": "EUR",
        "basis": "cash",
        "company": {
            "name": settings.get("company_name", ""),
            "street": settings.get("company_street", ""),
            "postal_code": settings.get("company_postal_code", ""),
            "city": settings.get("company_city", ""),
            "country": settings.get("company_country", ""),
            "tax_id": settings.get("tax_id", ""),
            "vat_id": settings.get("vat_id", ""),
            "small_business": settings.get("small_business") == "1",
        },
        "revenue_cents": revenue_cents,
        "expenses_cents": expenses_cents,
        "profit_cents": revenue_cents - expenses_cents,
        "groups": sorted(groups.values(), key=lambda item: item["group"]),
        "accounts": sorted(accounts.values(), key=lambda item: item["code"]),
        "months": month_rows,
    }


def render_json(report: dict[str, Any]) -> str:
    """Render an EÜR report as UTF-8 JSON."""

    return json.dumps(report, ensure_ascii=False, indent=2) + "\n"


def render_csv(report: dict[str, Any]) -> str:
    """Render a stable long-form CSV report with all money values in cents."""

    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(
        ["section", "euer_group", "account_code", "account_name", "month", "amount_cents"]
    )
    for group in report["groups"]:
        for account in group["accounts"]:
            for month in account["months"]:
                writer.writerow(
                    [
                        group["section"],
                        group["group"],
                        account["code"],
                        account["name"],
                        month["month"],
                        month["amount_cents"],
                    ]
                )
    writer.writerow(["total", "", "", "Revenue", "", report["revenue_cents"]])
    writer.writerow(["total", "", "", "Expenses", "", report["expenses_cents"]])
    writer.writerow(["total", "", "", "Profit", "", report["profit_cents"]])
    return output.getvalue()


def render_html(report: dict[str, Any]) -> str:
    """Render a printable, self-contained HTML EÜR."""

    company = report["company"]
    group_rows: list[str] = []
    for group in report["groups"]:
        for account in group["accounts"]:
            group_rows.append(
                "<tr>"
                f"<td>{html.escape(group['section'])}</td>"
                f"<td>{html.escape(group['group'])}</td>"
                f"<td>{html.escape(account['code'])}</td>"
                f"<td>{html.escape(account['name'])}</td>"
                f"<td class=\"money\">{format_eur(account['total_cents'])} €</td>"
                "</tr>"
            )
    month_rows = "".join(
        "<tr>"
        f"<td>{html.escape(month['month'])}</td>"
        f"<td class=\"money\">{format_eur(month['revenue_cents'])} €</td>"
        f"<td class=\"money\">{format_eur(month['expenses_cents'])} €</td>"
        f"<td class=\"money\">{format_eur(month['profit_cents'])} €</td>"
        "</tr>"
        for month in report["months"]
    )
    return f"""<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>EÜR {report['year']}</title>
<style>
@page {{ size: A4; margin: 16mm; }}
body {{ font: 10.5pt/1.35 Arial, sans-serif; color: #111; max-width: 920px; margin: 0 auto; }}
h1 {{ font-size: 20pt; margin: 0 0 4mm; }}
h2 {{ font-size: 13pt; margin-top: 7mm; border-bottom: 1px solid #888; padding-bottom: 1mm; }}
.meta {{ color: #444; margin-bottom: 6mm; }}
.summary {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 4mm; margin: 5mm 0; }}
.summary div {{ border: 1px solid #aaa; padding: 4mm; }}
.summary strong {{ display: block; font-size: 15pt; margin-top: 1mm; }}
table {{ width: 100%; border-collapse: collapse; margin: 3mm 0 6mm; }}
th, td {{ border-bottom: 1px solid #ccc; padding: 2mm; text-align: left; }}
th {{ background: #eee; }}
.money {{ text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }}
.note {{ color: #555; font-size: 9pt; margin-top: 8mm; }}
@media print {{ body {{ max-width: none; }} .no-print {{ display: none; }} }}
</style>
</head>
<body>
<h1>Einnahmenüberschussrechnung {report['year']}</h1>
<div class="meta">
{html.escape(company.get('name', '')) or 'Unternehmen'} · Steuernummer: {html.escape(company.get('tax_id', '')) or '—'}
 · USt-IdNr.: {html.escape(company.get('vat_id', '')) or '—'}
<br>{html.escape(' '.join(part for part in (company.get('street', ''), company.get('postal_code', ''), company.get('city', ''), company.get('country', '')) if part))}
</div>
<div class="summary">
<div>Einnahmen<strong class="money">{format_eur(report['revenue_cents'])} €</strong></div>
<div>Ausgaben<strong class="money">{format_eur(report['expenses_cents'])} €</strong></div>
<div>Gewinn<strong class="money">{format_eur(report['profit_cents'])} €</strong></div>
</div>
<h2>Kontenübersicht</h2>
<table>
<thead><tr><th>Bereich</th><th>EÜR-Gruppe</th><th>Konto</th><th>Bezeichnung</th><th class="money">Betrag</th></tr></thead>
<tbody>{''.join(group_rows) or '<tr><td colspan="5">Keine Buchungen im Geschäftsjahr.</td></tr>'}</tbody>
</table>
<h2>Monatsübersicht</h2>
<table>
<thead><tr><th>Monat</th><th class="money">Einnahmen</th><th class="money">Ausgaben</th><th class="money">Gewinn</th></tr></thead>
<tbody>{month_rows or '<tr><td colspan="4">Keine Buchungen im Geschäftsjahr.</td></tr>'}</tbody>
</table>
<p class="note">Zahlungsbasierte Auswertung (Einnahmenüberschussrechnung). Beträge in Euro.</p>
</body>
</html>
"""


def write_report(report: dict[str, Any], format_name: str, output_path: str) -> None:
    """Render and write an EÜR report to stdout or a file."""

    renderers = {"csv": render_csv, "json": render_json, "html": render_html}
    if format_name not in renderers:
        raise BookkeepingError("unsupported_report_format", 2)
    rendered = renderers[format_name](report)
    if output_path == "-":
        print(rendered, end="")
        return
    path = Path(output_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rendered, encoding="utf-8", newline="")
    except OSError as exc:
        raise BookkeepingError("report_write_failed", 2) from exc
