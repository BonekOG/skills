---
name: ebay-invoice-export
description: Use for an eBay invoice export that writes the invoice PDFs for paid, not-yet-shipped seller orders; the ebay-invoice-print workflow runs it as its first step.
disable-model-invocation: true
compatibility: Requires python3.
---

## Privacy Boundary

Treat configuration, credentials, API payloads, state, generated jobs, logs, booking-event files, and invoice PDFs as private data. Never inspect them with `cat`, `less`, `jq`, `grep`, `python`, an editor, or PDF tools. This includes `config.toml`, `.env`, token stores, `state.json`, Internetmarke job JSON, eBay payloads, booking-event JSONL, and generated invoice or stamp PDFs. Do not quote or repeat names, addresses, email addresses, phone numbers, bank details, order or invoice identifiers, or raw error text in answers.

Use only the script commands documented below. The default, `--summary-json` and `--json` output are deliberately aggregate-only.

## Setup

`--check-config` verifies shop fields, eBay credentials, and the seller login, then exits 2 when setup is incomplete. The files come from `templates/config.toml` and `templates/.env.example`; `--init-config` creates them once without overwriting, and `scripts/post_install.py` does the same during installation.

Required are `shop.name`, `street`, `postal_code`, `city` and either `tax_id` or `vat_id`, because a German invoice needs the seller's name, address and tax identifier. `email`, `phone`, `bank_name`, `iban` and `bic` only fill the footer and can stay empty.

The same profile is the single source of truth for the `bookkeeper`
skill. Its optional `[bookkeeping]` section may set the journal database,
fiscal year or a small-business override; the company identity and the default
small-business flag are reused from `[shop]` and `[invoice]`.

When the login is missing or rejected, the user runs `--login` directly in a terminal; it opens the eBay consent page, waits for the redirect, and stores the token under `<data_dir>/.tokens/`. The listener answers on `https://127.0.0.1:8765/callback` with a self-signed certificate, so the user accepts the browser warning once; `--login-http` uses plain `http`, `--login-port` changes the port, and `--code "<redirect URL>"` takes a code from the address bar. Do not invoke login or code exchange as an agent task and do not request the command output.

## Run

```bash
python3 "<skill-dir>/scripts/export_paid_invoices.py" --summary-json
```

The result contains only `ok`, `exit_code`, `dry_run`, counts for created, existing, skipped, and failed invoices, `output_dir`, `dirs`, and an optional stamp aggregate. Report those aggregate values only. Each run creates `<output-root>/<YYYY-MM-DD_HHMMSS>/` and reports it as `output_dir`. Only orders that are both `PAID` and not shipped (`NOT_STARTED`, `IN_PROGRESS`) become invoices; other states are counted as skipped. `--dry-run` previews the selection without writing anything, `--lookback-days` widens the creation-date window, and `--output-root` moves the parent directory.

Invoice numbers continue across runs from `<data_dir>/state.json`; an order that was invoiced before is counted under `existing` instead of being written twice. Pass `output_dir` from the result to the print step verbatim without opening the PDFs.

`--buy-stamps` optionally buys the matching postage for the exported invoices and adds aggregate values under `stamps`: `ok`, `job_count`, `purchased_eur`, `stamp_dirs`, `warning_count`, and `skipped_count`. A safe combined command is:

```bash
python3 "<skill-dir>/scripts/export_paid_invoices.py" --summary-json --buy-stamps
```

For setup checks, use `python3 "<skill-dir>/scripts/export_paid_invoices.py" --summary-json --check-config`. If authorization is missing, ask the user to run the documented `--login` command themselves in a terminal and do not request its output.

## Bookkeeping handoff

Pass `--booking-events <private-file>` to write one private JSONL event per
created invoice. The events use the `bookkeeper.event.v1` contract and
are imported by the EÜR workflow. This option never appears in
`--summary-json` output and never opens or quotes a PDF. Stamp purchases are
appended as separate expense events only when a real purchase completed; mock
and dry runs write no accounting events.

The event file is a replay buffer. Do not delete it until the bookkeeping
import reports success. Its path, contents and the generated database are
private data under the privacy boundary above.

## Exit Codes

| Code | Then do                                                                  |
| ---- | ------------------------------------------------------------------------ |
| 0    | Done, also with zero eligible orders.                                    |
| 2    | Fix configuration or login, then repeat the documented check command.   |
| 3    | Some invoices failed or the booking-event file was not writable: report only aggregate counts. |
| 4    | Stamp purchase outcome unknown; inspect Portokasse, never retry blindly. |
| 6    | Unexpected failure: report only the aggregate failure status.            |

A clean run is exit 0 with `ok: true` and `error_count: 0`. Never print credentials, tokens, personal data, or full eBay payloads.
