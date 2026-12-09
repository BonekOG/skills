# EÜR Bookkeeping Architecture

## Purpose

This package records the cash movements of a German sole proprietorship and
produces an Einnahmenüberschussrechnung (EÜR). It is deliberately smaller than
a general ledger product: the supported unit is a realized business payment,
not a balance-sheet transaction.

## Boundaries

Supported:

- cash-basis revenue and expenses in EUR;
- small-business revenue under § 19 UStG;
- standard-rated revenue and expenses with separately stored VAT;
- expenses that are booked gross because input VAT is not deductible;
- immutable event ingestion, an audit log and a Z3 audit package;
- an EÜR summary as CSV, JSON and printable HTML.

Not supported in the first version:

- balance sheets, accrual accounting, payroll, VAT returns or asset
  depreciation schedules;
- a legally binding substitute for advice from a Steuerberater;
- automatic classification of every receipt. The later mailbox/OCR job must
  emit the same reviewed event contract described below.

Z3 is not the internal database format. It is the denormalized package handed
to a tax auditor (Datenüberlassung, historically Z3). The internal model stays
normalized and append-only so that the same facts can produce EÜR views and
audit tables without duplicating the source of truth.

## Configuration source

The bookkeeping CLI reads the existing invoice profile at
`~/.config/ebay-invoice-export/config.toml`. The company name, address and tax
identifier come from `[shop]`; the § 19 UStG flag comes from
`[invoice].small_business`. An optional `[bookkeeping]` section can set the
journal database path, fiscal year, or override the small-business flag. This
keeps the invoice and bookkeeping views on one business identity rather than
asking for the same master data twice.

`BOOKKEEPING_CONFIG` selects another profile path, and `--db` is an explicit
database override for tests or temporary ledgers. The profile contains no
eBay credentials; those remain in the separate `.env` file.

## Storage model

The database is a local SQLite file. Every business fact enters through an
idempotent event. A successfully imported event writes:

1. the canonical event JSON and its SHA-256 digest;
2. an immutable journal entry and at least two journal lines;
3. a document record when the event has a source document;
4. an audit-log row whose hash includes the previous row's hash.

Journal entries, journal lines and audit rows are protected by database
triggers against `UPDATE` and `DELETE`. The hash chain makes out-of-band edits
detectable. The database should still be backed up and access-controlled like
any other bookkeeping record.

Payment exports are staged in `payment_transactions` (schema migration 2,
created on first use). Staged rows are immutable and are not part of the
journal until `book-transaction` turns one row into an `expense_paid` event
with the idempotency key `payment-tx:<tx_key>`.

Money is stored as integer cents. Dates are stored as ISO calendar dates;
timestamps are UTC ISO-8601 values. Currency totals are never stored as floats.

## Accounts

The package uses a small internal chart of accounts, not DATEV SKR03/04:

| Account | Purpose | EÜR group |
| --- | --- | --- |
| 4000 | Revenue, 19 % | revenue_19 |
| 4010 | Revenue, 7 % | revenue_7 |
| 4020 | Tax-free revenue | revenue_tax_free |
| 4030 | Revenue under § 19 UStG | revenue_small_business |
| 4100 | Goods purchased | cogs |
| 4200 | Subcontractor services | services |
| 4300 | Postage and shipping | postage |
| 4400 | Sales-platform fees | fees |
| 4500 | Office supplies | office |
| 4600 | Software and IT | software |
| 4700 | Advertising | advertising |
| 4800 | Travel | travel |
| 4900 | Other operating expenses | other_expense |
| 9000 | Bank | asset |
| 9010 | Cash | asset |
| 9100 | Input VAT | vat_input |
| 9200 | Output VAT | vat_output |

The EÜR report groups by the `euer_group` field, not by the account number, so
a later chart-of-accounts adapter can be added without changing reports.

## Event contract

One JSON object is one business event; JSONL input may contain a batch. The
required version is `bookkeeper.event.v1`. The importer still accepts the
earlier `euer-bookkeeping.event.v1` identifier for already written event files.

```json
{
  "schema": "bookkeeper.event.v1",
  "event_id": "01J00000000000000000000000",
  "type": "sales_invoice_paid",
  "occurred_at": "2026-12-03T10:15:00Z",
  "source": "ebay-invoice-export",
  "source_id": "ORDER-123",
  "idempotency_key": "ebay-invoice:ORDER-123",
  "currency": "EUR",
  "counterparty": {
    "role": "customer",
    "name": "Example",
    "street": "Example Street 1",
    "postal_code": "10115",
    "city": "Berlin",
    "country": "DE"
  },
  "document": {
    "kind": "sales_invoice",
    "number": "2026-0001",
    "date": "2026-12-03",
    "service_date": "2026-12-01",
    "file": "/private/path/2026-0001.pdf",
    "sha256": "..."
  },
  "payment": {
    "method": "ebay",
    "paid_at": "2026-12-03",
    "amount_cents": 11900
  },
  "tax_case": "standard_19",
  "lines": [
    {
      "description": "Article",
      "quantity": 1,
      "gross_cents": 11900,
      "net_cents": 10000,
      "tax_cents": 1900,
      "tax_rate_bp": 1900,
      "account": "4000"
    }
  ]
}
```

Supported event types are `sales_invoice_paid` and `expense_paid`. Expense
events use the same shape with role `supplier`, a `purchase_invoice` or
`receipt` document and an expense account on each line. A tax case of
`small_business` or `no_input_vat` books the gross amount to the expense
account. `standard_19` and `standard_7` split net and VAT.

A third type, `reversal`, is a storno. It has no lines of its own: it names
the original in `reverses_event_id`, uses the idempotency key
`reversal:<event_id>`, carries `booking_date` and `reason`, and books the
original journal lines with debit and credit swapped. A replacement event for a
correction is an ordinary `sales_invoice_paid` or `expense_paid` event with
`corrects_event_id`; it is accepted only after the original was reversed.

```json
{
  "schema": "bookkeeper.event.v1",
  "event_id": "<uuid5>",
  "type": "reversal",
  "occurred_at": "2026-12-10T09:00:00Z",
  "source": "bookkeeper",
  "idempotency_key": "reversal:<original event_id>",
  "reverses_event_id": "<original event_id>",
  "booking_date": "2026-12-10",
  "reason": "Bestellung storniert"
}
```

The event's monetary lines must add up exactly. An event whose idempotency key
already exists with a different canonical payload is rejected as a conflict;
the same payload is reported as already imported. This makes retries safe.

## eBay handoff

The exporter writes a private JSONL event file after a successful PDF export
into the workflow's persistent outbox (`booking-events/pending`). The runner
imports every pending file and moves it to `booking-events/imported` only after
a clean import. The
runner never reads or reports invoice contents. The importer returns aggregate
counts only.

Stamp purchases are appended as separate `expense_paid` events. A failed or
unknown purchase must not be booked as a completed expense. Mock and dry-run
runs never write accounting events.

The event file is a replay buffer, not the accounting record. Once imported,
the SQLite journal and audit chain are authoritative.

## Z3 package

The `z3` command writes a directory or ZIP containing `index.xml`, CSV tables,
the linked source documents under `belege/`, a manifest with file hashes and,
when supplied, the official `gdpdu-01-08-2002.dtd`. The index describes
semicolon-separated UTF-8 tables with CRLF records, comma decimals and a header
row. Read
[`z3-format.md`](z3-format.md) before changing column names or table shapes.

The official DTD is not redistributed by this package. The command accepts
`--dtd PATH`; without it, the export is clearly marked incomplete for an
actual audit handover. This keeps the package usable while respecting the
standard's distribution terms.

## Future mailbox and OCR job

The mailbox job is intentionally outside the first implementation. It should:

1. read only a dedicated, pre-filtered mailbox;
2. preserve the original attachment unchanged and compute its SHA-256;
3. extract text with an OCR engine, then ask a person to confirm supplier,
   date, amount, tax and expense account;
4. emit an `expense_paid` event with the original file path and hash;
5. call the same idempotent importer used by the eBay workflow.

OCR output must never post silently. A wrong expense classification is harder
to detect after printing than before booking.

## Operational expectations

- Run one importer at a time. SQLite's write lock and the event table protect
  against duplicate business events, not against two independent manual
  adjustments.
- Back up the database together with the source documents.
- Keep the database and document paths private. Command output is aggregate
  only.
- Before deleting an event buffer or an export, verify that the journal and
  audit chain contain the corresponding event.
