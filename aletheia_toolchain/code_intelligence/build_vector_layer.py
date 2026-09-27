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

from . import config, describe, levels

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


def node_text(rec: dict, purpose: dict | None = None) -> str:
    """The text a node is found by.

    Structure and prose both, in that order of specificity. Identifiers are
    included verbatim because exact-name recall is the thing embeddings are worst
    at and users rely on most — but structure alone was measurably not enough.

    A file vector used to read `FILE config.py at core/config.py` followed by an
    import list and a call list, with no statement of what the file was *for*.
    Routing a query to the right file on that basis worked 30% of the time; with
    the purpose text added it works 42%. The purpose was being extracted already
    and written only into the notes — the index never saw it.

    Symbols had the same hole and worse: a third of them carry a docstring, which
    is the author saying outright what the thing does, and none of it was indexed
    because the slicer discarded docstrings before the store was ever built.

    `purpose` is the `describe()` result for the containing file, passed in rather
    than computed here so one `DocIndex` serves a whole repository.
    """
    parts: list[str] = []
    kind = rec.get("kind")
    label = rec.get("label") or ""
    src = (rec.get("source") or {}).get("file") or ""

    if kind == "file":
        parts.append(f"FILE {label} at {src}")
        meta = rec.get("metadata") or {}
        # Purpose first: it is the only part of this vector written by a person,
        # and it is what a question about behaviour actually matches against.
        doc = (meta.get("module_docstring") or "").strip()
        stated = ((purpose or {}).get("purpose")
                  or (purpose or {}).get("text") or "").strip()
        for text in (doc, stated):
            if text and text not in parts:
                parts.append(text)
        for sym_name, sym_doc in ((purpose or {}).get("symbols") or [])[:8]:
            parts.append(f"{sym_name}: {sym_doc}")
        if meta.get("exports"):
            parts.append("exports: " + ", ".join(map(str, meta["exports"][:20])))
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
        qual = meta.get("qualname") or label
        parts.append(f"{qual} ({meta.get('type') or 'slice'}) in {src}")
        if meta.get("docstring"):
            parts.append(str(meta["docstring"]).strip())
        # A decorator or a base class states a role nothing in the body does:
        # `pytest.fixture` is scaffolding, `app.route` is an HTTP entry point.
        if meta.get("decorators"):
            parts.append("decorated with: " + ", ".join(map(str, meta["decorators"][:6])))
        if meta.get("bases"):
            parts.append("extends: " + ", ".join(map(str, meta["bases"][:6])))
        if meta.get("raises"):
            parts.append("raises: " + ", ".join(map(str, meta["raises"][:6])))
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

        # Vectors whose node no longer exists. `build_tier_store` clears a repo's
        # rows before rebuilding and prunes its orphaned JSON, but nothing did the
        # same here: a renamed or deleted symbol left its vector behind, still
        # searchable, pointing at a SQLite row that no longer resolves. Same
        # defect as the 7,132 phantom rows, one layer further out.
        live = {r["node_id"] for r in rows}
        orphans = sorted(existing - live)
        if orphans:
            for i in range(0, len(orphans), 2000):
                coll.delete(ids=orphans[i:i + 2000])
            print(f"    pruned {len(orphans):,} vectors whose node no longer exists",
                  flush=True)
            existing -= set(orphans)

        todo = [r for r in rows if r["node_id"] not in existing]
        print(f"=== {repo}: {len(rows)} nodes, {len(todo)} to embed ===", flush=True)
        if not todo:
            summary[repo] = {"total": len(rows), "embedded": 0, "skipped": len(rows)}
            continue

        # One index per repository, not one scan per file. Built only over the
        # files actually being embedded, and only when the checkout is present -
        # a repository indexed from a bundle whose source has moved still embeds,
        # it just embeds without the documented purposes.
        doc_index = None
        try:
            r_cfg = config.repo(repo)
            if r_cfg.root.exists():
                doc_index = describe.DocIndex(
                    r_cfg.root,
                    sorted({str(r["source_file"]) for r in rows if r["source_file"]}),
                    repo=repo)
        except Exception as exc:  # noqa: BLE001
            print(f"    no documentation index ({exc}); embedding structure only",
                  flush=True)
        purpose_cache: dict[str, dict] = {}

        def purpose_for(source_file: str) -> dict | None:
            """Describe the containing file once, however many nodes cite it."""
            if doc_index is None or not source_file:
                return None
            if source_file not in purpose_cache:
                try:
                    purpose_cache[source_file] = describe.describe(
                        r_cfg.root, source_file, repo, index=doc_index)
                except Exception:  # noqa: BLE001
                    purpose_cache[source_file] = {}
            return purpose_cache[source_file]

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
                text = node_text(
                    rec, purpose_for(str(r["source_file"] or ""))
                    if int(r["tier"]) == 1 else None)
                if not text.strip():
                    continue
                docs.append(text)
                ids.append(r["node_id"])
                # Metadata carries the *facts* so retrieval can filter before
                # ranking. Chroma rejects None, so every value is coerced.
                lvl = levels.label(rec, repo)
                metas.append({
                    "repo": repo,
                    "tier": int(r["tier"]),
                    # The level a result can *state* about itself. Never used as a
                    # filter by default: descending levels was measured against
                    # flat search and lost at p < 0.0001. Carried so a result can
                    # say what it is and what opening it would cost.
                    "abstraction_level": int(lvl["abstraction_level"]),
                    "level_name": str(lvl["level_name"]),
                    "subsystem": str(lvl["subsystem"]),
                    "descent_cost": int(lvl["descent_cost"]),
                    "address": str(lvl["address"]),
                    "kind": str(r["kind"] or ""),
                    "source_file": str(r["source_file"] or ""),
                    "label": str(r["label"] or ""),
                    "observed": int(r["observed"] or 0),
                    # -1.0, not 0.0, for an unmeasured node. Chroma rejects None,
                    # and coercing it to zero makes "no measurement" indistinguishable
                    # from "measured, nothing ran" - the confusion that had every
                    # observed file reporting 0% coverage. `staleness.sync_to_chroma`
                    # uses the same sentinel.
                    "observed_fraction": (-1.0 if r["observed_fraction"] is None
                                          else float(r["observed_fraction"])),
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
