# GoBD and Cash-Basis EÜR

Research snapshot: 3 December 2026. This is an engineering reference for the
requirements supported by the package and for the uncertainty that must remain
visible to users. It is not legal or tax advice. The correct treatment can
depend on facts outside a payment record, so consequential classifications
should be reviewed by the taxpayer or a qualified adviser.

## Scope and legal baseline

A cash-basis EÜR under § 4 Abs. 3 EStG generally compares business receipts with
business expenses for the calendar year. The package's safe supported unit is a
realized receipt or payment, not the issue of an invoice. The full statutory
profit calculation can also require asset registers, depreciation, inventory,
private use, additions and withdrawals, and other facts. Those areas remain
outside this package and must not be silently presented as a complete EÜR. [S5]

The GoBD apply to the tax-relevant books and records of an EÜR taxpayer,
including records a business maintains voluntarily. They require the system
and its processes to remain understandable and verifiable for the retention
period. The GoBD says that the size of a small business should be considered
when it assesses a small-business EÜR, but that does not remove the core
principles. [S1, Rz. 15, 25-28]

If this software records cash sales as part of an electronic cash register, it
should separately be assessed against the rules for electronic recording
systems and technical security devices under § 146a AO. Imported payment
records do not by themselves turn this package into a certified cash-register
system.

## What one business transaction must establish

Each actual money movement should be recorded individually and should make the
following facts recoverable:

- **Identity and origin:** event ID, source system, immutable source ID,
  idempotency key, and the ingestion timestamp.
- **Economic event:** receipt or payment, amount in EUR cents, currency, and
  the actual payment date. Keep invoice date and service date separately.
- **Business content:** a clear description sufficient for a knowledgeable
  third party to understand what was bought or sold and why it is business
  related.
- **Counterparty:** legal name and address where reasonably available, plus
  role such as customer or supplier. Customer data can be omitted in limited
  cases, such as anonymous cash sales, where it is not reasonably obtainable.
- **Classification:** expense or revenue account, EÜR group, and the person or
  rule that approved the classification.
- **Tax facts:** gross consideration, separately stated VAT where applicable,
  rate, exemption or reverse-charge basis, deductibility decision, and the
  dated tax profile used. Preserve source-document values separately from the
  software's conclusion.
- **Evidence:** document type, issuer, document number, date, storage key,
  MIME type, byte length, SHA-256, and unique document index.
- **Relationships:** payment-to-invoice links, credit or refund links, and
  correction links. One payment may require several documents, and one
  document may support several payments.
- **Lifecycle:** entered and reviewed timestamps, review outcome, and the
  revision that changed any derived value.

This follows the GoBD's individual-record and evidence requirements. An amount
and counterparty alone are not enough: the records must also explain the
content and business significance of the transaction. [S1, Rz. 30-41, 61-73;
S3, § 146 Abs. 1]

For a cash-basis report, use the date money was received or paid. Do not treat
the invoice date as the EÜR date. Record each partial payment separately and
link it to its invoice. Refunds, returned payments, and corrections should be
separate, linked events rather than destructive edits.

## Retention periods in 2025 and 2026

The following are nominal periods. Time runs from the end of the calendar year
in which the last entry was made, the record was created, or the business
letter was received or sent, as applicable. A record must remain longer while
it is material to a tax whose assessment period is still open. Implement a
legal hold; do not delete irreversibly merely because a nominal date has
passed. [S3, § 146; S4, § 147 Abs. 3-4]

| Record | Nominal period | Basis and practical reading |
| --- | ---: | --- |
| Books, journals, ledgers, tax records, inventories, and organizational instructions needed to understand them | 10 years | § 147 Abs. 1 Nr. 1 and Abs. 3 AO. Booking data in the journal and ledger belongs here. |
| Accounting vouchers (Buchungsbelege) | 8 years | § 147 Abs. 1 Nr. 4 and Abs. 3 AO. This is the period for the source document that supports a booking. |
| Received and issued invoices | 8 years | § 14b Abs. 1 UStG, subject to the longer extension where the document remains relevant to an open tax matter. |
| Receipts used as accounting vouchers | 8 years | Classify by function. A receipt that is only an incidental tax-relevant document, rather than a booking voucher, falls in the six-year category. |
| Received or sent business correspondence | 6 years | § 147 Abs. 1 Nr. 2-3 and Abs. 3 AO. Whether an email is correspondence depends on its function, not its transport technology. |
| Other documents material to taxation | 6 years | § 147 Abs. 1 Nr. 5 and Abs. 3 AO, again subject to a longer hold where relevant. |
| Customs records covered by § 147 Abs. 1 Nr. 4a AO | 10 years | Applies only if the business has such records. |

The reduction of the accounting-voucher period from ten to eight years took
effect for periods governed by the 2025 rule. This does not shorten the period
for the books and journal entries themselves. In engineering terms, keep the
transaction record for ten years and its voucher for eight years as the
default, then apply a hold when the facts or an open assessment require more.
[S4; S13]

An email that merely transports an attached invoice is comparable to an
envelope; the attachment remains the record. If the email itself contains
business-relevant statements, approvals, or explanations, treat it as business
correspondence and retain the message in its received form. [S1, Rz. 121]

## What unchangeability means

After information enters the accounting process, it must not be suppressed,
overwritten, deleted, changed, or falsified without the change becoming
identifiable. The original content and the fact that a later change occurred
must both remain ascertainable. Corrections are possible; destroying the
history of the original value and the correction is not. [S1, Rz. 58, 107-111;
S3, § 146 Abs. 4]

For this package, a suitable control set is:

1. Append-only events and journal data, with updates and deletes rejected by
   database controls.
2. Corrections represented by a new linked event or reversal, never by
   replacing the old row.
3. A change log that identifies the actor, time, reason, affected record,
   prior value, and new value for every permitted metadata, tax-profile, or
   classification change.
4. Restricted administrative access, protected backups, and periodic
   verification of the journal and audit hash chains.
5. Original source documents in protected storage, linked by stable IDs and
   checked against their stored hashes.

Unchangeability does **not** prescribe a database engine, blockchain, WORM
disk, PDF/A, electronic signature, or one permanent application. GoBD permits
hardware, software, and organizational controls, and also permits a system
change when records, metadata, links, readability, and evaluability are carried
forward equivalently. A plain filesystem without additional controls is
normally insufficient. [S1, Rz. 10, 110, 142-144]

A hash chain makes many out-of-band edits detectable; it does not make a file
impossible to alter. It must sit alongside access control, append-only
application behavior, protected backups, and verification. Never market a hash
chain alone as "unforgeable" or "immutable storage."

## Timeliness, completeness, traceability, and evidence

The record must be individual, complete, correct, prompt, and orderly. Do not
omit transactions, record the same economic fact twice, or leave unlinked
duplicate source documents. Idempotency rejects retries; exception reports
should expose unmatched payments, documents, and classifications. [S1, Rz. 36-47;
S3, § 146 Abs. 1]

For non-cash transactions, capture into the base record as soon as practical;
the GoBD treats capture within ten days as unobjectionable. Cash receipts and
cash expenses must be recorded daily. Receipts and other vouchers must be
secured promptly after receipt or creation. Ten days is a practical ceiling
for non-cash capture, not a year-end grace period. [S1, Rz. 45-47; S3, § 146
Abs. 1]

Traceability runs both ways: from a source document through the event and
journal to the EÜR and tax declaration, and from a report total back to the
individual source. Persist the unique document index and booking identifiers
in the booked record. A mutable filesystem path, a non-unique date, or a name
alone is weak linkage. [S1, Rz. 30-35, 71-74, 122]

Every transaction needs evidence of its occurrence and business character.
An external invoice is common but not the only permissible evidence; where no
third-party voucher exists, the process needs a documented own voucher or
equivalent evidence. For input VAT and many deductions, the substantive
invoice requirements can be stricter than generic bookkeeping evidence.
[S1, Rz. 61-66, 75-76; S6]

## Minimum useful audit trail and procedure documentation

The GoBD does not prescribe one universal audit-log schema, but the trail must
allow a third party to reconstruct what happened. A practical minimum for each
recorded action is:

- actor or pseudonymous user ID;
- UTC timestamp;
- action and outcome;
- entity type and stable entity ID;
- reason or review decision;
- prior and new content, or a digest that can be checked against stored
  content;
- source, request, event, and correlation IDs;
- software version and relevant rule or tax-profile version.

Log ingestion, duplicate rejection, OCR candidate creation, reviewer changes,
classification changes, corrections, tax-profile changes, retention holds,
exports, restores, migrations, and verification results. Protect the log from
ordinary update and deletion. GoBD's change-protocol principle also applies to
configuration, master data, and automated documents: a later setting change
must not change how an older transaction is interpreted. [S1, Rz. 58-60,
107-111; S3, § 146 Abs. 3-4]

The procedure documentation should be versioned and should cover the deployed
system, not an aspirational design. At minimum:

1. Purpose, scope, responsibilities, and excluded tax situations.
2. User workflow for capture, review, correction, reporting, and export.
3. Data dictionary, account and tax-code meanings, event rules, and validations.
4. Source-document, email, structured e-invoice, OCR, and hash procedures.
5. Access control, backup, restore, deletion prevention, and retention holds.
6. Release, migration, export, data-access, incident, and recovery procedures.
7. Control tests and evidence of the actual software versions in use.

This matches the GoBD's expected general, user, technical-system, and
operations documentation, with a historically traceable change history. Keep
the documentation while it is needed to understand retained records. [S1,
Rz. 34, 149-155]

## VAT and § 19 UStG records

Treat VAT as a fact-and-decision record, not a conclusion inferred only from a
business-wide flag.

- A sale made under § 19 Abs. 1 UStG records the full gross consideration as
  revenue, zero separately stated output VAT, and an explicit exemption basis.
  Do not manufacture a net amount by subtracting VAT.
- For a § 19 invoice, the minimum details are in § 34a UStDV, including an
  amount with a clear statement that the small-business exemption applies.
  Small businesses may continue to use a non-structured invoice; issuing a
  structured e-invoice remains possible with the recipient's agreement. [S6,
  § 14; S10; S11, Abschnitt 14.7a]
- For an expense, preserve the supplier invoice's gross amount, net amount,
  tax rate, tax amount, and invoice number. Input VAT is generally excluded
  from deduction when the input is used for § 19-exempt outputs, but mixed,
  private, and other uses can require a different analysis. Never convert
  every expense to gross merely because the taxpayer is a small business.
  [S8, especially § 15 Abs. 2; S11, Abschnitte 15.2a and 15.13]
- Store a dated tax profile: whether § 19 applies, any waiver under § 19 Abs. 3,
  effective dates, and who confirmed it. Use the profile in force for each
  transaction. The 2025/2026 thresholds are EUR 25,000 for the preceding year
  and EUR 100,000 for the current year; the BMF says the transaction that
  crosses the current-year threshold is not exempt. A threshold alert is
  useful, but classification still requires confirmation. [S9; S11]

This separation lets the EÜR count actual gross receipts and expenditures while
retaining enough data for a later VAT review. The package does not file VAT
returns and should state that boundary plainly.

## Requirements for a later email and OCR importer

The importer must retain provenance and preserve the source before deriving
searchable or structured data:

1. Save the original attachment bytes unchanged, with filename, MIME type,
   byte length, SHA-256, received timestamp, source mailbox, sender, recipients,
   Message-ID, and mailbox/folder identifier. Use a stable storage ID rather
   than only a mutable path.
2. If the email itself has a business-letter or booking-voucher function,
   preserve the original message format and relevant headers. If it is only a
   transport envelope, retain the attachment and enough envelope metadata to
   prove provenance. Do not rely on a PDF conversion that discards headers.
3. For a structured e-invoice, preserve the original structured payload, such
   as XML, byte-for-byte. Preserve a hybrid PDF part when it contains
   additional or divergent tax-relevant information such as booking notes or
   a qualified signature. A PDF-only copy is not a substitute for the
   structured invoice. [S2; S12]
4. For scanned paper or image receipts, retain the complete image and its
   hash. After OCR verification and correction, retain the OCR text and
   corrected extraction for the same retention period. Do not overwrite the
   unverified OCR result. [S1, Rz. 130-131]
5. Store OCR engine and version, language/settings, extraction timestamp,
   confidence where available, reviewer, approval time, every corrected field,
   and the difference between proposed and approved values.
6. Link the source document, review decision, canonical event, journal entry,
   and any later correction. Idempotency must include the source identity and
   content hash, and a same-key/different-content retry must fail closed.
7. Assign a retention class at ingestion and prevent cleanup until the period
   and any legal hold have both ended. A failed or unapproved OCR candidate is
   a working item, not a posting.

Human confirmation is the package's internal control; the GoBD does not state
a blanket rule that every OCR field must be manually reviewed. It does require
correct, complete records and preservation of verified/corrected OCR
information. Automated extraction can therefore be used only if equivalent
accuracy and review controls are demonstrated.

## Claims the software may and may not make

Acceptable, if backed by tests and stated within scope:

- "Designed to support documented GoBD controls for cash-basis EÜR records."
- "Rejects ordinary updates and deletes of journal and audit rows."
- "Detects changes that break the recorded audit hash chain."
- "Preserves the received structured part of supported e-invoices."
- "Produces a working EÜR summary and a documented audit-data export."
- "Flags tax decisions for review using a dated tax profile."

Avoid unqualified claims such as:

- "GoBD certified," "GoBD-zertifiziert," "officially approved," or "audit
  authority certified."
- "GoBD compliant" or "revisionssicher" as an absolute product property.
- "Tamper-proof," "unfalsifiable," or "legally compliant."
- "Complete EÜR" or "complete VAT records" when assets, depreciation,
  inventory, private use, VAT returns, or other excluded facts are outside the
  product.
- "Automatically eligible for § 19 UStG" or equivalent tax advice.
- "Audit-proof" merely because the database uses triggers, hashes, or backups.

The GoBD explicitly declines to give general positive statements about a
software product's conformity and says third-party certificates or testates
do not bind the tax authority. The facts entered, configuration, access
controls, operating process, releases, and actual use all affect
orderliness. Prefer precise capability statements and a published scope.
[S1, Rz. 179-181]

## Implementation checklist

- [ ] Create one event per realized receipt or payment; keep document and
      service dates separate from the EÜR cash date.
- [ ] Validate magnitude, sign, date, account, tax case, and line sum before
      posting; reject duplicate source IDs with different content.
- [ ] Store counterparty, business purpose, payment reference, and source
      provenance. Omit only data that is genuinely not reasonably obtainable.
- [ ] Preserve the gross amount and any invoice tax facts; store the reviewed
      EÜR treatment separately from the source values.
- [ ] Version the taxpayer's tax profile and attach the version used to each
      transaction.
- [ ] Store original source bytes, received format, MIME type, stable storage
      ID, and SHA-256; verify hashes on read and restore.
- [ ] Preserve XML for structured e-invoices and any tax-relevant PDF component;
      do not substitute a lossy print or image.
- [ ] Preserve verified OCR text, extraction metadata, corrections, reviewer,
      and timestamps.
- [ ] Link documents, events, journal rows, corrections, reports, and exports
      with stable IDs, including many-to-many links where needed.
- [ ] Make corrections additive and linked; protect the full journal, source
      events, metadata, and audit trail against unlogged change.
- [ ] Record actor, reason, time, prior/new content, source ID, and software
      and rule versions in the audit trail.
- [ ] Store nominal retention class, calculated earliest date, and legal-hold
      status; never delete automatically while the matter remains relevant.
- [ ] Provide machine-readable, complete data access with field definitions,
      table relationships, and reproducible human-readable reports.
- [ ] Back up the database and documents together; test restore and audit-chain
      verification and retain the results.
- [ ] Keep versioned procedure documentation, including every production
      release, migration, access policy, backup procedure, and control test.
- [ ] State the cash-EÜR scope and review boundary in the UI, report, and
      marketing copy.

## Sources

All sources were accessed on **3 December 2026**.

- [S1] Bundesfinanzministerium, *GoBD*, consolidated text in the official AO
  handbook (current version includes the amendment effective 14 July 2025):
  <https://ao.bundesfinanzministerium.de/ao/2026/Anhaenge/BMF-Schreiben-und-gleichlautende-Laendererlasse/Anhang-33/inhalt.html>
- [S2] Bundesfinanzministerium, *GoBD; 2. Änderung aufgrund verschiedener
  gesetzlicher Änderungen*, 14 July 2025:
  <https://www.bundesfinanzministerium.de/Content/DE/Downloads/BMF_Schreiben/Weitere_Steuerthemen/Abgabenordnung/2025-07-14-GoBD-2-aenderung.pdf?__blob=publicationFile&v=3>
- [S3] *Abgabenordnung*, § 146:
  <https://www.gesetze-im-internet.de/ao_1977/__146.html>
- [S4] *Abgabenordnung*, § 147:
  <https://www.gesetze-im-internet.de/ao_1977/__147.html>
- [S5] *Einkommensteuergesetz*, § 4, especially Abs. 3:
  <https://www.gesetze-im-internet.de/estg/__4.html>
- [S6] *Umsatzsteuergesetz*, § 14:
  <https://www.gesetze-im-internet.de/ustg_1980/__14.html>
- [S7] *Umsatzsteuergesetz*, § 14b:
  <https://www.gesetze-im-internet.de/ustg_1980/__14b.html>
- [S8] *Umsatzsteuergesetz*, § 15:
  <https://www.gesetze-im-internet.de/ustg_1980/__15.html>
- [S9] *Umsatzsteuergesetz*, § 19:
  <https://www.gesetze-im-internet.de/ustg_1980/__19.html>
- [S10] *Umsatzsteuer-Durchführungsverordnung*, § 34a:
  <https://www.gesetze-im-internet.de/ustdv_1980/__34a.html>
- [S11] Bundesfinanzministerium, *Sonderregelung für Kleinunternehmer:
  Neufassung des § 19 UStG ... zum 1. Januar 2025*, 18 March 2025:
  <https://www.bundesfinanzministerium.de/Content/DE/Downloads/BMF_Schreiben/Steuerarten/Umsatzsteuer/Umsatzsteuer-Anwendungserlass/2025-03-18-sonderregelung-kleinunternehmer.pdf?__blob=publicationFile&v=3>
- [S12] Bundesfinanzministerium, *FAQ zur obligatorischen E-Rechnung seit
  1. Januar 2025*:
  <https://www.bundesfinanzministerium.de/Content/DE/FAQ/e-rechnung.html>
- [S13] Bundesfinanzministerium, *Aufbewahrungsfristen für Buchungsbelege*,
  6 August 2025:
  <https://www.bundesfinanzministerium.de/Content/DE/Pressemitteilungen/Finanzpolitik/2025/08/2025-08-06-aufbewahrungsfristen-buchungsbelege.html>
