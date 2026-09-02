"""Does a level-aware ladder retrieve better than one flat index?

The store holds 16,672 symbol vectors against 2,224 file vectors, so **every**
query competes against the symbol layer whether or not symbols are what it wants.
The proposal is to make abstraction level explicit and descend it: search files
first, then search symbols only within the files already chosen.

This measures that against the flat index before anything is rebuilt. The tier
column already distinguishes files from symbols, so the ladder can be simulated
with filters — if it does not win here, splitting the index into per-level
collections would only make a losing design faster.

**Two tasks, because the trade-off is the point.** The ladder should help when the
target is a file and the symbol layer is noise; it may well *hurt* when the target
is a symbol, since a wrong file at step one loses the symbol permanently. Reporting
only the flattering task would be the same error as reporting only the happy path.

    Task FILE    given the query, is the containing file found?
    Task SYMBOL  given the query, is the exact symbol found?

Queries are reused verbatim from `retrieval_benchmark.json` — written by a local
model from function bodies with identifiers forbidden, and never from the indexed
text. Reusing them makes this a paired comparison against a result already on
record, and costs no new generation.
"""
from __future__ import annotations

import argparse
import json
import math
import urllib.request
from pathlib import Path

from . import config

# How many files the ladder carries from step one into step two. Too few and a
# correct file falls off the shortlist; too many and the ladder stops being one.
DEFAULT_FANOUT = 5


def embed(text: str) -> list[float] | None:
    req = urllib.request.Request(
        config.EMBED_URL,
        data=json.dumps({"model": config.EMBED_MODEL, "input": [text]}).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read())["data"][0]["embedding"]
    except Exception:  # noqa: BLE001
        return None


def rank_of(ids: list[str], target: str) -> int:
    """1-based rank, or 0 for absent. 0 sorts as a miss everywhere below."""
    return ids.index(target) + 1 if target in ids else 0


def flat(coll, vec, k: int) -> tuple[list[str], list[str]]:
    """One index, everything in it — the current behaviour."""
    res = coll.query(query_embeddings=[vec], n_results=k,
                     include=["metadatas"])
    return res["ids"][0], [m["source_file"] for m in res["metadatas"][0]]


def ladder(coll, vec, k: int, fanout: int) -> tuple[list[str], list[str]]:
    """Files first, then symbols within the files already chosen."""
    top = coll.query(query_embeddings=[vec], n_results=fanout,
                     where={"tier": {"$eq": 1}}, include=["metadatas"])
    files = [m["source_file"] for m in top["metadatas"][0]]
    if not files:
        return [], []
    sym = coll.query(query_embeddings=[vec], n_results=k,
                     where={"$and": [{"tier": {"$eq": 2}},
                                     {"source_file": {"$in": files}}]},
                     include=["metadatas"])
    return sym["ids"][0], [m["source_file"] for m in sym["metadatas"][0]]


def stats(ranks: list[int]) -> dict:
    n = len(ranks)
    return {"recall@1": sum(1 for r in ranks if r == 1) / n,
            "recall@5": sum(1 for r in ranks if 1 <= r <= 5) / n,
            "recall@10": sum(1 for r in ranks if r >= 1) / n,
            "mrr": sum(1 / r for r in ranks if r) / n}


def mcnemar(a_only: int, b_only: int) -> float:
    """Two-sided exact test on the discordant pairs. Only disagreements inform."""
    n = a_only + b_only
    if n == 0:
        return 1.0
    k = max(a_only, b_only)
    tail = sum(math.comb(n, i) * 0.5 ** n for i in range(k, n + 1))
    return min(1.0, 2 * tail)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--benchmark", default=None,
                    help="queries to reuse (default: the saved retrieval benchmark)")
    ap.add_argument("-k", type=int, default=10)
    ap.add_argument("--fanout", type=int, default=DEFAULT_FANOUT)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    import chromadb

    src = Path(args.benchmark) if args.benchmark else config.WORK / "retrieval_benchmark.json"
    saved = json.loads(src.read_text(encoding="utf-8"))
    repo, queries = saved["repo"], saved["queries"]
    coll = chromadb.PersistentClient(path=str(config.CHROMA_DIR)).get_collection(
        config.collection_name(repo))

    rows = []
    for i, q in enumerate(queries, 1):
        vec = embed(q["query"])
        if not vec:
            continue
        f_ids, f_files = flat(coll, vec, args.k)
        l_ids, l_files = ladder(coll, vec, args.k, args.fanout)
        rows.append({
            "label": q["label"], "file": q["file"],
            "flat_symbol": rank_of(f_ids, q["node_id"]),
            "ladder_symbol": rank_of(l_ids, q["node_id"]),
            "flat_file": rank_of(f_files, q["file"]),
            "ladder_file": rank_of(l_files, q["file"]),
        })
        if i % 10 == 0:
            print(f"  {i}/{len(queries)}...", flush=True)

    if not rows:
        print("no queries could be embedded")
        return

    out: dict = {"repo": repo, "n": len(rows), "k": args.k, "fanout": args.fanout}
    print(f"\n{len(rows)} queries on {repo}, k={args.k}, ladder fan-out={args.fanout}")
    for task in ("symbol", "file"):
        f = stats([r[f"flat_{task}"] for r in rows])
        l = stats([r[f"ladder_{task}"] for r in rows])
        fo = sum(1 for r in rows if r[f"flat_{task}"] and not r[f"ladder_{task}"])
        lo = sum(1 for r in rows if r[f"ladder_{task}"] and not r[f"flat_{task}"])
        p = mcnemar(fo, lo)
        out[task] = {"flat": f, "ladder": l, "flat_only": fo, "ladder_only": lo,
                     "mcnemar_p": p}
        print(f"\n  TASK: find the {task}")
        print(f"    {'metric':<12}{'flat':>9}{'ladder':>9}")
        for m in ("recall@1", "recall@5", "recall@10", "mrr"):
            print(f"    {m:<12}{f[m]:>8.1%}{l[m]:>9.1%}")
        print(f"    found by flat only {fo}, by ladder only {lo}, "
              f"McNemar p={p:.4f}"
              + ("  (significant)" if p < 0.05 else "  (not significant)"))

    dest = Path(args.out) if args.out else config.WORK / "abstraction_benchmark.json"
    out["rows"] = rows
    dest.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"\nwrote {dest}")


if __name__ == "__main__":
    main()
