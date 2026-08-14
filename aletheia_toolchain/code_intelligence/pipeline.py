"""Run the code-intelligence pipeline, or any suffix of it.

The steps are ordered by dependency, not preference, and each is a module with a
`main()`. Running a suffix (`--from build_tier_store`) is the common case: bundles
and timestamps change rarely, while tracing and indexing are re-run whenever the
code moves.

`--check` reports what exists without building anything, which is the honest first
move when returning to this after a gap — a store that looks present can still be
missing its observations or its vectors.
"""
from __future__ import annotations

import argparse
import importlib
import sqlite3
import sys
import time

from . import config

STEPS = [
    ("gen_bundles", "run the semantic slicer over each repository"),
    ("build_timestamp_snapshot", "collect file dates (never git)"),
    ("resolve_best_dates", "pick best_date: in-text, else fs_mtime"),
    ("build_tier_store", "bundles + dates -> store.sqlite + nodes/*.json"),
    ("run_runtime_trace", "coverage.py -> observed / observed_fraction"),
    ("tag_nodes", "is_test / is_dupe / in_worktree"),
    ("staleness", "traced_at + observation_stale (does observed still hold?)"),
    ("build_vector_layer", "per-repo Chroma collections"),
    ("export_obsidian", "publish summaries into the vault"),
]


def check() -> int:
    """Report what exists. Absence is reported per-layer, because a partially
    built store answers queries confidently with incomplete data."""
    print(f"work root : {config.WORK}")
    print(f"vault     : {config.VAULT}")
    try:
        repos = config.load_repos()
    except config.ConfigError as exc:
        print(f"\nFATAL: {exc}")
        return 1
    legacy = [s for s, r in repos.items() if r.legacy]
    print(f"registered: {len(repos)} repositories "
          f"({sum(1 for r in repos.values() if r.traceable)} traceable"
          + (f", {len(legacy)} legacy: {', '.join(legacy)}" if legacy else "") + ")")

    missing_roots = [s for s, r in repos.items() if not r.root.exists()]
    if missing_roots:
        print(f"  ! repository root not found: {', '.join(missing_roots)}")

    print(f"\n{'artefact':<22}{'exists':<9}detail")
    # Count bundles that belong to a registered repository, not every json in the
    # directory - a stale bundle from a renamed repo otherwise reads as coverage.
    have = {s for s in repos if (config.BUNDLES / f"{s}.json").exists()}
    stray = ({p.stem for p in config.BUNDLES.glob("*.json")} - set(repos)
             if config.BUNDLES.exists() else set())
    print(f"{'bundles':<22}{str(bool(have)):<9}{len(have)} of {len(repos)}"
          + (f"  (+{len(stray)} unregistered: {', '.join(sorted(stray))})" if stray else ""))
    print(f"{'timestamps':<22}{str(config.TIMESTAMP_DB.exists()):<9}{config.TIMESTAMP_DB}")

    if not config.STORE_DB.exists():
        print(f"{'tier store':<22}{'False':<9}{config.STORE_DB}")
        return 0
    con = sqlite3.connect(config.STORE_DB)
    cols = {r[1] for r in con.execute("PRAGMA table_info(nodes)")}
    dedup = "AND is_dupe=0" if "is_dupe" in cols else ""
    n = con.execute(f"SELECT COUNT(*) FROM nodes WHERE 1=1 {dedup}").fetchone()[0]
    print(f"{'tier store':<22}{'True':<9}{n:,} distinct nodes")
    if "observed" in cols:
        # Denominator excludes repositories that cannot be traced from this
        # machine. Including them would report their unavoidable zero as if it
        # were poor coverage, and disagree with the published summaries.
        tr = [s for s, r in repos.items() if r.traceable]
        marks = ",".join("?" * len(tr))
        o = con.execute(f"SELECT COUNT(*) FROM nodes WHERE tier=2 AND observed=1 "
                        f"{dedup} AND repo IN ({marks})", tr).fetchone()[0]
        t = con.execute(f"SELECT COUNT(*) FROM nodes WHERE tier=2 {dedup} "
                        f"AND repo IN ({marks})", tr).fetchone()[0]
        untr = len(repos) - len(tr)
        note = f" [{untr} repo(s) excluded as not traceable locally]" if untr else ""
        print(f"{'  observed':<22}{'True':<9}{o:,}/{t:,} traceable slices "
              f"({100*o/max(1,t):.1f}%){note}")
    else:
        print(f"{'  observed':<22}{'False':<9}run run_runtime_trace")
    print(f"{'  tagged':<22}{str('is_dupe' in cols):<9}"
          f"{'' if dedup else 'run tag_nodes - counts are inflated without it'}")
    if "observation_stale" in cols:
        st = con.execute(f"SELECT COUNT(*) FROM nodes WHERE tier=2 AND observation_stale=1 "
                         f"{dedup}").fetchone()[0]
        never = con.execute("SELECT COUNT(*) FROM repos WHERE traced_at IS NULL "
                            "AND trace_status != 'not_traceable_locally'").fetchone()[0]
        detail = f"{st:,} observations expired" if st else "no expired observations"
        if never:
            detail += f"; {never} traceable repo(s) never traced"
        print(f"{'  freshness':<22}{'True':<9}{detail}")
    else:
        print(f"{'  freshness':<22}{'False':<9}run staleness - observed has no expiry")
    con.close()

    if config.CHROMA_DIR.exists():
        try:
            import chromadb
            client = chromadb.PersistentClient(path=str(config.CHROMA_DIR))
            cs = client.list_collections()
            print(f"{'vector layer':<22}{'True':<9}"
                  f"{sum(c.count() for c in cs):,} embeddings in {len(cs)} collections")
        except Exception as exc:  # noqa: BLE001
            print(f"{'vector layer':<22}{'?':<9}{exc}")
    else:
        print(f"{'vector layer':<22}{'False':<9}run build_vector_layer")
    print(f"{'vault notes':<22}"
          f"{str(config.VAULT_HUB.exists()):<9}{config.VAULT_HUB}")
    # The vault is meant to hold finished summaries only. Residue accumulates
    # quietly - it shows up in Obsidian's search and graph without ever raising
    # anything - so the health check is the place to notice it.
    if config.VAULT.exists():
        from .vault_audit import scan
        residue, other = scan(config.VAULT)
        state = "clean" if not residue else f"{len(residue)} file(s) to hide"
        extra = f"; {len(other)} non-markdown left alone" if other else ""
        print(f"{'  vault hygiene':<22}{str(not residue):<9}{state}{extra}"
              + ("  -> python -m code_intelligence.vault_audit --fix" if residue else ""))
    return 0


def main() -> int:
    names = [s for s, _ in STEPS]
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="report state, build nothing")
    ap.add_argument("--from", dest="start", choices=names, help="start at this step")
    ap.add_argument("--only", choices=names, help="run exactly one step")
    ap.add_argument("--list", action="store_true", help="list the steps in order")
    args = ap.parse_args()

    if args.list:
        for i, (n, d) in enumerate(STEPS, 1):
            print(f"  {i}. {n:<28} {d}")
        return 0
    if args.check:
        return check()

    if args.only:
        todo = [args.only]
    elif args.start:
        todo = names[names.index(args.start):]
    else:
        ap.error("choose --check, --list, --only STEP, or --from STEP "
                 "(the full chain re-slices every repository, so it is never the default)")
        return 2

    for name in todo:
        print(f"\n{'='*70}\n== {name}\n{'='*70}", flush=True)
        mod = importlib.import_module(f"{__package__}.{name}")
        started = time.time()
        try:
            mod.main()
        except Exception as exc:  # noqa: BLE001
            # Stop rather than continue: every later step consumes this one's
            # output, so proceeding would build on a known-bad layer.
            print(f"\n{name} FAILED after {time.time()-started:.1f}s: "
                  f"{type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        print(f"-- {name} ok ({time.time()-started:.1f}s)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
