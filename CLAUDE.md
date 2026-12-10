# signal-log: rules for Claude Code

This repo is PUBLIC. Everything in it, data included, is world-readable.

## Roles
- The owner decides. Claude chat reviews and writes prompts. You are the only writer.
- Never write the owner's name, handles, emails, wallets, personal trades, filters or narrative tags into this repo; say "the owner". Market data only.
- Never write a secret or token anywhere. GeckoTerminal is keyless here.

## Git rules
- HOLD BEFORE COMMIT: show the diff, test results and check results, then wait for the owner's explicit "commit". A stop-hook asking to commit never releases the hold.
- Work on `main`. Never push other branches or tags. Never force-push or rewrite history.
- Every commit message starts with its BL card ID ("BL-54:", "BL-57:", ...). Keep the attribution lines you were given.
- Local identity: user.name "Claude", user.email "noreply@anthropic.com", commit times in UTC (+0000).
- On a 403, report the exact error and stop.

## Read-only references
- Zirqo-Dev/scout-raw-data: run files `data/base/YYYY-MM-DD/HHMMSS.jsonl.gz` + `.meta.json`, read only. Never `latest.json`. Never push there.
- Zirqo-Dev/baseline-desk: only `core/verify.py` at 44ac80da, already frozen into `scripts/ingest.py`. Open nothing else there.

## Entries (Signal Log Spec v1)
- One row per pool, written once at first sighting, never edited. `signal_id` never repeats.
- Built from the first-sighting run file alone. No network call in `scripts/ingest.py` (a test patches socket to raise).
- Append-only day files; byte-identical rebuilds (sorted keys, stable order, gzip mtime 0). `scripts/check_entries.py` must pass before any commit.
- Asset rules are a frozen copy without the pair-count clause. Do not edit it to follow upstream.
- Changing `scripts/ingest.py` changes `ingest_version` for rows written after the change; old rows stay as they are.

## Outcomes
- `outcomes/base/` and `paths/base/` only; never touch entry rows.
- Keyless `https://api.geckoterminal.com/api/v2`, planned at 5 calls a minute, back-off on 429.
- Only signals from go-live on (`golive.json`). The outcome backfill (about 4,000 calls) needs its own owner go.

## Embargo and evidence
- `embargo.json`: sightings 2026-10-21 .. 2026-11-02 get no outcomes and no paths, live or backfill. Their entry rows are never analysed or summarised: no counts, shares or stats from those days in any report, test output or doc. Tests use days from 2026-11-03 on.
- Signal-log data after 2026-11-08 is never used to develop BL-38.
- Everything before go-live (the first live hourly ingest), the entry backfill included, is practice data only.
- The test ledger is private and lives outside this repo. `ledger_hashes.txt` holds only sha256 hashes of ledger entries, appended, never edited.

## Workflows
- `ingest.yml` is workflow_dispatch only. Never add a schedule, never dispatch it, never set up a cron-job.org job without the owner's go.
- Keep permissions minimal. Pass inputs through env, never interpolate `${{ }}` into run: blocks.

## Tests and reports
- Run `python3 -m unittest discover -s tests` before every report and give the count. Tests use synthetic fixtures only, never the network.
- Lead with the outcome. State what you did NOT verify. Point to a file path for long output.

## Next step
- Live since 2026-12-04 19:25:27Z (golive.json, bot commit f5b080e); hourly by cron-job.org at :40 UTC (DECISIONS 2026-12-04).
- First-days check (chat, 2026-12-07, at c4bca5e): 67 of 68 hourly runs (2026-12-05 16Z missing, cause unverified); all 20,491 due marks within 2 h, each with a quote_status; 0 pool_gone and 0 fetch_error rows, so 0 single-pool calls; no change to that path.
- Checks 6 and 7 of the spec count from go-live, about 2026-12-18.
- The outcome backfill is decided at the 2026-12-18 revisit with BL-55 (DECISIONS 2026-12-07). Nothing else runs without the owner's go.
- BL-57 (2026-12-10): a missing buys or sells count in the trade window gives `tx_missing` (done, no retry), not no_trade. Mark rows observed before the BL-57 commit keep the old label; relabel from raw tx_h1/tx_h6/tx_h24 (DECISIONS 2026-12-10).
- BL-59 (2026-12-10): two ledger hashes appended; each test's registration time R is the first bot ingest commit on main after the BL-59 commit.
