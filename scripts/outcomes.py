#!/usr/bin/env python3
"""Outcomes for Signal Log entries: m0, marks and paths, from keyless
GeckoTerminal. Writes outcomes/base/ and paths/base/ only; never touches an
entry row.

  m0     the first price fetched at ingest, for every signal from go-live on
  marks  +1 h, +6 h, +24 h, +3 d, +7 d, +14 d after knowable_ts, for every
         signal, via the multi-pool endpoint (30 pools a call)
  paths  for the sample (new_hash + late_list): 5-minute candles at +3 d,
         hourly candles at +7 d and +14 d, one fetch each with its own status

Mark quote_status: ok; no_trade (buys and sells in the trade window both
present and both 0, see trade_window_h); tx_missing (buys or sells in the
trade window absent or null, or the window block missing: unknown, not
no_trade; done, never retried); fetch_error; pool_gone. A pool missing from a multi-pool
reply gets a single-pool check: 404 = pool_gone, anything else = fetch_error.
Statuses are never merged: every attempt is its own row. A mark or path is
done once it has a row whose status is not fetch_error, or after MAX_ATTEMPTS
fetch_error rows. A late fetch is allowed and keeps its own observed_ts.

Embargo: signals whose run_ts day is in embargo.json get no m0, marks or
paths, live or backfill. Go-live: without --backfill only signals with
run_ts >= golive.json's go_live_ts are fetched; without golive.json nothing
is. m0 is never fetched in backfill.

Keyless https://api.geckoterminal.com/api/v2, planned at 5 calls a minute
(12 s apart), backing off on 429. Stdlib only. Usage:
  python3 scripts/outcomes.py [--root .] [--max-calls N] [--backfill]
"""
import argparse
import gzip
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

NETWORK = "base"
LANE = "base"
BASE_URL = "https://api.geckoterminal.com/api/v2"
HEADERS = {"Accept": "application/json;version=20230302", "User-Agent": "signal-log/0.1"}
SPACING_S = 12.0                 # 5 calls a minute
BACKOFF_S = (30, 60, 120)        # on 429 (and 5xx), then the call is a fetch_error
MULTI_MAX = 30
MAX_ATTEMPTS = 3
DEFAULT_MAX_CALLS = 40           # about 8 minutes at 5 calls a minute

H = 3600
D = 24 * H
MARKS = (("1h", H), ("6h", 6 * H), ("24h", D), ("3d", 3 * D), ("7d", 7 * D), ("14d", 14 * D))
MARK_ORDER = ("m0",) + tuple(m for m, _ in MARKS)
PATHS = (("5m@3d", 3 * D, "minute", 5, 300),
         ("1h@7d", 7 * D, "hour", 1, H),
         ("1h@14d", 14 * D, "hour", 1, H))
PATH_SAMPLE = ("new_hash", "late_list")
TRADE_WINDOWS_H = (1, 6, 24)
TX_KEYS = ("buys", "sells", "buyers", "sellers")

STATUS_OK, STATUS_NO_TRADE, STATUS_FETCH_ERROR, STATUS_POOL_GONE, STATUS_EMPTY = (
    "ok", "no_trade", "fetch_error", "pool_gone", "empty")
STATUS_TX_MISSING = "tx_missing"   # marks only; "empty" stays the paths' "no candles"


# ------------------------------------------------------------- time, files

def parse_ts(value):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def fmt_ts(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def dumps(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def gzip_bytes(lines):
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


def read_dir_rows(d):
    rows = []
    if os.path.isdir(d):
        for name in sorted(os.listdir(d)):
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.jsonl\.gz", name):
                rows.extend(json.loads(x) for x in read_lines(os.path.join(d, name)))
    return rows


def append_rows(d, rows, day_key):
    """Append rows to d/YYYY-MM-DD.jsonl.gz by day_key(row); old lines are
    kept byte for byte, new lines follow in (signal_id, name) order."""
    by_day = {}
    for r in rows:
        by_day.setdefault(day_key(r), []).append(r)
    os.makedirs(d, exist_ok=True)
    for day, new in sorted(by_day.items()):
        path = os.path.join(d, f"{day}.jsonl.gz")
        lines = read_lines(path)
        new.sort(key=lambda r: (r["signal_id"], r.get("mark") or r.get("path")))
        lines.extend(dumps(r) for r in new)
        tmp = path + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(gzip_bytes(lines))
        os.replace(tmp, path)


def load_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


# ------------------------------------------------------------- HTTP

class Client:
    """Keyless GeckoTerminal GET, SPACING_S apart, backing off on 429/5xx.
    get(path) -> (status, payload): status is the HTTP code (200, 404, ...),
    or None when the call never got an answer. Counts calls against a budget."""

    def __init__(self, max_calls, opener=None, sleep=time.sleep, clock=time.monotonic):
        self.max_calls = max_calls
        self.calls = 0
        self.log = []                 # [(path, status)]
        self._open = opener or self._urlopen
        self._sleep = sleep
        self._clock = clock
        self._last = None

    @staticmethod
    def _urlopen(url):
        req = urllib.request.Request(url, headers=HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, None

    def can_call(self):
        return self.calls < self.max_calls

    def _wait(self):
        if self._last is not None:
            gap = SPACING_S - (self._clock() - self._last)
            if gap > 0:
                self._sleep(gap)

    def get(self, path):
        for i in range(len(BACKOFF_S) + 1):
            self._wait()
            self.calls += 1
            try:
                status, payload = self._open(BASE_URL + path)
            except Exception:  # network error: no answer
                status, payload = None, None
            self._last = self._clock()
            self.log.append((path, status))
            retry = status == 429 or (status is not None and 500 <= status < 600)
            if not retry or i == len(BACKOFF_S):
                return status, payload
            self._sleep(BACKOFF_S[i])
        return status, payload


# ------------------------------------------------------------- marks

def trade_window_h(gap_s):
    """The smallest of 1, 6, 24 hours covering the gap since the last mark.
    A gap over 24 h still gets 24: no_trade then means "no trades in the
    last 24 h" (owner, 2026-12-04, choice A)."""
    for w in TRADE_WINDOWS_H:
        if gap_s <= w * H:
            return w
    return TRADE_WINDOWS_H[-1]


def _tx(attrs, window):
    t = ((attrs.get("transactions") or {}).get(window)) or {}
    return {k: t.get(k) for k in TX_KEYS}


def mark_row(sig, mark, due, observed, status, window_h, attrs):
    a = attrs or {}
    vol = a.get("volume_usd") or {}
    return {
        "signal_id": sig["signal_id"],
        "mark": mark,
        "due_ts": fmt_ts(due),
        "observed_ts": fmt_ts(observed),
        "quote_status": status,
        "trade_window_h": window_h,
        "price_usd": a.get("base_token_price_usd"),
        "quote_token_price_usd": a.get("quote_token_price_usd"),
        "reserve_usd": a.get("reserve_in_usd"),
        "volume_usd_h1": vol.get("h1"),
        "volume_usd_h24": vol.get("h24"),
        "tx_h1": _tx(a, "h1"),
        "tx_h6": _tx(a, "h6"),
        "tx_h24": _tx(a, "h24"),
    }


def classify(attrs, window_h):
    """tx_missing if buys or sells in the window is absent or null (a missing
    window block included), even when the other count is positive; no_trade
    only if both are present and 0; else ok (owner, 2026-12-10, BL-57)."""
    t = _tx(attrs, f"h{window_h}")
    if t["buys"] is None or t["sells"] is None:
        return STATUS_TX_MISSING
    if t["buys"] == 0 and t["sells"] == 0:
        return STATUS_NO_TRADE
    return STATUS_OK


def mark_due(sig, mark):
    k = parse_ts(sig["knowable_ts"])
    return k if mark == "m0" else k + timedelta(seconds=dict(MARKS)[mark])


def eligible(sig, embargo, go_live, backfill):
    if sig["run_ts"][:10] in embargo:
        return False
    if backfill:
        return True
    return go_live is not None and sig["run_ts"] >= go_live


def _state(rows, key):
    """{(signal_id, name): (done, attempts, last non-error row)}. Any status
    but fetch_error (tx_missing included) makes it done: no retry."""
    st = {}
    for r in rows:
        k = (r["signal_id"], r[key])
        done, attempts, last = st.get(k, (False, 0, None))
        status = r.get("quote_status") or r.get("status")
        if status == STATUS_FETCH_ERROR:
            attempts += 1
        else:
            done, last = True, r
        st[k] = (done or attempts >= MAX_ATTEMPTS, attempts, last)
    return st


def due_marks(signals, done_rows, now, embargo, go_live, backfill):
    """-> [(due, sig, mark)] due by now and not done, earliest first."""
    st = _state(done_rows, "mark")
    out = []
    for sig in signals:
        if not eligible(sig, embargo, go_live, backfill):
            continue
        for mark in MARK_ORDER:
            if mark == "m0" and backfill and not (go_live and sig["run_ts"] >= go_live):
                continue
            due = mark_due(sig, mark)
            if due > now or st.get((sig["signal_id"], mark), (False,))[0]:
                continue
            out.append((due, sig, mark))
    out.sort(key=lambda x: (x[0], x[1]["signal_id"], MARK_ORDER.index(x[2])))
    return out


def _prev_ts(sig, mark, st, batch_obs):
    """When the last mark was taken: its observed_ts, else its due_ts. m0's
    "last mark" is the sighting itself (knowable_ts)."""
    i = MARK_ORDER.index(mark)
    if i == 0:
        return parse_ts(sig["knowable_ts"])
    prev = MARK_ORDER[i - 1]
    if (sig["signal_id"], prev) in batch_obs:
        return batch_obs[(sig["signal_id"], prev)]
    last = st.get((sig["signal_id"], prev), (False, 0, None))[2]
    if last is not None:
        return parse_ts(last["observed_ts"])
    return mark_due(sig, prev)


def run_marks(client, signals, done_rows, now, embargo, go_live, backfill, clock_now=None):
    """Fetch due marks, MULTI_MAX pools a call, within the client's budget.
    -> new mark rows."""
    clock_now = clock_now or (lambda: now)
    st = _state(done_rows, "mark")
    todo = due_marks(signals, done_rows, now, embargo, go_live, backfill)
    pools, order = {}, []
    for due, sig, mark in todo:
        if sig["pool"] not in pools:
            pools[sig["pool"]] = []
            order.append(sig["pool"])
        pools[sig["pool"]].append((due, sig, mark))
    rows, batch_obs = [], {}

    def emit(pool, status_fn, observed, attrs):
        for due, sig, mark in pools[pool]:
            gap = (observed - _prev_ts(sig, mark, st, batch_obs)).total_seconds()
            w = trade_window_h(gap)
            status = status_fn(w)
            rows.append(mark_row(sig, mark, due, observed, status, w, attrs))
            if status != STATUS_FETCH_ERROR:
                batch_obs[(sig["signal_id"], mark)] = observed

    for i in range(0, len(order), MULTI_MAX):
        if not client.can_call():
            break
        chunk = order[i:i + MULTI_MAX]
        status, payload = client.get(f"/networks/{NETWORK}/pools/multi/{','.join(chunk)}")
        observed = clock_now()
        if status != 200 or not isinstance(payload, dict):
            for pool in chunk:
                emit(pool, lambda w: STATUS_FETCH_ERROR, observed, None)
            continue
        got = {}
        for item in payload.get("data") or []:
            a = (item or {}).get("attributes") or {}
            addr = str(a.get("address") or (item.get("id") or "").split("_", 1)[-1]).lower()
            got[addr] = a
        for pool in chunk:
            if pool in got:
                emit(pool, lambda w, a=got[pool]: classify(a, w), observed, got[pool])
                continue
            if not client.can_call():
                emit(pool, lambda w: STATUS_FETCH_ERROR, observed, None)
                continue
            s1, _ = client.get(f"/networks/{NETWORK}/pools/{pool}")
            obs1 = clock_now()
            emit(pool, (lambda w: STATUS_POOL_GONE) if s1 == 404 else (lambda w: STATUS_FETCH_ERROR), obs1, None)
    return rows


# ------------------------------------------------------------- paths

def due_paths(signals, done_rows, now, embargo, go_live, backfill):
    st = _state(done_rows, "path")
    out = []
    for sig in signals:
        if sig.get("sample_group") not in PATH_SAMPLE or not eligible(sig, embargo, go_live, backfill):
            continue
        for name, offset, *_ in PATHS:
            due = parse_ts(sig["knowable_ts"]) + timedelta(seconds=offset)
            if due > now or st.get((sig["signal_id"], name), (False,))[0]:
                continue
            out.append((due, sig, name))
    out.sort(key=lambda x: (x[0], x[1]["signal_id"], x[2]))
    return out


def run_paths(client, signals, done_rows, now, embargo, go_live, backfill, clock_now=None):
    """One candle fetch per due path. Candles kept: from one interval before
    knowable_ts up to due_ts. Status: ok, empty (no candles), pool_gone
    (404) or fetch_error."""
    clock_now = clock_now or (lambda: now)
    spec = {name: (tf, agg, step) for name, _, tf, agg, step in PATHS}
    rows = []
    for due, sig, name in due_paths(signals, done_rows, now, embargo, go_live, backfill):
        if not client.can_call():
            break
        tf, agg, step = spec[name]
        before = int(due.timestamp())
        start = int(parse_ts(sig["knowable_ts"]).timestamp()) - step
        status, payload = client.get(
            f"/networks/{NETWORK}/pools/{sig['pool']}/ohlcv/{tf}"
            f"?aggregate={agg}&before_timestamp={before}&limit=1000&currency=usd")
        observed = clock_now()
        candles = None
        if status == 404:
            st = STATUS_POOL_GONE
        elif status != 200 or not isinstance(payload, dict):
            st = STATUS_FETCH_ERROR
        else:
            lst = (((payload.get("data") or {}).get("attributes") or {}).get("ohlcv_list"))
            if not isinstance(lst, list):
                st = STATUS_FETCH_ERROR
            else:
                candles = sorted(c for c in lst if isinstance(c, list) and c and start <= c[0] < before)
                st = STATUS_OK if candles else STATUS_EMPTY
        rows.append({"signal_id": sig["signal_id"], "path": name, "timeframe": tf, "aggregate": agg,
                     "due_ts": fmt_ts(due), "observed_ts": fmt_ts(observed), "status": st,
                     "candles": candles})
    return rows


# ------------------------------------------------------------- main

def run(root=".", max_calls=DEFAULT_MAX_CALLS, backfill=False, client=None, now=None, clock_now=None,
        log=print):
    now = now or datetime.now(timezone.utc)
    clock_now = clock_now or (lambda: datetime.now(timezone.utc))
    client = client or Client(max_calls)
    embargo = frozenset((load_json(os.path.join(root, "embargo.json"), {"dates": []}))["dates"])
    golive = load_json(os.path.join(root, "golive.json"))
    go_live = golive["go_live_ts"] if golive else None
    if go_live is None and not backfill:
        log("outcomes: no golive.json yet, nothing to fetch")
        return [], []
    signals = read_dir_rows(os.path.join(root, "entries", LANE))
    odir, pdir = os.path.join(root, "outcomes", LANE), os.path.join(root, "paths", LANE)
    marks = run_marks(client, signals, read_dir_rows(odir), now, embargo, go_live, backfill, clock_now)
    paths = run_paths(client, signals, read_dir_rows(pdir), now, embargo, go_live, backfill, clock_now)
    append_rows(odir, marks, lambda r: r["observed_ts"][:10])
    append_rows(pdir, paths, lambda r: r["observed_ts"][:10])
    log(f"outcomes: {client.calls} call(s), {len(marks)} mark row(s), {len(paths)} path row(s)")
    return marks, paths


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=".")
    ap.add_argument("--max-calls", type=int, default=DEFAULT_MAX_CALLS)
    ap.add_argument("--backfill", action="store_true",
                    help="also fetch signals from before go-live (needs the owner's go)")
    args = ap.parse_args(argv)
    run(args.root, args.max_calls, args.backfill)
    return 0


if __name__ == "__main__":
    sys.exit(main())
