---
name: internetmarke
description: Use when the user asks to buy Deutsche Post Internetmarke postage for Großbriefe from a JSON job with one sender and one or more recipients, to save the returned PDF sheets, or to recover a paid sheet without buying again; the skill never prints.
compatibility: Requires python3.
---

## Privacy boundary

Treat the job JSON and every stored sender or recipient value as opaque input.
Do not open, read, grep, parse, edit, summarize, quote, or otherwise inspect job
JSON, `config.toml`, `.env`, `state.json`, pending records, PDFs, or raw JSON.
Do not put sender or recipient values, including values for `--sender` or
`--recipient`, in chat. Run only the documented scripts, pass a job file by
path, and use `--summary-json` for every command whose result you need to read.

The summary output is deliberately limited to status, IDs, counts, EUR
amounts, PDF paths, the pending flag, `shop_order_id` when Portokasse
reconciliation needs it, and stable error codes. Never ask the user to paste
an address, stored record, PDF content, link, or raw provider response into
chat. Diagnose failures from `error_code` or setup issue codes and the
instructions in `references/operations.md`.

## Setup

`setup [--online]` creates `config.toml`, `.env` and `job.example.json` when
they are missing, reports stable setup issue codes and exits 2 until the
account can buy. `--online` also tests the DHL login.
`scripts/post_install.py` runs the same check during installation.

## Run

```bash
python3 "<skill-dir>/scripts/internetmarke.py" run "/abs/path/job.json" --summary-json
```

One job is one sender and its recipients. A sheet holds ten stamps at 2x5 and
becomes one PDF in `storage.output_dir`; a second run of a completed job
returns the stored files instead of buying again.

## Exit Codes

| Code | Then do                                                                  |
| ---- | ------------------------------------------------------------------------ |
| 0    | Done; `sheets[].pdf_path` holds one PDF per sheet                        |
| 2    | Setup, input or provider needs attention; act on `error_code`            |
| 4    | Purchase outcome unknown; never retry, follow `references/operations.md` |
| 6    | Unexpected failure; report the stable `internal` error code              |

A clean run is exit 0 with `ok: true`.
