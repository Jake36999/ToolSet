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

from . import config, levels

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
    # Opt-in only, and never a default. Restricting retrieval to a level is a
    # gate, and gating was measured: file-then-symbol descent found 30% of what
    # flat search found and nothing flat search missed. Offered because a caller
    # who *wants* only modules is not making that mistake - they already know
    # what they are looking for, which is exactly the case the gate does not hurt.
    if args.level:
        want = [k for k, v in levels.NAMES.items() if v in args.level]
        clauses.append({"abstraction_level": {"$in": want}} if len(want) > 1
                       else {"abstraction_level": {"$eq": want[0]}})
    if args.no_tests:
        clauses.append({"is_test": {"$eq": 0}})
    if args.tests_only:
        clauses.append({"is_test": {"$eq": 1}})
    # Kept as a guard rather than a filter: nothing with is_dupe=1 is embedded
    # any more, but an index built before that change still holds them, and a
    # stale index should not start returning the same function three times.
    clauses.append({"is_dupe": {"$eq": 0}})
    if not clauses:
        return None
    return clauses[0] if len(clauses) == 1 else {"$and": clauses}


def describe_observation(n: dict) -> str:
    """What the runtime evidence actually says, with its denominator named.

    Three states, not two. The missing one caused the defect this replaced: a file
    node carries `observed=1` from having a slice that ran, but its fraction was
    never computed, and `or 0` turned "not recorded" into the assertion
    `OBSERVED (0% of lines)` - simultaneously claiming the file ran and that none
    of it did. An absent measurement must read as absent.

    The denominator differs by tier and is therefore stated rather than implied.
    A file's fraction is coverage's own statement coverage; a slice's is executed
    lines over its whole line span, blank and comment lines included. Printing
    both as "% of lines" invited a comparison that is not valid.
    """
    if not n.get("observed"):
        return "not observed in any traced run"
    frac = n.get("observed_fraction")
    if frac is None:
        return "OBSERVED (part of it ran; coverage not recorded for this node)"
    unit = "of its statements" if n.get("tier") == 1 else "of its lines"
    return f"OBSERVED ({int(round(100 * frac))}% {unit})"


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
                   COALESCE(observation_stale,0) observation_stale,
                   abstraction_level, qualname, subsystem, descent_cost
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
    # No --include-duplicates flag: duplicates are not embedded at all, so it
    # could only ever be a no-op that looked like a working option. Their SQLite
    # rows remain, with canonical_of pointing at the original.
    ap.add_argument("--level", action="append",
                    choices=[v for k, v in sorted(levels.NAMES.items()) if k >= 2],
                    help="restrict to an abstraction level; repeatable. "
                         "Off by default - levels are labels, not a filter")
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
        obs = describe_observation(n)
        if n.get("observation_stale"):
            # Stale is not the same claim as unobserved: the evidence expired,
            # which calls for a re-trace, not for writing a test.
            obs += " [STALE - file changed since the trace]"
        flow = n.get("flow_confidence")
        static = f"static flow: {flow}" if flow else "no static flow position"
        # What this result *is*, stated before what is true about it. A reader
        # could not previously tell a 900-line module from a four-line helper
        # without opening one of them, and the cost of opening is the thing being
        # optimised. The level is stated, never used to filter by default:
        # descending levels was measured against flat search and lost, p < 0.0001.
        alevel = n.get("abstraction_level") or 0
        cost, unit = n.get("descent_cost") or 0, levels.UNITS.get(alevel, "")
        band = levels.name(alevel).upper() + (f", {cost} {unit}" if cost and unit else "")
        print(f"\n{i}. [{h['repo']}] {n.get('qualname') or n.get('label') or h['node_id']}"
              f"   (sim {sim:.3f})")
        print(f"   {band}" + (f"  |  {n['subsystem']}" if n.get("subsystem") else ""))
        # A file node has no line range, and printing `:None-None` for one reads
        # as missing data rather than as the whole file being the answer.
        span = (f":{n['start_line']}-{n['end_line']}"
                if n.get("start_line") and n.get("end_line") else "")
        print(f"   {n.get('source_file')}{span}")
        print(f"   {obs} | {static}"
              + (f" | risk {n['risk_level']}" if n.get("risk_level") else ""))
        if n.get("source_link"):
            print(f"   {n['source_link']}")


if __name__ == "__main__":
    main()
