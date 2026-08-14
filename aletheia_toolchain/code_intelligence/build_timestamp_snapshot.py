"""Timestamp snapshot: a deterministic chronology layer for a repository.

Chronology is the part of documentation enrichment most likely to be gotten
wrong, and getting it wrong is worse than omitting it — a reader misled about
which document is current will trust stale guidance. Rather than ask a model to
infer ordering from phase letters and filenames, this records what the
filesystem and git already know for certain.

Three independent time signals per file, because each lies in a different way:

  fs_mtime          - cheap and always available, but a checkout or copy resets it
  git_first/last    - authoritative for authored history, absent for untracked files
  in_text_timestamp - dates written inside the document itself; these survive
                      copying and are what the author actually meant, but they
                      are only as good as the author's discipline

Having all three lets a reader see when they disagree, which is exactly when a
chronological claim deserves suspicion. The database also stores doc->code
references so a document can be checked against the modification date of the code
it describes: a runbook older than the code it documents is a staleness signal
that no amount of prose analysis would surface.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from . import config

REPOS = {
    "network_management": Path(r"F:\network_management"),
    "quantule_mapper": Path(r"F:\quantule_mapper"),
    "mark_xlviii": Path(r"F:\Mark-XLVIII-main\Mark-XLVIII-main"),
    "knowledge_compiler_engine": Path(r"F:\knowledge_compiler_engine (DAG Engine)"),
}
GRAPHS = {
    "network_management": Path(r"F:\network_management\graphify-out\graph.json"),
    "quantule_mapper": Path(r"F:\quantule_mapper\graphify-out\graph.json"),
    "mark_xlviii": Path(r"F:\Mark-XLVIII-main\Mark-XLVIII-main\graphify-out\graph.json"),
    "knowledge_compiler_engine": Path(r"F:\knowledge_compiler_engine (DAG Engine)\graphify-out\graph.json"),
}
OUT_DB = config.TIMESTAMP_DB

DOC_EXTS = (".md", ".txt", ".rst", ".adoc")

# Dates as authors actually write them. Ordered most-specific first so a full
# ISO timestamp is preferred over a bare date on the same line.
DATE_PATTERNS = [
    re.compile(r"\b(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?)"),
    re.compile(r"\b(\d{4}-\d{2}-\d{2})\b"),
    re.compile(r"\b(\d{8})_(\d{6})\b"),          # 20260716_113033 style
    re.compile(r"\b(\d{4}/\d{2}/\d{2})\b"),
    re.compile(r"\b(\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{4})\b", re.I),
]


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def tracked_files(repo: Path) -> list[str]:
    out = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"],
                          cwd=str(repo), capture_output=True, text=True,
                          encoding="utf-8", errors="replace").stdout
    return [l.strip().replace("\\", "/") for l in out.splitlines() if l.strip()]


def git_date_map(repo: Path) -> dict[str, dict]:
    """First and last authored dates for every path, in one pass.

    Per-file `git log` would be a subprocess per file (hundreds); a single
    name-only walk over history is orders of magnitude faster and gives the same
    answer.
    """
    result = subprocess.run(
        ["git", "log", "--name-only", "--no-renames", "--date=iso-strict",
         "--pretty=format:@@@%aI"],
        cwd=str(repo), capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    dates: dict[str, dict] = {}
    current: str | None = None
    for line in result.stdout.splitlines():
        line = line.rstrip()
        if line.startswith("@@@"):
            current = line[3:].strip()
            continue
        if not line or current is None:
            continue
        path = line.replace("\\", "/")
        entry = dates.setdefault(path, {"first": current, "last": current, "commits": 0})
        entry["commits"] += 1
        # History walks newest-first, so the last one seen is the oldest.
        entry["first"] = current
    return dates


def extract_text_dates(text: str, limit: int = 6000) -> list[str]:
    """Dates written inside the document, taken from its opening section.

    Scanning the whole file would surface every date in a results table; the
    header is where authors record when the document itself was written.
    """
    head = text[:limit]
    found: list[str] = []
    for pat in DATE_PATTERNS:
        for m in pat.finditer(head):
            groups = [g for g in m.groups() if g]
            value = "_".join(groups)
            if value not in found:
                found.append(value)
            if len(found) >= 8:
                return found
    return found


def doc_code_refs(graph_path: Path) -> list[tuple[str, str]]:
    """(doc_path, code_path) pairs from the enriched graph, if one exists."""
    if not graph_path.exists():
        return []
    try:
        g = json.loads(graph_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []
    by_id = {n["id"]: n for n in g.get("nodes", [])}
    pairs = []
    for e in g.get("links", g.get("edges", [])):
        if e.get("_origin") not in ("doc_code_mention", "vault_rag_filename_match"):
            continue
        a, b = by_id.get(e.get("source")), by_id.get(e.get("target"))
        if not a or not b:
            continue
        # Undirected graph: identify the sides by origin rather than by position.
        if a.get("_origin") in ("repo_docs", "vault_rag") and b.get("_origin") == "ast":
            doc, code = a, b
        elif b.get("_origin") in ("repo_docs", "vault_rag") and a.get("_origin") == "ast":
            doc, code = b, a
        else:
            continue
        dp, cp = str(doc.get("source_file") or ""), str(code.get("source_file") or "")
        if dp and cp:
            pairs.append((dp.replace("\\", "/"), cp.replace("\\", "/")))
    return pairs


def main() -> None:
    OUT_DB.parent.mkdir(parents=True, exist_ok=True)
    if OUT_DB.exists():
        OUT_DB.unlink()
    con = sqlite3.connect(OUT_DB)
    con.executescript("""
        CREATE TABLE files (
            repo TEXT NOT NULL, path TEXT NOT NULL, kind TEXT NOT NULL,
            size_bytes INTEGER, sha256 TEXT,
            fs_mtime TEXT, git_first_commit TEXT, git_last_commit TEXT, git_commits INTEGER,
            in_text_dates TEXT, title TEXT,
            PRIMARY KEY (repo, path)
        );
        CREATE TABLE doc_code_refs (
            repo TEXT NOT NULL, doc_path TEXT NOT NULL, code_path TEXT NOT NULL,
            PRIMARY KEY (repo, doc_path, code_path)
        );
        CREATE TABLE snapshot_meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE INDEX idx_files_kind ON files(repo, kind);
        CREATE INDEX idx_refs_code ON doc_code_refs(repo, code_path);
    """)

    summary = {}
    for slug, repo in REPOS.items():
        if not repo.exists():
            continue
        print(f"=== {slug} ===", flush=True)
        gitmap = git_date_map(repo)
        rows = []
        docs = codes = 0
        for rel in tracked_files(repo):
            if rel.startswith("graphify-out/") or "/graphify-out/" in rel:
                continue
            p = repo / rel
            if not p.is_file():
                continue
            try:
                stat = p.stat()
            except OSError:
                continue
            is_doc = rel.lower().endswith(DOC_EXTS)
            title = None
            text_dates: list[str] = []
            sha = None
            # Hash and date-scan documents only: hashing every binary in a large
            # repo costs minutes and buys nothing for a chronology snapshot.
            if is_doc and stat.st_size < 4_000_000:
                try:
                    text = p.read_text(encoding="utf-8", errors="replace")
                    sha = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]
                    m = re.search(r"^#\s+(.+)$", text, re.MULTILINE)
                    title = m.group(1).strip()[:200] if m else None
                    text_dates = extract_text_dates(text)
                except OSError:
                    pass
            g = gitmap.get(rel, {})
            rows.append((slug, rel, "doc" if is_doc else "code", stat.st_size, sha,
                          iso(stat.st_mtime), g.get("first"), g.get("last"), g.get("commits", 0),
                          json.dumps(text_dates) if text_dates else None, title))
            docs += 1 if is_doc else 0
            codes += 0 if is_doc else 1

        con.executemany("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
        refs = [(slug, d, c) for d, c in doc_code_refs(GRAPHS.get(slug, Path("nul")))]
        con.executemany("INSERT OR REPLACE INTO doc_code_refs VALUES (?,?,?)", refs)
        con.commit()
        with_git = sum(1 for r in rows if r[6])
        with_text = sum(1 for r in rows if r[9])
        print(f"  files={len(rows)} (docs={docs} code={codes})  git-dated={with_git}  "
              f"in-text-dated={with_text}  doc->code refs={len(set(refs))}", flush=True)
        summary[slug] = {"files": len(rows), "docs": docs, "code": codes,
                          "git_dated": with_git, "text_dated": with_text, "refs": len(set(refs))}

    con.execute("INSERT OR REPLACE INTO snapshot_meta VALUES ('created_at', ?)",
                (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),))
    con.execute("INSERT OR REPLACE INTO snapshot_meta VALUES ('summary', ?)",
                (json.dumps(summary),))
    con.commit()
    con.close()
    print(f"\nWritten: {OUT_DB}")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
