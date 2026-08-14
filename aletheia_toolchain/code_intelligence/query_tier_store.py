"""Hybrid retrieval over the tier store: filter on facts, then rank by similarity.

The ordering is the whole point. Measured on this data, a nomic model asked to
separate production control flow from test scaffolding produced a score spread of
0.107 and ranked test fixtures top — embeddings resolve *topic*, and topic is not
importance, correctness, or reachability. So every fact the store already holds
(`observed`, `risk_level`, `tier`, `flow_confidence`, `is_entry_point`) is applied
as a hard filter before anything is ranked. Similarity only orders what survives.

Results carry their provenance: the SQLite row, the node JSON, and a
`file:///...#L<start>-L<end>` link to the source. A result you cannot open is a
claim, not evidence.

    python query_tier_store.py "where does session state get written" --repo mark_xlviii
    python query_tier_store.py "auth token validation" --repo agent_backend --observed
    python query_tier_store.py "retry logic" --repo toolset --tier 2 --risk HIGH
    python query_tier_store.py "entry point" --repos agent_backend,remember_me
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import urllib.request
from pathlib import Path

from . import config

STORE = config.STORE_DIR
CHROMA_DIR = config.CHROMA_DIR
EMBED_URL = config.EMBED_URL
EMBED_MODEL = config.EMBED_MODEL


def embed_one(text: str) -> list[float]:
    req = urllib.request.Request(
        EMBED_URL,
        data=json.dumps({"model": EMBED_MODEL, "input": [text]}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read())["data"][0]["embedding"]


def build_where(args) -> dict | None:
    """Facts, as hard constraints.

    Chroma needs an explicit $and once there is more than one clause; a bare dict
    of two keys is silently wrong in some versions, so the shape is built here
    rather than assembled inline at the call site.
    """
    clauses = []
    if args.tier:
        clauses.append({"tier": {"$eq": int(args.tier)}})
    if args.observed:
        clauses.append({"observed": {"$eq": 1}})
    if args.unobserved:
        clauses.append({"observed": {"$eq": 0}})
    if args.fresh:
        # Observed AND the file has not changed since the trace. "Fresh" is a
        # stricter claim than "observed" and deserves its own flag rather than
        # being conflated with it.
        clauses.append({"observed": {"$eq": 1}})
        clauses.append({"observation_stale": {"$eq": 0}})
    if args.risk:
        clauses.append({"risk_level": {"$eq": args.risk}})
    if args.confidence:
        clauses.append({"flow_confidence": {"$eq": args.confidence}})
    if args.entry_points:
        clauses.append({"is_entry_point": {"$eq": 1}})
    if args.kind:
        clauses.append({"kind": {"$eq": args.kind}})
    if args.no_tests:
        clauses.append({"is_test": {"$eq": 0}})
    if args.tests_only:
        clauses.append({"is_test": {"$eq": 1}})
    # Duplicates are suppressed by default, and the suppression is announced
    # rather than silent. Returning the same function three times from three
    # worktree checkouts is not three answers, and it was observed filling an
    # entire top-3. Only nodes with a known root-level original are hidden;
    # worktree code that exists nowhere else stays visible.
    if not args.include_duplicates:
        clauses.append({"is_dupe": {"$eq": 0}})
    if not clauses:
        return None
    return clauses[0] if len(clauses) == 1 else {"$and": clauses}


def enrich(node_ids: list[str]) -> dict[str, dict]:
    """Pull the canonical row. Chroma metadata is a copy; SQLite is the source."""
    if not node_ids:
        return {}
    con = sqlite3.connect(STORE / "store.sqlite")
    con.row_factory = sqlite3.Row
    marks = ",".join("?" * len(node_ids))
    rows = con.execute(
        f"""SELECT node_id, repo, tier, kind, label, source_file, start_line, end_line,
                   json_path, source_link, risk_level, flow_confidence,
                   COALESCE(observed,0) observed, observed_fraction, evidence, best_date,
                   COALESCE(observation_stale,0) observation_stale
            FROM nodes WHERE node_id IN ({marks})""", node_ids).fetchall()
    con.close()
    return {r["node_id"]: dict(r) for r in rows}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("query")
    ap.add_argument("--repo", help="single repo to search")
    ap.add_argument("--repos", help="comma-separated; searched separately, results merged")
    ap.add_argument("-k", type=int, default=8)
    ap.add_argument("--tier", type=int, choices=[1, 2])
    ap.add_argument("--kind")
    ap.add_argument("--observed", action="store_true", help="only code proven to have run")
    ap.add_argument("--fresh", action="store_true",
                    help="observed AND unchanged since the trace (evidence still holds)")
    ap.add_argument("--unobserved", action="store_true", help="only code never seen to run")
    ap.add_argument("--risk", help="e.g. HIGH")
    ap.add_argument("--confidence", help="static flow confidence: HIGH/MEDIUM/LOW")
    ap.add_argument("--entry-points", action="store_true")
    # Tests are 37% of the store and are named after what they test, so they rank
    # alongside the implementation under pure topic similarity. Both directions
    # are useful: excluding them to find the code, or restricting to them to find
    # what already covers it.
    ap.add_argument("--no-tests", action="store_true", help="exclude test-suite nodes")
    ap.add_argument("--tests-only", action="store_true", help="only test-suite nodes")
    ap.add_argument("--include-duplicates", action="store_true",
                    help="include worktree copies of code indexed at the repo root "
                         "(4,067 nodes in agent_backend; suppressed by default)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    import chromadb
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    available = {c.name for c in client.list_collections()}

    if args.repos:
        repos = [r.strip() for r in args.repos.split(",") if r.strip()]
    elif args.repo:
        repos = [args.repo]
    else:
        # No repo named -> search everything, but say so. Silent cross-repo
        # search is how attribution gets lost; the per-repo collections make
        # the span explicit rather than incidental.
        repos = sorted(n[len("tier_"):] for n in available)
        print(f"[no --repo given; searching all {len(repos)}: {', '.join(repos)}]",
              file=sys.stderr)

    where = build_where(args)
    vec = embed_one(args.query)

    hits = []
    for repo in repos:
        name = f"tier_{repo}"
        if name not in available:
            print(f"[skip {repo}: no collection]", file=sys.stderr)
            continue
        coll = client.get_collection(name)
        try:
            res = coll.query(query_embeddings=[vec], n_results=args.k, where=where,
                             include=["distances", "documents"])
        except Exception as exc:  # noqa: BLE001
            print(f"[skip {repo}: {exc}]", file=sys.stderr)
            continue
        for nid, dist, doc in zip(res["ids"][0], res["distances"][0], res["documents"][0]):
            hits.append({"node_id": nid, "repo": repo, "distance": dist, "text": doc})

    hits.sort(key=lambda h: h["distance"])
    hits = hits[:args.k]
    meta = enrich([h["node_id"] for h in hits])
    for h in hits:
        h["node"] = meta.get(h["node_id"], {})

    if args.json:
        print(json.dumps(hits, indent=2, default=str))
        return

    if not hits:
        print("no matches under those filters")
        return
    for i, h in enumerate(hits, 1):
        n = h["node"]
        sim = 1 - h["distance"]
        # Observation is stated as its own line because it is the one field that
        # is a measurement rather than a reconstruction, and the two must not
        # read as equivalent.
        obs = (f"OBSERVED ({int(round(100 * (n.get('observed_fraction') or 0)))}% of lines)"
               if n.get("observed") else "not observed in any traced run")
        if n.get("observation_stale"):
            # Stale is not the same claim as unobserved: the evidence expired,
            # which calls for a re-trace, not for writing a test.
            obs += " [STALE - file changed since the trace]"
        flow = n.get("flow_confidence")
        static = f"static flow: {flow}" if flow else "no static flow position"
        print(f"\n{i}. [{h['repo']}] {n.get('label') or h['node_id']}   (sim {sim:.3f})")
        print(f"   {n.get('source_file')}:{n.get('start_line')}-{n.get('end_line')}")
        print(f"   {obs} | {static}"
              + (f" | risk {n['risk_level']}" if n.get("risk_level") else ""))
        if n.get("source_link"):
            print(f"   {n['source_link']}")


if __name__ == "__main__":
    main()
