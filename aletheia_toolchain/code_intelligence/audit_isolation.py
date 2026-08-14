"""Adversarial audit: is each project's memory genuinely its own, and still queryable across?

Two requirements pull against each other. A project-scoped workflow must never
see another project's content. A cross-cutting workflow ("how do I build?") must
be able to compare projects. The dangerous middle is a cross-repo answer that
*blends* projects without attribution — describing a coherent system that does
not exist anywhere.

So these checks are deliberately hostile. Each one tries to make the data lie:
pick the labels most likely to collide, look for edges that shouldn't exist,
query the way a careless workflow would. A check that only confirms what the
design intends proves nothing.

Exit status is informational; the report is the product.
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

from . import config

REPO_GRAPHS = {
    "network_management": Path(r"F:\network_management\graphify-out\graph.json"),
    "quantule_mapper": Path(r"F:\quantule_mapper\graphify-out\graph.json"),
    "knowledge_compiler_engine": Path(r"F:\knowledge_compiler_engine (DAG Engine)\graphify-out\graph.json"),
    "mark_xlviii": Path(r"F:\Mark-XLVIII-main\Mark-XLVIII-main\graphify-out\graph.json"),
    "remember_me": Path(r"D:\remember_me\graphify-out\graph.json"),
    "toolset": Path(r"D:\Aletheia_project\DEV_TOOLS\ToolSet\graphify-out\graph.json"),
    "agent_backend": Path(r"C:\Users\jakem\Documents\Agent backend\graphify-out\graph.json"),
}
MERGED = config.MERGED_GRAPH
TIMESTAMP_DB = config.TIMESTAMP_DB
VAULT_PROJECTS = {
    "Network Management": Path(r"C:\personal\efforts\projects\Network Management"),
    "IRER - quantule mapper": Path(r"C:\personal\efforts\projects\IRER - quantule mapper"),
    "Custom Agent Forge": Path(r"C:\personal\efforts\projects\Custom Agent Forge"),
}

findings: list[dict] = []


def record(check: str, severity: str, detail: str, evidence=None) -> None:
    findings.append({"check": check, "severity": severity, "detail": detail,
                     "evidence": evidence or []})
    marker = {"pass": "PASS", "warn": "WARN", "fail": "FAIL", "info": "INFO"}[severity]
    print(f"[{marker}] {check}: {detail}")
    for line in (evidence or [])[:4]:
        print(f"          {line}")


def load(path: Path) -> tuple[list, list]:
    if not path.exists():
        return [], []
    g = json.loads(path.read_text(encoding="utf-8"))
    return g.get("nodes", []), g.get("links", g.get("edges", []))


# ---------------------------------------------------------------- isolation

def check_merged_edges_never_cross(nodes, links) -> None:
    """The strongest isolation claim: no edge joins two repos.

    If one exists, every downstream traversal can silently walk from one project
    into another, and community detection will fuse them.
    """
    by_id = {n["id"]: n for n in nodes}
    crossing = []
    for e in links:
        a, b = by_id.get(e.get("source")), by_id.get(e.get("target"))
        if not a or not b:
            continue
        ra, rb = a.get("repo"), b.get("repo")
        if ra and rb and ra != rb:
            crossing.append(f"{ra} -> {rb} via {e.get('relation')}")
    if crossing:
        record("merged: cross-repo edges", "fail",
               f"{len(crossing)} edge(s) join two repositories", crossing)
    else:
        record("merged: cross-repo edges", "pass",
               f"0 of {len(links)} edges join two repositories")


def check_id_collisions(nodes) -> None:
    """Two repos must never share a node id, or merge silently fuses entities."""
    seen: dict[str, str] = {}
    collisions = []
    for n in nodes:
        nid, repo = n.get("id"), n.get("repo")
        if nid in seen and seen[nid] != repo:
            collisions.append(f"{nid} in {seen[nid]} and {repo}")
        seen[nid] = repo
    if collisions:
        record("merged: node id collisions", "fail",
               f"{len(collisions)} id(s) shared across repos", collisions)
    else:
        record("merged: node id collisions", "pass",
               f"all {len(seen)} node ids are repo-unique")


def check_label_ambiguity(nodes) -> None:
    """The realistic leak: identical *labels* across repos.

    IDs are prefixed so they cannot collide, but a workflow that searches by name
    ("find DAGRuntime") will match several repos at once. That is not a defect in
    the data — it is a hazard for any consumer that drops the repo field, so it
    needs to be quantified rather than assumed away.
    """
    by_label: dict[str, set] = defaultdict(set)
    for n in nodes:
        lbl = str(n.get("label") or "").strip()
        if lbl and n.get("repo"):
            by_label[lbl].add(n["repo"])
    shared = {l: r for l, r in by_label.items() if len(r) > 1}

    # Separate generic language constructs from genuinely meaningful collisions.
    # `main()` colliding across seven repos is not a leak hazard - nobody looks
    # up "main" expecting one answer. A shared *domain* name is the real risk,
    # because it reads like the same component appearing twice.
    GENERIC = re.compile(
        r"^(\.?(__)?(init|main|run|get|set|new|str|repr|len|next|iter|enter|exit|call|"
        r"post|setup|teardown|close|open|read|write|load|save|parse|build|to_dict|"
        r"from_dict|name|value|path|data|config|test|setUp|tearDown)(__)?\(\)?)$|"
        r"^(Any|Path|Optional|Dict|List|Tuple|Union|Callable|Iterator|Self|None|True|False|"
        r"Error|Exception|Result|Config|Logger|Base|Item|Node|Model|Manager|Handler)$",
        re.I)
    meaningful = {l: r for l, r in shared.items()
                  if not GENERIC.match(l.strip()) and len(l.strip()) > 4}
    worst = sorted(meaningful.items(), key=lambda kv: -len(kv[1]))[:6]
    record("merged: ambiguous labels", "warn" if meaningful else "pass",
           f"{len(shared)} of {len(by_label)} labels appear in >1 repo, but only "
           f"{len(meaningful)} ({100*len(meaningful)/max(1,len(by_label)):.1f}%) are "
           f"non-generic - those are the ones a name-only lookup could genuinely conflate",
           [f"'{l}' in {sorted(r)}" for l, r in worst])


def check_similarity_edges_stay_home() -> None:
    """Embedding similarity is the most likely place for a leak.

    Cosine similarity has no notion of project boundaries: two unrelated repos
    describing 'validation gates' will score highly.

    Ownership is tested against each project's own territory, not against path
    shape. An earlier version treated any absolute path as foreign and flagged
    326 edges in mark_xlviii — all of which pointed at `F:\Mark-XLVIII-main    Jarvis_notes`, that project's own vault, which legitimately sits beside the
    repo rather than inside it. Judging provenance by where a file *looks* like
    it lives rather than who owns it manufactures alarm.
    """
    TERRITORY = {
        "network_management": (r"f:/network_management",),
        "quantule_mapper": (r"f:/quantule_mapper",),
        "knowledge_compiler_engine": (r"f:/knowledge_compiler_engine",),
        "mark_xlviii": (r"f:/mark-xlviii-main",),          # repo AND its sibling vault
        "remember_me": (r"d:/remember_me",),
        "toolset": (r"d:/aletheia_project/dev_tools/toolset",),
        "agent_backend": (r"c:/users/jakem/documents/agent backend",),
    }
    offenders = []
    checked = 0
    for slug, path in REPO_GRAPHS.items():
        nodes, links = load(path)
        if not nodes:
            continue
        by_id = {n["id"]: n for n in nodes}
        own = TERRITORY.get(slug, ())
        for e in links:
            if "similarity" not in str(e.get("_origin", "")):
                continue
            checked += 1
            for nid in (e.get("source"), e.get("target")):
                n = by_id.get(nid) or {}
                sf = str(n.get("source_file") or "").replace("\\", "/").lower()
                if not re.match(r"^[a-z]:/", sf):
                    continue                       # repo-relative: definitionally in-repo
                if own and not any(sf.startswith(t) for t in own):
                    offenders.append(f"{slug}: foreign material -> {sf[:70]}")
    record("similarity edges stay in-repo", "fail" if offenders else "pass",
           f"{len(offenders)} of {checked} similarity edge(s) reference another project's material",
           offenders)


def check_vault_cross_links() -> None:
    """A wikilink from one project's notes into another's would blur the boundary."""
    stems = {label: {f.stem for f in d.glob("*.md")} for label, d in VAULT_PROJECTS.items() if d.exists()}
    external = {"Efforts Index", "Master Atlas Index", "Master Atlas Glossary", "Efforts Glossary"}
    leaks = []
    for label, d in VAULT_PROJECTS.items():
        if not d.exists():
            continue
        for f in d.glob("*.md"):
            text = f.read_text(encoding="utf-8", errors="replace")
            if "source_type: graph-export" not in text:
                continue          # user's own notes; not ours to police
            for link in re.findall(r"\[\[([^\]]+)\]\]", text):
                if link in stems[label] or link in external:
                    continue
                for other, other_stems in stems.items():
                    if other != label and link in other_stems:
                        leaks.append(f"{label}/{f.name} -> [[{link}]] (lives in {other})")
    record("vault: cross-project wikilinks", "fail" if leaks else "pass",
           f"{len(leaks)} generated note(s) link into another project", leaks)


def check_timestamp_db_scoping() -> None:
    """Every row must carry a repo, or a query without a filter blends projects."""
    if not TIMESTAMP_DB.exists():
        record("timestamps: scoping", "warn", "database not found")
        return
    con = sqlite3.connect(TIMESTAMP_DB)
    null_repo = con.execute("SELECT COUNT(*) FROM files WHERE repo IS NULL OR repo=''").fetchone()[0]
    total = con.execute("SELECT COUNT(*) FROM files").fetchone()[0]
    refs_null = con.execute("SELECT COUNT(*) FROM doc_code_refs WHERE repo IS NULL OR repo=''").fetchone()[0]
    # A path appearing under two repos would make an unfiltered join ambiguous.
    dupes = con.execute(
        "SELECT path, COUNT(DISTINCT repo) c FROM files GROUP BY path HAVING c>1 ORDER BY c DESC LIMIT 5"
    ).fetchall()
    con.close()
    sev = "fail" if (null_repo or refs_null) else ("warn" if dupes else "pass")
    record("timestamps: scoping", sev,
           f"{total} rows, {null_repo} without repo, {refs_null} refs without repo, "
           f"{len(dupes)} path(s) present in >1 repo",
           [f"'{p}' in {c} repos" for p, c in dupes])


# ------------------------------------------------------- cross-repo queryability

def check_cross_repo_attribution(nodes) -> None:
    """Can a cross-cutting query answer *per repo* rather than in aggregate?

    This is the capability the portfolio work needs: 'how do I handle config'
    should return one answer per project, each attributable. It only works if
    every node carries its repo — so measure coverage.
    """
    total = len(nodes)
    tagged = sum(1 for n in nodes if n.get("repo"))
    sev = "pass" if tagged == total else "fail"
    record("cross-repo: attribution coverage", sev,
           f"{tagged}/{total} merged nodes carry a repo tag "
           f"({100*tagged/max(1,total):.1f}%) - required for attributable cross-repo answers")


def probe_cross_cutting_themes(nodes) -> None:
    """Actually run the portfolio-style query and show it stays attributable.

    Themes chosen to span build-practice concerns rather than domain topics,
    since the goal is comparing *how* things are built.
    """
    themes = {
        "config / settings": r"\b(config|settings|env|dotenv)\b",
        "validation / gates": r"\b(validat|gate|verify|check|assert)\w*\b",
        "orchestration / pipeline": r"\b(orchestrat|pipeline|workflow|runner|scheduler)\w*\b",
        "persistence / storage": r"\b(store|repositor|persist|database|sqlite|ledger)\w*\b",
        "policy / safety": r"\b(polic|guard|approv|permission|safety|redact)\w*\b",
        "telemetry / logging": r"\b(log|telemetr|metric|trace|monitor)\w*\b",
    }
    print()
    print("  cross-cutting themes, per repository (nodes matching by label):")
    header = sorted({n.get("repo") for n in nodes if n.get("repo")})
    print(f"    {'theme':<26}" + "".join(f"{h[:11]:>13}" for h in header))
    for theme, pat in themes.items():
        rx = re.compile(pat, re.I)
        counts = Counter(n["repo"] for n in nodes
                          if n.get("repo") and rx.search(str(n.get("label") or "")))
        row = "".join(f"{counts.get(h, 0):>13}" for h in header)
        print(f"    {theme:<26}{row}")
    record("cross-repo: thematic comparison", "info",
           "themes resolve per-repo with counts; see table above")


def main() -> None:
    nodes, links = load(MERGED)
    if not nodes:
        print("merged graph not found")
        return
    print(f"merged graph: {len(nodes)} nodes, {len(links)} edges\n")
    print("--- isolation ---")
    check_merged_edges_never_cross(nodes, links)
    check_id_collisions(nodes)
    check_label_ambiguity(nodes)
    check_similarity_edges_stay_home()
    check_vault_cross_links()
    check_timestamp_db_scoping()
    print("\n--- cross-repo queryability ---")
    check_cross_repo_attribution(nodes)
    probe_cross_cutting_themes(nodes)

    print()
    tally = Counter(f["severity"] for f in findings)
    print(f"summary: {tally.get('pass',0)} pass, {tally.get('warn',0)} warn, "
          f"{tally.get('fail',0)} fail, {tally.get('info',0)} info")
    Path(r"C:\Users\jakem\AppData\Local\Temp\claude\D--Aletheia-project-DEV-TOOLS-ToolSet"
         r"\a8344d3a-ad4b-4adc-a03b-ab6bac0d5645\scratchpad\isolation_audit.json").write_text(
        json.dumps(findings, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
