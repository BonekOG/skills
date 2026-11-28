---
name: ebay-invoice-export
description: Use for an eBay invoice export that writes the invoice PDFs for paid, not-yet-shipped seller orders into a new local directory and stops; the ebay-invoice-print workflow runs it as its first step.
disable-model-invocation: true
---

# eBay Invoice Export

Turns the seller's paid, not-yet-shipped eBay orders into one invoice PDF per order inside a newly created directory, then stops. The normal path is the `ebay-invoice-print` workflow, which reads this file, exports, and prints the new directory in one request; this package never starts on its own.

## Run

```bash
python3 "<skill-dir>/scripts/export_paid_invoices.py" --json
```

Each run creates `<output-root>/<YYYY-MM-DD_HHMMSS>/` and reports it as `output_dir`. Only orders that are both `PAID` and not shipped (`NOT_STARTED`, `IN_PROGRESS`) become invoices; unpaid, cancelled, refunded, `FULFILLED`, `PARTIALLY_FULFILLED` and unknown states land in `skipped` with a reason. `--dry-run` lists the same selection without writing anything, `--lookback-days` widens the creation-date window, `--output-root` moves the parent directory.

Invoice numbers continue across runs from `<data_dir>/state.json`; an order that was invoiced before is reported under `existing` instead of being written twice. Pass `output_dir` from the result to the print step verbatim.

## Setup

`--check-config` verifies shop fields, eBay credentials and the seller login and exits 2 naming what is missing. The files come from `templates/config.toml` and `templates/.env.example`; `--init-config` creates them once without overwriting, and `scripts/post_install.py` does the same during installation.

Required are `shop.name`, `street`, `postal_code`, `city` and either `tax_id` or `vat_id`, because a German invoice needs the seller's name, address and tax identifier. `email`, `phone`, `bank_name`, `iban` and `bic` only fill the footer and can stay empty.

When the login is missing or rejected, `--login` opens the eBay consent page, waits for the redirect and stores the token under `<data_dir>/.tokens/`. The listener answers on `https://127.0.0.1:8765/callback` with a self-signed certificate, so accept the browser warning once; `--login-http` uses plain `http`, `--login-port` changes the port, and `--code "<redirect URL>"` takes a code from the address bar.

## Exit Codes

| Code | Then do                                                                    |
| ---- | -------------------------------------------------------------------------- |
| 0    | Done, also with zero eligible orders.                                      |
| 2    | Fix configuration or login, then repeat `--check-config`.                   |
| 3    | Some orders failed: report the invoice numbers and the `errors` entries.   |
| 6    | Unexpected failure: report the error.                                      |

A clean run is exit 0 with `ok: true` and empty `errors`. Never print credentials, tokens, or full eBay payloads.
