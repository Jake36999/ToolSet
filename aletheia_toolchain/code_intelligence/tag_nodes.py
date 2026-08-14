"""Tag nodes with retrieval-relevant facts, without re-embedding anything.

Two populations distort retrieval if left unmarked, and both are cheap to fix
because Chroma metadata is mutable independently of vectors — re-embedding the
whole store costs ~30 minutes and changes nothing.

**Tests.** 37% of the store is test code, and tests are named after the thing they
test, so under topic similarity they rank alongside — often above — the
implementation. A search for "where session state gets persisted" returned
`test_task_review_schedule_is_explicit_and_persisted` in its top 4.

**Duplicate checkouts.** `agent_backend` was indexed with four git worktrees under
`.claude/worktrees/`. 62% of its slices are re-copies of code already indexed at the
repository root, which showed up as the same function filling an entire top-3 from
three different checkouts.

Nothing is deleted. The copies are real files, and which checkout is canonical is a
judgement call; the flags record the relationship and let retrieval decide.

Both facts are written to SQLite *and* Chroma. SQLite is canonical, but a filter
that exists in only one layer is a filter that silently disagrees with itself.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import PurePosixPath

from . import config

TEST_DIRS = {"test", "tests", "testing", "_tests", "spec", "specs"}
TEST_FILE = re.compile(r"^(test_.*|.*_test|conftest|.*\.test|.*\.spec)$", re.I)

# Directory prefixes holding a *copy* of code indexed elsewhere in the same repo.
# Deliberately narrow: only patterns proven duplicated in this store.
COPY_MARKERS = (".claude/worktrees/",)

CHUNK = 2000


def is_test(path: str) -> bool:
    """Match path *segments*, never substrings.

    `contest/`, `latest/` and `fastest_path.py` all contain "test" and none of
    them are tests.
    """
    if not path:
        return False
    p = PurePosixPath(path.replace("\\", "/"))
    if any(part.lower() in TEST_DIRS for part in p.parts[:-1]):
        return True
    return bool(TEST_FILE.match(p.stem))


def strip_copy_prefix(path: str) -> str | None:
    """Return the repo-root-relative path a copy corresponds to, else None."""
    p = (path or "").replace("\\", "/")
    for marker in COPY_MARKERS:
        if p.startswith(marker):
            rest = p[len(marker):]
            return rest.split("/", 1)[1] if "/" in rest else None
    return None


def compute_flags(rows) -> dict[str, dict]:
    """Derive every flag for one repository's rows.

    `in_worktree` and `is_dupe` are separate facts and must stay separate: 898 of
    agent_backend's worktree nodes match no root-level original because they are
    branch-only code that was never merged. Collapsing the two would suppress the
    one population that exists nowhere else in the store.
    """
    by_key = {}
    for r in rows:
        if strip_copy_prefix(r["source_file"] or "") is None:
            by_key[(r["source_file"], r["label"], r["start_line"])] = r["node_id"]

    flags = {}
    for r in rows:
        root = strip_copy_prefix(r["source_file"] or "")
        canon = ""
        if root is not None:
            canon = by_key.get((root, r["label"], r["start_line"]), "") or ""
        flags[r["node_id"]] = {
            "is_test": int(is_test(r["source_file"] or "")),
            "in_worktree": int(root is not None),
            "is_dupe": int(bool(canon)),
            "canonical_of": canon,
        }
    return flags


def main() -> None:
    import chromadb

    con = sqlite3.connect(config.STORE_DB)
    con.row_factory = sqlite3.Row
    cols = {r[1] for r in con.execute("PRAGMA table_info(nodes)")}
    for name, decl in (("is_test", "INTEGER DEFAULT 0"),
                       ("is_dupe", "INTEGER DEFAULT 0"),
                       ("in_worktree", "INTEGER DEFAULT 0"),
                       ("canonical_of", "TEXT")):
        if name not in cols:
            con.execute(f"ALTER TABLE nodes ADD COLUMN {name} {decl}")

    client = chromadb.PersistentClient(path=str(config.CHROMA_DIR))
    existing = {c.name for c in client.list_collections()}

    totals = {"test": 0, "dupe": 0, "worktree": 0}
    for slug in sorted(config.load_repos()):
        rows = con.execute(
            "SELECT node_id, source_file, label, start_line FROM nodes WHERE repo=?",
            (slug,)).fetchall()
        if not rows:
            continue
        flags = compute_flags(rows)

        con.executemany(
            "UPDATE nodes SET is_test=?, is_dupe=?, in_worktree=?, canonical_of=? "
            "WHERE node_id=?",
            [(f["is_test"], f["is_dupe"], f["in_worktree"], f["canonical_of"] or None, nid)
             for nid, f in flags.items()])
        con.commit()

        name = config.collection_name(slug)
        if name in existing:
            coll = client.get_collection(name)
            got = coll.get(include=["metadatas"])
            ids, metas = [], []
            for nid, m in zip(got["ids"], got["metadatas"]):
                if nid not in flags:
                    continue
                # Merge, never replace: update() overwrites the whole metadata dict
                # per id, so a bare {"is_test": n} would drop observed/risk_level
                # and break every existing filter.
                merged = dict(m or {})
                merged.update(flags[nid])
                ids.append(nid)
                metas.append(merged)
            # Written for every repository even when the count is zero. Chroma
            # treats a missing key as non-matching, so `is_dupe == 0` would return
            # nothing at all from a collection that never had the field written.
            for i in range(0, len(ids), CHUNK):
                coll.update(ids=ids[i:i + CHUNK], metadatas=metas[i:i + CHUNK])

        n_t = sum(f["is_test"] for f in flags.values())
        n_d = sum(f["is_dupe"] for f in flags.values())
        n_w = sum(f["in_worktree"] for f in flags.values())
        totals["test"] += n_t
        totals["dupe"] += n_d
        totals["worktree"] += n_w
        extra = (f", {n_d} duplicate copies ({n_w - n_d} worktree-only)" if n_w else "")
        print(f"{slug:<26} {len(rows):>6} nodes, {n_t:>5} test{extra}", flush=True)

    con.close()
    print(f"\ntagged {totals['test']} test nodes, {totals['dupe']} duplicates "
          f"({totals['worktree'] - totals['dupe']} worktree-only, kept visible)")


if __name__ == "__main__":
    main()
