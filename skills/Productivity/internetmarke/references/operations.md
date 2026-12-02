# Operations

Run `status`, `list`, `pending` and `page-formats` with `--summary-json`. Their
safe summary contains only operational metadata: IDs, counts, EUR amounts,
PDF paths, pending state, `shop_order_id` where reconciliation needs it, and
stable error codes. Never open or grep `state.json` or a pending record, and
never read a stored PDF to diagnose the workflow.

## Sheet layout

One checkout is one sheet. A job with fewer recipients than the sheet capacity
still produces a full sheet with empty slots; twenty recipients at 2x5 become
two PDFs of ten. `--dry-run` and `--mock` use the layout stored by the last
live purchase, or 2x5 when none is stored, so their plan can differ from an
account with another page format. A real purchase reads the live catalog.

## Job ids and duplicates

Without `job_id` the package hashes the canonical sender-and-recipient JSON.
The same file then returns the stored PDFs instead of buying again. An explicit
`job_id` is only a lookup key: reusing it with different recipients returns the
old PDFs without comparing the content.

A completed job still blocks a second purchase when its PDFs were deleted
afterwards. That is intentional; `list --summary-json` reports the stored PDF
paths without exposing address data.

## Unknown purchase outcome

The package writes a `pending` record before sending a checkout and refuses
every further purchase while it exists.

1. Run `pending --summary-json`. Read only `pending`, `status`, `job_id`,
   `sheet_id`, `count`, `total_eur` and `shop_order_id`.
2. Compare `shop_order_id`, amount and count with the Portokasse movement.
3. Inspect the recovery plan with `recover --dry-run --summary-json`; it uses
   the stored result internally and exposes no link.
4. If the sheet is stored, run `recover --summary-json`. It saves the sheet to
   `output_dir` and never buys again.
5. Without a charge, `clear-pending --confirm --summary-json` releases the
   local block. It buys nothing and refunds nothing.
6. With a charge and neither a recoverable result nor a PDF, download the
   voucher from the portal into `output_dir`, then clear the record. The job
   stays `partial`. Do not ask for voucher content or address data in chat.

Never repeat `run` after a timeout. That is the path to duplicate postage. A
failure is resolved from its stable `error_code`; provider text, links, raw
JSON and address-bearing records stay opaque.

## Partial jobs

A started job stays `partial` until every planned sheet is stored, including
when it stops before the first PDF, and `run` refuses it. `forget-job JOB_ID
--confirm --summary-json` drops the job marker and keeps the PDFs, so a later
run of the same file buys every sheet again. After forgetting, build a job file
with only the unpurchased recipients and a new `job_id`.

## Data

`<storage.data_dir>/state.json` is internal state for the scripts. It can hold
jobs, sheets, addresses, download links and pending recovery data. Treat the
file, pending records, PDFs and all provider responses as opaque; do not open,
read, grep, edit, summarize or quote them. It never holds credentials.
