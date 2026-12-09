# Verfahrensdokumentation (procedure documentation)

Short GoBD procedure documentation for a sole trader who books with this
package. Fill the bracketed parts once, keep a dated copy with the backups and
update it whenever the procedure changes. It describes the procedure; it is not
a certification and does not replace review by a Steuerberater.

## 1. Scope and responsibility

- Business: [name, address, tax number], sole trader, cash-basis EÜR (§ 4 Abs. 3
  EStG), Kleinunternehmer under § 19 UStG as configured in
  `[invoice].small_business` of the invoice profile.
- Responsible person: [owner]. Operators: the owner and the automation agents
  that run the documented commands.
- System: `bookkeeper` skill (Python standard library, SQLite), installed under
  `~/.codex/skills/bookkeeper`, database
  `~/.local/share/bookkeeper/bookkeeping.sqlite3`.

## 2. What is recorded

| Business transaction | Source | Recorded as |
|---|---|---|
| eBay sale with invoice | eBay invoice export, invoice PDF | `sales_invoice_paid` event, journal entry, document hash |
| Stamp purchase (Internetmarke) | stamp job, stamp-sheet PDF | `expense_paid` event (postage) |
| Other outgoing payments, eBay fees | bank/PayPal/eBay payment export, receipt | staged row in `payment_transactions`, booked only by `book-transaction` |
| Storno / correction | person, with reason | `reversal` event (+ replacement with `corrects_event_id`) |

Every event carries a unique `event_id`, an `idempotency_key`, the source and
source id, the payment date and the SHA-256 of its document. The journal is
double-entry, in integer cents, one entry per event.

## 3. Capture and timing

- The eBay workflow runs Monday to Friday at 15:30 (launchd). It writes events
  to a persistent outbox and imports them right after the run; a failed import
  stays in the outbox and is retried, never re-created.
- Payment exports are staged when downloaded (at least monthly) and reviewed;
  each outgoing business payment is booked explicitly with a receipt or, where
  the payment line is the only evidence, with the stored payment line.
- Bookings are entered promptly, at the latest within the following month.

## 4. Immutability and audit trail

- SQLite triggers abort every UPDATE or DELETE on `events`, `documents`,
  `journal_entries`, `journal_lines`, `audit_log` and `payment_transactions`.
- Each write appends an `audit_log` row whose `row_hash` covers the previous
  row's hash (hash chain from a zero genesis hash). The audit row of an import
  stores the SHA-256 of the canonical event payload.
- `verify` recomputes the chain, payload hashes, journal balance and storno
  mirrors; run it after every import, restore or software update.
- Schema changes are additive migrations recorded in `schema_migrations` and in
  the audit chain; existing rows are never rewritten.
- Limit: whoever controls the file can replace the whole database. The
  off-machine encrypted backups and their recorded audit-head hash (backup
  sidecar and manifest) are the external anchor.

## 5. Storno and correction

1. Never edit or delete a booking.
2. `reverse <event_id> --reason ... --date ...` books the mirror image of the
   original entry on the storno date and links it by `reverses_event_id`.
3. For a wrong booking, `correct <event_id> --reason ... --file replacement.json`
   writes the storno and the replacement (with `corrects_event_id`) in one
   transaction.
4. Each event can be reversed once; a storno of a storno is rejected.
5. Keep the reason specific (what was wrong, who decided).

## 6. Documents (Belege)

- Invoice PDFs and stamp sheets are stored in the workflow output folders; their
  SHA-256 is fixed at import. Payment-line evidence lives in `belege/` next to
  the database.
- Documents are kept in the original format and are not edited. The Z3 package
  copies them and checks the hashes.

## 7. Backup and restore

- `backup --output-dir <dir> --include-documents` takes a consistent SQLite
  snapshot, verifies it, adds the referenced documents and a manifest with
  SHA-256 digests and the audit-head hash, and encrypts the archive with
  `openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -md sha256`.
- The passphrase is kept in the macOS Keychain (or an environment variable for
  automation) and in a second offline place (e.g. a sealed paper copy). Losing
  it makes the backups unreadable.
- Frequency: [daily after the 15:30 run / weekly], plus before every software
  update. Destination: [chosen off-machine location]. At least one copy is
  outside the building.
- Restore: `restore --input <file> --target <new path>` refuses an existing
  target, decrypts into a private temporary folder, checks every digest, the
  database integrity, the schema and the hash chain, then copies the database.
  Afterwards run `check` and `verify`, then point the configuration at the
  restored file.
- Test a restore at least once a quarter and after changing the destination;
  record date, file and result here: [log].

## 8. Retention

- Books, journals, the EÜR, procedure documentation and the database: 10 years
  (§ 147 Abs. 1 Nr. 1 and Abs. 3 AO).
- Booking vouchers (invoices, receipts, payment evidence): 8 years since the
  2025 change of § 147 Abs. 3 AO; keeping them for 10 years together with the
  books is simpler and allowed.
- The period starts at the end of the calendar year of the last entry or of the
  document. Do not delete backups younger than the retention period; the sevDesk
  export (2022 to 2026) is archived unchanged as its own record.

## 9. Handover to the tax adviser and auditors

- `datev-export --year <YYYY>` writes the EXTF Buchungsstapel (SKR04, no BU
  key) for the tax adviser.
- `z3 --year <YYYY>` writes the data-access package (index.xml, CSV, documents,
  manifest) for a tax audit.
- No ELSTER submission happens from this system.

## 10. Change log

| Date | Change | By |
|---|---|---|
| [YYYY-MM-DD] | Initial version | [name] |
