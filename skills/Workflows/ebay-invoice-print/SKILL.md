---
name: ebay-invoice-print
description: Use when the user asks to export, create or print eBay invoices, for example "exportiere mir alle eBay-Rechnungen"; writes invoice PDFs for the paid, not-yet-shipped orders and prints the invoices of the current date.
---

# eBay Invoice Print

This is the entry point for the invoice process. It runs the export, then prints the invoices that came out of it. A plain request such as "exportiere mir alle eBay-Rechnungen" is enough; the run continues into printing without a second request.

## Paths

Both step packages install flat under `~/.codex/skills`. The environment variables override the locations when the packages live elsewhere.

```bash
EXPORT="${EBAY_INVOICE_EXPORT_SKILL:-${CODEX_HOME:-$HOME/.codex}/skills/ebay-invoice-export}"
PRINT="${PRINT_DOCUMENTS_SKILL:-${CODEX_HOME:-$HOME/.codex}/skills/print-documents}"
ROOT="${EBAY_INVOICE_OUTPUT_ROOT:-$HOME/Documents/eBay-Rechnungen}"
PRINTER="${EBAY_INVOICE_PRINTER:-$(lpstat -d 2>/dev/null | sed -n 's/^[^:]*: //p' | head -n 1)}"
if [ -z "$PRINTER" ]; then
  set -- $(lpstat -e 2>/dev/null)
  [ "$#" -eq 1 ] && PRINTER="$1"
fi
printf 'export=%s\nprint=%s\nroot=%s\nprinter=%s\n' "$EXPORT" "$PRINT" "$ROOT" "$PRINTER"
```

An empty `printer` means the system has several queues and none is the default; name the intended one in `EBAY_INVOICE_PRINTER` before printing.

## 1. Read the export procedure

Read `$EXPORT/SKILL.md` before running anything; in this repository the same file is `skills/Productivity/ebay-invoice-export/SKILL.md`. It owns the configuration, the seller login and the script flags. Follow it here as the first step of this workflow.

## 2. Check Setup

```bash
python3 "$EXPORT/scripts/export_paid_invoices.py" --check-config --json
```

Stop when it exits non-zero. When `authorization.state` is `missing` or `invalid`, run `--login` once and continue only after it exits 0.

## 3. Export

```bash
python3 "$EXPORT/scripts/export_paid_invoices.py" \
  --lookback-days "${EBAY_INVOICE_LOOKBACK_DAYS:-90}" \
  --output-root "$ROOT" \
  --json
```

Continue only with exit 0. Take `output_dir` from the result as it is written. With exit 3, report the successful invoice numbers and the `errors` entries, and stop; do not print a partial batch. Never relax the payment or fulfillment filter to fill a batch.

## 4. Select the directories to print

With a non-empty `created`, print `output_dir` from the export result and nothing else: `DIRS=("<output_dir>")`. An export that wrote nothing removes its directory and returns a null `output_dir`.

With an empty `created`, the run wrote no new invoice, but invoices from the current date may already be on disk from an earlier run. Print every directory below `$ROOT` whose name starts with the current date in UTC, the clock the export uses for the directory name:

```bash
DIRS=()
for dir in "$ROOT"/"$(date -u +%F)"_*; do
  [ -d "$dir" ] && DIRS+=("$dir")
done
printf '%s\n' "${DIRS[@]}"
```

When that list is empty too, report that no invoices exist for the current date and stop without printing.

## 5. Print

```bash
for dir in "${DIRS[@]}"; do
  python3 "$PRINT/scripts/print_documents.py" \
    --directory "$dir" \
    --printer "$PRINTER" \
    --no-state \
    --json
done
```

`--no-state` is deliberate: the workflow does not check whether a document was printed before. Whoever starts it wants paper, so every PDF in the selected directories is sent again, including one that already went through the printer today.

## 6. Report

Report the invoice numbers and file names per directory, the exact directories, the printer name, and the printed and failed counts with every exit code. When one directory fails, report it and continue with the remaining ones; starting the workflow again repeats the whole print.
