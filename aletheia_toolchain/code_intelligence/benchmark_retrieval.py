"""Measure whether the vector layer earns its place, against a grep baseline.

The layer was verified for mechanics — counts reconcile, isolation holds, filters
work — but never for the only thing that matters: does semantic retrieval find
code that keyword search cannot? This answers that with numbers instead of
assertion, and is built so it cannot flatter the result:

**Queries come from the source, not the index.** The embedded text is
`label / args / returns / calls / mutations`. Querying with any of that would test
whether the index can find itself. Instead a local model reads the *function body*
and writes what the code is for, under instruction to avoid the identifiers. That
is also the realistic case: you know what you want, not what it is called.

**The baseline is what a person would actually do.** Search the query's content
words across the repository's text and rank files by how many distinct terms hit.
Not a strawman — for a query whose wording happens to appear in the code, keyword
search wins, and it should. The control raises rather than scoring zero if it
indexes nothing, because a silently empty baseline would hand the vector layer a
perfect win against no opponent.

**Nodes with docstrings are excluded.** A docstring is verbatim in the file, so
any query derived from it is trivially greppable and would hand the baseline a
win it would not get in practice. The remaining population — undocumented code —
is also the population where finding things is actually hard.

Reported: recall@1/5/10 and MRR for each method, plus the disagreement breakdown,
which is the interesting part. A tie tells you nothing; the cases where exactly
one method succeeds tell you what each is for.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sqlite3
import urllib.request
from pathlib import Path

from . import config

CHAT_URL = config.EMBED_URL.replace("/embeddings", "/chat/completions")
STOP = {
    "the", "a", "an", "and", "or", "of", "to", "for", "in", "on", "with", "that",
    "this", "it", "its", "is", "are", "be", "by", "from", "as", "at", "into",
    "when", "if", "then", "how", "what", "which", "where", "does", "do", "was",
    "returns", "return", "given", "using", "use", "used", "we", "you", "code",
}


def ask(model: str, prompt: str, timeout: int = 180) -> str | None:
    """One short query from the model.

    `/no_think` and a generous token budget are both required, not belt-and-braces.
    qwen3 reasons inside a <think> block that is stripped before use; at a 120-token
    budget the block consumed the entire allowance, every call returned an empty
    answer, and the harness silently skipped candidate after candidate for ten
    minutes without producing a single query.
    """
    body = {"model": model, "temperature": 0.2, "max_tokens": 400,
            "messages": [{"role": "user", "content": "/no_think\n" + prompt}]}
    req = urllib.request.Request(
        CHAT_URL, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            txt = json.loads(resp.read())["choices"][0]["message"]["content"]
    except Exception:  # noqa: BLE001
        return None
    # qwen3 emits chain-of-thought in <think> blocks; keep only the answer.
    txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.S).strip()
    return txt.strip().strip('"').split("\n")[0][:200] or None


def embed_one(text: str) -> list[float] | None:
    req = urllib.request.Request(
        config.EMBED_URL,
        data=json.dumps({"model": config.EMBED_MODEL, "input": [text]}).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read())["data"][0]["embedding"]
    except Exception:  # noqa: BLE001
        return None


def remap_ids(con, repo: str, queries: list[dict]) -> tuple[list[dict], int]:
    """Re-point saved queries at the node ids the current store uses.

    A saved benchmark is only worth having if it survives a rebuild, and node ids
    are not stable across one: qualifying slice ids with the owning class changed
    every method's id. Without this, re-running a saved benchmark scores every
    method as a miss and reports a collapse in recall that is really a rename.

    The body hash inside an id *is* stable - it is a hash of the AST - so the old
    id's trailing hash identifies the same code under its new name. Falling back
    to (file, label) covers ids that predate the hash suffix.

    Returns the remapped queries and the number that could not be found at all,
    which is a real result: a query whose target no longer exists should be
    dropped from the comparison rather than silently scored zero.
    """
    rows = con.execute(
        "SELECT node_id, source_file, label FROM nodes WHERE repo=? AND tier=2",
        (repo,)).fetchall()
    by_hash: dict[str, str] = {}
    by_place: dict[tuple[str, str], list[str]] = {}
    for nid, src, label in rows:
        tail = str(nid).rsplit("_", 1)[-1]
        if len(tail) == 10 and all(c in "0123456789abcdef" for c in tail):
            by_hash.setdefault(tail, nid)
        by_place.setdefault((str(src), str(label)), []).append(nid)

    out, lost = [], 0
    for q in queries:
        old = str(q.get("node_id") or "")
        tail = old.rsplit("_", 1)[-1]
        found = by_hash.get(tail)
        if not found:
            cands = by_place.get((str(q.get("file")), str(q.get("label")))) or []
            found = cands[0] if len(cands) == 1 else None
        if not found:
            lost += 1
            continue
        out.append({**q, "node_id": found})
    return out, lost


def read_body(root: Path, rel: str, start: int, end: int) -> str | None:
    p = root / rel
    try:
        lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return None
    body = "\n".join(lines[start - 1:end])
    return body if 3 <= len(body.splitlines()) <= 80 else None


def has_docstring(body: str) -> bool:
    return bool(re.search(r'^\s*(?:"""|\'\'\')', body, re.M))


def strip_docstring(body: str) -> str:
    """Remove the docstring, leaving the code.

    Needed only for `--documented`, and it is what keeps that mode honest. The
    index now contains symbol docstrings; if the model writing the query could
    also see the docstring it would paraphrase it, and the benchmark would be
    measuring whether a sentence retrieves its own paraphrase. Showing the model
    the body alone keeps the query independent of the indexed text, which is the
    same protocol the identifier ban already enforces.
    """
    lines, out, fence, seen = body.splitlines(), [], None, False
    for line in lines:
        if fence is None and not seen:
            m = re.match(r'^\s*(?:[rbuRBU]{0,2})("""|\'\'\')', line)
            if m:
                fence, seen = m.group(1), True
                rest = line[m.end():]
                if fence in rest:          # opened and closed on one line
                    fence = None
                continue
        if fence is not None:
            if fence in line:
                fence = None
            continue
        out.append(line)
    return "\n".join(out)


CODE_EXTS = {".py", ".js", ".ts", ".tsx", ".jsx", ".rs", ".go", ".java", ".rb",
             ".ps1", ".sh", ".c", ".h", ".cpp", ".cs", ".sql", ".toml", ".yaml", ".yml"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist",
             "build", ".mypy_cache", ".pytest_cache", "site-packages"}


class KeywordIndex:
    """The baseline a person actually has: search the text of the repository.

    Built in Python rather than shelling to ripgrep, which is not installed on
    this machine. That absence matters more than it sounds: the first version
    shelled out, `rg` was missing, every baseline query silently returned an
    empty list, and the vector layer would have scored a flawless win against
    nothing. A benchmark that cannot run its own control must say so, so an
    empty index raises instead of returning zeros.

    Content is read once and reused across queries, so this is a fixed cost
    rather than a per-query one.
    """

    def __init__(self, root: Path):
        self.files: dict[str, str] = {}
        for p in root.rglob("*"):
            if not p.is_file() or p.suffix.lower() not in CODE_EXTS:
                continue
            if any(part in SKIP_DIRS for part in p.parts):
                continue
            try:
                if p.stat().st_size > 2_000_000:
                    continue
                self.files[p.resolve().as_posix()] = p.read_text(
                    encoding="utf-8", errors="ignore").lower()
            except OSError:
                continue
        if not self.files:
            raise RuntimeError(
                f"keyword baseline indexed 0 files under {root} - the control is "
                f"broken, and any comparison against it would be meaningless")

    def rank(self, query: str, limit: int = 10) -> list[str]:
        """Rank files by how many *distinct* query terms they contain.

        Distinct terms rather than total hits: a file repeating one common word
        a hundred times is not a better match than one containing four of the
        six terms once each.
        """
        terms = [w for w in re.findall(r"[a-zA-Z]{4,}", query.lower())
                 if w not in STOP][:6]
        if not terms:
            return []
        score: dict[str, int] = {}
        for path, text in self.files.items():
            hits = sum(1 for t in terms if t in text)
            if hits:
                score[path] = hits
        return sorted(score, key=lambda f: (-score[f], f))[:limit]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=60, help="queries to generate")
    ap.add_argument("--repo", default="mark_xlviii")
    ap.add_argument("--model", default="qwen/qwen3-8b")
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--documented", action="store_true",
                    help="select symbols that HAVE a docstring, and hide that "
                         "docstring from the query writer. The complementary "
                         "population to the default, and the only one that can "
                         "measure what indexing docstrings is worth")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    import chromadb

    r = config.repo(args.repo)
    con = sqlite3.connect(config.STORE_DB)
    con.row_factory = sqlite3.Row
    rows = con.execute("""SELECT node_id, label, source_file, start_line, end_line
                          FROM nodes WHERE repo=? AND tier=2 AND is_dupe=0 AND is_test=0
                            AND start_line IS NOT NULL AND end_line IS NOT NULL""",
                       (args.repo,)).fetchall()
    random.Random(args.seed).shuffle(rows)

    client = chromadb.PersistentClient(path=str(config.CHROMA_DIR))
    coll = client.get_collection(config.collection_name(args.repo))

    print(f"indexing {args.repo} for the keyword baseline...", flush=True)
    kw = KeywordIndex(r.root)
    print(f"  baseline indexed {len(kw.files):,} files", flush=True)

    results, skipped = [], {"no_body": 0, "docstring": 0, "no_query": 0, "no_embed": 0}
    attempts, max_attempts = 0, args.n * 8
    for row in rows:
        if len(results) >= args.n:
            break
        attempts += 1
        if attempts > max_attempts:
            print(f"  giving up after {attempts} candidates for {len(results)} "
                  f"queries - skip reasons: {skipped}", flush=True)
            break
        body = read_body(r.root, row["source_file"], row["start_line"], row["end_line"])
        if not body:
            skipped["no_body"] += 1
            continue
        documented = has_docstring(body)
        if args.documented:
            # The complementary population. The default benchmark excludes
            # documented symbols, which made it structurally unable to measure
            # what indexing docstrings is worth - the targets had none.
            if not documented:
                skipped["docstring"] += 1
                continue
            body = strip_docstring(body)
            if len(body.strip().splitlines()) < 3:
                skipped["no_body"] += 1
                continue
        elif documented:
            skipped["docstring"] += 1
            continue

        prompt = (
            "Below is a function from a codebase. In ONE sentence, describe what a "
            "developer would be looking for if they wanted this function - describe "
            "its PURPOSE in plain English.\n"
            "Rules: do NOT use the function's name or any identifier from the code. "
            "Do not mention variable names. Write it as a search query, not a "
            "summary. No preamble.\n\n"
            f"```\n{body}\n```")
        query = ask(args.model, prompt)
        if not query or len(query) < 15:
            skipped["no_query"] += 1
            continue

        # Guard against the model leaking the identifier anyway, which would make
        # the query trivially greppable and quietly invalidate the comparison.
        label = (row["label"] or "").lower().strip("_")
        if label and len(label) > 3 and label in query.lower().replace(" ", "_"):
            skipped["no_query"] += 1
            continue

        vec = embed_one(query)
        if not vec:
            skipped["no_embed"] += 1
            continue

        res = coll.query(query_embeddings=[vec], n_results=10,
                         where={"is_dupe": {"$eq": 0}}, include=[])
        vec_ids = res["ids"][0]
        v_rank = vec_ids.index(row["node_id"]) + 1 if row["node_id"] in vec_ids else 0

        target_file = (r.root / row["source_file"]).resolve().as_posix()
        g_files = kw.rank(query)
        g_rank = g_files.index(target_file) + 1 if target_file in g_files else 0

        results.append({"node_id": row["node_id"], "label": row["label"],
                        "file": row["source_file"], "query": query,
                        "vector_rank": v_rank, "grep_rank": g_rank})
        print(f"  [{len(results)}/{args.n}] vec_rank={v_rank or '-'} "
              f"kw_rank={g_rank or '-'}  {row['label'][:34]}", flush=True)

    con.close()
    if not results:
        print("no usable queries generated")
        return

    def stats(key: str) -> dict:
        rk = [x[key] for x in results]
        n = len(rk)
        return {
            "recall@1": sum(1 for r_ in rk if r_ == 1) / n,
            "recall@5": sum(1 for r_ in rk if 1 <= r_ <= 5) / n,
            "recall@10": sum(1 for r_ in rk if r_ >= 1) / n,
            "mrr": sum(1 / r_ for r_ in rk if r_) / n,
        }

    v, g = stats("vector_rank"), stats("grep_rank")
    print(f"\n{len(results)} queries over {args.repo} "
          f"(skipped: {skipped})")
    print(f"\n{'metric':<12}{'vector':>10}{'grep':>10}")
    for k in ("recall@1", "recall@5", "recall@10", "mrr"):
        print(f"{k:<12}{v[k]:>9.1%}{g[k]:>10.1%}")

    both = sum(1 for x in results if x["vector_rank"] and x["grep_rank"])
    only_v = sum(1 for x in results if x["vector_rank"] and not x["grep_rank"])
    only_g = sum(1 for x in results if not x["vector_rank"] and x["grep_rank"])
    neither = sum(1 for x in results if not x["vector_rank"] and not x["grep_rank"])
    print(f"\nfound by both      {both:>4}"
          f"\nvector only        {only_v:>4}"
          f"\ngrep only          {only_g:>4}"
          f"\nneither            {neither:>4}")

    out = Path(args.out) if args.out else config.WORK / "retrieval_benchmark.json"
    out.write_text(json.dumps(
        {"repo": args.repo, "model": args.model, "n": len(results),
         "skipped": skipped, "vector": v, "grep": g,
         "disagreement": {"both": both, "vector_only": only_v,
                          "grep_only": only_g, "neither": neither},
         "queries": results}, indent=2), encoding="utf-8")
    print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
