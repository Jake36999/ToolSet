"""Give `observed` an expiry date.

Coverage is a snapshot: it records that a line ran *at some past moment*. Nothing
in the store previously recorded when that moment was, so an observation taken
before a file was rewritten looked identical to one taken after. The flag stayed
`observed = 1` and quietly became a claim about code that no longer exists.

This closes that by recording two dates and comparing them:

    repos.traced_at   when the coverage run for this repository happened
    nodes.best_date   when the file was last changed (in-text date, else fs mtime)

A node is **stale** when its file changed after the trace. That is not the same as
"not observed" and must not collapse into it — stale means *the evidence expired*,
which calls for a re-run, while unobserved means *the suite never reached it*,
which calls for a test. Opposite responses, so they get separate fields.

Two deliberate limits. `best_date` is mostly filesystem mtime, which moves for
reasons other than edits (a checkout, a copy), so staleness over-reports rather
than under-reports — the safe direction for a freshness signal. And a repository
that was never traced has no observations to expire; its nodes are neither fresh
nor stale, and are reported as untraced instead of being scored.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import config

# Columns this module reads or writes. `observed`, `observed_fraction` and
# `evidence` are created by `run_runtime_trace`, which has not necessarily run -
# a store whose repositories are all legacy or untraceable never gets them, and
# every statement here would fail on `no such column`. Declared rather than
# assumed, using the same declarations the tracer uses.
COLUMNS = (
    ("observation_stale", "INTEGER DEFAULT 0"),
    ("observed", "INTEGER DEFAULT 0"),
    ("observed_fraction", "REAL"),
    ("evidence", "TEXT"),
)
REPO_COLUMNS = (
    ("traced_at", "TEXT"),
)


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def discover_trace_times() -> dict[str, str]:
    """When did each coverage run actually happen?

    Read from the coverage.json each run leaves behind rather than assumed: the
    artefact's mtime is the moment the measurement was written, which is the
    thing being dated. Repositories with no artefact are simply absent.
    """
    out: dict[str, str] = {}
    if not config.RUNTIME_DIR.exists():
        return out
    for d in config.RUNTIME_DIR.iterdir():
        cj = d / "coverage.json"
        if d.is_dir() and cj.exists():
            out[d.name] = _iso(cj.stat().st_mtime)
    return out


def backfill_dates(con: sqlite3.Connection) -> int:
    """Copy best_date from the timestamp snapshot onto nodes that lack it.

    Done in place rather than by rebuilding the tier store, because a rebuild
    would discard `observed`, `is_dupe` and every other fact layered on since.
    """
    if not config.TIMESTAMP_DB.exists():
        return 0
    con.execute("ATTACH DATABASE ? AS ts", (str(config.TIMESTAMP_DB),))
    try:
        cur = con.execute("""
            UPDATE nodes SET
              best_date = (SELECT f.best_date FROM ts.files f
                           WHERE f.repo = nodes.repo AND f.path = nodes.source_file),
              date_source = (SELECT f.best_date_source FROM ts.files f
                             WHERE f.repo = nodes.repo AND f.path = nodes.source_file)
            WHERE EXISTS (SELECT 1 FROM ts.files f
                          WHERE f.repo = nodes.repo AND f.path = nodes.source_file
                            AND f.best_date IS NOT NULL)
              AND (nodes.best_date IS NULL OR nodes.best_date = '')""")
        con.commit()
        return cur.rowcount
    finally:
        con.execute("DETACH DATABASE ts")


def sync_to_chroma(con: sqlite3.Connection) -> int:
    """Mirror the observation facts into vector metadata.

    A filter that lives in only one layer is a filter that silently disagrees
    with itself: Chroma treats a missing key as non-matching, so `--fresh`
    returned *nothing at all* until this existed, rather than returning
    everything or erroring. Written for every node in every collection,
    including the zeros, for exactly that reason.

    `observed_fraction` travels with it because the tracer computes it after the
    vectors are written. File nodes were embedded carrying 0.0 - the same false
    zero that made `OBSERVED (0% of lines)` - and SQLite is canonical, so a copy
    that disagrees with it is a defect waiting to be read.
    """
    if not config.CHROMA_DIR.exists():
        return 0
    try:
        import chromadb
    except ImportError:
        print("chromadb not installed - vector metadata not synced")
        return 0

    client = chromadb.PersistentClient(path=str(config.CHROMA_DIR))
    synced = 0
    for coll in client.list_collections():
        slug = coll.name[len("tier_"):]
        flags = {r["node_id"]: (int(r["observation_stale"] or 0),
                                r["observed_fraction"])
                 for r in con.execute(
            "SELECT node_id, observation_stale, observed_fraction "
            "FROM nodes WHERE repo=?", (slug,))}
        if not flags:
            continue
        got = coll.get(include=["metadatas"])
        ids, metas = [], []
        for nid, m in zip(got["ids"], got["metadatas"]):
            if nid not in flags:
                continue
            stale, frac = flags[nid]
            merged = dict(m or {})
            merged["observation_stale"] = stale
            # Chroma rejects None, so an unmeasured node carries -1.0 rather
            # than 0.0. Zero is a real coverage result and must stay distinct
            # from "no measurement was taken".
            merged["observed_fraction"] = -1.0 if frac is None else float(frac)
            ids.append(nid)
            metas.append(merged)
        for i in range(0, len(ids), 2000):
            coll.update(ids=ids[i:i + 2000], metadatas=metas[i:i + 2000])
        synced += len(ids)
    print(f"synced freshness onto {synced:,} vector records")
    return synced


def main() -> None:
    con = sqlite3.connect(config.STORE_DB)
    con.row_factory = sqlite3.Row
    cols = {r[1] for r in con.execute("PRAGMA table_info(nodes)")}
    for name, decl in COLUMNS:
        if name not in cols:
            con.execute(f"ALTER TABLE nodes ADD COLUMN {name} {decl}")
    rcols = {r[1] for r in con.execute("PRAGMA table_info(repos)")}
    for name, decl in REPO_COLUMNS:
        if name not in rcols:
            con.execute(f"ALTER TABLE repos ADD COLUMN {name} {decl}")

    filled = backfill_dates(con)
    if filled:
        print(f"backfilled best_date onto {filled:,} nodes")

    times = discover_trace_times()
    for slug, when in times.items():
        con.execute("UPDATE repos SET traced_at=? WHERE repo=?", (when, slug))
    con.commit()

    print(f"\n{'repo':<26}{'traced at':<22}{'observed':>9}{'stale':>8}  note")
    total_stale = 0
    for r in con.execute("SELECT repo, trace_status, traced_at FROM repos ORDER BY repo"):
        slug, status, traced = r["repo"], r["trace_status"], r["traced_at"]
        if not traced:
            n = con.execute("SELECT COUNT(*) FROM nodes WHERE repo=? AND tier=2 AND is_dupe=0",
                            (slug,)).fetchone()[0]
            print(f"{slug:<26}{'never':<22}{'-':>9}{'-':>8}  {status} ({n:,} slices unscored)")
            continue

        # Compare only where both dates exist. A node with no date cannot be
        # judged stale, and guessing would manufacture a signal from absence.
        #
        # Both sides are UTC (verified against file mtimes), but they are written
        # in two formats - traced_at carries a trailing Z and best_date does not.
        # Lexicographic ordering happens to be correct across that difference
        # today; RTRIM makes it correct by construction instead, so a later change
        # to either writer cannot silently invert the comparison.
        con.execute("""UPDATE nodes SET observation_stale =
                         CASE WHEN observed=1 AND best_date IS NOT NULL
                                   AND RTRIM(best_date,'Z') > RTRIM(?,'Z')
                              THEN 1 ELSE 0 END
                       WHERE repo=?""", (traced, slug))
        obs = con.execute("SELECT COUNT(*) FROM nodes WHERE repo=? AND tier=2 "
                          "AND is_dupe=0 AND observed=1", (slug,)).fetchone()[0]
        stale = con.execute("SELECT COUNT(*) FROM nodes WHERE repo=? AND tier=2 "
                            "AND is_dupe=0 AND observation_stale=1", (slug,)).fetchone()[0]
        undated = con.execute("SELECT COUNT(*) FROM nodes WHERE repo=? AND tier=2 "
                              "AND is_dupe=0 AND observed=1 AND best_date IS NULL",
                              (slug,)).fetchone()[0]
        total_stale += stale
        note = f"{undated} observed nodes undated" if undated else ""
        pct = f"{100*stale/obs:.0f}%" if obs else "-"
        print(f"{slug:<26}{traced:<22}{obs:>9}{stale:>8}  {note or pct + ' expired'}")
    con.commit()
    sync_to_chroma(con)
    con.close()
    print(f"\n{total_stale:,} observations have expired (their file changed after the trace)")


if __name__ == "__main__":
    main()
