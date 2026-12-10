# signal-log

The Signal log for the Base lane (BL-54). Every Base pool that
[scout-raw-data](https://github.com/Zirqo-Dev/scout-raw-data) sights gets one
entry row, written once at its first sighting and never edited. Separate
files record what happened afterwards: prices at fixed marks for every
signal, and candle paths for a sample. Built to Signal Log Spec v1 (approved
by the owner 2026-12-04).

On-chain data provided by [GeckoTerminal](https://www.geckoterminal.com)

## Market data only

This repo is public and holds market data only: pool and token addresses,
prices, reserves, volumes, trade counts and the times they were seen. No
owner details, wallets, personal trades, filters or narrative tags. No
trading advice. No secrets: GeckoTerminal is used keyless.

## Practice vs evidence

Evidence rule (owner, 2026-12-04; scout-raw-data docs/CHANGES.md): rows whose
run ts is after a test's registration time in the test ledger may count as
evidence for that test, read through this repo and nowhere else.

- **Practice data.** Everything before go-live (the first live hourly
  ingest), the entry backfill in this repo included, and anything built from
  it. Never evidence.
- **Evidence.** Only rows from after go-live, and only for a test registered
  before them.

`golive.json` was written once by the first live ingest
(`ingest.py --live`): go-live is 2026-12-04 19:25:27Z (bot commit f5b080e).
Every entry before that is practice data.

### ledger_hashes.txt

The test ledger is private and lives outside this repo. When a test is
registered, the sha256 of its ledger entry (the entry's exact bytes) is
appended here as one lower-case hex line. This proves when a test was
registered and that it has not changed, without publishing the test. The
file is append-only. Each line is one registered test, in the order registered.

## Embargo

`embargo.json` holds one date list for all desks: sightings on
2026-10-21 .. 2026-11-02 (BL-39 stage 2's window) get no outcomes and no
paths, live or backfill. Their entry rows are built but never analysed or
summarised: no counts, shares or stats from those days in any report, test
output or doc. Tests use days from 2026-11-03 on.

Signal-log data after 2026-11-08 is never used to develop BL-38.

## Layout

```
scripts/ingest.py         entries from scout-raw-data run files; stdlib, no network
scripts/check_entries.py  fails if a signal_id repeats or a committed row changed
scripts/outcomes.py       m0, marks and paths from keyless GeckoTerminal
tests/                    unittest, synthetic fixtures, no network
entries/base/YYYY-MM-DD.jsonl.gz   entry rows by first-sighting run day (UTC)
entries/base/processed.txt         run files already ingested
outcomes/base/YYYY-MM-DD.jsonl.gz  m0 and mark rows, by observed day
paths/base/YYYY-MM-DD.jsonl.gz     candle paths, by observed day
embargo.json              the embargoed sighting days
golive.json               written by the first live ingest (2026-12-04 19:25:27Z)
ledger_hashes.txt         sha256 of private test-ledger entries
.github/workflows/ingest.yml   workflow_dispatch only
```

### Entry rows

One row per pool, `signal_id = base:base:<pool address, lower case>`
(Uniswap v4 ids are 66 characters). A row is built from its first-sighting
run file (`data/base/YYYY-MM-DD/HHMMSS.jsonl.gz` + `.meta.json`) alone; never
from `latest.json`, never with a network call.

- `run_ts` (the meta `ts`), `knowable_ts` = run_ts + ceil(duration_s),
  `run_file`, `sources` and `ranks` from that run only.
- `sample_group` / `p_pick`: `new_hash` (0.1), `late_list` (1.0),
  `warm_up` (null) or null; `hash_token` is the token new_hash hashed. See
  docs/DECISIONS.md.
- `pool`, `dex`, `base_token`, `quote_token` addresses; `base_symbol`,
  `base_name`, `quote_symbol` for display only.
- `pool_created_at`, `age_at_sight_s` (at knowable_ts).
- `price_usd` (base token, the sighting's price, never a buy price),
  `reserve_usd`, `fdv_usd`, `market_cap_usd`, `volume_usd`, `transactions`
  (buys, sells, buyers, sellers per window), `price_change_percentage`, as
  GeckoTerminal gave them.
- `base_asset_kind`, `quote_asset_kind` (stable / wrapped / quote / "") from
  a frozen copy of baseline-desk's asset rules without the pair-count
  clause; `asset_rules_source_sha256`, `asset_rules_copy_sha256`.
- `weth_price_usd` and `run_coverage` from the same run.
- `collector_version` (scout-raw-data's `script_version`) and
  `ingest_version` (sha256 of `scripts/ingest.py`).

Rebuilds are byte-identical: sorted keys, rows in (run_ts, signal_id) order,
gzip with no name and mtime 0. Rows are identical across zlib versions; the
compressed bytes may differ between zlib versions. `check_entries.py`
compares rows, not bytes.

### Outcomes and paths

Never written into entry rows. Marks at +1 h, +6 h, +24 h, +3 d, +7 d and
+14 d after knowable_ts, plus m0 at ingest, via the multi-pool endpoint
(30 pools a call). Each mark row: `due_ts`, `observed_ts`, `quote_status`
(ok / no_trade / tx_missing / fetch_error / pool_gone), `trade_window_h`, `price_usd` (base) and
`quote_token_price_usd` (quote) from the same reply, reserve,
volume and trade counts. no_trade only when buys and sells in the trade
window are both present and 0; tx_missing when either is absent or null (the
count is unknown; the mark is done, not retried). Rows observed before BL-57
read a missing count as 0: relabel from `tx_h1` / `tx_h6` / `tx_h24`, not from
`quote_status` (docs/DECISIONS.md). Paths for new_hash + late_list: 5-minute candles at
+3 d, hourly candles at +7 d and +14 d, each with its own status. Keyless
`https://api.geckoterminal.com/api/v2`, 5 calls a minute, back-off on 429.
Only signals from go-live on, unless the owner gives a separate go for a
backfill.

## Tests

```
python3 -m unittest discover -s tests
```
