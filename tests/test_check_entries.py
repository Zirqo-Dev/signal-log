import gzip
import json
import os
import shutil
import subprocess
import tempfile
import unittest

from fixtures import ROOT, ingest, standard_source  # noqa: F401
import check_entries


def git(root, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    subprocess.run(["git", "-C", root, *args], check=True, capture_output=True, env=env)


class Guard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.src = os.path.join(self.tmp, "scout")
        os.makedirs(self.src)
        self.rels = standard_source(self.src)
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        shutil.copy(os.path.join(ROOT, "embargo.json"), self.repo)
        git(self.repo, "init", "-q")
        ingest.ingest(self.src, self.repo, max_files=3, log=lambda *_: None)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "entries")
        self.day = os.path.join(self.repo, "entries", "base", "2026-11-05.jsonl.gz")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def lines(self):
        with gzip.open(self.day, "rt") as fh:
            return [x.rstrip("\n") for x in fh]

    def write(self, lines):
        with open(self.day, "wb") as fh:
            fh.write(ingest.gzip_bytes(lines))

    def test_clean_and_appended_pass(self):
        self.assertEqual(check_entries.check(self.repo), [])
        ingest.ingest(self.src, self.repo, log=lambda *_: None)
        self.assertEqual(check_entries.check(self.repo), [])

    def test_changed_row_fails(self):
        lines = self.lines()
        row = json.loads(lines[0])
        row["price_usd"] = "999"
        lines[0] = ingest.dumps(row)
        self.write(lines)
        self.assertTrue(any("changed or removed" in p for p in check_entries.check(self.repo)))

    def test_removed_row_fails(self):
        self.write(self.lines()[1:])
        self.assertTrue(check_entries.check(self.repo))

    def test_removed_day_file_fails(self):
        os.remove(self.day)
        self.assertTrue(any("is gone" in p for p in check_entries.check(self.repo)))

    def test_repeated_signal_id_fails(self):
        lines = self.lines()
        self.write(lines + [lines[0]])
        self.assertTrue(any("duplicate signal_id" in p for p in check_entries.check(self.repo, ref="")))

    def test_repeat_across_day_files_fails(self):
        other = os.path.join(self.repo, "entries", "base", "2026-11-06.jsonl.gz")
        row = json.loads(self.lines()[0])
        row["run_ts"] = "2026-11-06T09:00:00+00:00"
        with open(other, "wb") as fh:
            fh.write(ingest.gzip_bytes([ingest.dumps(row)]))
        self.assertTrue(any("duplicate signal_id" in p for p in check_entries.check(self.repo, ref="")))

    def test_ingest_refuses_duplicate_state(self):
        lines = self.lines()
        self.write(lines + [lines[0]])
        with self.assertRaises(SystemExit):
            ingest.ingest(self.src, self.repo, log=lambda *_: None)

    def test_processed_list_shrink_fails(self):
        p = os.path.join(self.repo, "entries", "base", "processed.txt")
        with open(p, "w") as fh:
            fh.write(self.rels[0] + "\n")
        self.assertTrue(any("processed.txt" in x for x in check_entries.check(self.repo)))


if __name__ == "__main__":
    unittest.main()
