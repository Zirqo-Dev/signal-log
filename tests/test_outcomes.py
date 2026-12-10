import gzip
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from fixtures import ROOT, addr  # noqa: F401  (sets sys.path)
import outcomes as oc

KNOW = datetime(2026, 11, 10, 1, 2, 0, tzinfo=timezone.utc)


def sig(n, group=None, day_offset=0, knowable=KNOW):
    k = knowable + timedelta(days=day_offset)
    pool = addr(0xC100 + n, 64 if n % 2 else 40)
    return {"signal_id": f"base:base:{pool}", "pool": pool, "sample_group": group,
            "run_ts": oc.fmt_ts(k - timedelta(seconds=101)), "knowable_ts": oc.fmt_ts(k)}


def attrs(pool, h1=(1, 1), h6=(2, 2), h24=(5, 5), price="0.5", quote_price=None):
    def w(b, s):
        return {"buys": b, "sells": s, "buyers": b, "sellers": s, "unique_traders": b + s}
    a = {"address": pool, "base_token_price_usd": price, "reserve_in_usd": "100",
         "volume_usd": {"h1": "1", "h24": "9"},
         "transactions": {"h1": w(*h1), "h6": w(*h6), "h24": w(*h24)}}
    if quote_price is not None:
        a["quote_token_price_usd"] = quote_price
    return a


class FakeAPI:
    """Stands in for urlopen: routes by path, records every URL."""

    def __init__(self, pools=None, single=None, multi_status=200, candles=None, candle_status=200,
                 first_statuses=()):
        self.pools = pools or {}            # pool -> attrs returned by multi
        self.single = single or {}          # pool -> status of the single-pool check
        self.multi_status = multi_status
        self.candles = candles if candles is not None else {}
        self.candle_status = candle_status
        self.first = list(first_statuses)   # statuses to return before normal behaviour
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        if self.first:
            return self.first.pop(0), None
        path = url[len(oc.BASE_URL):]
        if "/pools/multi/" in path:
            if self.multi_status != 200:
                return self.multi_status, None
            asked = path.split("/pools/multi/")[1].split(",")
            data = [{"id": f"base_{p}", "attributes": self.pools[p]} for p in asked if p in self.pools]
            return 200, {"data": data}
        if "/ohlcv/" in path:
            if self.candle_status != 200:
                return self.candle_status, None
            pool = path.split("/pools/")[1].split("/")[0]
            return 200, {"data": {"attributes": {"ohlcv_list": self.candles.get(pool, [])}}}
        pool = path.split("/pools/")[1]
        return self.single.get(pool, 500), None


def read(path):
    with open(path, "rb") as fh:
        return fh.read()


def client(api, max_calls=100):
    clock = [0.0]
    slept = []

    def sleep(s):
        slept.append(s)
        clock[0] += s
    c = oc.Client(max_calls, opener=api, sleep=sleep, clock=lambda: clock[0])
    c.slept = slept
    return c


GO = "2026-11-01T00:00:00+00:00"   # go-live before every test signal unless stated
NOEMB = frozenset()


class Windows(unittest.TestCase):
    def test_trade_window(self):
        self.assertEqual(oc.trade_window_h(0), 1)
        self.assertEqual(oc.trade_window_h(3600), 1)
        self.assertEqual(oc.trade_window_h(3601), 6)
        self.assertEqual(oc.trade_window_h(6 * 3600), 6)
        self.assertEqual(oc.trade_window_h(7 * 3600), 24)
        self.assertEqual(oc.trade_window_h(86400), 24)
        self.assertEqual(oc.trade_window_h(3 * 86400), 24)

    def test_no_trade_over_24h_gap_means_last_24h_only(self):
        # +3 d mark, last mark (+24 h) observed two days earlier: window 24 h.
        s = sig(1)
        prev = {"signal_id": s["signal_id"], "mark": "24h", "quote_status": "ok",
                "observed_ts": oc.fmt_ts(KNOW + timedelta(days=1))}
        now = KNOW + timedelta(days=3, minutes=5)
        api = FakeAPI(pools={s["pool"]: attrs(s["pool"], h1=(0, 0), h6=(0, 0), h24=(0, 0))})
        done = [dict(prev, mark=m) for m in ("m0", "1h", "6h")] + [prev]
        rows = oc.run_marks(client(api), [s], done, now, NOEMB, GO, False)
        self.assertEqual([(r["mark"], r["trade_window_h"], r["quote_status"]) for r in rows],
                         [("3d", 24, "no_trade")])
        # trades two days ago are not seen by the 24 h window: still no_trade
        self.assertEqual(rows[0]["tx_h24"]["buys"], 0)

    def test_trades_in_window_are_ok(self):
        s = sig(1)
        now = KNOW + timedelta(hours=1, minutes=1)
        done = [{"signal_id": s["signal_id"], "mark": "m0", "quote_status": "ok",
                 "observed_ts": oc.fmt_ts(KNOW)}]
        api = FakeAPI(pools={s["pool"]: attrs(s["pool"], h1=(0, 1))})
        rows = oc.run_marks(client(api), [s], done, now, NOEMB, GO, False)
        self.assertEqual([(r["mark"], r["trade_window_h"], r["quote_status"]) for r in rows],
                         [("1h", 6, "ok")])     # gap 1 h 1 min -> 6 h window

    def test_every_mark_row_has_trade_window_and_fields(self):
        s = sig(1)
        api = FakeAPI(pools={s["pool"]: attrs(s["pool"])})
        rows = oc.run_marks(client(api), [s], [], KNOW + timedelta(days=15), NOEMB, GO, False)
        self.assertEqual([r["mark"] for r in rows], list(oc.MARK_ORDER))
        for r in rows:
            self.assertIn(r["trade_window_h"], (1, 6, 24))
            for k in ("due_ts", "observed_ts", "price_usd", "quote_token_price_usd", "reserve_usd",
                      "volume_usd_h1", "volume_usd_h24", "tx_h1", "tx_h24"):
                self.assertIn(k, r)
            self.assertIsNone(r["quote_token_price_usd"])   # absent in the reply -> null
            self.assertEqual(set(r["tx_h1"]), {"buys", "sells", "buyers", "sellers"})


class MissingCounts(unittest.TestCase):
    """BL-57 (owner, 2026-12-10): a missing count is unknown (tx_missing), not no_trade."""

    @staticmethod
    def _a(h1):
        a = attrs("0x1")
        if h1 is None:
            del a["transactions"]["h1"]
        else:
            a["transactions"]["h1"] = h1
        return a

    def test_classify_missing_zero_present(self):
        cases = [
            ({"buys": 0, "sells": 0}, "no_trade"),
            ({"buys": 0, "sells": 1}, "ok"),
            ({"buys": 2, "sells": 0}, "ok"),
            ({"buys": 3, "sells": 4}, "ok"),
            ({"sells": 0}, "tx_missing"),                 # buys absent
            ({"buys": 0}, "tx_missing"),                  # sells absent
            ({"buys": None, "sells": 0}, "tx_missing"),   # buys null
            ({"buys": 0, "sells": None}, "tx_missing"),   # sells null
            ({"buys": 5, "sells": None}, "tx_missing"),   # even with the other count positive
            ({"buys": None, "sells": 5}, "tx_missing"),
            ({}, "tx_missing"),                           # empty window block
            (None, "tx_missing"),                         # window block missing
        ]
        for h1, want in cases:
            with self.subTest(h1=h1):
                self.assertEqual(oc.classify(self._a(h1), 1), want)

    def test_no_transactions_at_all_is_tx_missing(self):
        a = attrs("0x1")
        del a["transactions"]
        for w in oc.TRADE_WINDOWS_H:
            self.assertEqual(oc.classify(a, w), "tx_missing")
        self.assertEqual(oc.classify({}, 24), "tx_missing")

    def test_only_the_trade_window_counts(self):
        a = attrs("0x1", h1=(0, 0), h6=(1, 1))
        del a["transactions"]["h24"]
        self.assertEqual(oc.classify(a, 1), "no_trade")
        self.assertEqual(oc.classify(a, 6), "ok")
        self.assertEqual(oc.classify(a, 24), "tx_missing")

    def test_status_name_is_new(self):
        self.assertEqual(oc.STATUS_TX_MISSING, "tx_missing")
        self.assertNotIn(oc.STATUS_TX_MISSING, (oc.STATUS_OK, oc.STATUS_NO_TRADE, oc.STATUS_FETCH_ERROR,
                                                oc.STATUS_POOL_GONE, oc.STATUS_EMPTY))

    def test_run_marks_writes_tx_missing_and_keeps_raw_counts(self):
        s = sig(1)
        a = attrs(s["pool"])
        a["transactions"]["h1"] = {"buys": 4, "sells": None, "buyers": 4, "sellers": None}
        api = FakeAPI(pools={s["pool"]: a})
        rows = oc.run_marks(client(api), [s], [], KNOW, NOEMB, GO, False)
        self.assertEqual([(r["mark"], r["trade_window_h"], r["quote_status"]) for r in rows],
                         [("m0", 1, "tx_missing")])
        self.assertEqual(rows[0]["tx_h1"], {"buys": 4, "sells": None, "buyers": 4, "sellers": None})
        self.assertEqual(rows[0]["price_usd"], "0.5")

    def test_tx_missing_is_done_with_no_retry(self):
        s = sig(1)
        row = {"signal_id": s["signal_id"], "mark": "m0", "quote_status": "tx_missing",
               "observed_ts": oc.fmt_ts(KNOW)}
        self.assertEqual(oc._state([row], "mark")[(s["signal_id"], "m0")], (True, 0, row))
        self.assertEqual(oc.due_marks([s], [row], KNOW, NOEMB, GO, False), [])
        api = FakeAPI(pools={s["pool"]: attrs(s["pool"])})
        self.assertEqual(oc.run_marks(client(api), [s], [row], KNOW, NOEMB, GO, False), [])
        self.assertEqual(api.urls, [])

    def test_tx_missing_mark_sets_the_next_window(self):
        # +1 h mark after a tx_missing m0 observed at knowable_ts + 30 min: gap 31 min -> 1 h window
        s = sig(1)
        row = {"signal_id": s["signal_id"], "mark": "m0", "quote_status": "tx_missing",
               "observed_ts": oc.fmt_ts(KNOW + timedelta(minutes=30))}
        now = KNOW + timedelta(hours=1, minutes=1)
        api = FakeAPI(pools={s["pool"]: attrs(s["pool"], h1=(0, 0))})
        rows = oc.run_marks(client(api), [s], [row], now, NOEMB, GO, False)
        self.assertEqual([(r["mark"], r["trade_window_h"], r["quote_status"]) for r in rows],
                         [("1h", 1, "no_trade")])


class BothSidesPrices(unittest.TestCase):
    """Owner, 2026-12-04: every mark row stores both sides' prices from the same reply."""

    def _rows(self, a, s):
        api = FakeAPI(pools={s["pool"]: a})
        return oc.run_marks(client(api), [s], [], KNOW + timedelta(days=15), NOEMB, GO, False)

    def test_normal_pool_token_is_base(self):
        s = sig(1)   # TOKEN/WETH: the token's price is the base side
        rows = self._rows(attrs(s["pool"], price="0.0123", quote_price="3500.1"), s)
        self.assertEqual([r["mark"] for r in rows], list(oc.MARK_ORDER))
        for r in rows:
            self.assertEqual(r["price_usd"], "0.0123")
            self.assertEqual(r["quote_token_price_usd"], "3500.1")

    def test_weth_base_pool_token_is_quote(self):
        s = sig(2)   # WETH/TOKEN: base is the quote asset, the token's price is the quote side
        rows = self._rows(attrs(s["pool"], price="3500.1", quote_price="0.0123"), s)
        self.assertEqual([r["mark"] for r in rows], list(oc.MARK_ORDER))
        for r in rows:
            self.assertEqual(r["price_usd"], "3500.1")
            self.assertEqual(r["quote_token_price_usd"], "0.0123")


class Statuses(unittest.TestCase):
    def test_missing_pool_single_check(self):
        a, b, c = sig(1), sig(2), sig(3)
        api = FakeAPI(pools={a["pool"]: attrs(a["pool"])}, single={b["pool"]: 404, c["pool"]: 200})
        rows = oc.run_marks(client(api), [a, b, c], [], KNOW, NOEMB, GO, False)
        st = {r["signal_id"]: r["quote_status"] for r in rows}
        self.assertEqual(st, {a["signal_id"]: "ok", b["signal_id"]: "pool_gone",
                              c["signal_id"]: "fetch_error"})
        self.assertEqual(len(api.urls), 3)          # 1 multi + 2 single checks

    def test_multi_failure_is_fetch_error_without_single_checks(self):
        a, b = sig(1), sig(2)
        api = FakeAPI(multi_status=503)
        rows = oc.run_marks(client(api), [a, b], [], KNOW, NOEMB, GO, False)
        self.assertEqual({r["quote_status"] for r in rows}, {"fetch_error"})
        self.assertTrue(all("/multi/" in u for u in api.urls))

    def test_fetch_error_is_retried_then_given_up_and_statuses_not_merged(self):
        a = sig(1)
        err = {"signal_id": a["signal_id"], "mark": "m0", "quote_status": "fetch_error",
               "observed_ts": oc.fmt_ts(KNOW)}
        api = FakeAPI(pools={a["pool"]: attrs(a["pool"])})
        rows = oc.run_marks(client(api), [a], [err], KNOW, NOEMB, GO, False)
        self.assertEqual([r["quote_status"] for r in rows], ["ok"])
        rows = oc.run_marks(client(api), [a], [err] * oc.MAX_ATTEMPTS, KNOW, NOEMB, GO, False)
        self.assertEqual(rows, [])

    def test_chunks_of_30(self):
        sigs = [sig(i) for i in range(1, 62)]
        api = FakeAPI(pools={s["pool"]: attrs(s["pool"]) for s in sigs})
        rows = oc.run_marks(client(api), sigs, [], KNOW, NOEMB, GO, False)
        self.assertEqual(len(api.urls), 3)
        self.assertEqual([len(u.split("/multi/")[1].split(",")) for u in api.urls], [30, 30, 1])
        self.assertEqual(len(rows), 61)

    def test_late_fetch_keeps_its_observed_ts(self):
        a = sig(1)
        api = FakeAPI(pools={a["pool"]: attrs(a["pool"])})
        now = KNOW + timedelta(hours=9)
        rows = oc.run_marks(client(api), [a], [], now, NOEMB, GO, False, clock_now=lambda: now)
        r1 = [r for r in rows if r["mark"] == "1h"][0]
        self.assertEqual(r1["due_ts"], oc.fmt_ts(KNOW + timedelta(hours=1)))
        self.assertEqual(r1["observed_ts"], oc.fmt_ts(now))


class EmbargoAndGoLive(unittest.TestCase):
    def test_embargoed_days_get_no_marks_or_paths_live_or_backfill(self):
        emb = frozenset({KNOW.strftime("%Y-%m-%d")})   # a test day stands in for the real list
        a = sig(1, group="late_list")
        api = FakeAPI(pools={a["pool"]: attrs(a["pool"])}, candles={a["pool"]: [[1, 1, 1, 1, 1, 1]]})
        later = KNOW + timedelta(days=20)
        for backfill in (False, True):
            self.assertEqual(oc.run_marks(client(api), [a], [], later, emb, GO, backfill), [])
            self.assertEqual(oc.run_paths(client(api), [a], [], later, emb, GO, backfill), [])
        self.assertEqual(api.urls, [])

    def test_real_embargo_list_blocks_its_dates(self):
        with open(os.path.join(ROOT, "embargo.json")) as fh:
            emb = frozenset(json.load(fh)["dates"])
        s = {"signal_id": "x", "run_ts": "2026-10-25T01:00:00+00:00"}
        self.assertFalse(oc.eligible(s, emb, "2026-01-01T00:00:00+00:00", False))
        self.assertFalse(oc.eligible(s, emb, None, True))
        s2 = {"signal_id": "y", "run_ts": "2026-11-03T00:00:00+00:00"}
        self.assertTrue(oc.eligible(s2, emb, None, True))

    def test_before_go_live_needs_backfill_and_never_gets_m0(self):
        a = sig(1)
        go = oc.fmt_ts(KNOW + timedelta(days=1))
        api = FakeAPI(pools={a["pool"]: attrs(a["pool"])})
        now = KNOW + timedelta(days=2)
        self.assertEqual(oc.run_marks(client(api), [a], [], now, NOEMB, go, False), [])
        rows = oc.run_marks(client(api), [a], [], now, NOEMB, go, True)
        self.assertEqual([r["mark"] for r in rows], ["1h", "6h", "24h"])

    def test_run_without_golive_fetches_nothing(self):
        tmp = tempfile.mkdtemp()
        try:
            api = FakeAPI()
            m, p = oc.run(tmp, client=client(api), log=lambda *_: None)
            self.assertEqual((m, p, api.urls), ([], [], []))
        finally:
            shutil.rmtree(tmp)


class Paths(unittest.TestCase):
    def test_only_the_sample_gets_paths_with_own_statuses(self):
        a, b, c, d = sig(1, "new_hash"), sig(2, "late_list"), sig(3, None), sig(4, "warm_up")
        t0 = int(KNOW.timestamp())
        api = FakeAPI(candles={a["pool"]: [[t0 + 600, 1, 2, 0.5, 1.5, 10], [t0 - 10000, 9, 9, 9, 9, 9]],
                               b["pool"]: []})
        now = KNOW + timedelta(days=15)
        rows = oc.run_paths(client(api), [a, b, c, d], [], now, NOEMB, GO, False)
        got = {(r["signal_id"], r["path"]): r for r in rows}
        self.assertEqual(sorted({sid for sid, _ in got}), sorted([a["signal_id"], b["signal_id"]]))
        self.assertEqual(len(rows), 6)
        ra = got[(a["signal_id"], "5m@3d")]
        self.assertEqual((ra["status"], ra["timeframe"], ra["aggregate"]), ("ok", "minute", 5))
        self.assertEqual(ra["candles"], [[t0 + 600, 1, 2, 0.5, 1.5, 10]])
        self.assertEqual(got[(b["signal_id"], "1h@7d")]["status"], "empty")
        self.assertIn("aggregate=5", api.urls[0] + api.urls[1])

    def test_path_404_and_errors(self):
        a = sig(1, "new_hash")
        now = KNOW + timedelta(days=3, minutes=1)
        rows = oc.run_paths(client(FakeAPI(candle_status=404)), [a], [], now, NOEMB, GO, False)
        self.assertEqual([(r["path"], r["status"]) for r in rows], [("5m@3d", "pool_gone")])
        rows = oc.run_paths(client(FakeAPI(candle_status=500)), [a], [], now, NOEMB, GO, False)
        self.assertEqual([r["status"] for r in rows], ["fetch_error"])


class ClientRules(unittest.TestCase):
    def test_keyless_base_url_and_headers(self):
        self.assertEqual(oc.BASE_URL, "https://api.geckoterminal.com/api/v2")
        self.assertFalse({k.lower() for k in oc.HEADERS} & {"authorization", "x-api-key", "x-cg-pro-api-key"})

    def test_spacing_and_429_backoff(self):
        api = FakeAPI(pools={}, first_statuses=[429, 429])
        c = client(api)
        status, _ = c.get("/networks/base/pools/multi/0x1")
        self.assertEqual(status, 200)
        self.assertEqual(c.slept[:1], [oc.BACKOFF_S[0]])
        self.assertEqual(c.calls, 3)
        c.get("/networks/base/pools/multi/0x2")
        self.assertEqual(oc.SPACING_S, 12.0)          # 5 calls a minute
        self.assertAlmostEqual(c.slept[-1], oc.SPACING_S)

    def test_429_exhausted_is_fetch_error(self):
        a = sig(1)
        api = FakeAPI(first_statuses=[429] * 4)
        rows = oc.run_marks(client(api), [a], [], KNOW, NOEMB, GO, False)
        self.assertEqual([r["quote_status"] for r in rows], ["fetch_error"])

    def test_budget_stops_calls(self):
        sigs = [sig(i) for i in range(1, 62)]
        api = FakeAPI(pools={s["pool"]: attrs(s["pool"]) for s in sigs})
        rows = oc.run_marks(client(api, max_calls=1), sigs, [], KNOW, NOEMB, GO, False)
        self.assertEqual((len(api.urls), len(rows)), (1, 30))


class Files(unittest.TestCase):
    def test_run_writes_only_outcomes_and_paths_and_never_touches_entries(self):
        tmp = tempfile.mkdtemp()
        try:
            shutil.copy(os.path.join(ROOT, "embargo.json"), tmp)
            edir = os.path.join(tmp, "entries", "base")
            os.makedirs(edir)
            a = sig(1, "new_hash")
            entry_path = os.path.join(edir, "2026-11-10.jsonl.gz")
            with gzip.open(entry_path, "wt") as fh:
                fh.write(json.dumps(a) + "\n")
            before = read(entry_path)
            with open(os.path.join(tmp, "golive.json"), "w") as fh:
                json.dump({"go_live_ts": GO}, fh)
            api = FakeAPI(pools={a["pool"]: attrs(a["pool"])}, candles={a["pool"]: []})
            now = KNOW + timedelta(days=4)
            oc.run(tmp, client=client(api), now=now, clock_now=lambda: now, log=lambda *_: None)
            self.assertEqual(read(entry_path), before)
            self.assertTrue(os.listdir(os.path.join(tmp, "outcomes", "base")))
            self.assertTrue(os.listdir(os.path.join(tmp, "paths", "base")))
            # a second run finds nothing left to do and keeps the files
            snap = {n: read(os.path.join(tmp, "outcomes", "base", n))
                    for n in os.listdir(os.path.join(tmp, "outcomes", "base"))}
            api2 = FakeAPI()
            oc.run(tmp, client=client(api2), now=now, clock_now=lambda: now, log=lambda *_: None)
            self.assertEqual(api2.urls, [])
            for n, data in snap.items():
                self.assertEqual(read(os.path.join(tmp, "outcomes", "base", n)), data)
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
