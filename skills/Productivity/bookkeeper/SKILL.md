---
name: bookkeeper
description: Use when recording cash-basis business income and expenses for a German sole proprietorship, importing the eBay and stamp workflow events, reversing or correcting a booking, staging bank/PayPal/eBay payment exports, producing an EÜR report, a DATEV EXTF export or a Z3/GoBD audit package, or making and restoring an encrypted backup.
disable-model-invocation: true
compatibility: Requires python3.
---

# Bookkeeper

This package keeps a private, append-only SQLite journal for a cash-basis
Einnahmenüberschussrechnung. It accepts reviewed business events, produces a
printable EÜR summary, and packages the same facts for a tax-audit data handover
(historically called Z3).

It is not a certified accounting system, a tax return, a VAT return, or a
substitute for a Steuerberater. Use the output as a structured working record
and have the treatment reviewed where the law or the individual case requires
it.

## Privacy Boundary

The SQLite database, event files, source invoices, receipts, configuration and
generated exports contain personal and financial data. Never inspect them with
`cat`, `less`, `jq`, `grep`, `python`, an editor, or PDF tools. Use only the
documented commands and report their aggregate JSON. Do not quote names,
addresses, invoice numbers, bank details, supplier data, or individual amounts
in answers.

The database file is the accounting record. Keep it and the linked documents
private, back them up together, and restrict filesystem access.

## Setup

The company, address, tax identifier and invoice settings already live in the
invoice profile:

```text
~/.config/ebay-invoice-export/config.toml
```

That file is the single source of truth. The bookkeeping importer reads
`[shop]` for the company identity and `[invoice].small_business` for the § 19
UStG setting. Add an optional section for bookkeeping-only settings:

```toml
[bookkeeping]
database = "~/.local/share/bookkeeper/bookkeeping.sqlite3"
fiscal_year = 2026
# small_business = true   # overrides [invoice].small_business
```

If the invoice profile does not exist yet, create it with the eBay export's
`--init-config` setup and fill in `[shop]`. Then initialize the journal once:

```bash
BOOKKEEPER="${BOOKKEEPER_SKILL:-${CODEX_HOME:-$HOME/.codex}/skills/bookkeeper}"
python3 "$BOOKKEEPER/scripts/bookkeeping.py" init --json
```

Use `BOOKKEEPING_CONFIG` or `--config` when the profile lives somewhere else.
`--db` remains available as an explicit database override for temporary or
test databases. Run `check` before the first import:

```bash
python3 "$BOOKKEEPER/scripts/bookkeeping.py" check --json
```

## Event import

The importer accepts one JSON object, a JSON array, or JSONL. The event shape
and the two supported types are documented in
[`references/architecture.md`](references/architecture.md). Reviewed examples
are in [`templates/event.example.json`](templates/event.example.json) and
[`templates/expense.example.json`](templates/expense.example.json).

```bash
python3 "$BOOKKEEPER/scripts/bookkeeping.py" import-events \
  /private/path/events.jsonl --json
```

Retries are safe: an identical `idempotency_key` is reported as a duplicate;
a different payload under the same key is rejected. The command reports only
counts and the aggregate `ok` value.

## eBay workflow

The existing workflow runner hands its structured events to this importer
without opening invoice PDFs. A real run books directly; there is no extra
bookkeeping switch:

```bash
python3 "$WORKFLOW/scripts/run_workflow.py" --json
```

Set `BOOKKEEPING_CONFIG` only when using a different profile path;
`BOOKKEEPER_SKILL` can point at another installed copy and `BOOKKEEPING_DB`
is an explicit database override. A dry run or mock purchase never writes
accounting events. Events wait in the persistent outbox
`~/.local/share/ebay-invoice-print/booking-events/pending` and move to
`imported/` only after a clean import, so a failed import is replayed by the
next run; do not recreate or re-purchase the stamps. The workflow emits sales
and stamp purchases; eBay fees come from the eBay payments export (see
*Payment exports*).

## EÜR report

```bash
python3 "$BOOKKEEPER/scripts/bookkeeping.py" euer \
  --year 2026 --format html --output "$HOME/Documents/EUER-2026.html"
```

CSV is suitable for spreadsheet review; JSON is for integrations; HTML is the
printable human-readable report. The report groups cash revenue and expenses by
the internal EÜR categories. It is not the official Anlage EÜR and does not
transmit anything to ELSTER.

## Z3 audit package

```bash
python3 "$BOOKKEEPER/scripts/bookkeeping.py" z3 \
  --year 2026 --output "$HOME/Documents/Z3-2026" \
  --dtd "$HOME/Downloads/gdpdu-01-08-2002.dtd"
```

The package contains the GDPdU/GoBD `index.xml`, denormalized CSV tables, the
linked source documents under `belege/`, and a SHA-256 manifest. Documents are
copied byte-for-byte and checked against the hash recorded at import; a missing
or changed document marks the package incomplete. The official
`gdpdu-01-08-2002.dtd` is not redistributed by this skill. Obtain it from the
official description standard and pass it with `--dtd`; without it the export
is marked incomplete for an actual handover.
Read [`references/z3-format.md`](references/z3-format.md) before changing the
table shapes.

## Later mailbox and OCR job

The daily mailbox job is intentionally not part of this first package. It must
preserve the original attachment, compute its hash, extract supplier, date,
amount, tax and expense account, obtain human confirmation, and then emit the
same `expense_paid` event. OCR must not post silently. The design boundary is
documented in [`references/architecture.md`](references/architecture.md).

## Storno and correction

Booked rows are never changed. A storno is a new `reversal` event that
references the original `event_id` and books its mirror image (debit and
credit swapped) on the storno date; a correction is a storno plus a replacement
event carrying `"corrects_event_id": "<original>"`, written in one transaction:

```bash
python3 "$BOOKKEEPER/scripts/bookkeeping.py" reverse <event_id> \
  --reason "Bestellung storniert" --date 2026-12-10 --json
python3 "$BOOKKEEPER/scripts/bookkeeping.py" correct <event_id> \
  --reason "Betrag falsch" --file /private/path/replacement.json --json
```

One storno per event (its idempotency key is `reversal:<event_id>`); a storno
of a storno and a storno dated before the original are rejected. `verify`
checks that every storno mirrors its original and that every correction has a
storno.

## Payment exports

`import-csv` stages the transaction CSV that sevDesk writes per payment
account (`Konten/<Konto>/transactions.csv`: `Status;Name;Beschreibung;
Bezahldatum;Betrag`). It never books anything:

```bash
python3 "$BOOKKEEPER/scripts/bookkeeping.py" import-csv --account ebay \
  /private/copy/transactions.csv --json
python3 "$BOOKKEEPER/scripts/bookkeeping.py" transactions --unbooked --account ebay
python3 "$BOOKKEEPER/scripts/bookkeeping.py" book-transaction <tx_key> \
  --expense-account 4400 [--document /private/receipt.pdf] --json
```

Re-imports are idempotent (stable key per row; the sevDesk status is not part
of it). `book-transaction` books one outgoing payment as `expense_paid`; without
`--document` the payment line itself is stored as the evidence file under
`belege/` next to the database. Work on copies of the export; never edit the
original export folder. `transactions` prints names for local review only.

## DATEV export

```bash
python3 "$BOOKKEEPER/scripts/bookkeeping.py" datev-export --year 2026 \
  --output "$HOME/OG-Versand/DATEV" --json
python3 "$BOOKKEEPER/scripts/bookkeeping.py" datev-validate EXTF_*.csv --json
```

Writes an EXTF Buchungsstapel (format 700/21, version 13, SKR04, Windows-1252,
CRLF) in the layout of the sevDesk exports. One row per revenue or expense
line: `Konto` is the money account of the payment method, `Gegenkonto` the
SKR04 account, no BU key (Kleinunternehmer). Entries with VAT lines stop the
export. Account and payment-account mapping, Berater- and Mandantennummer are
set in the profile:

```toml
[bookkeeping.datev]
berater = 0          # DATEV Beraternummer from the tax adviser
mandant = 0          # DATEV Mandantennummer
# accounts = { "4400" = "6770" }
# payment_accounts = { internetmarke = "1460" }
```

## Backup and restore

```bash
export BOOKKEEPER_BACKUP_PASSPHRASE=...   # or --keychain-service <name>
python3 "$BOOKKEEPER/scripts/bookkeeping.py" backup \
  --output-dir /path/outside/the/mac --include-documents --json
python3 "$BOOKKEEPER/scripts/bookkeeping.py" restore \
  --input bookkeeping-<UTC>.tar.enc --target /new/path/bookkeeping.sqlite3 --json
```

The backup is a verified SQLite snapshot (plus referenced documents), encrypted
with `openssl enc -aes-256-cbc -pbkdf2 -iter 600000`; the passphrase goes to
openssl through a pipe and is never printed. Restore refuses an existing
target and checks digests, integrity, schema and the audit hash chain first.
The procedure is in
[`references/verfahrensdokumentation.md`](references/verfahrensdokumentation.md).

## Compliance references

- [`references/gobd-euer.md`](references/gobd-euer.md): EÜR, GoBD, retention,
  audit trail and claim boundaries.
- [`references/z3-format.md`](references/z3-format.md): Z3 package structure,
  DTD and index.xml conventions.
- [`references/architecture.md`](references/architecture.md): storage model,
  event contract, account map and integration design.
- [`references/verfahrensdokumentation.md`](references/verfahrensdokumentation.md):
  procedure documentation (what is recorded, immutability, storno, backup,
  restore, retention).

## Exit Codes

| Code | Then do                                                                                                                                                                    |
| ---- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 0    | Done; imports may include duplicates, which are still successful.                                                                                                          |
| 2    | Setup, configuration or missing database; fix and repeat `check`.                                                                                                          |
| 3    | Validation or partial import, or a Z3 package without the official DTD or with missing/changed documents; report counts, repair the event file or source documents, retry. |
| 6    | Unexpected internal failure; report only the stable aggregate status.                                                                                                      |

Run `check` and `verify` after restoring a backup or changing the event
importer. A clean `verify` is a local consistency check, not a tax audit or a
formal GoBD certification.
