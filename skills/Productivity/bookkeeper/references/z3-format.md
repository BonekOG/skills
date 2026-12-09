# Z3 / GDPdU-GoBD Data Handover

## Status and scope

This document defines the handover contract for the `bookkeeper` audit
package. It follows the GDPdU/GoBD description standard and uses the older
`gdpdu-01-08-2002.dtd` profile. The facts here were checked on 3 December
2026. Sources and links are listed at the end.

## What Z3 means

Z3 is tax-audit shorthand for `Datenüberlassung`, the delivery of data to the
tax authority under section 147(6), point 3 of the Abgabenordnung (AO). The
current GoBD describes the requested material as the taxpayer's mandatory
records, including metadata, master data, transactional data, internal and
external links, and electronic documents. It can be handed over on a data
carrier or through an exchange platform. The finance authority may not take
the data from the taxpayer's system itself
([§ 147 AO][ao147]; [BMF GoBD amendment of 11 March 2024, Rz. 167][bmf-gobd-2024];
[BMF GoBD amendment of 14 July 2025][bmf-gobd]).

The Z3 package is therefore an audit snapshot: a selected, frozen, readable
and self-describing projection of the bookkeeping. It is separate from the
internal SQLite model. The BMF explicitly says that the description standard
does not prescribe the scope, structure, or names of the accounting data; the
taxpayer must provide the requested content in a largely denormalized form
together with the information needed to evaluate it
([BMF, Anlage 33, sections 1 and 1.2][bmf-anlage]).

The package should preserve enough relationships to reconstruct every exported
transaction. A direct SQLite dump or an undocumented set of CSVs is not a Z3
export merely because it contains the same facts.

## Legal duty versus technical convention

The following distinction matters:

- **The legal duty** comes from the audit request and the GoBD/AO framework.
  The taxpayer must supply the requested records completely and in a format
  that can be evaluated without the internal application. The package must be
  consistent with the retained bookkeeping and its audit trail.
- **The description standard is a voluntary technical aid.** The BMF describes
  the standard as an import interface which software suppliers and audited
  businesses may use voluntarily when handing data over. It does not decide
  the accounting content ([BMF, Anlage 33, sections 1 and 1.1][bmf-anlage]).
- **The XML/DTD/CSV rules become binding for this profile** once the package
  claims conformity with it, or when the audit request or an agreement names
  that standard. In that case the declared DTD, file inventory, column order,
  formats, and relationships must agree.
- **Technical conformance is not substantive completeness.** CaseWare states
  that Beschreibungsstandard conformity can prove only that an export can be
  processed; it cannot prove that the export contains the full tax-relevant
  scope ([CaseWare Z3 overview][caseware-z3]).

Do not label a package “GoBD-compliant” or “ready for handover” merely because
an XML parser accepts `index.xml`. Content completeness, period selection,
bookkeeping correctness, and importability remain separate checks.

## Required package files

A complete DTD-based handover directory contains:

| File | Purpose |
| --- | --- |
| `index.xml` | Machine-readable contents list and table schema, including file names, encodings, delimiters, column types, primary keys, foreign keys, and row range. |
| `gdpdu-01-08-2002.dtd` | The official, unmodified DTD against which `index.xml` is declared and validated. It describes the XML language; it does not contain the export data. |
| One data file per declared table, normally `.csv` | The actual denormalized bookkeeping tables. Every `<Table>` URL must resolve to the delivered file. |

The DTD must be in the same directory as `index.xml`, and its filename in the
`DOCTYPE` declaration must match exactly:

```xml
<!DOCTYPE DataSet SYSTEM "gdpdu-01-08-2002.dtd">
```

The standard says to include the DTD in the data package and not to modify it;
its import tool uses `index.xml` as the map of the delivered files
([CaseWare standard, pp. 10 and 50][caseware-standard]). The file named in the
`DOCTYPE` must be the actual DTD instance in the handover directory. An XML
syntax check without the external DTD is not a DTD validation.

The 2002 file supplied by CaseWare identifies itself as description-standard
version 1.1. Do not mix it with later DTD syntax. In particular, the 2002 DTD
has no `Alias`, `AcceptNoTables`, or `Extension` support. A document using one
of those elements is not valid against this file.

A hash manifest, `README`, or similar extra file may be added by this package,
but it is not one of the standard's required import files. Extra metadata must
not replace the DTD or create undeclared table dependencies.

### DTD use and distribution

The DTD validates the grammar and element order of `index.xml`. It does not
validate CSV contents, primary-key uniqueness, referential integrity, date
validity, or whether the export contains the right accounting facts. A local
check can be run in the package directory with:

```sh
xmllint --noout --valid index.xml
```

The CaseWare implementation guide is copyrighted, and it says that the DTD
must not be modified and must accompany a data carrier or data package
([CaseWare standard, pp. 1 and 50][caseware-standard]). The public CaseWare
download page distributes the official DTD files
([CaseWare downloads][caseware-downloads]). Those facts require an unmodified
DTD in a concrete audit handover. They do not supply a clear, general license
to embed or redistribute the DTD inside an application distribution. Keep two
decisions separate: include an externally obtained copy in the customer's
handover package, and obtain the necessary rights before bundling it as a
product asset. A package without the DTD is incomplete for handover.

## CSV and table contract

Use `VariableLength` tables with this deterministic profile:

| Rule | Package convention |
| --- | --- |
| Encoding | UTF-8 without a BOM, explicitly declared with `<UTF8/>`. The DTD default is ANSI when no encoding is given. |
| Field delimiter | Semicolon, explicitly declared with `<ColumnDelimiter>;</ColumnDelimiter>`. |
| Record delimiter | CRLF, explicitly declared as `&#13;&#10;`. |
| Text encapsulation | Double quote, declared with `<TextEncapsulator>"</TextEncapsulator>`; double an embedded quote. |
| Decimal separator | Comma, declared with `<DecimalSymbol>,</DecimalSymbol>`. |
| Grouping separator | Dot is declared by the DTD default, but monetary values are emitted without grouping dots. |
| Header | Exactly one header row. Header names and order must equal the column names and declaration order in `index.xml`. |
| Data start | `<Range><From>2</From></Range>`. `From` is the start record, so 2 skips the header row; there must be no additional preamble before it. |
| Table names | Use lowercase ASCII with underscores. Do not put `"`, `&`, `<`, or `>` into XML names or descriptions without XML escaping. |
| URLs | Use relative paths only. Absolute URLs are not supported. |

The BMF sample-index guidance says that every delivered CSV should begin with
a header record and that the fields must appear in the described order
([BMF, Anlage 33, section 1.4][bmf-anlage]). The CaseWare standard defines
`Range/From` as the table's starting record
([CaseWare standard, p. 29][caseware-standard]). `From=2` is our package rule
for combining those two facts; it is not a free-standing legal requirement
that every CSV file must contain a header.

The underlying defaults are ANSI, semicolon, CRLF, comma, dot, and
`DD.MM.YYYY`; `Accuracy` defaults to zero. This package declares the chosen
encoding and numerical settings explicitly to prevent a locale or importer
default from silently changing the meaning
([CaseWare standard, pp. 24-32][caseware-standard]).

If an importer or a later profile does not skip the header through `Range`,
change the package contract deliberately and retest it. Leaving `From=1` with
a header row risks importing the header as data.

### Primaries, foreign keys, dates, and numbers

- Declare every table's primary key as one or more consecutive
  `VariablePrimaryKey` elements before its ordinary `VariableColumn` elements.
  Their names and order must match the first columns of the CSV. A composite
  key is represented by multiple consecutive key elements.
- Declare a foreign key after all key and ordinary column declarations. Its
  `<Name>` identifies an already-declared local column and `<References>`
  names the referenced table's `<Name>`. Both sides must use the same type.
  In the 2002 DTD there is no column-alias syntax, so use the same column name
  on both sides (for example `konto`).
- Export dates as `YYYY-MM-DD` and declare `<Date><Format>YYYY-MM-DD</Format>
  </Date>` for every date column. `DD.MM.YYYY` is the DTD default and other
  listed formats are valid, but this package uses one explicit ISO format to
  match the internal contract. Do not put UTC timestamps in a `Date` column;
  use `AlphaNumeric` with a documented ISO-8601 convention.
- Use `<Numeric><Accuracy>2</Accuracy></Numeric>` for euro amounts and
  percentages represented with two decimal places. Use `Accuracy=0` for
  integer IDs, sort orders, and positions. `Accuracy` is the number of digits
  to the right of the decimal separator. Never use `ImpliedAccuracy` for an
  ordinary delimited export. Results are undefined when imported numbers
  contain more decimal places than their declaration allows
  ([CaseWare standard, pp. 24 and 30][caseware-standard]).
- Keep amounts in decimal EUR in the export even though the internal journal
  stores integer cents. Convert exactly: for example, internal `11900` cents
  becomes `"119,00"`. Use a leading minus sign for negative values (`-1,50`).
- Use stable, non-empty identifiers for primary keys. This package uses
  SQLite integer IDs for document and journal-line rows and text IDs for
  postings and accounts. Never use a displayed name, row position, or current
  timestamp as an identity.
- Validate uniqueness and referential integrity after serialization. The DTD
  can describe `ForeignKey`; it cannot prove that the referenced row exists.

## `index.xml` skeleton

The following is a complete XML instance for the six tables recommended in
this package. `gdpdu-01-08-2002.dtd` must sit next to it. The `<Version>` value
is the version of this data delivery, not the version of the DTD. Replace the
example supplier, period, and IDs with the actual handover values.

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE DataSet SYSTEM "gdpdu-01-08-2002.dtd">
<DataSet>
  <Version>2026.1</Version>
  <DataSupplier>
    <Name>Example Sole Proprietorship</Name>
    <Location>Berlin, Germany</Location>
    <Comment>EÜR Z3 export, tax year 2026</Comment>
  </DataSupplier>
  <Media>
    <Name>EÜR audit package 2026</Name>
    <Table>
      <URL>belege.csv</URL>
      <Name>belege</Name>
      <Description>Evidence documents and immutable file references</Description>
      <UTF8/>
      <DecimalSymbol>,</DecimalSymbol>
      <DigitGroupingSymbol>.</DigitGroupingSymbol>
      <Range><From>2</From></Range>
      <VariableLength>
        <ColumnDelimiter>;</ColumnDelimiter>
        <RecordDelimiter>&#13;&#10;</RecordDelimiter>
        <TextEncapsulator>"</TextEncapsulator>
        <VariablePrimaryKey><Name>beleg_id</Name><Numeric><Accuracy>0</Accuracy></Numeric></VariablePrimaryKey>
        <VariableColumn><Name>belegart</Name><AlphaNumeric/><MaxLength>32</MaxLength></VariableColumn>
        <VariableColumn><Name>belegnummer</Name><AlphaNumeric/><MaxLength>100</MaxLength></VariableColumn>
        <VariableColumn><Name>belegdatum</Name><Date><Format>YYYY-MM-DD</Format></Date></VariableColumn>
        <VariableColumn><Name>leistungsdatum</Name><Date><Format>YYYY-MM-DD</Format></Date></VariableColumn>
        <VariableColumn><Name>geschaeftspartner_rolle</Name><AlphaNumeric/><MaxLength>32</MaxLength></VariableColumn>
        <VariableColumn><Name>geschaeftspartner_name</Name><AlphaNumeric/><MaxLength>255</MaxLength></VariableColumn>
        <VariableColumn><Name>strasse</Name><AlphaNumeric/><MaxLength>255</MaxLength></VariableColumn>
        <VariableColumn><Name>postleitzahl</Name><AlphaNumeric/><MaxLength>32</MaxLength></VariableColumn>
        <VariableColumn><Name>ort</Name><AlphaNumeric/><MaxLength>128</MaxLength></VariableColumn>
        <VariableColumn><Name>land</Name><AlphaNumeric/><MaxLength>2</MaxLength></VariableColumn>
        <VariableColumn><Name>ust_id</Name><AlphaNumeric/><MaxLength>32</MaxLength></VariableColumn>
        <VariableColumn><Name>quelle</Name><AlphaNumeric/><MaxLength>64</MaxLength></VariableColumn>
        <VariableColumn><Name>quell_id</Name><AlphaNumeric/><MaxLength>128</MaxLength></VariableColumn>
        <VariableColumn><Name>dateiname</Name><AlphaNumeric/><MaxLength>255</MaxLength></VariableColumn>
        <VariableColumn><Name>sha256</Name><AlphaNumeric/><MaxLength>64</MaxLength></VariableColumn>
        <VariableColumn><Name>erstellt_am</Name><AlphaNumeric/><MaxLength>35</MaxLength></VariableColumn>
      </VariableLength>
    </Table>
    <Table>
      <URL>konten.csv</URL>
      <Name>konten</Name>
      <Description>Chart of accounts used by the exported postings</Description>
      <UTF8/>
      <DecimalSymbol>,</DecimalSymbol>
      <DigitGroupingSymbol>.</DigitGroupingSymbol>
      <Range><From>2</From></Range>
      <VariableLength>
        <ColumnDelimiter>;</ColumnDelimiter>
        <RecordDelimiter>&#13;&#10;</RecordDelimiter>
        <TextEncapsulator>"</TextEncapsulator>
        <VariablePrimaryKey><Name>konto</Name><AlphaNumeric/><MaxLength>16</MaxLength></VariablePrimaryKey>
        <VariableColumn><Name>bezeichnung</Name><AlphaNumeric/><MaxLength>128</MaxLength></VariableColumn>
        <VariableColumn><Name>kontenart</Name><AlphaNumeric/><MaxLength>32</MaxLength></VariableColumn>
        <VariableColumn><Name>euer_gruppe</Name><AlphaNumeric/><MaxLength>64</MaxLength></VariableColumn>
        <VariableColumn><Name>sortierung</Name><Numeric><Accuracy>0</Accuracy></Numeric></VariableColumn>
      </VariableLength>
    </Table>
    <Table>
      <URL>buchungen.csv</URL>
      <Name>buchungen</Name>
      <Description>Immutable journal headers derived from accepted events</Description>
      <UTF8/>
      <DecimalSymbol>,</DecimalSymbol>
      <DigitGroupingSymbol>.</DigitGroupingSymbol>
      <Range><From>2</From></Range>
      <VariableLength>
        <ColumnDelimiter>;</ColumnDelimiter>
        <RecordDelimiter>&#13;&#10;</RecordDelimiter>
        <TextEncapsulator>"</TextEncapsulator>
        <VariablePrimaryKey><Name>buchung_id</Name><AlphaNumeric/><MaxLength>64</MaxLength></VariablePrimaryKey>
        <VariableColumn><Name>ereignis_id</Name><AlphaNumeric/><MaxLength>64</MaxLength></VariableColumn>
        <VariableColumn><Name>ereignisart</Name><AlphaNumeric/><MaxLength>64</MaxLength></VariableColumn>
        <VariableColumn><Name>ereigniszeitpunkt</Name><AlphaNumeric/><MaxLength>35</MaxLength></VariableColumn>
        <VariableColumn><Name>quelle</Name><AlphaNumeric/><MaxLength>64</MaxLength></VariableColumn>
        <VariableColumn><Name>quell_id</Name><AlphaNumeric/><MaxLength>128</MaxLength></VariableColumn>
        <VariableColumn><Name>buchungsdatum</Name><Date><Format>YYYY-MM-DD</Format></Date></VariableColumn>
        <VariableColumn><Name>beschreibung</Name><AlphaNumeric/><MaxLength>255</MaxLength></VariableColumn>
        <VariableColumn><Name>ereignis_sha256</Name><AlphaNumeric/><MaxLength>64</MaxLength></VariableColumn>
        <VariableColumn><Name>importiert_am</Name><AlphaNumeric/><MaxLength>35</MaxLength></VariableColumn>
        <VariableColumn><Name>erstellt_am</Name><AlphaNumeric/><MaxLength>35</MaxLength></VariableColumn>
      </VariableLength>
    </Table>
    <Table>
      <URL>buchungszeilen.csv</URL>
      <Name>buchungszeilen</Name>
      <Description>Balanced debit and credit lines for each posting</Description>
      <UTF8/>
      <DecimalSymbol>,</DecimalSymbol>
      <DigitGroupingSymbol>.</DigitGroupingSymbol>
      <Range><From>2</From></Range>
      <VariableLength>
        <ColumnDelimiter>;</ColumnDelimiter>
        <RecordDelimiter>&#13;&#10;</RecordDelimiter>
        <TextEncapsulator>"</TextEncapsulator>
        <VariablePrimaryKey><Name>zeile_id</Name><Numeric><Accuracy>0</Accuracy></Numeric></VariablePrimaryKey>
        <VariableColumn><Name>buchung_id</Name><AlphaNumeric/><MaxLength>64</MaxLength></VariableColumn>
        <VariableColumn><Name>zeilennummer</Name><Numeric><Accuracy>0</Accuracy></Numeric></VariableColumn>
        <VariableColumn><Name>konto</Name><AlphaNumeric/><MaxLength>16</MaxLength></VariableColumn>
        <VariableColumn><Name>soll</Name><Numeric><Accuracy>2</Accuracy></Numeric></VariableColumn>
        <VariableColumn><Name>haben</Name><Numeric><Accuracy>2</Accuracy></Numeric></VariableColumn>
        <VariableColumn><Name>steuersatz</Name><Numeric><Accuracy>2</Accuracy></Numeric></VariableColumn>
        <VariableColumn><Name>steuerfall</Name><AlphaNumeric/><MaxLength>32</MaxLength></VariableColumn>
        <VariableColumn><Name>beleg_id</Name><Numeric><Accuracy>0</Accuracy></Numeric></VariableColumn>
        <VariableColumn><Name>notiz</Name><AlphaNumeric/><MaxLength>512</MaxLength></VariableColumn>
        <ForeignKey><Name>buchung_id</Name><References>buchungen</References></ForeignKey>
        <ForeignKey><Name>konto</Name><References>konten</References></ForeignKey>
        <ForeignKey><Name>beleg_id</Name><References>belege</References></ForeignKey>
      </VariableLength>
    </Table>
    <Table>
      <URL>beleg_buchung.csv</URL>
      <Name>beleg_buchung</Name>
      <Description>Many-to-many links between evidence documents and postings</Description>
      <UTF8/>
      <DecimalSymbol>,</DecimalSymbol>
      <DigitGroupingSymbol>.</DigitGroupingSymbol>
      <Range><From>2</From></Range>
      <VariableLength>
        <ColumnDelimiter>;</ColumnDelimiter>
        <RecordDelimiter>&#13;&#10;</RecordDelimiter>
        <TextEncapsulator>"</TextEncapsulator>
        <VariablePrimaryKey><Name>beleg_id</Name><Numeric><Accuracy>0</Accuracy></Numeric></VariablePrimaryKey>
        <VariablePrimaryKey><Name>buchung_id</Name><AlphaNumeric/><MaxLength>64</MaxLength></VariablePrimaryKey>
        <ForeignKey><Name>beleg_id</Name><References>belege</References></ForeignKey>
        <ForeignKey><Name>buchung_id</Name><References>buchungen</References></ForeignKey>
      </VariableLength>
    </Table>
    <Table>
      <URL>stammdaten.csv</URL>
      <Name>stammdaten</Name>
      <Description>Company and export metadata as key-value pairs</Description>
      <UTF8/>
      <DecimalSymbol>,</DecimalSymbol>
      <DigitGroupingSymbol>.</DigitGroupingSymbol>
      <Range><From>2</From></Range>
      <VariableLength>
        <ColumnDelimiter>;</ColumnDelimiter>
        <RecordDelimiter>&#13;&#10;</RecordDelimiter>
        <TextEncapsulator>"</TextEncapsulator>
        <VariablePrimaryKey><Name>schluessel</Name><AlphaNumeric/><MaxLength>64</MaxLength></VariablePrimaryKey>
        <VariableColumn><Name>wert</Name><AlphaNumeric/><MaxLength>1024</MaxLength></VariableColumn>
      </VariableLength>
    </Table>
  </Media>
</DataSet>
```

## Recommended export model

### `belege`

One row per immutable source document referenced by a posting. The CSV keeps
the package-relative document name and hash; this package copies linked source
documents byte-for-byte into `belege/` and omits any document whose hash no
longer matches the recorded value.

| Column | Role |
| --- | --- |
| `beleg_id` | Primary key; stable SQLite document ID, exported as an opaque text key. |
| `belegart` | `sales_invoice`, `purchase_invoice`, `receipt`, etc. |
| `belegnummer` | Business document number, preserved as text. |
| `belegdatum` | Document date in the declared `YYYY-MM-DD` format. |
| `leistungsdatum` | Service date in the same format; leave blank only when the source has no service date. |
| `geschaeftspartner_rolle` | Customer, supplier, or other party role. |
| `geschaeftspartner_name` | Party name as recorded on the transaction. |
| `strasse`, `postleitzahl`, `ort`, `land` | Address fields where reasonably available. |
| `ust_id` | Party VAT ID where applicable and available. |
| `quelle`, `quellen_id` | Ingest source and its immutable source identifier. |
| `dateiname` | Portable relative document name. If the current internal field is `original_path`, map it to a path inside the package rather than exporting a private workstation path. |
| `sha256` | Lowercase SHA-256 of the exact archived document bytes. |
| `erstellt_am` | UTC ISO-8601 ingestion timestamp stored as `AlphaNumeric`. |

This package has no separate party table in the six-table export, so it
denormalizes the counterparty role, name, address, country, and VAT ID here.
Do not leave the audit package unable to explain who stands behind the
transaction.

### `konten`

One row per account used by the export.

| Column | Role |
| --- | --- |
| `konto` | Primary key; stable account code. |
| `bezeichnung` | Account name. |
| `kontenart` | Asset, revenue, expense, VAT, etc. |
| `euer_gruppe` | Stable EÜR report mapping. |
| `sortierung` | Presentation order as `Numeric` with accuracy 0. |

### `buchungen`

One row per immutable journal header.

| Column | Role |
| --- | --- |
| `buchung_id` | Primary key. |
| `ereignis_id` | Source event identifier and trace to the audit log. |
| `ereignisart` | Event type, such as `sales_invoice_paid`. |
| `ereigniszeitpunkt` | Event time as UTC ISO-8601 text. |
| `quelle` | Ingest source, such as `ebay-invoice-export`. |
| `quell_id` | Source-system identifier. |
| `buchungsdatum` | Posting/payment date in the declared `YYYY-MM-DD` format. |
| `beschreibung` | Short business-purpose description. |
| `ereignis_sha256` | SHA-256 of the canonical event payload. |
| `importiert_am` | UTC ISO-8601 timestamp stored as `AlphaNumeric`. |
| `erstellt_am` | UTC ISO-8601 journal creation timestamp. |

### `buchungszeilen`

One row per debit or credit line. Use positive amounts and exactly one nonzero
side in `soll` and `haben`; do not hide direction in an ambiguous sign.

| Column | Role |
| --- | --- |
| `zeile_id` | Primary key; stable SQLite line ID with accuracy 0. |
| `buchung_id` | Foreign key to `buchungen`. |
| `zeilennummer` | One-based line position with accuracy 0. |
| `konto` | Foreign key to `konten`. |
| `soll` | Debit amount in EUR, or `0,00`. |
| `haben` | Credit amount in EUR, or `0,00`. |
| `steuersatz` | VAT rate as a percentage, for example `19,00`. |
| `steuerfall` | Canonical tax case, such as `standard_19` or `small_business`. |
| `beleg_id` | Foreign key to `belege` with accuracy 0. |
| `notiz` | Line description or source item text. |

### `beleg_buchung`

One row per document-to-posting association. Its primary key is the pair
`(beleg_id, buchung_id)`. This link table supports a document that relates to
more than one posting and a posting that needs more than one document. Add a
`zuordnung_typ` column if the source can distinguish source-document and
payment-proof links; otherwise the two columns are sufficient.

### `stammdaten`

One row per key/value fact, with `schluessel` as primary key. Use rows for
company name, tax identifiers, legal tax regime, accounting period, and export
profile settings. If settings become time-versioned, add `kategorie`,
`wert_typ`, and `gueltig_ab` together and update the key definition rather
than silently reusing one mutable value.

### Relationships

```text
belege 1 ---- * beleg_buchung * ---- 1 buchungen
buchungen 1 ---- * buchungszeilen * ---- 1 konten
stammdaten provides versioned company/period/export context
```

The internal event remains the source of truth. The export must not create a
second mutable ledger, and reconstructing the EÜR from these tables must
produce the same totals as the internal journal.

## Handover readiness gate

A package is ready only after all of the checks in this section pass on the
exact final directory that is handed over.

### Scope and accounting content

- Confirm the taxpayer, tax years, reporting period, currency, and requested
  audit scope with the person responsible for the handover.
- Include every requested master record, transaction, opening/closing fact,
  document reference, and relevant link. Exclude only what the requester has
  expressly scoped out.
- If electronic source documents are requested, include the actual document
  bytes with paths that resolve inside the delivered package or use the
  agreed document repository. A private workstation path that does not work
  on the recipient's machine is only a reference, not delivery of the file.
- Freeze the source ledger before export. The exported records must match the
  immutable journal and audit chain, with no open drafts or later edits.
- Reconcile event counts, posting counts, line counts, net/VAT/gross totals,
  and EÜR result against the internal journal.
- Ensure every exported posting and document has an audit-log trace and a
  reconstructable source identity.

### XML and package inventory

- Use the exact, unmodified `gdpdu-01-08-2002.dtd` beside `index.xml`, and
  declare it with the matching `DOCTYPE` system identifier.
- Parse and validate `index.xml` against that DTD. Also check that the XML is
  well formed before import.
- Verify that every `<URL>` resolves inside the package and every declared
  table exists. Conversely, every required CSV must be declared; CaseWare
  reports a missing table or an unresolved foreign-key target as an
  inconsistent handover ([CaseWare standard, p. 50][caseware-standard]).
- Extract the final ZIP into a clean directory and repeat validation there.
  Do not validate an unpacked staging directory while delivering a different
  archive.
- If hashes are published, calculate them from the final member bytes and
  verify them after extraction. A hash manifest is supplemental and does not
  make an invalid DTD package valid.

### CSV shape and values

- Confirm every file is declared UTF-8, has no BOM, ends lines with CRLF, uses
  semicolon delimiters and double-quoted fields where needed, and has exactly
  one header row.
- Compare the physical header vector with the ordered `VariablePrimaryKey` and
  `VariableColumn` names in `index.xml`; reject missing, extra, reordered, or
  renamed columns.
- Confirm `Range/From=2` for every file with the package header convention and
  that no preamble exists before the header.
- Check every primary key for non-empty, unique values, including composite
  keys. Check every foreign-key value against its declared target.
- Check that every `Date` value matches its declared format and every
  `Numeric` value has no more decimal places than its `Accuracy`.
- Recompute money from the original integer cents and verify sums. Do not
  convert through binary floating point. Check debit/credit balance, implied
  VAT, and header-to-line totals.
- Scan for control characters, unmatched quotes, unescaped field delimiters,
  locale-dependent text, private workstation paths, credentials, and leaked
  secrets. Audit data is expected in the package; secrets are not.

### Import and handoff approval

- Run `index.xml` and all tables through IDEA with SmartX/SmartV on the target
  version and record the result, warnings, and any manual mapping choices.
- Have the responsible accountant compare imported counts and totals with the
  frozen source ledger and approve the exact final archive.
- Store the export version, DTD hash, archive hash, file count, row counts,
  validation output, and approver in the handover record.

The DTD check proves XML grammar. Only a real IDEA/SmartX import and a content
review can establish that the package actually imports and represents the
requested bookkeeping.

## What remains unverified without IDEA/SmartV

An offline DTD validation and CSV inspection cannot establish importer
behavior. In particular, they cannot prove that the target IDEA/SmartX version
will accept the ZIP layout, skip each header exactly once, preserve UTF-8 text,
interpret every declared date and decimal value, recognize the foreign keys,
or expose the intended column names and types in its analysis views. CaseWare
describes SmartV as the component that checks `index.xml` and the data for
conformity and technical errors, and identifies an actual IDEA for
GDPdU/GoBD import as the safe final test
([CaseWare standard, p. 50][caseware-standard]).

This repository reference has not itself been exercised through a real
IDEA/SmartX import. Do not turn the skeleton above into a claim of end-to-end
interoperability until that test has been run against a generated package,
including a package where descriptions contain umlauts, semicolons, quotation
marks, negative amounts, and a document linked to multiple postings.

## Sources

All sources accessed 3 December 2026.

- [BMF, Abgabenordnung handbook 2025, Anhang 33, Anlage: Ergänzende
  Informationen zur Datenüberlassung][bmf-anlage]. Sections 1.1–1.4 define the
  voluntary technical standard, denormalized delivery, and sample-index CSV
  conventions.
- [BMF, GoBD amendment of 11 March 2024][bmf-gobd-2024]. Supplies the amended
  Rz. 167 definition of Datenüberlassung (Z3).
- [BMF, GoBD second amendment of 14 July 2025][bmf-gobd]. Confirms the current
  GoBD context and effective date.
- [Abgabenordnung § 147][ao147]. Statutory basis in subsection (6), point 3 for
  transfer of data in a machine-evaluable format.
- [CaseWare/Audicon, Beschreibungsstandard für die Datenträgerüberlassung,
  version 1.6, 1 March 2019][caseware-standard]. Primary technical description
  of `index.xml`, DTD use, element semantics, defaults, examples, and import
  validation limits.
- [CaseWare, Beschreibungsstandard downloads][caseware-downloads]. Official
  distribution page for the index template and the 2002, 2004, and 2019 DTDs.
- [CaseWare, Z3-Daten im Beschreibungsstandard][caseware-z3]. Distinguishes
  technical export conformity from substantive coverage.
- [DATEV, documentation no. 9211123, GDPdU/GoBD export][datev-doc].
  Manufacturer documentation confirming the role of `Index.xml` and the
  accompanying 2002 DTD in a product export.

[bmf-anlage]: https://ao.bundesfinanzministerium.de/ao/2025/Anhaenge/BMF-Schreiben-und-gleichlautende-Laendererlasse/Anhang-33/anlage.html
[bmf-gobd-2024]: https://www.bundesfinanzministerium.de/Content/DE/Downloads/BMF_Schreiben/Weitere_Steuerthemen/Abgabenordnung/AO-Anwendungserlass/2024-03-11-aenderung-gobd.pdf?__blob=publicationFile&v=3
[bmf-gobd]: https://www.bundesfinanzministerium.de/Content/DE/Downloads/BMF_Schreiben/Weitere_Steuerthemen/Abgabenordnung/2025-07-14-GoBD-2-aenderung.html
[ao147]: https://www.gesetze-im-internet.de/ao_1977/__147.html
[caseware-standard]: https://www.caseware.net/fileadmin/audicon/media/allgemeine_bilder/Beschreibungsstandard-GDPdU-01-03-2019.pdf
[caseware-downloads]: https://www.caseware.com/de/beschreibungsstandard
[caseware-z3]: https://www.caseware.net/loesungen/tax-compliance/gobd/z3-datenzugriff-wie-kann-ich-meine-daten-im-beschreibungsstandard-exportieren/
[datev-doc]: https://www.datev.de/dnlexom/v2/content/documents/9211123/pdf
