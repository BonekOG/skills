---
name: print-documents
description: Use when printing PDFs or other documents from one local directory through a named local printer, with dry-run, filtering, and resumable print status.
---

# Print Documents

Send the matching documents in one directory to a local printer. The default is a non-recursive batch of PDF files at the directory's top level.

## Inspect First

```bash
python3 "<skill-dir>/scripts/print_documents.py" \
  --directory "/absolute/path/to/documents" \
  --printer "Printer Name" \
  --dry-run \
  --json
```

`--extensions pdf,png` selects several file types. `--recursive` includes subdirectories. Hidden files and symlinks are skipped.

## Print

```bash
python3 "<skill-dir>/scripts/print_documents.py" \
  --directory "/absolute/path/to/documents" \
  --printer "Printer Name" \
  --json
```

The default command is `lp -d {printer} {file}`. Without `--printer`, it uses `lp {file}` and the system default printer.

Use a custom command when CUPS is not available:

```bash
python3 "<skill-dir>/scripts/print_documents.py" \
  --directory "/absolute/path/to/documents" \
  --command "/path/to/print-command --document {file}" \
  --json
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

Report the exact directory, printer, selected count, printed count, already-printed count, failures, and input file hashes from the JSON result. Do not retry a whole batch after a partial failure; rerun the same directory so successful document hashes are skipped.
