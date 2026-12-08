"""The code-intelligence store, reachable by a model.

Until now it was not. The store indexes seven repositories, holds runtime
observations nothing else has, and had **no MCP surface of any kind** - so the
answer to "why are these tools never used in my workflows" was literally that
there was no way to use them. Everything went through a CLI a person had to
remember, from a terminal, inside a session that was already paying to read the
files by hand.

The lesson is borrowed from the Resource-Library, whose agent surface was equally
good and equally unreachable for want of a `.mcp.json`. Its `tool_capabilities`
payload pre-answered every mistake an outside agent made against it, including
mine. So every tool here carries `use_when`, and `store_status` leads with
staleness, because the failure that actually happens is a model trusting a
confident answer from an index that no longer matches the tree.

**What this surface will not do.** It reads. It cannot rebuild the store, run a
trace, write a note or execute anything from the repositories it describes - the
pipeline stays a deliberate, human-run act. A read surface is safe to hand to a
model; a build surface is not.

**Why a store answer can be cheaper than reading.** Measured on the session that
wrote this: 449k of 516k tokens were conversation - file contents and command
output entering the window and staying there. A `find_symbol` result is a few
hundred tokens and names the file and line range, so the read that follows is
one file rather than a search across many. That only holds while the store is
current, which is why staleness is the first thing this reports rather than a
detail buried in a status command.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

from . import config, levels

SERVER_NAME = "code-intelligence"
# No repository count here. A number in a description is a fact that goes stale
# the moment an eighth repository is added, and this server exists because
# something went stale quietly.
SERVER_INSTRUCTIONS = (
    "A queryable index of the user's repositories: files, symbols, call edges, "
    "and which code was observed actually running under test.\n\n"
    "Call `orient` first. This session was probably started inside the project "
    "being worked on rather than in the repository that holds this tooling, so "
    "`orient` is how you learn which indexed repository you are standing in, "
    "what is known about it, and whether that knowledge is still current.\n\n"
    "Then ask where something lives before reading files to find out - "
    "`find_symbol` for code by behaviour, `find_file` for a module by purpose. "
    "A result names the file and line range, so the read that follows is one "
    "file rather than a search.\n\n"
    "If `orient` or `store_status` reports the index is behind the tree, say so "
    "when you answer from it. A stale index answers confidently and is wrong, "
    "which is worse than having no index at all."
)

MAX_RESULTS = 25


# --------------------------------------------------------------------- helpers

def _con() -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{config.STORE_DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _embed(text: str) -> list[float] | None:
    import urllib.request
    req = urllib.request.Request(
        config.EMBED_URL,
        data=json.dumps({"model": config.EMBED_MODEL, "input": [text]}).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read())["data"][0]["embedding"]
    except Exception:  # noqa: BLE001
        return None


def _describe_row(r: sqlite3.Row) -> dict[str, Any]:
    """One result, stating what it is and what opening it would cost."""
    lvl = r["abstraction_level"] or 0
    out: dict[str, Any] = {
        "node_id": r["node_id"],
        "name": r["qualname"] or r["label"],
        "level": levels.name(lvl),
        "repo": r["repo"],
        "file": r["source_file"],
        "subsystem": r["subsystem"],
    }
    if r["start_line"]:
        out["lines"] = f"{r['start_line']}-{r['end_line']}"
    if r["descent_cost"]:
        out["size"] = f"{r['descent_cost']} {levels.UNITS.get(lvl, '')}".strip()
    # Runtime evidence is the one thing here that is a measurement rather than a
    # reconstruction, so it is never merged with the static claim beside it.
    if r["observed"]:
        frac = r["observed_fraction"]
        out["observed"] = ("ran under test; coverage not recorded" if frac is None
                           else f"ran under test ({int(round(100 * frac))}% of its "
                                f"{'statements' if lvl == levels.FILE else 'lines'})")
        if r["observation_stale"]:
            out["observed"] += " [STALE: file changed after the trace]"
    else:
        out["observed"] = "never seen to run in any traced run"
    if r["risk_level"]:
        out["risk"] = r["risk_level"]
    if r["source_link"]:
        out["open"] = r["source_link"]
    return out


# ----------------------------------------------------------------------- tools

def tool_capabilities() -> dict[str, Any]:
    """What this server can answer, and when each tool is the right one."""
    return {
        "server": SERVER_NAME,
        "read_only": True,
        "tools": [
            {"name": "orient",
             "purpose": "which indexed repository this session is standing in, "
                        "and whether the index still matches it",
             "use_when": "first, at the start of a session - it is the cheapest "
                         "way to learn what is known about the code around you"},
            {"name": "store_status",
             "purpose": "what the index holds, and whether it still matches the tree",
             "use_when": "before trusting any answer from here, and always if the "
                         "question is about current code"},
            {"name": "find_symbol",
             "purpose": "locate a function, class or method by what it does",
             "use_when": "you know the behaviour but not the name or the file - "
                         "instead of grepping for a name you are guessing at"},
            {"name": "find_file",
             "purpose": "locate a module by what it is for",
             "use_when": "you want the file rather than the symbol; returns how "
                         "many symbols it holds so you know the cost of opening it"},
            {"name": "get_node",
             "purpose": "the full record for one node, including its call edges",
             "use_when": "a search result looks right and you want its detail "
                         "without opening the source"},
            {"name": "what_calls",
             "purpose": "callers and callees of one symbol",
             "use_when": "judging blast radius before a change"},
            {"name": "untested",
             "purpose": "code never observed running, ranked by risk",
             "use_when": "deciding where a test would be worth writing"},
        ],
        "notes": [
            "`observed` is a measurement from coverage.py; `risk` and call edges "
            "are static reconstructions. They are reported separately and must "
            "not be averaged into one confidence.",
            "Levels are labels, not filters: repo, subsystem, file, symbol, "
            "member. Descending them was measured against flat search and lost, "
            "so search is flat by default.",
            "A repository marked not traceable has no runtime evidence at all - "
            "absence of `observed` there means nothing was measured, not that "
            "the code is dead.",
        ],
    }


def tool_orient(cwd: str = "") -> dict[str, Any]:
    """Where am I, what does this store know about it, and is that current?

    The orientation problem, stated plainly: sessions are started in the project
    being worked on - `F:\Mark-XLVIII-main`, `D:\Resource-Library` - not in the
    repository that holds the tooling. A session there has no idea a cross-repo
    index exists, which repository it is standing in as far as that index is
    concerned, or whether the index still matches the tree. So it reads files to
    find out, which is the cost this store was built to remove.

    This answers all three in one call, which is why the server instructions ask
    for it first.
    """
    from . import discover

    here = Path(cwd or os.getcwd()).resolve()
    known = config.load_repos()

    # Longest matching root wins: a worktree inside a repo is still that repo,
    # and a repo nested inside another must not be claimed by the outer one.
    match, best = None, -1
    for slug, r in known.items():
        try:
            root = r.root.resolve()
        except OSError:
            continue
        if here == root or root in here.parents:
            if len(str(root)) > best:
                match, best = slug, len(str(root))

    out: dict[str, Any] = {"cwd": str(here)}
    if match is None:
        out["repo"] = None
        out["note"] = (
            "This directory is not one of the indexed repositories, so the store "
            "cannot answer about the code here. It still indexes: "
            + ", ".join(sorted(known)) + ". Searching without a `repo` argument "
            "spans all of them, which is useful for 'have I solved this before'.")
        return out

    r = known[match]
    con = _con()
    try:
        row = con.execute(
            "SELECT built_at, tier1_nodes, tier2_nodes, trace_status FROM repos "
            "WHERE repo=?", (match,)).fetchone()
        observed = con.execute(
            "SELECT COUNT(*) FROM nodes WHERE repo=? AND tier=2 AND observed=1 "
            "AND COALESCE(is_dupe,0)=0", (match,)).fetchone()[0]
        total = con.execute(
            "SELECT COUNT(*) FROM nodes WHERE repo=? AND tier=2 "
            "AND COALESCE(is_dupe,0)=0", (match,)).fetchone()[0]
    finally:
        con.close()

    out["repo"] = match
    out["indexed"] = {"files": row["tier1_nodes"] if row else 0,
                      "symbols": row["tier2_nodes"] if row else 0,
                      "built_at": (row["built_at"] or "")[:16] if row else "never"}
    try:
        stale, why = discover.staleness(
            config.BUNDLES / "manifests" / f"{match}.txt", r.root, r.exclude)
        out["current"] = not stale
        if stale:
            out["why_stale"] = why
    except Exception as exc:  # noqa: BLE001
        out["current"] = None
        out["why_stale"] = f"could not check: {exc}"

    if not r.traceable:
        out["runtime"] = ("not traceable from this machine - "
                          + (r.trace_note or "no coverage exists for this repo"))
    else:
        out["runtime"] = (f"{observed} of {total} symbols observed running "
                          f"under test" if total else "no symbols indexed")
    if r.legacy:
        out["legacy"] = ("marked legacy - kept for reference; prefer not to build "
                         "new work on it")

    out["start_here"] = [
        f"find_symbol(query, repo='{match}') - locate code by what it does",
        f"find_file(query, repo='{match}') - locate a module by what it is for",
        f"untested(repo='{match}') - where a test would be worth writing",
    ]
    if out.get("current") is False:
        out["warning"] = ("This repository's index is behind its tree. Treat "
                          "answers as possibly describing code that has changed, "
                          "and ask a person to run "
                          "`python -m code_intelligence.pipeline`.")
    return out


def tool_store_status() -> dict[str, Any]:
    """What the index holds and whether it still describes the tree.

    Leads with staleness deliberately. A store that silently answers from a
    43-day-old file list is the defect this whole layer was rebuilt to fix.
    """
    from . import discover

    con = _con()
    try:
        repos = []
        for r in con.execute(
                "SELECT repo, built_at, tier1_nodes, tier2_nodes, trace_status "
                "FROM repos ORDER BY repo"):
            entry = {"repo": r["repo"], "built_at": (r["built_at"] or "")[:16],
                     "files": r["tier1_nodes"], "symbols": r["tier2_nodes"],
                     "runtime": r["trace_status"]}
            try:
                cfg = config.repo(r["repo"])
                if cfg.root.exists():
                    stale, why = discover.staleness(
                        config.BUNDLES / "manifests" / f"{r['repo']}.txt",
                        cfg.root, cfg.exclude)
                    entry["current"] = not stale
                    if stale:
                        entry["why_stale"] = why
                else:
                    entry["current"] = None
                    entry["why_stale"] = "repository root not reachable from here"
            except Exception as exc:  # noqa: BLE001
                entry["current"] = None
                entry["why_stale"] = f"could not check: {exc}"
            repos.append(entry)
        total = con.execute(
            "SELECT COUNT(*) FROM nodes WHERE COALESCE(is_dupe,0)=0").fetchone()[0]
    finally:
        con.close()
    out_of_date = [r["repo"] for r in repos if r.get("current") is False]
    return {
        "nodes": total,
        "repos": repos,
        "verdict": ("every repository's index matches its tree"
                    if not out_of_date else
                    f"OUT OF DATE for {', '.join(out_of_date)} - answers about "
                    f"those may describe code that has changed. Ask a person to "
                    f"run `python -m code_intelligence.pipeline`."),
    }


def _search(query: str, repo: str | None, level: str | None,
            observed_only: bool, limit: int) -> dict[str, Any]:
    vec = _embed(query)
    if vec is None:
        return {"error": "no embedding model reachable at " + config.EMBED_URL,
                "hint": "start LM Studio, or ask a person to. Retrieval here is "
                        "semantic and cannot fall back to exact matching."}
    import chromadb

    client = chromadb.PersistentClient(path=str(config.CHROMA_DIR))
    available = {c.name for c in client.list_collections()}
    slugs = [repo] if repo else sorted(n[len("tier_"):] for n in available)

    clauses: list[dict] = [{"is_dupe": {"$eq": 0}}]
    if level:
        want = [k for k, v in levels.NAMES.items() if v == level]
        if want:
            clauses.append({"abstraction_level": {"$eq": want[0]}})
    if observed_only:
        clauses.append({"observed": {"$eq": 1}})
    where = clauses[0] if len(clauses) == 1 else {"$and": clauses}

    hits: list[tuple[float, str, str]] = []
    for slug in slugs:
        name = f"tier_{slug}"
        if name not in available:
            continue
        try:
            res = client.get_collection(name).query(
                query_embeddings=[vec], n_results=min(limit, MAX_RESULTS),
                where=where, include=["distances"])
        except Exception:  # noqa: BLE001
            continue
        for nid, dist in zip(res["ids"][0], res["distances"][0]):
            hits.append((dist, nid, slug))
    hits.sort()
    hits = hits[:min(limit, MAX_RESULTS)]
    if not hits:
        return {"results": [], "note": "nothing matched under those filters. "
                                       "This store may simply not contain it - "
                                       "check store_status before concluding the "
                                       "code does not exist."}
    con = _con()
    try:
        marks = ",".join("?" * len(hits))
        rows = {r["node_id"]: r for r in con.execute(
            f"""SELECT node_id, repo, label, qualname, source_file, start_line,
                       end_line, subsystem, abstraction_level, descent_cost,
                       risk_level, source_link,
                       COALESCE(observed,0) observed, observed_fraction,
                       COALESCE(observation_stale,0) observation_stale
                FROM nodes WHERE node_id IN ({marks})""",
            [h[1] for h in hits])}
    finally:
        con.close()
    out = []
    for dist, nid, _ in hits:
        r = rows.get(nid)
        if r is None:
            continue
        item = _describe_row(r)
        item["similarity"] = round(1 - dist, 3)
        out.append(item)
    return {"results": out}


def tool_find_symbol(query: str, repo: str | None = None,
                     observed_only: bool = False, limit: int = 8) -> dict[str, Any]:
    """Find a function, class or method by what it does rather than its name."""
    return _search(query, repo, None, observed_only, limit)


def tool_find_file(query: str, repo: str | None = None,
                   limit: int = 8) -> dict[str, Any]:
    """Find a module by what it is for. Results say how many symbols it holds."""
    return _search(query, repo, "file", False, limit)


def tool_get_node(node_id: str) -> dict[str, Any]:
    """Everything recorded about one node, including its call edges."""
    con = _con()
    try:
        r = con.execute(
            """SELECT node_id, repo, label, qualname, source_file, start_line,
                      end_line, subsystem, abstraction_level, descent_cost,
                      risk_level, source_link, json_path, flow_confidence,
                      COALESCE(observed,0) observed, observed_fraction,
                      COALESCE(observation_stale,0) observation_stale
               FROM nodes WHERE node_id=?""", (node_id,)).fetchone()
        if r is None:
            return {"error": f"no node {node_id!r}. Ids change when code is "
                             f"renamed; search for it again rather than reusing "
                             f"an id from an earlier session."}
        out = _describe_row(r)
        if r["flow_confidence"]:
            out["static_flow"] = (
                f"{r['flow_confidence']} confidence - reconstructed from call "
                f"edges, not observed")
        rec_path = config.STORE_DIR / (r["json_path"] or "")
        if rec_path.exists():
            try:
                rec = json.loads(rec_path.read_text(encoding="utf-8"))
                meta = rec.get("metadata") or {}
                for key in ("docstring", "decorators", "bases", "raises"):
                    if meta.get(key):
                        out[key] = meta[key]
                sig = meta.get("signature") or {}
                if sig.get("args"):
                    out["args"] = sig["args"]
                if sig.get("returns") and sig["returns"] != "unknown":
                    out["returns"] = sig["returns"]
            except (OSError, json.JSONDecodeError):
                pass
        return out
    finally:
        con.close()


def tool_what_calls(node_id: str) -> dict[str, Any]:
    """Callers and callees of one symbol, for judging blast radius."""
    con = _con()
    try:
        def side(col_self: str, col_other: str) -> list[dict]:
            rows = con.execute(
                f"""SELECT n.node_id, n.qualname, n.label, n.source_file,
                           n.start_line, e.confidence
                    FROM edges e JOIN nodes n ON n.node_id = e.{col_other}
                    WHERE e.{col_self}=? AND e.relation='calls' LIMIT 40""",
                (node_id,)).fetchall()
            return [{"name": r["qualname"] or r["label"], "file": r["source_file"],
                     "line": r["start_line"], "node_id": r["node_id"]} for r in rows]
        return {"node_id": node_id,
                "callers": side("target_id", "source_id"),
                "callees": side("source_id", "target_id"),
                "note": "Call edges are a static reconstruction. An edge the "
                        "analyser could not resolve is absent rather than "
                        "guessed, so this understates rather than overstates."}
    finally:
        con.close()


def tool_untested(repo: str | None = None, limit: int = 15) -> dict[str, Any]:
    """Code never observed running, highest risk first."""
    con = _con()
    try:
        sql = ("""SELECT node_id, repo, label, qualname, source_file, start_line,
                         end_line, subsystem, abstraction_level, descent_cost,
                         risk_level, source_link,
                         COALESCE(observed,0) observed, observed_fraction,
                         COALESCE(observation_stale,0) observation_stale
                  FROM nodes
                  WHERE tier=2 AND COALESCE(observed,0)=0
                    AND COALESCE(is_dupe,0)=0 AND COALESCE(is_test,0)=0 """
               + ("AND repo=? " if repo else "")
               + """ORDER BY CASE risk_level WHEN 'CRITICAL' THEN 0 WHEN 'HIGH'
                      THEN 1 WHEN 'MEDIUM' THEN 2 ELSE 3 END,
                      COALESCE(risk_score,0) DESC LIMIT ?""")
        args = ([repo, min(limit, MAX_RESULTS)] if repo else [min(limit, MAX_RESULTS)])
        rows = con.execute(sql, args).fetchall()
    finally:
        con.close()
    caveat = []
    for slug in ({r["repo"] for r in rows} if rows else set()):
        try:
            if not config.repo(slug).traceable:
                caveat.append(slug)
        except Exception:  # noqa: BLE001
            pass
    out = {"results": [_describe_row(r) for r in rows]}
    if caveat:
        out["caveat"] = (f"{', '.join(sorted(caveat))} cannot be traced from this "
                         f"machine, so 'never observed' there means nothing was "
                         f"measured - not that the code is unreachable.")
    return out


TOOLS = {
    "capabilities": tool_capabilities,
    "orient": tool_orient,
    "store_status": tool_store_status,
    "find_symbol": tool_find_symbol,
    "find_file": tool_find_file,
    "get_node": tool_get_node,
    "what_calls": tool_what_calls,
    "untested": tool_untested,
}


def _server_class() -> tuple[object | None, list[str]]:
    """Find a usable server class, and say why each candidate failed.

    Three import paths, because the SDK renamed its server class mid-flight and
    did so as a breaking change installed silently overnight: `mcp` went 1.x to
    2.x between one session and the next, `mcp.server.fastmcp.FastMCP` became a
    stub that raises `ModuleNotFoundError` on import purely to explain the
    rename, and the real class moved to `mcp.server.mcpserver.MCPServer` - same
    shape, decorator-based `.tool()`, sync `.run()`, confirmed compatible rather
    than assumed. The standalone `fastmcp` package is tried last because the
    installed build here raises ImportError for the same class name unless
    server extras are present, which is a different failure again.

    Returned errors distinguish "not installed" from "installed, API moved" -
    the previous single message ("fastmcp not installed") stayed on screen while
    mcp 2.2.0 sat in site-packages with the class renamed, which is what made
    this take minutes to diagnose instead of one read of the traceback.
    """
    errors = []
    for modpath, clsname in (("mcp.server.fastmcp", "FastMCP"),
                             ("mcp.server.mcpserver", "MCPServer"),
                             ("fastmcp", "FastMCP")):
        try:
            mod = __import__(modpath, fromlist=[clsname])
            return getattr(mod, clsname), errors
        except ImportError as exc:
            errors.append(f"{modpath}.{clsname}: {exc}")
    return None, errors


def build_server():
    """Wire the tools onto whichever MCP server class is usable. None if none is.

    Kept importable without one so every tool above can be called directly by a
    test, which is the only reason they are plain functions.
    """
    server_cls, errors = _server_class()
    if server_cls is None:
        print("no usable MCP server class found:\n  " + "\n  ".join(errors),
              file=sys.stderr)
        return None
    server = server_cls(SERVER_NAME, instructions=SERVER_INSTRUCTIONS)
    for name, fn in TOOLS.items():
        server.tool(name=name)(fn)
    return server


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - entry point
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--list-tools", action="store_true",
                    help="print the capability payload and exit")
    ap.add_argument("--call", metavar="TOOL",
                    help="invoke one tool directly, for checking it works")
    ap.add_argument("--query", default="", help="argument for --call")
    args = ap.parse_args(argv)

    if args.list_tools:
        print(json.dumps(tool_capabilities(), indent=2))
        return 0
    if args.call:
        fn = TOOLS.get(args.call)
        if not fn:
            print(f"no tool {args.call!r}; have {', '.join(TOOLS)}", file=sys.stderr)
            return 2
        result = fn(args.query) if args.query else fn()
        print(json.dumps(result, indent=2, default=str))
        return 0

    server = build_server()
    if server is None:
        # build_server() already printed which import paths it tried and why
        # each failed - not repeated here, since a second, vaguer message under
        # the detailed one is how "fastmcp not installed" outlived being true.
        return 1
    server.run()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
