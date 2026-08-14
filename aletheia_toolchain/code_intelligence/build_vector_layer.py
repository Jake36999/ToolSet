"""Vector layer over the tier-store node records.

SQLite stays canonical; this adds relevance. The two answer different questions —
"what is true about this node" versus "which nodes resemble what I'm describing"
— and conflating them is how a store starts returning confident nonsense.

**One collection per repository, deliberately.** A single collection filtered by a
`repo` field would work right up until a caller forgets the filter, and the
isolation audit showed name-only lookups conflate projects at a measurable rate
(1,626 non-generic labels appear in more than one repo). Per-repo collections make
a project-scoped query structurally incapable of returning another project's code.
Cross-repo search then has to name the repos it spans, which keeps attribution in
the query rather than hoping it survives the results.

**Embeddings rank topic, not importance.** Measured earlier on this data: asking a
nomic model to separate production control flow from test scaffolding produced a
score spread of 0.107 and put test fixtures top. So the vector index is paired
with the structured columns the store already holds — `observed`, `risk_level`,
`tier`, `flow_confidence` — and retrieval filters on facts before ranking by
similarity. Similarity alone would confidently return the wrong thing.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

from . import config

STORE = config.STORE_DIR
CHROMA_DIR = config.CHROMA_DIR
EMBED_URL = config.EMBED_URL
EMBED_MODEL = config.EMBED_MODEL
# Measured against this LM Studio instance: throughput was flat from batch 16 to
# 64 (~6.5/s) but rose ~2.4x at batch 192 and again with 3 concurrent requests.
# That shape says per-request overhead, not saturated compute, so both levers are
# pulled. Embedding is parallel; Chroma writes stay on the main thread, since a
# PersistentClient is not safe to share across threads or processes.
BATCH = config.EMBED_BATCH
WORKERS = config.EMBED_WORKERS


def embed(texts: list[str], timeout: int = 300) -> list[list[float]] | None:
    req = urllib.request.Request(
        EMBED_URL,
        data=json.dumps({"model": EMBED_MODEL, "input": texts}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read())
        return [r["embedding"] for r in sorted(payload["data"], key=lambda x: x.get("index", 0))]
    except Exception as exc:  # noqa: BLE001
        print(f"    embed failed: {exc}", flush=True)
        return None


def node_text(rec: dict) -> str:
    """The text a node is found by.

    Structure matters more than prose here: a reader searching for "where does
    session state get written" is describing calls and mutations, not adjectives.
    Identifiers are included verbatim because exact-name recall is the thing
    embeddings are worst at and users rely on most.
    """
    parts: list[str] = []
    kind = rec.get("kind")
    label = rec.get("label") or ""
    src = (rec.get("source") or {}).get("file") or ""

    if kind == "file":
        parts.append(f"FILE {label} at {src}")
        meta = rec.get("metadata") or {}
        if meta.get("is_entry_point"):
            parts.append("entry point")
        conns = rec.get("connections") or {}
        if conns.get("imports"):
            parts.append("imports: " + ", ".join(map(str, conns["imports"][:20])))
        if conns.get("calls_out"):
            # Bare symbol names only. Call entries are fully qualified, so a file
            # in a deeply-nested path repeated that path once per call and filled
            # the whole budget with one directory name instead of identifiers.
            names = sorted({str(c).rsplit("::", 1)[-1] for c in conns["calls_out"][:40]})
            parts.append("calls: " + ", ".join(names[:25]))
    else:
        meta = rec.get("metadata") or {}
        parts.append(f"{label} ({meta.get('type') or 'slice'}) in {src}")
        # Take only args/returns from the signature. Its `calls` list repeats
        # fully-qualified paths that are already emitted below, and at 300 chars
        # that repetition crowded out every actual identifier - the embedding
        # would have been dominated by directory names.
        sig = meta.get("signature")
        if isinstance(sig, dict):
            args = sig.get("args") or []
            if args:
                parts.append(f"args: {', '.join(map(str, args[:12]))}")
            ret = sig.get("returns")
            if ret and ret != "unknown":
                parts.append(f"returns: {ret}")
            side = sig.get("side_effects")
            if side and side != ["none"]:
                parts.append(f"side effects: {', '.join(map(str, side[:6]))}")
        conns = rec.get("connections") or {}
        if conns.get("calls"):
            names = [str(c).rsplit("::", 1)[-1] for c in conns["calls"][:15]]
            parts.append("calls: " + ", ".join(names))
        if conns.get("mutations"):
            parts.append("mutates: " + ", ".join(map(str, conns["mutations"][:15])))
        ex = rec.get("execution") or {}
        if ex.get("confidence"):
            parts.append(f"on execution path ({ex['confidence']} confidence)")
    return "\n".join(parts)[:4000]


def main() -> None:
    import chromadb

    CHROMA_DIR.mkdir(parents=True, exist_ok=True)
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))

    con = sqlite3.connect(STORE / "store.sqlite")
    con.row_factory = sqlite3.Row
    repos = [r["repo"] for r in con.execute("SELECT DISTINCT repo FROM nodes ORDER BY repo")]

    summary = {}
    for repo in repos:
        rows = con.execute("""SELECT node_id, tier, kind, json_path, source_file, label,
                              COALESCE(observed,0) observed, observed_fraction, risk_level,
                              COALESCE(observation_stale,0) observation_stale,
                              COALESCE(is_test,0) is_test, COALESCE(is_dupe,0) is_dupe,
                              COALESCE(in_worktree,0) in_worktree,
                              flow_confidence, is_entry_point, best_date
                              FROM nodes WHERE repo=?
                              -- Duplicates are never embedded. They are copies of
                              -- code already indexed at the repository root, every
                              -- query filters them out, and embedding them cost
                              -- 4,067 vectors and seven minutes of every rebuild
                              -- to produce results that could not be returned.
                              -- `canonical_of` on the SQLite row still points at
                              -- the original, so a suppressed copy stays traceable.
                                AND COALESCE(is_dupe, 0) = 0""", (repo,)).fetchall()
        coll = client.get_or_create_collection(
            name=f"tier_{repo}"[:60],
            metadata={"repo": repo, "hnsw:space": "cosine"},
        )
        existing = set()
        try:
            got = coll.get(include=[])
            existing = set(got.get("ids") or [])
        except Exception:
            pass

        todo = [r for r in rows if r["node_id"] not in existing]
        print(f"=== {repo}: {len(rows)} nodes, {len(todo)} to embed ===", flush=True)
        if not todo:
            summary[repo] = {"total": len(rows), "embedded": 0, "skipped": len(rows)}
            continue

        added = failed = 0
        started = time.time()
        pending: list[tuple[list[str], list[str], list[dict]]] = []

        def flush() -> None:
            """Embed the queued chunks concurrently, then write them in order.

            Results are zipped back to their own chunk rather than concatenated,
            so a chunk whose embed call fails is dropped alone instead of
            shifting every subsequent vector onto the wrong document.
            """
            nonlocal added, failed
            if not pending:
                return
            with cf.ThreadPoolExecutor(WORKERS) as ex:
                vecs = list(ex.map(lambda c: embed(c[0]), pending))
            for (docs_, ids_, metas_), v in zip(pending, vecs):
                if not v or len(v) != len(docs_):
                    failed += len(docs_)
                    continue
                coll.add(ids=ids_, documents=docs_, embeddings=v, metadatas=metas_)
                added += len(docs_)
            pending.clear()
            rate = added / max(1e-6, time.time() - started)
            print(f"    {added}/{len(todo)}  ({rate:.0f}/s)", flush=True)

        for i in range(0, len(todo), BATCH):
            chunk = todo[i:i + BATCH]
            docs, metas, ids = [], [], []
            for r in chunk:
                p = STORE / (r["json_path"] or "")
                if not p.exists():
                    continue
                try:
                    rec = json.loads(p.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    continue
                text = node_text(rec)
                if not text.strip():
                    continue
                docs.append(text)
                ids.append(r["node_id"])
                # Metadata carries the *facts* so retrieval can filter before
                # ranking. Chroma rejects None, so every value is coerced.
                metas.append({
                    "repo": repo,
                    "tier": int(r["tier"]),
                    "kind": str(r["kind"] or ""),
                    "source_file": str(r["source_file"] or ""),
                    "label": str(r["label"] or ""),
                    "observed": int(r["observed"] or 0),
                    "observed_fraction": float(r["observed_fraction"] or 0.0),
                    "risk_level": str(r["risk_level"] or ""),
                    # Every filterable fact is written here, not left to a later
                    # step. staleness/tag_nodes also sync into Chroma, but if
                    # either ran before this collection existed the field would be
                    # absent - and Chroma treats an absent key as non-matching, so
                    # the filter returns nothing rather than everything.
                    "observation_stale": int(r["observation_stale"] or 0),
                    "is_test": int(r["is_test"] or 0),
                    "is_dupe": int(r["is_dupe"] or 0),
                    "in_worktree": int(r["in_worktree"] or 0),
                    "flow_confidence": str(r["flow_confidence"] or ""),
                    "is_entry_point": int(r["is_entry_point"] or 0),
                    "best_date": str(r["best_date"] or ""),
                })
            if not docs:
                continue
            pending.append((docs, ids, metas))
            if len(pending) >= WORKERS:
                flush()
        flush()

        summary[repo] = {"total": len(rows), "embedded": added, "failed": failed,
                          "elapsed_s": round(time.time() - started, 1)}
        print(f"    -> embedded {added}, failed {failed}, "
              f"{summary[repo]['elapsed_s']}s", flush=True)

    con.close()
    (STORE / "vector_layer_summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8")
    print("\n" + json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
