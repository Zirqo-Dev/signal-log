#!/usr/bin/env python3
"""Guard for entries/base/: fails (exit 1) when

  - a signal_id appears twice, in one day file or across day files;
  - a row sits in the wrong day file, or a day file is out of (run_ts, signal_id) order;
  - a row committed at the git ref (default HEAD) has changed, moved or gone:
    every day file at the ref must be a byte-for-byte prefix (line by line)
    of the working-tree file, and processed.txt at the ref a subset of the
    working tree's.

Entry rows are written once and never edited. Stdlib only. Usage:
  python3 scripts/check_entries.py [--root .] [--ref HEAD]
"""
import argparse
import gzip
import io
import json
import os
import re
import subprocess
import sys

ENTRIES = "entries/base"
DAY_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\.jsonl\.gz")


def lines_of(data):
    with gzip.open(io.BytesIO(data), "rt", encoding="ascii") as fh:
        return [line.rstrip("\n") for line in fh if line.strip()]


def git_show(root, ref, rel):
    """Bytes of rel at ref, None when the file (or the ref) is not there."""
    try:
        out = subprocess.run(["git", "-C", root, "show", f"{ref}:{rel}"],
                             capture_output=True, check=False)
    except OSError:
        return None
    return out.stdout if out.returncode == 0 else None


def git_ls(root, ref, rel_dir):
    try:
        out = subprocess.run(["git", "-C", root, "ls-tree", "--name-only", f"{ref}:{rel_dir}"],
                             capture_output=True, text=True, check=False)
    except OSError:
        return []
    return out.stdout.split() if out.returncode == 0 else []


def check(root=".", ref="HEAD"):
    """-> list of problems (empty when all is well)."""
    problems = []
    edir = os.path.join(root, ENTRIES)
    current = {}
    if os.path.isdir(edir):
        for name in sorted(os.listdir(edir)):
            if DAY_RE.fullmatch(name):
                with open(os.path.join(edir, name), "rb") as fh:
                    current[name] = lines_of(fh.read())

    seen = {}
    for name, lines in current.items():
        day = DAY_RE.fullmatch(name).group(1)
        prev_key = None
        for i, line in enumerate(lines):
            row = json.loads(line)
            sid = row.get("signal_id")
            if sid in seen:
                problems.append(f"duplicate signal_id {sid}: {seen[sid]} and {name}:{i + 1}")
            else:
                seen[sid] = f"{name}:{i + 1}"
            if str(row.get("run_ts", ""))[:10] != day:
                problems.append(f"{name}:{i + 1} run_ts {row.get('run_ts')} not in {day}")
            key = (row.get("run_ts"), sid)
            if prev_key is not None and key < prev_key:
                problems.append(f"{name}:{i + 1} out of order")
            prev_key = key

    if ref:
        for name in git_ls(root, ref, ENTRIES):
            rel = f"{ENTRIES}/{name}"
            data = git_show(root, ref, rel)
            if data is None:
                continue
            if name == "processed.txt":
                old = set(data.decode("ascii").split())
                path = os.path.join(edir, name)
                new = set()
                if os.path.exists(path):
                    with open(path, encoding="ascii") as fh:
                        new = set(fh.read().split())
                if old - new:
                    problems.append(f"processed.txt lost {len(old - new)} entr(y/ies) committed at {ref}")
                continue
            if not DAY_RE.fullmatch(name):
                continue
            old = lines_of(data)
            new = current.get(name)
            if new is None:
                problems.append(f"{rel} committed at {ref} is gone")
            elif new[:len(old)] != old:
                bad = next((i for i, (a, b) in enumerate(zip(old, new)) if a != b), min(len(old), len(new)))
                problems.append(f"{rel}: row {bad + 1} committed at {ref} changed or removed")
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=".")
    ap.add_argument("--ref", default="HEAD", help="git ref to compare with; '' to skip")
    args = ap.parse_args(argv)
    problems = check(args.root, args.ref)
    for p in problems:
        print("FAIL", p)
    print("check_entries:", "FAIL" if problems else "ok")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
