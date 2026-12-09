---
name: print-documents
description: Use when printing PDFs or other documents from one local directory through a named local printer, with dry-run, filtering, and resumable print status.
---

## Privacy Boundary

Treat document names and contents as private. Do not open, read, grep, render,
OCR, or summarize the files. Run only the documented script commands and use
their aggregate output; never inspect the directory to learn document names.

## Inspect First

```bash
python3 "<skill-dir>/scripts/print_documents.py" \
  --directory "/absolute/path/to/documents" \
  --printer "Printer Name" \
  --dry-run \
  --summary-json
```

`--extensions pdf,png` selects several file types. `--recursive` includes subdirectories. Hidden files and symlinks are skipped.

## Print

```bash
python3 "<skill-dir>/scripts/print_documents.py" \
  --directory "/absolute/path/to/documents" \
  --printer "Printer Name" \
  --summary-json
```

The default command is `lp -d {printer} {file}`. Without `--printer`, it uses `lp {file}` and the system default printer.

Use a custom command when CUPS is not available:

```bash
python3 "<skill-dir>/scripts/print_documents.py" \
  --directory "/absolute/path/to/documents" \
  --command "/path/to/print-command --document {file}" \
  --summary-json
```

The template is split into arguments and executed without a shell. An explicit `--printer` requires `{printer}` in the custom template.

## Print State

The script records job state in `.print-state.json` inside the document directory unless `--no-state` is used. A successful document hash is skipped on a later run against the same directory. A command that times out is recorded as `UNKNOWN` and is not retried automatically because the printer may already have accepted the job. Inspect the queue before using `--reprint-unknown` or `--reprint`.

Only use `--reprint` after confirming the earlier output physically; it bypasses duplicate-dispatch protection and can send another job.

## Exit Codes

| Code | Meaning                                                               |
| ---- | --------------------------------------------------------------------- |
| 0    | Every selected document was printed or was already successful         |
| 2    | Invalid arguments, state, or print command                            |
| 3    | One or more selected documents failed or has an unknown prior outcome |

A clean run is exit 0 with `ok: true` and `failed: 0`. Exit 0 means the print command accepted every job, not that the physical page output was visually verified.

## Reporting

Report only the aggregate `directory`, `printer`, `count`, `printed`,
`already_printed`/skipped and `failed` values returned by `--summary-json`.
Never report document names, relative paths, hashes, provider output or stderr,
and do not open the documents. Do not retry a whole batch after a partial
failure; rerun the same directory so successful documents are skipped.
