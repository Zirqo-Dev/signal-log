# Decisions

Owner decisions and the definitions built on them. Newest last.

## 2026-12-04: Signal Log Spec v1 (owner)

Approved by the owner. Entries: one row per pool, written once at first
sighting, never edited, from the first-sighting run file alone, no network.
Outcomes in separate files (m0; marks at +1 h, +6 h, +24 h, +3 d, +7 d,
+14 d; paths for the sample). Keyless GeckoTerminal, 5 calls a minute.

## 2026-12-04: scope A for BL-54 (owner)

This story: code, tests, docs, `ingest.yml` (dispatch only, not dispatched)
and the entry backfill. Not in it: the outcome backfill (about 4,000 calls),
any cron-job.org job, any schedule, any dispatch. Each needs its own go.

## 2026-12-04: embargo (owner)

One date list for all desks, `embargo.json`: sightings 2026-10-21 ..
2026-11-02 (BL-39 stage 2's window) get no outcomes and no paths, live or
backfill. Their entry rows are built but never analysed or summarised. Tests
use days from 2026-11-03 on. Signal-log data after 2026-11-08 is never used
to develop BL-38.

## 2026-12-04: evidence rule (owner)

Everything before go-live (the first live hourly ingest), the entry backfill
included, is practice data only. The test ledger is private and outside this
repo; `ledger_hashes.txt` holds only sha256 hashes of its entries.

Go-live, as built: the first `ingest.py --live` run writes `golive.json`
with `go_live_ts` = the run_ts of the newest run file it processed. Without
`--backfill`, outcomes are fetched only for signals with run_ts >= go_live_ts.
Run files that the first live ingest catches up on before that run are
practice data and get no outcomes without a backfill go. m0 is never fetched
in a backfill.

## 2026-12-04: no_trade window, choice A (owner)

`quote_status` = no_trade when a mark sees zero buys and zero sells in its
trade window: the smallest of 1 h, 6 h and 24 h that covers the time since
the last mark (its observed_ts; m0 counts from knowable_ts). GeckoTerminal
gives no window longer than 24 h, so for a gap over 24 h (the +3 d, +7 d and
+14 d marks) no_trade means "no trades in the last 24 h". Every mark row
stores `trade_window_h` (1, 6 or 24) so this stays visible. Tested in
`tests/test_outcomes.py` (Windows).

## 2026-12-04: asset flags without the pair-count clause (owner)

`base_asset_kind` / `quote_asset_kind` come from a frozen copy of
baseline-desk core/verify.py at 44ac80da (ASSET, QUOTE_ASSETS, _FIAT,
_WRAPPED, norm_symbol, asset_kind), with one change: `asset_kind()` has no
`base_pairs` / `quote_pairs` arguments and no `quote_pairs > base_pairs`
clause. Pair counts would be fetched later and leak into the entry, which
the spec forbids. A token is "quote" only through QUOTE_ASSETS. Recorded on
every row: `asset_rules_source_sha256` (the original verify.py,
a8feefc666b11bc6e0c8dd316cef58613c6915ebd8b76c996860aac114479037) and
`asset_rules_copy_sha256` (the trimmed copy between the markers in
`scripts/ingest.py`,
5a70f03d95f06e46936a9dd23eb6e13119362821a1d313636800275b0ba96dba).

## 2026-12-04: sample groups (owner, with the hash-side change)

- `new_hash` (p_pick 0.1): a sighting from new_pools whose hashed token falls
  in a fixed 10% slice: the first 8 bytes of sha256(lower-case address), as a
  big-endian integer, mod 100 < 10. Hashing the token, not the pool, means
  a token with several pools is not picked more often.
- Hash side (owner): if the pool's base token is a known quote asset (WETH
  0x4200000000000000000000000000000000000006, USDC
  0x833589fcd6edb6e08f4c7c32d4f71b54bda02913, cbBTC
  0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf, ZORA
  0x1111111111166b7fe7bd91427724b487980afc69, or any address in
  QUOTE_ASSETS), the other token is hashed instead, so one quote asset is
  never picked or skipped wholesale. If both are quote assets, the base is
  hashed. The hashed token is stored as `hash_token`.
- `late_list` (p_pick 1.0): not from new_pools (trending and/or top_volume
  only), and the pool's token (chosen the same way as the hashed token) was
  never seen in an earlier run, as base or quote. All get paths.
- `warm_up` (p_pick null): the established pools of the log's first day:
  first sighted in a 2026-10-21 run, not from new_pools, and with
  pool_created_at before the log's first run (2026-10-21T15:15:11+00:00).
  Their tokens count as seen. No paths. (Inside the embargo either way.)
- Otherwise sample_group and p_pick are null. Paths go to new_hash and
  late_list only.

## 2026-12-04: entry details (as built)

- `knowable_ts` = run_ts + ceil(duration_s), whole seconds.
- `weth_price_usd`: the WETH price from the run's own WETH pool (WETH as base
  or quote) with the largest reserve_in_usd, ties by pool address; null when
  the run has none.
- `run_coverage`: the pool_created_at span of the run's new_pools rows, from
  the meta's `new_paging` when present (`"from": "meta.new_paging"`), else
  derived from the rows (`"from": "rows"`), plus the meta's calls and ok.
- GeckoTerminal number strings are stored as given.
- A run file older than the newest processed one stops ingest with an error
  (first sighting would no longer be certain).
- Marks: a fetch_error row is kept and the mark retried, up to 3 attempts.
  Paths: status ok, empty (no candles), pool_gone (404) or fetch_error.

## 2026-12-04: marks store both sides' prices (owner)

- Every mark row (m0 included) stores `price_usd` (base) and
  `quote_token_price_usd` (quote, null when absent) from the same reply;
  tests value the non-quote token's side (the quote side when the base is a
  quote asset, e.g. WETH/TOKEN).

## 2026-12-04: go-live (owner)
The owner set the repo's Actions permission to read and write and dispatched ingest.yml once. Bot commit f5b080e wrote golive.json: go_live_ts 2026-12-04T19:25:27+00:00 (first live run 192527); the 182525 run file was caught up before it as practice data. The evidence clock starts at go_live_ts.

## 2026-12-04: hourly trigger by cron-job.org (owner)
A cron-job.org job "signal-log ingest" POSTs workflow_dispatch {"ref":"main"} at minute 40 of every hour UTC (first scheduled run 2026-12-04 20:40Z). ingest.yml itself stays workflow_dispatch only; no GitHub schedule. The job uses its own fine-grained token "signal-log cron" (this repo only; Actions read and write, Metadata read), which expires 2027-03-04: renew by late February. No token value is written anywhere.

## 2026-12-07: outcome backfill deferred (owner)
The outcome backfill (about 4,000 calls) is deferred to the 2026-12-18 revisit and decided together with BL-55 (the parallel test runner). Why: a backfilled mark is fetched at run time and keeps that observed_ts, so an old signal's +1 h .. +14 d marks would all be one current snapshot; only the sampled candle paths carry history; all of it is practice data only. Rejected: running it now as built; rescoping it to candle paths first; dropping it.

## 2026-12-10: missing trade counts are tx_missing, not no_trade (owner, BL-57)
`classify()` gives `quote_status` = no_trade only when buys and sells in the trade window are both present and both 0. If either is absent or null (a missing window block included), the mark gets `tx_missing`, even when the other count is positive: the count is unknown. `empty` keeps its meaning (a path with no candles) and is not reused. A tx_missing mark is done, never retried (no extra API calls), and counts as the last observed mark for the next trade window. The cut: mark rows observed before the BL-57 commit were labelled by the old rule (a missing count read as 0, so a missing count could show as no_trade or ok) and are never rewritten; a reader relabels any row from its raw `tx_h1` / `tx_h6` / `tx_h24` counts, not from `quote_status`. No new row field. Tested in `tests/test_outcomes.py` (MissingCounts).
