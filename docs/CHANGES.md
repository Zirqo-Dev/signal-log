# Changes

Dated record of what this repo logs and how. Changes to entry rules move only
with the owner's approval and a line here.

- 2026-12-04: BL-54, Signal Log Spec v1 (approved by the owner 2026-12-04).
  Entries for the Base lane from scout-raw-data run files; outcome and path
  code (not run on real data); `ingest.yml`, workflow_dispatch only.
- 2026-12-04: entry backfill over every scout-raw-data run file from
  2026-10-21 up to scout-raw-data commit
  ec21d93919729f9ed96aaf726d8ecb814f7ad4e0, 0 API calls. Practice data only
  (evidence rule). Asset rules frozen from baseline-desk core/verify.py at
  44ac80da84d191d077be8ddd365c3e02957939a4 (source sha256
  a8feefc666b11bc6e0c8dd316cef58613c6915ebd8b76c996860aac114479037; trimmed
  copy sha256 5a70f03d95f06e46936a9dd23eb6e13119362821a1d313636800275b0ba96dba).
- 2026-12-04: `embargo.json` (2026-10-21 .. 2026-11-02) and an empty
  `ledger_hashes.txt` added.
- 2026-12-04: mark rows (m0 and every mark) also store `quote_token_price_usd`
  from the same reply (null when absent). Outcomes only; entry rows and
  `ingest.py` unchanged, `ingest_version` unchanged.
- 2026-12-04: go-live at 19:25:27Z (golive.json, bot commit f5b080e); outcomes from then on; hourly ingest by cron-job.org workflow_dispatch at :40 UTC from 20:40Z (DECISIONS).
- 2026-12-10: BL-57, mark `quote_status` tx_missing when buys or sells in the trade window is absent or null; no_trade only when both are present and 0 (DECISIONS). Rows observed before this commit are not relabelled; relabel from raw `tx_h1` / `tx_h6` / `tx_h24`. Outcomes only; entry rows and `ingest.py` unchanged, `ingest_version` unchanged.
- 2026-12-10: BL-59, two test hashes appended to ledger_hashes.txt; the tests are registered and their text stays private.
