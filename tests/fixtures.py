"""Synthetic scout-raw-data run files for tests. Addresses are synthetic
(0x00..-prefixed counters), except the named quote assets imported from
ingest. Days are from 2026-11-03 on only (embargo.json)."""
import gzip
import json
import os
import sys
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import ingest  # noqa: E402


def addr(n, width=40):
    return "0x" + format(n, f"0{width}x")


def token_in_slice(want, start=1):
    """A synthetic token address that is (want=True) or is not in the 10% slice."""
    n = start
    while ingest.in_new_hash_slice(addr(0xA0000000 + n)) != want:
        n += 1
    return addr(0xA0000000 + n)


def tx(buys=1, sells=1):
    w = {"buys": buys, "sells": sells, "buyers": buys, "sellers": sells, "unique_traders": buys + sells}
    return {k: dict(w) for k in ("m5", "m15", "m30", "h1", "h6", "h24")}


def pool_row(pool, base, quote, sources=("new",), ranks=None, base_sym="AAA", quote_sym="WETH",
             created="2026-11-05T00:30:00Z", price="0.01", quote_price="3000.0", reserve="1000.5",
             dex="uniswap-v4-base"):
    ranks = ranks or {s: i + 1 for i, s in enumerate(sources)}
    return {
        "network": "base", "pool": pool, "sources": list(sources), "ranks": dict(ranks),
        "attributes": {
            "base_token_price_usd": price, "quote_token_price_usd": quote_price,
            "base_token_price_native_currency": "0.000001",
            "address": pool, "name": f"{base_sym} / {quote_sym}", "pool_created_at": created,
            "fdv_usd": "10000", "market_cap_usd": None,
            "price_change_percentage": {"m5": "0", "h1": "1.5", "h24": "-2"},
            "transactions": tx(), "volume_usd": {"m5": "1", "h1": "10", "h24": "100"},
            "reserve_in_usd": reserve,
        },
        "relationships": {"base_token": f"base_{base}", "quote_token": f"base_{quote}", "dex": dex},
        "base_token_attr": {"address": base, "name": f"{base_sym} token", "symbol": base_sym,
                            "decimals": 18, "image_url": "missing.png", "coingecko_coin_id": None},
        "quote_token_attr": {"address": quote, "name": f"{quote_sym} token", "symbol": quote_sym,
                             "decimals": 18, "image_url": "missing.png", "coingecko_coin_id": None},
    }


def write_run(source, ts, rows, duration=100.4, new_paging=None, script_version="feedface" * 5):
    """Write YYYY-MM-DD/HHMMSS.jsonl.gz + .meta.json as log_base.py does."""
    if isinstance(ts, str):
        ts = datetime.fromisoformat(ts)
    ts = ts.astimezone(timezone.utc)
    day = os.path.join(source, ts.strftime("%Y-%m-%d"))
    os.makedirs(day, exist_ok=True)
    stem = os.path.join(day, ts.strftime("%H%M%S"))
    tss = ts.isoformat(timespec="seconds")
    with gzip.open(stem + ".jsonl.gz", "wt", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(dict(r, ts=tss), separators=(",", ":")) + "\n")
    meta = {"ts": tss, "script_version": script_version, "universe": [], "calls": 12, "ok": 12,
            "errors": {}, "pools_written": len(rows), "duration_s": duration}
    if new_paging is not None:
        meta["new_paging"] = new_paging
    with open(stem + ".meta.json", "w", encoding="utf-8") as fh:
        json.dump(meta, fh)
    return f"{ts.strftime('%Y-%m-%d')}/{ts.strftime('%H%M%S')}.jsonl.gz"


def standard_source(source):
    """Six runs over two days (Nov 5-6) with repeats, a v4 id and WETH pools."""
    weth, usdc = ingest.WETH, ingest.USDC
    v4 = addr(0xBEEF, 64)                       # a 66-character Uniswap v4 pool id
    t = [addr(0xA0000000 + i) for i in range(1, 12)]
    p = [addr(0xC0000000 + i) for i in range(1, 30)]
    start = datetime(2026, 11, 5, 1, 0, 5, tzinfo=timezone.utc)
    runs = [
        [pool_row(p[0], t[0], weth), pool_row(v4.upper().replace("0X", "0x"), t[1], weth),
         pool_row(p[1], weth, usdc, sources=("trending", "top_volume"), base_sym="WETH",
                  quote_sym="USDC", price="3010.5", quote_price="1.0", reserve="9000000",
                  created="2024-01-01T00:00:00Z")],
        [pool_row(p[0], t[0], weth), pool_row(p[2], t[2], weth, sources=("trending",),
                                              created="2026-11-04T10:00:00Z")],
        [pool_row(p[3], weth, t[3]), pool_row(p[4], t[4], weth, sources=("new", "trending"))],
        [pool_row(p[5], t[5], usdc), pool_row(p[6], t[2], weth, sources=("top_volume",))],
        [pool_row(p[7], t[6], weth), pool_row(p[0], t[0], weth)],
        [pool_row(p[8], t[7], weth), pool_row(p[9], t[8], weth, sources=("trending",))],
    ]
    rels = []
    for i, rows in enumerate(runs):
        ts = start + timedelta(hours=12 * i // 2, minutes=i)
        rels.append(write_run(source, ts, rows))
    return rels
