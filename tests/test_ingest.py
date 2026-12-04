import gzip
import hashlib
import inspect
import json
import os
import shutil
import socket
import tempfile
import unittest
import urllib.request
from unittest import mock

from fixtures import ROOT, addr, ingest, pool_row, standard_source, token_in_slice, write_run

ENTRY_KEYS = {
    "signal_id", "lane", "chain", "pool", "run_file", "run_ts", "knowable_ts", "sources", "ranks",
    "sample_group", "p_pick", "hash_token", "dex", "base_token", "quote_token", "base_symbol",
    "base_name", "quote_symbol", "pool_created_at", "age_at_sight_s", "price_usd", "reserve_usd",
    "fdv_usd", "market_cap_usd", "volume_usd", "transactions", "price_change_percentage",
    "base_asset_kind", "quote_asset_kind", "asset_rules_source_sha256", "asset_rules_copy_sha256",
    "weth_price_usd", "run_coverage", "collector_version", "ingest_version",
}

# sha256 of the trimmed frozen asset rules in scripts/ingest.py. Changing the
# copy must change this line too (and docs/DECISIONS.md).
ASSET_RULES_COPY_SHA256 = "5a70f03d95f06e46936a9dd23eb6e13119362821a1d313636800275b0ba96dba"


def quiet(*_):
    pass


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.src = os.path.join(self.tmp, "scout", "data", "base")
        os.makedirs(self.src)
        self.rels = standard_source(self.src)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def out(self, name):
        d = os.path.join(self.tmp, name)
        os.makedirs(d, exist_ok=True)
        shutil.copy(os.path.join(ROOT, "embargo.json"), d)
        return d

    def rows(self, out):
        edir = os.path.join(out, "entries", "base")
        rows = []
        for name in sorted(os.listdir(edir)):
            if name.endswith(".jsonl.gz"):
                with gzip.open(os.path.join(edir, name), "rt") as fh:
                    rows.extend(json.loads(x) for x in fh)
        return rows

    def by_pool(self, out):
        return {r["pool"]: r for r in self.rows(out)}

    def files(self, out):
        edir = os.path.join(out, "entries", "base")
        res = {}
        for name in sorted(os.listdir(edir)):
            with open(os.path.join(edir, name), "rb") as fh:
                res[name] = fh.read()
        return res


class NoNetwork(Base):
    def test_ingest_makes_no_network_call(self):
        def boom(*a, **k):
            raise AssertionError("network call during ingest")
        out = self.out("o")
        with mock.patch.object(socket, "socket", boom), \
                mock.patch.object(socket, "create_connection", boom), \
                mock.patch.object(socket, "getaddrinfo", boom), \
                mock.patch.object(urllib.request, "urlopen", boom):
            ingest.ingest(self.src, out, log=quiet)
        self.assertEqual(len(self.rows(out)), 11)


class Determinism(Base):
    def test_rebuild_is_byte_identical(self):
        a, b = self.out("a"), self.out("b")
        ingest.ingest(self.src, a, log=quiet)
        ingest.ingest(self.src, b, log=quiet)
        self.assertEqual(self.files(a), self.files(b))
        self.assertEqual([r["signal_id"] for r in self.rows(a)], [r["signal_id"] for r in self.rows(b)])

    def test_gzip_header_has_mtime_zero_and_no_name(self):
        a = self.out("a")
        ingest.ingest(self.src, a, log=quiet)
        data = self.files(a)["2026-11-05.jsonl.gz"]
        self.assertEqual(data[4:8], b"\x00\x00\x00\x00")       # MTIME
        self.assertEqual(data[3] & 0x08, 0)                    # no FNAME

    def test_file_by_file_equals_full_rebuild(self):
        full, step = self.out("full"), self.out("step")
        ingest.ingest(self.src, full, log=quiet)
        while ingest.ingest(self.src, step, max_files=1, log=quiet):
            pass
        self.assertEqual(self.files(full), self.files(step))

    def test_rows_have_sorted_keys_and_only_spec_fields(self):
        a = self.out("a")
        ingest.ingest(self.src, a, log=quiet)
        with gzip.open(os.path.join(a, "entries/base/2026-11-05.jsonl.gz"), "rt") as fh:
            for line in fh:
                row = json.loads(line)
                self.assertEqual(set(row), ENTRY_KEYS)
                self.assertEqual(line.rstrip("\n"), json.dumps(row, sort_keys=True, separators=(",", ":")))
                self.assertEqual(set(row["transactions"]["h1"]), {"buys", "sells", "buyers", "sellers"})


class AppendOnly(Base):
    def test_existing_rows_are_kept_byte_for_byte(self):
        a = self.out("a")
        ingest.ingest(self.src, a, max_files=1, log=quiet)
        before = gzip.decompress(self.files(a)["2026-11-05.jsonl.gz"])
        ingest.ingest(self.src, a, log=quiet)
        after = gzip.decompress(self.files(a)["2026-11-05.jsonl.gz"])
        self.assertTrue(after.startswith(before))
        self.assertGreater(len(after), len(before))

    def test_a_pool_is_logged_once_from_its_first_sighting(self):
        a = self.out("a")
        ingest.ingest(self.src, a, log=quiet)
        rows = self.rows(a)
        ids = [r["signal_id"] for r in rows]
        self.assertEqual(len(ids), len(set(ids)))
        p0 = addr(0xC0000001)
        r = self.by_pool(a)[p0]
        self.assertEqual(r["run_file"], self.rels[0])

    def test_rerun_adds_nothing(self):
        a = self.out("a")
        ingest.ingest(self.src, a, log=quiet)
        before = self.files(a)
        self.assertEqual(ingest.ingest(self.src, a, log=quiet), [])
        self.assertEqual(self.files(a), before)

    def test_processed_list(self):
        a = self.out("a")
        ingest.ingest(self.src, a, log=quiet)
        with open(os.path.join(a, "entries/base/processed.txt")) as fh:
            self.assertEqual(fh.read().split(), self.rels)

    def test_out_of_order_file_is_refused(self):
        a = self.out("a")
        ingest.ingest(self.src, a, log=quiet)
        write_run(self.src, "2026-11-05T02:00:00+00:00", [pool_row(addr(0xD1), addr(0xD2), ingest.WETH)])
        with self.assertRaises(SystemExit):
            ingest.ingest(self.src, a, log=quiet)

    def test_latest_json_is_never_read(self):
        with open(os.path.join(self.src, "latest.json"), "w") as fh:
            fh.write("not json")
        a = self.out("a")
        ingest.ingest(self.src, a, log=quiet)
        self.assertEqual(len(self.rows(a)), 11)

    def test_meta_only_run_is_skipped(self):
        day = os.path.join(self.src, "2026-11-07")
        os.makedirs(day)
        with open(os.path.join(day, "010000.meta.json"), "w") as fh:
            json.dump({"ts": "2026-11-07T01:00:00+00:00", "ok": 0}, fh)
        a = self.out("a")
        self.assertEqual(ingest.ingest(self.src, a, log=quiet), self.rels)


class Fields(Base):
    def setUp(self):
        super().setUp()
        self.o = self.out("a")
        ingest.ingest(self.src, self.o, log=quiet)
        self.r = self.by_pool(self.o)

    def test_v4_id_is_lowercased_and_66_chars(self):
        v4 = addr(0xBEEF, 64)
        self.assertEqual(len(v4), 66)
        row = self.r[v4]
        self.assertEqual(row["signal_id"], "base:base:" + v4)

    def test_times(self):
        row = self.r[addr(0xC0000001)]
        self.assertEqual(row["run_ts"], "2026-11-05T01:00:05+00:00")
        self.assertEqual(row["knowable_ts"], "2026-11-05T01:01:46+00:00")   # + ceil(100.4 s)
        self.assertEqual(row["age_at_sight_s"], 31 * 60 + 46)                # from 00:30:00Z

    def test_market_fields_verbatim(self):
        row = self.r[addr(0xC0000001)]
        self.assertEqual(row["price_usd"], "0.01")
        self.assertEqual(row["reserve_usd"], "1000.5")
        self.assertEqual(row["fdv_usd"], "10000")
        self.assertIsNone(row["market_cap_usd"])
        self.assertEqual(row["volume_usd"]["h24"], "100")
        self.assertEqual(row["dex"], "uniswap-v4-base")
        self.assertEqual(row["sources"], ["new"])
        self.assertEqual(row["ranks"], {"new": 1})

    def test_weth_price_from_the_runs_own_rows(self):
        # run 0 holds WETH/USDC (reserve 9e6) and WETH-quoted pools at 3000.0
        self.assertEqual(self.r[addr(0xC0000001)]["weth_price_usd"], "3010.5")
        self.assertEqual(self.r[addr(0xC0000003)]["weth_price_usd"], "3000.0")
        rows = [pool_row(addr(0xE1), addr(0xE2), addr(0xE3), quote_sym="XYZ")]
        self.assertIsNone(ingest.weth_price(rows))

    def test_run_coverage_from_rows_without_new_paging(self):
        cov = self.r[addr(0xC0000001)]["run_coverage"]
        self.assertEqual(cov["from"], "rows")
        self.assertEqual(cov["oldest_created_at"], "2026-11-05T00:30:00Z")

    def test_run_coverage_from_meta_when_present(self):
        src = os.path.join(self.tmp, "s2")
        np_ = {"pages": 3, "stop": "overlap", "oldest_created_at": "2026-11-09T00:00:00Z",
               "newest_created_at": "2026-11-09T01:00:00Z"}
        write_run(src, "2026-11-09T02:00:00+00:00", [pool_row(addr(0xF1), addr(0xF2), ingest.WETH)],
                  new_paging=np_)
        o = self.out("b")
        ingest.ingest(src, o, log=quiet)
        cov = self.rows(o)[0]["run_coverage"]
        self.assertEqual((cov["from"], cov["oldest_created_at"], cov["newest_created_at"]),
                         ("meta.new_paging", "2026-11-09T00:00:00Z", "2026-11-09T01:00:00Z"))

    def test_versions(self):
        row = self.r[addr(0xC0000001)]
        self.assertEqual(row["collector_version"], "feedface" * 5)
        with open(os.path.join(ROOT, "scripts", "ingest.py"), "rb") as fh:
            self.assertEqual(row["ingest_version"], hashlib.sha256(fh.read()).hexdigest())
        self.assertEqual(row["asset_rules_source_sha256"],
                         "a8feefc666b11bc6e0c8dd316cef58613c6915ebd8b76c996860aac114479037")
        self.assertEqual(row["asset_rules_copy_sha256"], ASSET_RULES_COPY_SHA256)


class SampleGroups(Base):
    def test_new_hash_picks_the_10_percent_slice(self):
        o = self.out("a")
        ingest.ingest(self.src, o, log=quiet)
        for row in self.rows(o):
            if "new" in row["sources"]:
                picked = ingest.in_new_hash_slice(row["hash_token"])
                self.assertEqual(row["sample_group"], "new_hash" if picked else None)
                self.assertEqual(row["p_pick"], 0.1 if picked else None)

    def test_hash_bucket_is_fixed(self):
        # The slice must never move: these values are pinned.
        self.assertEqual(ingest.hash_bucket("0xABC"), ingest.hash_bucket("0xabc"))
        h = hashlib.sha256(b"0x0000000000000000000000000000000000000001").digest()
        self.assertEqual(ingest.hash_bucket(addr(1)), int.from_bytes(h[:8], "big") % 100)

    def test_same_token_same_decision_across_pools(self):
        tin, tout = token_in_slice(True), token_in_slice(False)
        src = os.path.join(self.tmp, "s2")
        write_run(src, "2026-11-10T01:00:00+00:00", [
            pool_row(addr(0x11), tin, ingest.WETH), pool_row(addr(0x12), tin, ingest.USDC),
            pool_row(addr(0x13), tout, ingest.WETH), pool_row(addr(0x14), tout, ingest.USDC)])
        o = self.out("b")
        ingest.ingest(src, o, log=quiet)
        g = {r["pool"]: r["sample_group"] for r in self.rows(o)}
        self.assertEqual([g[addr(0x11)], g[addr(0x12)], g[addr(0x13)], g[addr(0x14)]],
                         ["new_hash", "new_hash", None, None])

    def test_quote_asset_base_hashes_the_other_token(self):
        tin = token_in_slice(True)
        for q in (ingest.WETH, ingest.USDC, ingest.CBBTC, ingest.ZORA):
            self.assertEqual(ingest.hash_token(q, tin), tin)
            self.assertEqual(ingest.hash_token(tin, q), tin)
        self.assertEqual(ingest.hash_token(ingest.WETH, ingest.USDC), ingest.WETH)
        src = os.path.join(self.tmp, "s2")
        write_run(src, "2026-11-10T01:00:00+00:00", [
            pool_row(addr(0x21), ingest.WETH, tin, base_sym="WETH", quote_sym="NEW")])
        o = self.out("b")
        ingest.ingest(src, o, log=quiet)
        row = self.rows(o)[0]
        self.assertEqual((row["hash_token"], row["sample_group"]), (tin, "new_hash"))

    def test_late_list(self):
        o = self.out("a")
        ingest.ingest(self.src, o, log=quiet)
        r = self.by_pool(o)
        # a token first seen on trending: late_list, p_pick 1.0
        self.assertEqual((r[addr(0xC0000003)]["sample_group"], r[addr(0xC0000003)]["p_pick"]),
                         ("late_list", 1.0))
        # the same token later on top_volume in another pool: already seen
        self.assertIsNone(r[addr(0xC0000007)]["sample_group"])
        # WETH/USDC not from new: WETH is a quote asset, hashed side is WETH, not seen before
        self.assertEqual(r[addr(0xC0000002)]["sample_group"], "late_list")
        self.assertEqual(r[addr(0xC000000A)]["sample_group"], "late_list")
        # a new pool that is also trending is a new-pool sighting, not late_list
        self.assertIn(r[addr(0xC0000005)]["sample_group"], ("new_hash", None))
        self.assertIsNone(r[addr(0xC0000002)]["hash_token"])

    def test_warm_up_rule(self):
        created = ingest.parse_ts("2026-11-04T00:00:00Z")
        with mock.patch.object(ingest, "WARM_UP_DAY", "2026-11-05"), \
                mock.patch.object(ingest, "LOG_START_TS", "2026-11-05T01:00:05+00:00"):
            self.assertEqual(ingest.sample_group(False, addr(5), set(), "2026-11-05", created),
                             ("warm_up", None))
            # created after the log start: normal rules
            later = ingest.parse_ts("2026-11-05T02:00:00Z")
            self.assertEqual(ingest.sample_group(False, addr(5), set(), "2026-11-05", later),
                             ("late_list", 1.0))
            # another day: normal rules
            self.assertEqual(ingest.sample_group(False, addr(5), set(), "2026-11-06", created),
                             ("late_list", 1.0))
            # new_pools sightings are never warm_up
            self.assertNotEqual(ingest.sample_group(True, addr(5), set(), "2026-11-05", created)[0],
                                "warm_up")

    def test_warm_up_constants(self):
        self.assertEqual(ingest.WARM_UP_DAY, "2026-10-21")
        self.assertEqual(ingest.LOG_START_TS, "2026-10-21T15:15:11+00:00")


class AssetRules(unittest.TestCase):
    def test_no_pair_count_clause(self):
        params = list(inspect.signature(ingest.asset_kind).parameters)
        self.assertEqual(params, ["symbol", "price", "address"])
        src = inspect.getsource(ingest.asset_kind)
        self.assertNotIn("quote_pairs >", src.split('"""')[-1])
        self.assertNotIn("base_pairs", src.split('"""')[-1])

    def test_quote_only_through_quote_assets(self):
        self.assertEqual(ingest.asset_kind("ZORA", 0.01, ingest.ZORA), "quote")
        self.assertEqual(ingest.asset_kind("zora", 0.01, ingest.ZORA.upper().replace("0X", "0x")), "quote")
        self.assertEqual(ingest.asset_kind("MEME", 0.01, addr(0x77)), "")
        self.assertEqual(ingest.asset_kind("ZORA", 0.01, addr(0x78)), "")
        self.assertEqual(ingest.QUOTE_ASSETS, {ingest.ZORA})

    def test_stable_and_wrapped_as_upstream(self):
        k = ingest.asset_kind
        self.assertEqual(k("USDC", 1.0, ingest.USDC), "stable")
        self.assertEqual(k("EURC", 1.1, addr(1)), "stable")
        self.assertEqual(k("tGBP", 1.3, addr(1)), "stable")
        self.assertEqual(k("DAI", 1.0, addr(1)), "stable")
        self.assertEqual(k("cbBTC", 90000.0, ingest.CBBTC), "wrapped")
        self.assertEqual(k("wstETH", None, addr(1)), "wrapped")
        self.assertEqual(k("superOETHb", None, addr(1)), "wrapped")
        self.assertEqual(k("GOOGLc", 284.6, addr(1)), "wrapped")
        self.assertEqual(k("PEPE", 99.0, addr(1)), "")
        self.assertEqual(k("PEPE", True, addr(1)), "")

    def test_frozen_copy_hash(self):
        self.assertEqual(ingest.asset_rules_copy_sha256(), ASSET_RULES_COPY_SHA256)


class Embargo(unittest.TestCase):
    def test_embargo_dates(self):
        with open(os.path.join(ROOT, "embargo.json")) as fh:
            dates = json.load(fh)["dates"]
        self.assertEqual(dates[0], "2026-10-21")
        self.assertEqual(dates[-1], "2026-11-02")
        self.assertEqual(len(dates), 13)
        self.assertEqual(dates, sorted(set(dates)))


class GoLive(Base):
    def test_live_writes_golive_once(self):
        o = self.out("a")
        ingest.ingest(self.src, o, max_files=2, log=quiet)
        self.assertFalse(os.path.exists(os.path.join(o, "golive.json")))
        ingest.ingest(self.src, o, max_files=2, live=True, log=quiet)
        with open(os.path.join(o, "golive.json")) as fh:
            g = json.load(fh)
        self.assertEqual(g["first_live_run"], self.rels[3])
        ingest.ingest(self.src, o, live=True, log=quiet)
        with open(os.path.join(o, "golive.json")) as fh:
            self.assertEqual(json.load(fh), g)


if __name__ == "__main__":
    unittest.main()
