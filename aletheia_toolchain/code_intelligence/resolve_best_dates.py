"""Resolve one trustworthy date per file, with its provenance recorded.

Split out of the snapshot builder so it can be re-run after any rebuild without
re-deriving the whole database. The ordering is the important part and it is
NOT the usual one: these repositories were committed in bulk, so a commit date
records when the repo was imported, not when the work happened. Trusting git
here produced "0 of 85 docs are stale" — a clean-looking result that was purely
an artefact of every file sharing one date.

Order of trust:
  1. a date written inside the document  - author intent, survives copying
  2. filesystem mtime                    - coarse but real, ~60 distinct days here
  3. (git is stored but never used for ordering)
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from . import config

DB = config.TIMESTAMP_DB


def parse(value: str) -> datetime | None:
    v = value.strip()
    m = re.match(r"^(\d{8})_(\d{6})$", v)          # 20260716_113033
    if m:
        d, t = m.group(1), m.group(2)
        v = f"{d[:4]}-{d[4:6]}-{d[6:]}T{t[:2]}:{t[2:4]}:{t[4:]}"
    v = v.replace("/", "-").replace(" ", "T").rstrip("Z")
    for fmt, size in (("%Y-%m-%dT%H:%M:%S", 19), ("%Y-%m-%dT%H:%M", 16), ("%Y-%m-%d", 10)):
        try:
            return datetime.strptime(v[:size], fmt)
        except ValueError:
            continue
    return None


def main() -> None:
    con = sqlite3.connect(DB)
    cols = {r[1] for r in con.execute("PRAGMA table_info(files)")}
    if "best_date" not in cols:
        con.execute("ALTER TABLE files ADD COLUMN best_date TEXT")
        con.execute("ALTER TABLE files ADD COLUMN best_date_source TEXT")

    rows = con.execute(
        "SELECT repo, path, fs_mtime, in_text_dates FROM files").fetchall()
    updates = []
    for repo, path, fs_mtime, in_text in rows:
        best = source = None
        if in_text:
            try:
                cands = [parse(x) for x in json.loads(in_text)]
            except json.JSONDecodeError:
                cands = []
            # A document often carries several dates (created, updated, run IDs).
            # The latest is the best evidence of when it last said something.
            cands = [c for c in cands if c and 2020 < c.year < 2030]
            if cands:
                best, source = max(cands), "in_text"
        if best is None and fs_mtime:
            best, source = parse(fs_mtime), "fs_mtime"
        if best:
            updates.append((best.strftime("%Y-%m-%dT%H:%M:%S"), source, repo, path))

    con.executemany(
        "UPDATE files SET best_date=?, best_date_source=? WHERE repo=? AND path=?", updates)
    con.commit()

    print(f"resolved {len(updates)} of {len(rows)} files")
    for repo, in_text_n, fs_n in con.execute(
        "SELECT repo, SUM(best_date_source='in_text'), SUM(best_date_source='fs_mtime') "
        "FROM files GROUP BY repo"
    ):
        print(f"  {repo}: {in_text_n} in-text, {fs_n} fs_mtime")
    con.close()


if __name__ == "__main__":
    main()
