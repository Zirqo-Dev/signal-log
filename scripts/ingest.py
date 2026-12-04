#!/usr/bin/env python3
"""Build Signal Log entry rows for the Base lane from scout-raw-data run files.

One row per pool, written once, at the pool's first sighting, never edited.
A row is built from its first-sighting run file (HHMMSS.jsonl.gz and its
.meta.json) alone: no network call, no later data. latest.json is never read.

Ingest reads every unprocessed data/base/YYYY-MM-DD/HHMMSS.jsonl.gz in path
(time) order, appends new rows to entries/base/YYYY-MM-DD.jsonl.gz (the run's
UTC day) and records each file in entries/base/processed.txt. A day file is
rewritten as its old rows, byte for byte, followed by the new rows; rows are
in (run_ts, signal_id) order, keys sorted, gzip mtime 0, so a rebuild from
the same run files gives the same bytes.

This file is self-contained on purpose: ingest_version is its sha256, so it
covers every rule that shapes a row, the frozen asset rules included.

Stdlib only. Usage:
  python3 scripts/ingest.py --source PATH/TO/scout-raw-data/data/base [--out .]
                            [--max-files N] [--live]
"""
import argparse
import gzip
import hashlib
import io
import json
import math
import os
import re
import sys
from datetime import datetime, timedelta, timezone

LANE = "base"
CHAIN = "base"
ENTRIES_DIR = os.path.join("entries", LANE)
PROCESSED = "processed.txt"
EMBARGO_FILE = "embargo.json"
GOLIVE_FILE = "golive.json"
NEW_SOURCE = "new"

# Sample groups (Signal Log Spec v1; DECISIONS 2026-12-04).
NEW_HASH_SLICE = 10          # sha256(token) first 8 bytes mod 100 < 10: a fixed 10% slice
NEW_HASH_P = 0.1
LATE_LIST_P = 1.0
WARM_UP_DAY = "2026-10-21"                    # the log's first day
LOG_START_TS = "2026-10-21T15:15:11+00:00"    # ts of scout-raw-data's first run file

# Known quote assets on Base (addresses checked against scout-raw-data rows).
# When a new pool's base token is one of these, new_hash hashes the other
# token, so one quote asset is never picked or skipped wholesale (owner,
# 2026-12-04). QUOTE_ASSETS (frozen copy below) is included too.
WETH = "0x4200000000000000000000000000000000000006"
USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
CBBTC = "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf"
ZORA = "0x1111111111166b7fe7bd91427724b487980afc69"

TX_KEYS = ("buys", "sells", "buyers", "sellers")

# --- BEGIN FROZEN ASSET RULES ---
# Frozen copy of Zirqo-Dev/baseline-desk core/verify.py at
# 44ac80da84d191d077be8ddd365c3e02957939a4 (ASSET, QUOTE_ASSETS, _FIAT,
# _WRAPPED, norm_symbol, asset_kind). Never edited to follow upstream.
# CHANGED FROM THE ORIGINAL: asset_kind() has no base_pairs/quote_pairs
# arguments and no "quote_pairs > base_pairs" clause. Pair counts would be
# fetched after the sighting and leak later data into the entry, so the spec
# forbids them. A token is "quote" only through QUOTE_ASSETS.
ASSET = {
    "fiat": ("EUR", "GBP", "CHF", "JPY", "CAD", "AUD", "SGD"),  # with 0-2 letters before, 0-1 after (tGBP, EURC)
    "stable_names": {"DAI", "GHO", "FRAX"},
    "wrapped_price_usd": 100,  # a fresh launch never trades this high; wrapped ETH/BTC and tokenized stocks do
    "wrapped_prefixes": ("W", "WT", "CB", "ST", "WST", "MS", "R", "WE", "EZ", "RS", "T", "L", "SUPERO"),
    "wrapped_majors": ("ETH", "BTC"),
}
QUOTE_ASSETS = {"0x1111111111166b7fe7bd91427724b487980afc69"}  # ZORA (WETH, ETH and USDC never become leads)
_FIAT = re.compile(r"[A-Z]{0,2}(%s)[A-Z]?" % "|".join(ASSET["fiat"]))
_WRAPPED = re.compile(r"(%s)?(%s)B?" % ("|".join(sorted(ASSET["wrapped_prefixes"], key=len, reverse=True)),
                                         "|".join(ASSET["wrapped_majors"])))


def norm_symbol(symbol):
    """BL-31: the symbol uppercased, letters and digits only ("I O F" = "IOF", "U.S OIL" = "USOIL"); "" if none."""
    return "".join(ch for ch in str(symbol or "").upper() if ch.isalnum())


def asset_kind(symbol, price, address):
    """BL-31: "stable", "wrapped", "quote" or "" for one token, from data in hand. Never raises.

    stable  : the normalized symbol contains USD, or is 0-2 letters + EUR/GBP/CHF/JPY/CAD/AUD/SGD + 0-1 letter, or DAI/GHO/FRAX
    wrapped : price >= 100 USD, or the symbol is a wrapped/staked ETH or BTC name (cbETH, wstETH, msETH, cbBTC, superOETHb)
    quote   : a known quote asset (ZORA). (Pair-count clause removed: see the note above.)
    """
    s = norm_symbol(symbol)
    if "USD" in s or _FIAT.fullmatch(s) or s in ASSET["stable_names"]:
        return "stable"
    if (isinstance(price, (int, float)) and not isinstance(price, bool) and price >= ASSET["wrapped_price_usd"]) \
            or _WRAPPED.fullmatch(s):
        return "wrapped"
    if str(address or "").lower() in QUOTE_ASSETS:
        return "quote"
    return ""
# --- END FROZEN ASSET RULES ---

# sha256 of baseline-desk core/verify.py at 44ac80da (the whole original file).
ASSET_RULES_SOURCE_SHA256 = "a8feefc666b11bc6e0c8dd316cef58613c6915ebd8b76c996860aac114479037"

HASH_QUOTE_ASSETS = frozenset({WETH, USDC, CBBTC, ZORA} | QUOTE_ASSETS)


def _file_bytes(path):
    with open(path, "rb") as fh:
        return fh.read()


def ingest_version(path=__file__):
    """sha256 of this script."""
    return hashlib.sha256(_file_bytes(path)).hexdigest()


def asset_rules_copy_sha256(path=__file__):
    """sha256 of the trimmed frozen copy: the bytes between the BEGIN and END
    marker lines, markers included."""
    body = _file_bytes(path)
    begin = body.index(b"# --- BEGIN FROZEN ASSET RULES ---")
    end_marker = b"# --- END FROZEN ASSET RULES ---"
    end = body.index(end_marker, begin) + len(end_marker)
    return hashlib.sha256(body[begin:end]).hexdigest()


# ------------------------------------------------------------- small helpers

def parse_ts(value):
    """ISO 8601 ("Z" allowed) -> aware datetime, None when it does not parse."""
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def fmt_ts(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def to_float(value):
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def token_address(row, key):
    """Lower-case token address from the included token object, else from the
    relationship id ("base_0x...")."""
    attr = row.get(key + "_attr") or {}
    addr = attr.get("address")
    if not addr:
        rid = (row.get("relationships") or {}).get(key) or ""
        addr = rid.split("_", 1)[1] if "_" in rid else None
    return addr.lower() if isinstance(addr, str) and addr else None


def hash_bucket(address):
    """0-99 from the first 8 bytes of sha256(lower-case address)."""
    digest = hashlib.sha256(address.lower().encode("ascii")).digest()
    return int.from_bytes(digest[:8], "big") % 100


def in_new_hash_slice(address):
    return hash_bucket(address) < NEW_HASH_SLICE


def hash_token(base, quote):
    """The token new_hash hashes: the base token, unless it is a known quote
    asset and the quote token is not, then the quote token."""
    if base in HASH_QUOTE_ASSETS and quote and quote not in HASH_QUOTE_ASSETS:
        return quote
    return base


def dumps(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def gzip_bytes(lines):
    """Deterministic gzip: no file name, mtime 0, level 9."""
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0, compresslevel=9) as gz:
        for line in lines:
            gz.write(line.encode("ascii") + b"\n")
    return buf.getvalue()


def read_lines(path):
    if not os.path.exists(path):
        return []
    with gzip.open(path, "rt", encoding="ascii") as fh:
        return [line.rstrip("\n") for line in fh if line.strip()]


def write_atomic(path, data):
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


def load_embargo(root):
    path = os.path.join(root, EMBARGO_FILE)
    if not os.path.exists(path):
        return frozenset()
    with open(path, encoding="utf-8") as fh:
        return frozenset(json.load(fh)["dates"])


# ------------------------------------------------------------- run files

def list_run_files(source):
    """-> sorted ["YYYY-MM-DD/HHMMSS.jsonl.gz"] under the scout data/base dir."""
    out = []
    for day in sorted(os.listdir(source)):
        d = os.path.join(source, day)
        if not (os.path.isdir(d) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day)):
            continue
        for name in sorted(os.listdir(d)):
            if re.fullmatch(r"\d{6}\.jsonl\.gz", name):
                out.append(f"{day}/{name}")
    return out


def read_run(source, rel):
    gz_path = os.path.join(source, *rel.split("/"))
    meta_path = gz_path[: -len(".jsonl.gz")] + ".meta.json"
    with open(meta_path, encoding="utf-8") as fh:
        meta = json.load(fh)
    rows = []
    with gzip.open(gz_path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    return meta, rows


def weth_price(rows):
    """WETH's USD price from the run's own rows: the WETH pool (WETH as base
    or quote) with the largest reserve_in_usd, ties by pool address. The
    value is kept as GeckoTerminal gave it. None when the run has no such
    pool with a price."""
    best = None
    for r in rows:
        a = r.get("attributes") or {}
        if token_address(r, "base_token") == WETH:
            price = a.get("base_token_price_usd")
        elif token_address(r, "quote_token") == WETH:
            price = a.get("quote_token_price_usd")
        else:
            continue
        if to_float(price) is None:
            continue
        key = (to_float(a.get("reserve_in_usd")) or 0.0, str(r.get("pool") or "").lower())
        if best is None or key > best[0]:
            best = (key, price)
    return best[1] if best else None


def run_coverage(meta, rows):
    """The pool_created_at span of the run's new_pools rows: from the meta's
    new_paging when it has one ("meta.new_paging"), else derived from the
    rows whose sources include "new" ("rows"), as log_base.py computes it."""
    np_ = meta.get("new_paging")
    if isinstance(np_, dict) and "oldest_created_at" in np_:
        oldest, newest, frm = np_.get("oldest_created_at"), np_.get("newest_created_at"), "meta.new_paging"
    else:
        vals = []
        for r in rows:
            if NEW_SOURCE in (r.get("sources") or []):
                raw = (r.get("attributes") or {}).get("pool_created_at")
                dt = parse_ts(raw)
                if dt is not None:
                    vals.append((dt, raw))
        oldest = min(vals, key=lambda v: v[0])[1] if vals else None
        newest = max(vals, key=lambda v: v[0])[1] if vals else None
        frm = "rows"
    return {"from": frm, "oldest_created_at": oldest, "newest_created_at": newest,
            "calls": meta.get("calls"), "ok": meta.get("ok")}


def tx_subset(transactions):
    out = {}
    for window, v in sorted((transactions or {}).items()):
        if isinstance(v, dict):
            out[window] = {k: v.get(k) for k in TX_KEYS}
    return out


def sample_group(is_new, subject, seen_tokens, run_day, created_dt):
    """-> (sample_group, p_pick). subject is hash_token(base, quote): the
    token the pool is about (the other token when the base is a known quote
    asset).

    new_hash  : a new_pools sighting whose subject token is in the fixed 10%
                hash slice. p_pick 0.1.
    warm_up   : first seen on the log's first day, not from new_pools, and
                created before the log's first run. p_pick null.
    late_list : not from new_pools and its subject token never seen before
                (as base or quote) in an earlier run. p_pick 1.0.
    else (None, None)."""
    if is_new:
        return ("new_hash", NEW_HASH_P) if subject and in_new_hash_slice(subject) else (None, None)
    if run_day == WARM_UP_DAY and created_dt is not None and created_dt < parse_ts(LOG_START_TS):
        return ("warm_up", None)
    if subject and subject not in seen_tokens:
        return ("late_list", LATE_LIST_P)
    return (None, None)


def build_rows(rel, meta, raw_rows, known_ids, seen_tokens, versions):
    """Entry rows for the pools in one run file that were never logged.
    known_ids and seen_tokens are the state before this run; neither is
    changed here."""
    run_ts_dt = parse_ts(meta["ts"])
    run_ts = fmt_ts(run_ts_dt)
    duration = meta.get("duration_s")
    duration = to_float(duration) if duration is not None else None
    knowable_dt = run_ts_dt + timedelta(seconds=math.ceil(duration or 0))
    knowable_ts = fmt_ts(knowable_dt)
    run_day = rel.split("/")[0]
    weth = weth_price(raw_rows)
    coverage = run_coverage(meta, raw_rows)

    out = {}
    for r in raw_rows:
        pool = str(r.get("pool") or "").lower()
        if not pool:
            continue
        sid = f"{LANE}:{CHAIN}:{pool}"
        if sid in known_ids or sid in out:
            continue
        a = r.get("attributes") or {}
        bt = r.get("base_token_attr") or {}
        qt = r.get("quote_token_attr") or {}
        base = token_address(r, "base_token")
        quote = token_address(r, "quote_token")
        sources = list(r.get("sources") or [])
        is_new = NEW_SOURCE in sources
        subject = hash_token(base, quote) if base else None
        created_raw = a.get("pool_created_at")
        created_dt = parse_ts(created_raw)
        group, p_pick = sample_group(is_new, subject, seen_tokens, run_day, created_dt)
        age = int((knowable_dt - created_dt).total_seconds()) if created_dt else None
        out[sid] = {
            "signal_id": sid,
            "lane": LANE,
            "chain": CHAIN,
            "pool": pool,
            "run_file": rel,
            "run_ts": run_ts,
            "knowable_ts": knowable_ts,
            "sources": sources,
            "ranks": r.get("ranks") or {},
            "sample_group": group,
            "p_pick": p_pick,
            "hash_token": subject if is_new else None,
            "dex": (r.get("relationships") or {}).get("dex"),
            "base_token": base,
            "quote_token": quote,
            "base_symbol": bt.get("symbol"),
            "base_name": bt.get("name"),
            "quote_symbol": qt.get("symbol"),
            "pool_created_at": created_raw,
            "age_at_sight_s": age,
            "price_usd": a.get("base_token_price_usd"),
            "reserve_usd": a.get("reserve_in_usd"),
            "fdv_usd": a.get("fdv_usd"),
            "market_cap_usd": a.get("market_cap_usd"),
            "volume_usd": a.get("volume_usd"),
            "transactions": tx_subset(a.get("transactions")),
            "price_change_percentage": a.get("price_change_percentage"),
            "base_asset_kind": asset_kind(bt.get("symbol"), to_float(a.get("base_token_price_usd")), base),
            "quote_asset_kind": asset_kind(qt.get("symbol"), to_float(a.get("quote_token_price_usd")), quote),
            "asset_rules_source_sha256": ASSET_RULES_SOURCE_SHA256,
            "asset_rules_copy_sha256": versions["asset_rules_copy"],
            "weth_price_usd": weth,
            "run_coverage": coverage,
            "collector_version": meta.get("script_version"),
            "ingest_version": versions["ingest"],
        }
    return [out[k] for k in sorted(out)]


# ------------------------------------------------------------- state

def load_state(out_root):
    """-> (processed [rel], known signal_ids, seen tokens, {day: [lines]})."""
    edir = os.path.join(out_root, ENTRIES_DIR)
    processed = []
    p = os.path.join(edir, PROCESSED)
    if os.path.exists(p):
        with open(p, encoding="ascii") as fh:
            processed = [line.strip() for line in fh if line.strip()]
    known, seen, days = set(), set(), {}
    if os.path.isdir(edir):
        for name in sorted(os.listdir(edir)):
            m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})\.jsonl\.gz", name)
            if not m:
                continue
            lines = read_lines(os.path.join(edir, name))
            days[m.group(1)] = lines
            for line in lines:
                row = json.loads(line)
                if row["signal_id"] in known:
                    raise SystemExit(f"duplicate signal_id in entries: {row['signal_id']}")
                known.add(row["signal_id"])
                for t in (row.get("base_token"), row.get("quote_token")):
                    if t:
                        seen.add(t)
    return processed, known, seen, days


def ingest(source, out_root=".", max_files=None, live=False, log=print):
    """Process unprocessed run files in time order. -> list of processed rels."""
    versions = {"ingest": ingest_version(), "asset_rules_copy": asset_rules_copy_sha256()}
    embargo = load_embargo(out_root)
    processed, known, seen, days = load_state(out_root)
    done = set(processed)
    last = max(processed) if processed else None
    todo = [rel for rel in list_run_files(source) if rel not in done]
    if last is not None:
        early = [rel for rel in todo if rel < last]
        if early:
            raise SystemExit(f"out-of-order run file(s) older than {last}: {early[:3]}; "
                             "first sighting is no longer certain, needs the owner")
    if max_files is not None:
        todo = todo[:max_files]

    touched = set()
    shown_files = shown_rows = 0
    for rel in todo:
        meta, raw_rows = read_run(source, rel)
        new = build_rows(rel, meta, raw_rows, known, seen, versions)
        day = rel.split("/")[0]
        lines = days.setdefault(day, [])
        if lines and new and json.loads(lines[-1])["run_ts"] > new[0]["run_ts"]:
            raise SystemExit(f"{rel}: run_ts earlier than the last row of {day}")
        for row in new:
            lines.append(dumps(row))
            known.add(row["signal_id"])
        for row in new:
            for t in (row["base_token"], row["quote_token"]):
                if t:
                    seen.add(t)
        touched.add(day)
        processed.append(rel)
        if day not in embargo:
            shown_files += 1
            shown_rows += len(new)

    edir = os.path.join(out_root, ENTRIES_DIR)
    os.makedirs(edir, exist_ok=True)
    for day in sorted(touched):
        write_atomic(os.path.join(edir, f"{day}.jsonl.gz"), gzip_bytes(days[day]))
    if todo:
        write_atomic(os.path.join(edir, PROCESSED),
                     ("\n".join(sorted(processed)) + "\n").encode("ascii"))
    if live and todo and not os.path.exists(os.path.join(out_root, GOLIVE_FILE)):
        meta, _ = read_run(source, todo[-1])
        golive = {"go_live_ts": fmt_ts(parse_ts(meta["ts"])), "first_live_run": todo[-1]}
        write_atomic(os.path.join(out_root, GOLIVE_FILE), (dumps(golive) + "\n").encode("ascii"))
    # Counts from embargoed days are never printed (embargo.json).
    log(f"ingest: outside the embargo {shown_files} run file(s), {shown_rows} new row(s); "
        "embargoed days are not summarised")
    return todo


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--source", required=True, help="scout-raw-data's data/base directory")
    ap.add_argument("--out", default=".", help="signal-log repo root")
    ap.add_argument("--max-files", type=int, default=None)
    ap.add_argument("--live", action="store_true", help="a live ingest: writes golive.json once")
    args = ap.parse_args(argv)
    ingest(args.source, args.out, args.max_files, args.live)
    return 0


if __name__ == "__main__":
    sys.exit(main())
