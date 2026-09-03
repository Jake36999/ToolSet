"""Tier store: a two-level, per-node knowledge layer built from the slicer bundle.

Built from the semantic slicer rather than graphify, because the slicer already
carries what this needs and graphify does not: per-slice call/mutation data,
entrypoint-rooted execution flow with a self-declared confidence, collision risk,
and a state-mutation map. Graphify contributes only what the slicer lacks —
community structure and the documentation layer — so it becomes a secondary
input rather than the source of truth.

Two tiers, matching how a person actually navigates code:

  Tier 1  one node per file. What it is, what it imports, what imports it,
          whether it is an entrypoint. The "open the folder and see the wiring"
          view.
  Tier 2  one node per slice (function/class/method), carrying its position in
          the reconstructed execution flow, what it calls, what calls it, and
          which state it mutates. The "click a file, see how it runs" view.

Every node gets a JSON record and two links: to the source (file plus line
range, so it opens where the thing actually is) and to a Markdown note. Notes
are written only where they earn their place — 31,000 model-written summaries is
the cost that has to be avoided, so prose is reserved for files and for slices
that carry real flow.

Confidence is propagated, never invented. The slicer labels an execution flow
HIGH/MEDIUM/LOW based on whether it found a named entrypoint and how many
dynamic behaviours it could not resolve. That label travels onto every node in
the flow, so a consumer can tell a traced fact from a reconstructed guess.
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from . import config, levels

SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
    node_id       TEXT PRIMARY KEY,
    repo          TEXT NOT NULL,
    tier          INTEGER NOT NULL,
    kind          TEXT NOT NULL,
    label         TEXT,
    source_file   TEXT,
    start_line    INTEGER,
    end_line      INTEGER,
    is_entry_point INTEGER DEFAULT 0,
    flow_confidence TEXT,
    flow_position INTEGER,
    risk_score    INTEGER,
    risk_level    TEXT,
    callers_count INTEGER,
    callees_count INTEGER,
    mutations_count INTEGER,
    syntax_valid  INTEGER,
    best_date     TEXT,
    date_source   TEXT,
    json_path     TEXT,
    md_path       TEXT,
    source_link   TEXT,
    parent_id     TEXT,
    -- Semantic level, distinct from `tier`. Tier is where a node is stored;
    -- level is what it is. They agree for files and diverge for symbols: a
    -- method inside a class (4) sits one below a module-level function (3),
    -- and tier cannot express that. Recorded so results can *say* what they
    -- are - never to gate retrieval, which was measured and lost.
    abstraction_level INTEGER,
    qualname      TEXT,
    subsystem     TEXT,
    descent_cost  INTEGER
);
CREATE TABLE IF NOT EXISTS edges (
    repo TEXT NOT NULL, source_id TEXT NOT NULL, target_id TEXT NOT NULL,
    relation TEXT NOT NULL, tier INTEGER, confidence TEXT,
    PRIMARY KEY (repo, source_id, target_id, relation)
);
CREATE TABLE IF NOT EXISTS execution_flow (
    repo TEXT NOT NULL, file_path TEXT NOT NULL, step INTEGER NOT NULL,
    node_id TEXT NOT NULL, confidence TEXT, truncated INTEGER DEFAULT 0,
    PRIMARY KEY (repo, file_path, step)
);
CREATE TABLE IF NOT EXISTS mutations (
    repo TEXT NOT NULL, file_path TEXT NOT NULL, variable TEXT NOT NULL,
    mutated_by TEXT NOT NULL,
    PRIMARY KEY (repo, file_path, variable, mutated_by)
);
CREATE TABLE IF NOT EXISTS uncertainties (
    repo TEXT NOT NULL, file_path TEXT NOT NULL, slice_name TEXT,
    kind TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS repos (
    repo TEXT PRIMARY KEY, root_path TEXT, bundle_hash TEXT,
    bundle_path TEXT, built_at TEXT, tier1_nodes INTEGER, tier2_nodes INTEGER,
    -- Seeded from repos.json, then refined by run_runtime_trace. These were
    -- previously added by hand to a live database, so a rebuild silently dropped
    -- them and every downstream reader broke on a missing column.
    trace_status TEXT, trace_note TEXT, traced_at TEXT,
    -- Provenance of the analysis this store was built from: which
    -- inputs (content_hash), which analyser (slicer/cache version),
    -- and when. Recorded so a store can answer 'is this current?'
    -- without re-deriving it from artefact mtimes.
    content_hash TEXT, slicer_version TEXT, bundle_generated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_nodes_repo_tier ON nodes(repo, tier);
CREATE INDEX IF NOT EXISTS idx_nodes_file ON nodes(repo, source_file);
CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(repo, source_id);
CREATE INDEX IF NOT EXISTS idx_edges_tgt ON edges(repo, target_id);
"""


def migrate(con: sqlite3.Connection) -> list[str]:
    """Add columns the declared schema has and the live database does not.

    `CREATE TABLE IF NOT EXISTS` does nothing to a table that already exists, so
    adding a column to SCHEMA left every existing store one INSERT away from
    `table nodes has no column named ...`. The alternative - deleting the database
    on every schema change - throws away the trace observations, which are the one
    layer here that cannot be recomputed from source.

    Only additive changes are handled, and deliberately so: a rename or a type
    change should be a decision someone makes, not something a builder infers.
    Returns what it added, so a rebuild can say what it changed.
    """
    added: list[str] = []
    for stmt in SCHEMA.split("CREATE TABLE IF NOT EXISTS ")[1:]:
        table = stmt.split("(", 1)[0].strip()
        try:
            have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        except sqlite3.Error:
            continue
        if not have:
            continue  # table did not exist; executescript has just created it
        body = stmt.split("(", 1)[1].split(");", 1)[0]  # first close: index DDL follows
        for line in body.splitlines():
            line = line.split("--", 1)[0].strip().rstrip(",")
            if not line or line.upper().startswith(("PRIMARY", "FOREIGN", "UNIQUE")):
                continue
            col, _, decl = line.partition(" ")
            if col and col not in have and decl.strip():
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl.strip()}")
                added.append(f"{table}.{col}")
    if added:
        con.commit()
    return added


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(text).lower()).strip("_")[:120]


def node_id(repo: str, kind: str, key: str) -> str:
    """Repo-prefixed so ids stay unique when stores are combined.

    The isolation audit showed name-only lookups conflate projects; prefixing at
    the identifier level makes that mistake impossible rather than merely unlikely.
    """
    return f"{slug(repo)}::{kind}::{slug(key)}"


def fs_name(nid: str) -> str:
    """Filesystem-safe filename for a node id.

    Ids keep `::` as their separator because that is the canonical, readable form
    and matches the convention used elsewhere in the graph. Windows will not
    accept `:` in a filename, so the on-disk name is derived rather than the id
    being compromised to suit the filesystem.
    """
    return nid.replace("::", "__")


def source_link(root: Path, rel: str, start: int | None = None, end: int | None = None) -> str:
    """A link that opens where the thing is, not merely the file it lives in."""
    p = (root / rel).as_posix()
    if start:
        return f"file:///{p}#L{start}" + (f"-L{end}" if end and end != start else "")
    return f"file:///{p}"


def load_dates(db: Path, repo_slug: str) -> dict:
    if not db.exists():
        return {}
    try:
        con = sqlite3.connect(db)
        rows = con.execute(
            "SELECT path, best_date, best_date_source FROM files WHERE repo=? AND best_date IS NOT NULL",
            (repo_slug,)).fetchall()
        con.close()
        return {r[0]: (r[1], r[2]) for r in rows}
    except sqlite3.Error:
        return {}


class TierStoreBuilder:
    def __init__(self, out_dir: Path, timestamp_db: Path | None = None):
        self.out = out_dir
        self.nodes_dir = out_dir / "nodes"
        self.notes_dir = out_dir / "notes"
        for d in (self.nodes_dir, self.notes_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.db_path = out_dir / "store.sqlite"
        self.con = sqlite3.connect(self.db_path)
        self.con.executescript(SCHEMA)
        migrate(self.con)
        self.timestamp_db = timestamp_db

    # ------------------------------------------------------------------ build

    def clear(self, repo: str) -> int:
        """Drop everything the last build wrote for this repository.

        `INSERT OR REPLACE` updates a row whose id already exists and leaves
        alone one whose id has gone. That is not a rebuild, it is a merge, and
        every id that ever existed survived: a deleted file, a renamed function,
        or - measured here - 7,132 rows stranded in one go when slice ids became
        class-qualified. Phantom rows are worse than missing ones. They carry a
        `json_path` that still resolves, so they embed, rank and return like any
        other node while describing code that is no longer there.

        Observations are re-derived by `run_runtime_trace` after every build, so
        clearing them here loses nothing that the pipeline does not replace.
        """
        before = self.con.execute(
            "SELECT COUNT(*) FROM nodes WHERE repo=?", (repo,)).fetchone()[0]
        self.con.execute("DELETE FROM nodes WHERE repo=?", (repo,))
        for table in ("edges", "execution_flow", "mutations", "uncertainties"):
            self.con.execute(f"DELETE FROM {table} WHERE repo=?", (repo,))
        self.con.commit()
        return before

    def prune_orphan_files(self, keep: set[str]) -> int:
        """Delete node JSONs no longer referenced by any row.

        The same defect on disk: a renamed slice leaves its old record behind,
        and a reader following a stale path gets a plausible, obsolete answer.
        """
        removed = 0
        wanted = {fs_name(nid) + ".json" for nid in keep}
        for p in self.nodes_dir.glob("*.json"):
            if p.name not in wanted:
                try:
                    p.unlink()
                    removed += 1
                except OSError:
                    pass
        return removed

    def build(self, repo: str, root: Path, bundle_path: Path, dates_slug: str | None = None) -> dict:
        bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
        dates = load_dates(self.timestamp_db, dates_slug or repo) if self.timestamp_db else {}
        stale_rows = self.clear(repo)

        files = bundle.get("layer_2_intelligence", []) or []
        dep_graph = bundle.get("layer_2_5_slice_dependency_graph", {}) or {}
        flows = bundle.get("layer_2_6_execution_flow", {}) or {}
        risk = bundle.get("layer_2_7_patch_collision_risk", {}) or {}
        mutmap = bundle.get("state_mutation_map", {}) or {}
        entrypoints = set(bundle.get("layer_1_8_entry_points", []) or [])
        imports = {e.get("path"): e.get("imports", []) for e in bundle.get("layer_1_7_import_graph", []) or []}
        uncert = bundle.get("layer_x_uncertainties", {}) or {}

        # Where each slice sits in its file's reconstructed run order, and how
        # much that reconstruction can be trusted.
        flow_pos: dict[str, tuple[int, str]] = {}
        for fpath, info in flows.items():
            if not isinstance(info, dict):
                continue
            conf = info.get("confidence", "UNKNOWN")
            for i, sid in enumerate(info.get("path", []) or []):
                flow_pos[sid] = (i, conf)

        node_rows, edge_rows, flow_rows, mut_rows, unc_rows = [], [], [], [], []
        slice_owner: dict[str, str] = {}
        t1 = t2 = 0

        # ---- Tier 1: one node per file --------------------------------------
        for entry in files:
            rel = str(entry.get("path") or "").replace("\\", "/")
            if not rel or "/.cache/" in f"/{rel}":
                continue
            fid = node_id(repo, "file", rel)
            slices = entry.get("slices") or []
            is_entry = bool(entry.get("is_entry_point")) or rel in entrypoints
            fdate, fsrc = dates.get(rel, (None, None))
            fconf = (flows.get(rel) or {}).get("confidence") if isinstance(flows.get(rel), dict) else None

            record = {
                "node_id": fid, "tier": 1, "kind": "file", "repo": repo,
                "label": Path(rel).name, "source": {
                    "file": rel, "link": source_link(root, rel),
                    "fingerprint": entry.get("fingerprint", {}),
                },
                "links": {
                    "source": source_link(root, rel),
                    "markdown": f"notes/{fs_name(fid)}.md",
                    "json": f"nodes/{fs_name(fid)}.json",
                },
                "metadata": {
                    "is_entry_point": is_entry,
                    "syntax_valid": bool(entry.get("syntax_valid", True)),
                    "slice_count": len(slices),
                    "last_touched": fdate, "date_source": fsrc,
                    "execution_flow_confidence": fconf,
                    # Authored, not inferred: the module's own statement of what it
                    # is, and its declared public interface.
                    "module_docstring": entry.get("module_docstring") or "",
                    "exports": entry.get("exports") or [],
                },
                "connections": {
                    "imports": imports.get(rel, []),
                    "calls_out": sorted(set(entry.get("call_graph") or []))[:40],
                },
                "children": [],
            }

            # ---- Tier 2: one node per slice ---------------------------------
            for s in slices:
                sid_raw = s.get("slice_id")
                if not sid_raw:
                    continue
                sid = node_id(repo, "slice", sid_raw)
                slice_owner[sid_raw] = sid
                r = risk.get(sid_raw, {}) or {}
                pos, conf = flow_pos.get(sid_raw, (None, None))
                start, end = s.get("start_line"), s.get("end_line")

                srecord = {
                    "node_id": sid, "tier": 2, "kind": "slice", "repo": repo,
                    "label": s.get("name") or "<unnamed>",
                    "parent": fid,
                    "source": {
                        "file": rel, "start_line": start, "end_line": end,
                        "link": source_link(root, rel, start, end),
                    },
                    "links": {
                        "source": source_link(root, rel, start, end),
                        "markdown": f"notes/{fs_name(sid)}.md",
                        "json": f"nodes/{fs_name(sid)}.json",
                        "parent": f"nodes/{fs_name(fid)}.json",
                    },
                    "metadata": {
                        "type": s.get("type"),
                        # Authored meaning. `docstring` is the only field in this
                        # record the author wrote rather than the slicer inferred,
                        # and `parent_type` is what separates a member (level 4)
                        # from a module-level symbol (level 3).
                        "qualname": s.get("qualname") or s.get("name"),
                        "parent_symbol": s.get("parent") or "",
                        "parent_type": s.get("parent_type") or "",
                        "docstring": s.get("docstring") or "",
                        "decorators": s.get("decorators") or [],
                        "bases": s.get("bases") or [],
                        "raises": s.get("raises") or [],
                        "signature": s.get("signature"),
                        "component": s.get("component"),
                        "density": s.get("density"),
                        "risk_score": r.get("risk_score"),
                        "risk_level": r.get("risk_level"),
                        "mutations_count": r.get("mutations_count"),
                        "side_effects_weight": r.get("side_effects_weight"),
                        "entrypoint_context": r.get("entrypoint_context"),
                    },
                    "execution": {
                        "position": pos,
                        "confidence": conf,
                        "note": ("Reconstructed statically from call edges rooted at an "
                                  "entrypoint - not an observed trace. Confidence is the "
                                  "slicer's own assessment." if conf else
                                  "Not on any reconstructed execution path."),
                    },
                    "connections": {
                        "calls": s.get("calls", [])[:40],
                        "callers": r.get("callers", [])[:40],
                        "callees": r.get("callees", [])[:40],
                        "mutations": s.get("mutations", [])[:40],
                    },
                }
                srecord["level"] = levels.label(srecord, repo)
                (self.nodes_dir / f"{fs_name(sid)}.json").write_text(
                    json.dumps(srecord, indent=2, ensure_ascii=False), encoding="utf-8")
                record["children"].append(sid)
                node_rows.append({
                    "node_id": sid, "repo": repo, "tier": 2, "kind": "slice",
                    "label": srecord["label"], "source_file": rel,
                    "start_line": start, "end_line": end, "is_entry_point": 0,
                    "flow_confidence": conf, "flow_position": pos,
                    "risk_score": r.get("risk_score"), "risk_level": r.get("risk_level"),
                    "callers_count": r.get("callers_count"),
                    "callees_count": r.get("callees_count"),
                    "mutations_count": r.get("mutations_count"),
                    "syntax_valid": 1, "best_date": fdate, "date_source": fsrc,
                    "json_path": f"nodes/{fs_name(sid)}.json",
                    "md_path": f"notes/{fs_name(sid)}.md",
                    "source_link": srecord["source"]["link"], "parent_id": fid,
                    "abstraction_level": srecord["level"]["abstraction_level"],
                    "qualname": srecord["metadata"].get("qualname") or srecord["label"],
                    "subsystem": srecord["level"]["subsystem"],
                    "descent_cost": srecord["level"]["descent_cost"],
                })
                t2 += 1

            record["level"] = levels.label(record, repo)
            (self.nodes_dir / f"{fs_name(fid)}.json").write_text(
                json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
            node_rows.append({
                "node_id": fid, "repo": repo, "tier": 1, "kind": "file",
                "label": record["label"], "source_file": rel,
                "start_line": None, "end_line": None,
                "is_entry_point": int(is_entry), "flow_confidence": fconf,
                "flow_position": None, "risk_score": None, "risk_level": None,
                "callers_count": None, "callees_count": None, "mutations_count": None,
                "syntax_valid": int(bool(entry.get("syntax_valid", True))),
                "best_date": fdate, "date_source": fsrc,
                "json_path": f"nodes/{fs_name(fid)}.json",
                "md_path": f"notes/{fs_name(fid)}.md",
                "source_link": record["source"]["link"], "parent_id": None,
                "abstraction_level": record["level"]["abstraction_level"],
                "qualname": record["label"],
                "subsystem": record["level"]["subsystem"],
                "descent_cost": record["level"]["descent_cost"],
            })
            t1 += 1

        # ---- edges -----------------------------------------------------------
        for src_raw, targets in dep_graph.items():
            src = slice_owner.get(src_raw)
            if not src:
                continue
            for tgt_raw in targets or []:
                tgt = slice_owner.get(tgt_raw)
                if tgt and tgt != src:
                    edge_rows.append((repo, src, tgt, "calls", 2, "EXTRACTED"))

        # Tier-1 edges are lifted from Tier-2 calls: if any slice in A calls a
        # slice in B, the files depend. Derived rather than guessed.
        file_of = {r["node_id"]: r["parent_id"] for r in node_rows if r["tier"] == 2}
        seen_file_edges = set()
        for _, src, tgt, *_ in edge_rows:
            fa, fb = file_of.get(src), file_of.get(tgt)
            if fa and fb and fa != fb and (fa, fb) not in seen_file_edges:
                seen_file_edges.add((fa, fb))
                edge_rows.append((repo, fa, fb, "depends_on", 1, "DERIVED"))

        for fpath, info in flows.items():
            if not isinstance(info, dict):
                continue
            conf = info.get("confidence", "UNKNOWN")
            trunc = int(bool(info.get("truncated")))
            for i, sid_raw in enumerate(info.get("path", []) or []):
                mapped = slice_owner.get(sid_raw)
                if mapped:
                    flow_rows.append((repo, fpath, i, mapped, conf, trunc))

        for fpath, variables in mutmap.items():
            if not isinstance(variables, dict):
                continue
            for var, fns in variables.items():
                for fn in (fns or []):
                    mut_rows.append((repo, fpath, str(var), str(fn)))

        for item in uncert.get("dynamic_behaviors", []) or []:
            for flag in item.get("flags", []) or []:
                unc_rows.append((repo, item.get("path"), flag.get("slice"),
                                  flag.get("type"), flag.get("detail")))

        cur = self.con
        NODE_COLS = ["node_id","repo","tier","kind","label","source_file","start_line",
                     "end_line","is_entry_point","flow_confidence","flow_position",
                     "risk_score","risk_level","callers_count","callees_count",
                     "mutations_count","syntax_valid","best_date","date_source",
                     "json_path","md_path","source_link","parent_id",
                     "abstraction_level","qualname","subsystem","descent_cost"]
        cur.executemany(
            f"INSERT OR REPLACE INTO nodes ({','.join(NODE_COLS)}) "
            f"VALUES ({','.join(':'+c for c in NODE_COLS)})", node_rows)
        cur.executemany("INSERT OR REPLACE INTO edges VALUES (?,?,?,?,?,?)", edge_rows)
        cur.executemany("INSERT OR REPLACE INTO execution_flow VALUES (?,?,?,?,?,?)", flow_rows)
        cur.executemany("INSERT OR REPLACE INTO mutations VALUES (?,?,?,?)", mut_rows)
        cur.executemany("INSERT INTO uncertainties VALUES (?,?,?,?,?)", unc_rows)
        # Seed trace status from the registry. A repository that cannot be traced
        # from this machine says so from the moment it is indexed, rather than
        # looking merely untested until something gets round to running it.
        try:
            meta = config.repo(repo)
            status = "traceable_pending" if meta.traceable else "not_traceable_locally"
            note = meta.trace_note
        except Exception:
            status, note = "unknown", ""
        bmeta = bundle.get("meta") or {}
        cur.execute(
            "INSERT OR REPLACE INTO repos (repo, root_path, bundle_hash, bundle_path,"
            " built_at, tier1_nodes, tier2_nodes, trace_status, trace_note,"
            " content_hash, slicer_version, bundle_generated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                repo, str(root), (bundle.get("verification") or {}).get("bundle_hash"),
                str(bundle_path),
                datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), t1, t2,
                status, note,
                bmeta.get("content_hash"), bmeta.get("slicer_version"),
                bmeta.get("generated_at")))
        self.con.commit()

        return {"repo": repo, "tier1": t1, "tier2": t2, "edges": len(edge_rows),
                "flow_steps": len(flow_rows), "mutations": len(mut_rows),
                "uncertainties": len(unc_rows),
                # Rows this repo had before the rebuild, and how many of them no
                # longer exist under any id. The second number is the one that
                # matters: it counts nodes that were being returned by queries
                # while describing code that had moved or gone. Reported rather
                # than silent, because a large value means saved node ids are void.
                "rows_before": stale_rows,
                "rows_dropped": max(0, stale_rows - (t1 + t2))}

    def close(self) -> None:
        self.con.close()


def main(out_dir: Path | None = None) -> None:
    # Never read sys.argv here. The pipeline imports this module and calls main()
    # directly, so sys.argv still holds *the pipeline's* arguments: running
    # `pipeline --from build_tier_store` took "--from" as the output directory and
    # silently built a complete 184MB store into a folder literally named `--from`.
    # The caller passes a destination; the CLI parses one in __main__.
    out = out_dir or config.STORE_DIR
    bundles = config.BUNDLES
    builder = TierStoreBuilder(out, timestamp_db=config.TIMESTAMP_DB)
    repos = {slug: r.root for slug, r in config.load_repos().items()}

    results = []
    # Named `repo_slug`, not `slug` — the latter shadows the module-level slug()
    # helper that node_id() depends on, and the failure surfaces far from here.
    for repo_slug, root in repos.items():
        bundle = bundles / f"{repo_slug}.json"
        if not bundle.exists():
            print(f"{repo_slug}: no bundle, skipped", flush=True)
            continue
        r = builder.build(repo=repo_slug, root=Path(root), bundle_path=bundle,
                          dates_slug=repo_slug)
        results.append(r)
        print(f"{repo_slug}: tier1={r['tier1']} tier2={r['tier2']} edges={r['edges']} "
              f"flow={r['flow_steps']} mut={r['mutations']}"
              + (f"  (dropped {r['rows_dropped']:,} nodes that no longer exist)"
                 if r.get("rows_dropped") else ""), flush=True)

    # Only once every repository has been rebuilt. Pruning per repo would delete
    # the records of any repository whose bundle was missing this run.
    kept = {row[0] for row in builder.con.execute("SELECT node_id FROM nodes")}
    pruned = builder.prune_orphan_files(kept)
    if pruned:
        print(f"\npruned {pruned:,} node JSONs no longer referenced by any row",
              flush=True)
    builder.close()

    print()
    print(json.dumps({
        "repos": len(results),
        "tier1_total": sum(r["tier1"] for r in results),
        "tier2_total": sum(r["tier2"] for r in results),
        "edges_total": sum(r["edges"] for r in results),
        "flow_steps_total": sum(r["flow_steps"] for r in results),
        "mutations_total": sum(r["mutations"] for r in results),
        "uncertainties_total": sum(r["uncertainties"] for r in results),
    }, indent=2))


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Build the tier store from slicer bundles.")
    ap.add_argument("out_dir", nargs="?", default=None,
                    help="destination (default: the configured store)")
    a = ap.parse_args()
    main(Path(a.out_dir) if a.out_dir else None)
