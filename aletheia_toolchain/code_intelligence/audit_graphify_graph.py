"""What does graphify's persisted graph record, and where does it mislead?

Reproduces every number in `docs/graphify-representation-findings.md`. Read-only:
it opens graph files and repository sources and writes one JSON report.

graphify is used in this toolchain as "memory store #2 — structure". This audit
asks whether the *data model* can carry that job, as opposed to whether the tool
runs. Six questions, each answered against ground truth that does not come from
graphify:

  1. SCHEMA      what does a node / edge actually record?
  2. DIRECTION   does a persisted edge still point the way the code does?
                 Ground truth is Python's own `ast`, not the graph.
  3. SYMBOLS     is a node a symbol? Counts external stubs, data-file keys,
                 cloned definitions (identity by content, not by name).
  4. NAMESPACE   is a community id an identity? In a merged graph it is not: ids
                 are per-repo integers copied through unchanged. Everything in
                 section 5 therefore keys communities as (repo, id).
  5. ABSTRACTION do communities recover anything above file level? Normalised
                 mutual information against file / subsystem, plus controlled
                 re-clusterings run with graphify's own `cluster()` (not an
                 emulation) so the stored partition is reproduced first and the
                 experiments are known to measure the same algorithm.
  6. LAYERING    does the dependency structure admit a canonical abstraction
                 hierarchy at all? (SCC condensation of the file graph.)

Limits stated up front, because the findings are only as wide as the test:
  - Direction is scored on Python, module-level function pairs in one file, where
    a call is unambiguous. Other relations and languages are not scored.
  - The re-clusterings use one Louvain seed and one resolution, replicated across
    interpreter hash seeds (graphify's `cluster()` depends on them, so one run is
    one draw). They show that an effect exists, not how large it is across settings.
  - Clone detection is exact-after-normalisation (`ast.unparse`). Near-copies
    count as distinct, so the clone figure is a floor.
  - The merged graph is a snapshot (see `merged_graph_written`). Per-repo graphs
    on disk may be newer; `community_namespace` reports where they disagree.
"""
from __future__ import annotations

import argparse
import ast
import collections
import hashlib
import importlib.util
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import config, levels

# graphify is a uv tool with its own venv; its cluster.py needs only networkx, so
# it is loaded by path and run in this interpreter. Override with GRAPHIFY_HOME.
GRAPHIFY_HOME = Path(os.environ.get("GRAPHIFY_HOME", r"F:\uv-data\tools\graphifyy"))

CODE_EXTS = {".py", ".rs", ".js", ".ts", ".tsx", ".ps1", ".sh"}
DATA_EXTS = {".json", ".md", ".yaml", ".yml", ".toml", ".txt"}
TEST_DIRS = {"test", "tests", "__tests__", "spec", "specs"}
TEST_SUFFIXES = ("_test.py", ".test.ts", ".test.tsx", ".test.js", ".spec.ts", ".spec.js")

CONTAINMENT = {"contains", "method", "defines"}
DEPENDENCY = {"calls", "references", "uses", "imports", "imports_from", "inherits",
              "extends", "implements", "re_exports", "indirect_call"}

# Attributes a consumer might reasonably expect on a symbol node.
EXPECTED_NODE_ATTRS = ("kind", "level", "is_test", "body_hash", "qualname", "language",
                       "visibility", "is_external")


# ------------------------------------------------------------------ utilities

def load(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def norm(p: str | None) -> str:
    return (p or "").replace("\\", "/")


def ext_of(p: str) -> str:
    base = norm(p).rsplit("/", 1)[-1]
    return ("." + base.rsplit(".", 1)[-1].lower()) if "." in base else ""


def is_test_path(sf: str) -> bool:
    """Segment-based, never substring: `latest/`, `contest/`, `fastest_path.py`
    must not count as tests (a bug this repo has already had once)."""
    parts = norm(sf).lower().split("/")
    base = parts[-1]
    return (any(p in TEST_DIRS for p in parts[:-1])
            or base.startswith("test_") or base.endswith(TEST_SUFFIXES))


def shape(n: dict) -> str:
    """What a node is, inferred from the only evidence available: its label's
    punctuation and where it came from. The graph records no `kind`, so this has
    to be reverse-engineered — which is itself finding 1."""
    origin = n.get("_origin")
    if origin == "directory_hierarchy":
        return "synthetic directory (added later)"
    if origin != "ast":
        return "non-AST (document / vault / concept)"
    sf = n.get("source_file") or ""
    if not sf:
        return "external-reference stub"
    if ext_of(sf) in DATA_EXTS and n.get("source_location") != "L1":
        return "data key / heading"
    if n.get("source_location") == "L1":
        return "file"
    lab = str(n.get("label", ""))
    if lab.startswith(".") and lab.endswith("()"):
        return "method"
    if lab.endswith("()"):
        return "function"
    return "class / constant / other"


def cid(n: dict) -> tuple:
    """A community's identity. graphify numbers communities 0..k *within one
    graph*, and `merge-graphs` copies that integer through unchanged, so the bare
    integer is not an identity in a merged graph. (repo, integer) is."""
    return (n.get("repo"), n.get("community"))


def relation_family(r: str) -> str:
    if r in CONTAINMENT or r in DEPENDENCY:
        return "structural (parsed from code)"
    if r == "contained_in":
        return "synthetic hierarchy (added later)"
    return "semantic / documentary"


def code_nodes_of(g: dict) -> dict:
    """Nodes that are real code locations: AST-extracted, a code file extension."""
    return {n["id"]: n for n in g["nodes"]
            if n.get("_origin") == "ast" and n.get("file_type") == "code"
            and n.get("source_file") and ext_of(n["source_file"]) in CODE_EXTS}


def to_nx(g: dict):
    """The stored JSON as graphify itself would load it."""
    import networkx as nx
    from networkx.readwrite import json_graph
    try:
        G = json_graph.node_link_graph(g, edges="links")
    except TypeError:                      # networkx < 3.4
        G = json_graph.node_link_graph(g)
    return nx.Graph(G) if G.is_directed() or G.is_multigraph() else G


def load_cluster_fn(home: Path):
    """graphify's own `cluster()`, loaded by path. If graphify is not installed
    here, a plain Louvain with graphify's parameters stands in — and the report
    says so, because it omits graphify's oversize / cohesion re-splitting."""
    path = Path(home) / "Lib" / "site-packages" / "graphify" / "cluster.py"
    if path.exists():
        spec = importlib.util.spec_from_file_location("graphify_cluster", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.cluster, f"graphify cluster.py ({path})"
    import networkx as nx

    def louvain(G):
        parts = nx.community.louvain_communities(G, seed=42, threshold=1e-4, resolution=1.0, max_level=10)
        return {i: sorted(p) for i, p in enumerate(parts)}
    return louvain, "networkx Louvain stand-in (graphify not found; no re-splitting)"


def nmi(a: list, b: list) -> float:
    """Normalised mutual information, arithmetic-mean normalisation."""
    n = len(a)
    if n == 0:
        return float("nan")
    ca, cb, cab = collections.Counter(a), collections.Counter(b), collections.Counter(zip(a, b))
    h = lambda c: -sum(v / n * math.log(v / n) for v in c.values())  # noqa: E731
    ha, hb = h(ca), h(cb)
    mi = sum(v / n * math.log((v / n) / ((ca[x] / n) * (cb[y] / n))) for (x, y), v in cab.items())
    return mi / ((ha + hb) / 2) if (ha + hb) else 1.0


def tarjan(adj: dict) -> list[list]:
    """Iterative Tarjan SCC. Components come out in reverse topological order."""
    index, low, on, stack, out, counter = {}, {}, set(), [], [], 0
    for root in list(adj):
        if root in index:
            continue
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on.add(root)
        work = [(root, iter(adj[root]))]
        while work:
            node, it = work[-1]
            advanced = False
            for nxt in it:
                if nxt not in index:
                    index[nxt] = low[nxt] = counter
                    counter += 1
                    stack.append(nxt)
                    on.add(nxt)
                    work.append((nxt, iter(adj.get(nxt, ()))))
                    advanced = True
                    break
                if nxt in on:
                    low[node] = min(low[node], index[nxt])
            if advanced:
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                comp = []
                while True:
                    w = stack.pop()
                    on.discard(w)
                    comp.append(w)
                    if w == node:
                        break
                out.append(comp)
    return out


# ------------------------------------------------------------------ 1. schema

def schema(g: dict) -> dict:
    nodes, links = g["nodes"], g["links"]
    nk, lk = collections.Counter(), collections.Counter()
    # `.keys()`, not the dict: Counter.update(mapping) reads a mapping as
    # element -> count and would try to add the *values*, which fails the moment
    # a node carries a nested dict (e.g. `metadata`).
    for n in nodes:
        nk.update(n.keys())
    for e in links:
        lk.update(e.keys())
    return {
        "directed": g.get("directed"), "multigraph": g.get("multigraph"),
        "nodes": len(nodes), "links": len(links),
        "node_attrs": dict(nk.most_common()), "link_attrs": dict(lk.most_common()),
        "expected_but_absent": [a for a in EXPECTED_NODE_ATTRS if not nk.get(a)],
        "relations": dict(collections.Counter(e["relation"] for e in links).most_common()),
        "relation_families": dict(collections.Counter(relation_family(e["relation"]) for e in links).most_common()),
        "node_file_type": dict(collections.Counter(n.get("file_type") for n in nodes).most_common()),
        "node_origin": dict(collections.Counter(n.get("_origin", "(unset)") for n in nodes).most_common()),
        "link_weight": {str(k): v for k, v in
                        collections.Counter(e.get("weight") for e in links).most_common(5)},
        "link_confidence": dict(collections.Counter(e.get("confidence") for e in links).most_common()),
        "synthetic_nodes": sum(1 for n in nodes if n.get("_origin") == "directory_hierarchy"),
    }


# ---------------------------------------------------------------- 2. direction

def orientation_vs_node_order(g: dict) -> dict:
    """If an undirected graph emits (u, v) in node-list order, orientation is a
    function of insertion order and carries no information. 100% here means the
    stored direction is exactly that function."""
    order = {n["id"]: i for i, n in enumerate(g["nodes"])}
    def frac(rel=None):
        tot = ok = 0
        for e in g["links"]:
            if rel and e["relation"] != rel:
                continue
            if e["source"] in order and e["target"] in order:
                tot += 1
                ok += order[e["source"]] < order[e["target"]]
        return (ok / tot if tot else None, tot)
    return {"all_links": frac(), "calls": frac("calls")}


def direction_truth(g: dict, roots_by_tag: dict[str, Path], default_tag: str | None = None,
                    only_tag: str | None = None) -> dict:
    """Score persisted `calls` edges against what the source says.

    Only module-level function pairs in the same Python file, and only pairs where
    exactly one direction of calling exists, are scored. Everything else is
    excluded and counted, so a wrong orientation cannot hide in "ambiguous".
    """
    nodes = {n["id"]: n for n in g["nodes"]}
    tag_of = lambda n: n.get("repo") or default_tag  # noqa: E731
    pairs = collections.defaultdict(list)
    for e in g["links"]:
        if e["relation"] != "calls":
            continue
        s, t = nodes.get(e["source"]), nodes.get(e["target"])
        if not s or not t or tag_of(s) != tag_of(t):
            continue
        if only_tag and tag_of(s) != only_tag:
            continue
        sf = s.get("source_file")
        if not sf or sf != t.get("source_file") or not sf.endswith(".py"):
            continue
        sl, tl = s["label"], t["label"]
        if sl.startswith(".") or tl.startswith(".") or not sl.endswith("()") or not tl.endswith("()"):
            continue
        pairs[(tag_of(s), sf)].append((sl[:-2], tl[:-2]))

    tally = collections.Counter()
    for (tag, rel), plist in pairs.items():
        root = roots_by_tag.get(tag)
        if not root:
            tally["repo not in registry"] += len(plist)
            continue
        try:
            tree = ast.parse((root / rel).read_text(encoding="utf-8", errors="replace"))
        except (OSError, SyntaxError, ValueError):
            tally["file unreadable / unparseable"] += len(plist)
            continue
        funcs = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        calls = {name: {c.func.id for c in ast.walk(fn)
                        if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)} & set(funcs) - {name}
                 for name, fn in funcs.items()}
        for u, v in plist:
            if u not in funcs or v not in funcs:
                tally["endpoint is not a module-level def"] += 1
                continue
            uv, vu = v in calls[u], u in calls[v]
            if uv and not vu:
                tally["correct"] += 1
            elif vu and not uv:
                tally["reversed"] += 1
            elif uv and vu:
                tally["mutual recursion (excluded)"] += 1
            else:
                tally["no direct call in source (excluded)"] += 1
    scored = tally["correct"] + tally["reversed"]
    return {"scored": scored, "correct": tally["correct"], "reversed": tally["reversed"],
            "reversed_fraction": (tally["reversed"] / scored) if scored else None,
            "excluded": {k: v for k, v in tally.items() if k not in ("correct", "reversed")}}


# ----------------------------------------------------------------- 3. symbols

def symbols(g: dict, root_by_tag: dict[str, Path], do_clones: bool) -> dict:
    ast_nodes = [n for n in g["nodes"] if n.get("_origin") == "ast"]
    by_label = collections.defaultdict(list)
    for n in ast_nodes:
        by_label[n["label"]].append(n)
    shared = {k: v for k, v in by_label.items() if len(v) > 1}
    shared_nodes = sum(len(v) for v in shared.values())

    census = collections.Counter(shape(n) for n in g["nodes"])
    stubs = [n for n in ast_nodes if not n.get("source_file")]
    below = [n for n in ast_nodes if n.get("source_file") and ext_of(n["source_file"]) in DATA_EXTS
             and n.get("source_location") != "L1"]
    deg = collections.Counter()
    for e in g["links"]:
        deg[e["source"]] += 1
        deg[e["target"]] += 1
    stub_ids = {n["id"] for n in stubs}

    out = {
        "ast_nodes": len(ast_nodes),
        "distinct_labels": len(by_label),
        "labels_shared": len(shared),
        "nodes_sharing_a_label": shared_nodes,
        "nodes_sharing_a_label_fraction": shared_nodes / max(len(ast_nodes), 1),
        "shape_census": dict(census.most_common()),
        # the catch-all bucket: what is in it?
        "class_or_other_bucket_by_file_type": dict(collections.Counter(
            n.get("file_type") for n in g["nodes"] if shape(n) == "class / constant / other")),
        "external_stubs": len(stubs),
        "external_stub_fraction": len(stubs) / max(len(ast_nodes), 1),
        "external_stub_endpoint_share": sum(deg[i] for i in stub_ids) / max(sum(deg.values()), 1),
        "top_stub_labels": collections.Counter(n["label"] for n in stubs).most_common(12),
        "data_or_prose_keys_below_file": len(below),
        "data_or_prose_keys_fraction": len(below) / max(len(ast_nodes), 1),
        "data_or_prose_keys_by_file_type": dict(collections.Counter(n.get("file_type") for n in below)),
        "top_shared_labels": [(k, len(v), len({x["source_file"] for x in v}),
                               len({x["repo"] for x in v}))
                              for k, v in sorted(shared.items(), key=lambda kv: -len(kv[1]))[:20]],
    }
    if do_clones:
        out["clones"] = clone_census(ast_nodes, root_by_tag)
    return out


def clone_census(ast_nodes: list[dict], root_by_tag: dict[str, Path], min_copies: int = 5) -> dict:
    """Identity by content. For function labels carried by >= `min_copies` nodes,
    how many distinct bodies are there? Bodies are compared after `ast.unparse`, so
    formatting and comments do not count as difference."""
    groups = collections.defaultdict(list)
    for n in ast_nodes:
        lab, sf = str(n["label"]), n.get("source_file") or ""
        if lab.endswith("()") and not lab.startswith(".") and sf.endswith(".py"):
            groups[lab].append(n)
    groups = {k: v for k, v in groups.items() if len(v) >= min_copies}

    cache: dict[tuple, dict] = {}
    def bodies(tag, rel):
        key = (tag, rel)
        if key not in cache:
            root = root_by_tag.get(tag)
            table = {}
            try:
                tree = ast.parse((root / rel).read_text(encoding="utf-8", errors="replace"))
                for d in tree.body:
                    if isinstance(d, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        table[d.name] = hashlib.sha1(ast.unparse(d).encode()).hexdigest()[:12]
            except (OSError, SyntaxError, ValueError, AttributeError, TypeError):
                pass
            cache[key] = table
        return cache[key]

    rows, total_nodes, total_distinct, unresolved = [], 0, 0, 0
    for lab, ns in groups.items():
        hs = []
        for n in ns:
            h = bodies(n["repo"], n["source_file"]).get(lab[:-2])
            if h:
                hs.append(h)
            else:
                unresolved += 1
        if hs:
            total_nodes += len(hs)
            total_distinct += len(set(hs))
            rows.append((lab, len(hs), len(set(hs))))
    rows.sort(key=lambda r: -(r[1] - r[2]))
    return {
        "labels_examined": len(rows), "min_copies": min_copies,
        "function_nodes": total_nodes, "distinct_bodies": total_distinct,
        "redundant_nodes": total_nodes - total_distinct,
        "redundant_fraction": (total_nodes - total_distinct) / max(total_nodes, 1),
        "unresolved": unresolved,
        "most_redundant": rows[:10],
    }


# --------------------------------------------------------------- 4. namespace

def community_namespace(g: dict, repos: dict) -> dict:
    """Is `community` an identity in the merged graph?

    Measured two ways. (a) Collision: how many stored ids are shared by nodes of
    more than one repo — given that no edge crosses repos, those "communities" are
    disjoint unions, not communities. (b) Provenance: is the stored id simply the
    per-repo graph's own id, copied through?
    """
    by_id = collections.defaultdict(collections.Counter)
    ids_per_repo = collections.defaultdict(set)
    for n in g["nodes"]:
        by_id[n.get("community")][n.get("repo")] += 1
        ids_per_repo[n.get("repo")].add(n.get("community"))
    multi = [c for c, r in by_id.items() if len(r) > 1]
    node_repo = {n["id"]: n.get("repo") for n in g["nodes"]}
    cross = sum(1 for e in g["links"] if node_repo.get(e["source"]) != node_repo.get(e["target"]))
    biggest = max(by_id, key=lambda c: sum(by_id[c].values()))

    provenance = {}
    for r in repos.values():
        p, tag = r.root / "graphify-out" / "graph.json", r.root.name
        if not p.exists():
            provenance[tag] = "per-repo graph missing"
            continue
        stored = {n["id"]: n.get("community") for n in load(p)["nodes"]}
        same = diff = none = 0
        for n in g["nodes"]:
            if n.get("repo") != tag:
                continue
            if n.get("local_id") not in stored:
                none += 1
            elif stored[n["local_id"]] == n.get("community"):
                same += 1
            else:
                diff += 1
        provenance[tag] = {"identical": same, "different": diff, "no_counterpart": none}
    return {
        "stored_ids": len(by_id),
        "namespaced_communities": sum(len(s) for s in ids_per_repo.values()),
        "ids_shared_by_2plus_repos": len(multi),
        "ids_shared_by_2plus_repos_fraction": len(multi) / max(len(by_id), 1),
        "nodes_in_shared_ids": sum(sum(by_id[c].values()) for c in multi),
        "repos_per_id": dict(sorted(collections.Counter(len(r) for r in by_id.values()).items())),
        "edges_crossing_repos": cross,
        "ids_used_per_repo": {str(k): [len(v), max(v)] for k, v in
                              sorted(ids_per_repo.items(), key=lambda kv: -len(kv[1]))},
        "largest_stored_id": {"id": biggest, "nodes": sum(by_id[biggest].values()),
                              "nodes_per_repo": dict(by_id[biggest])},
        "provenance_vs_per_repo_graph": provenance,
    }


def merge_repro(repos: dict, roots_by_tag: dict, home: Path) -> dict:
    """Causal test of the two merged-graph defects. Run graphify's own
    `merge-graphs` on the two smallest per-repo graphs; measure direction and
    community ids on the output against the same graphs before the merge."""
    exe = Path(home) / "Scripts" / "graphify.exe"
    if not exe.exists():
        return {"skipped": f"{exe} not found"}
    cands = sorted(((r.root / "graphify-out" / "graph.json", r) for r in repos.values()
                    if (r.root / "graphify-out" / "graph.json").exists()),
                   key=lambda t: t[0].stat().st_size)[:2]
    if len(cands) < 2:
        return {"skipped": "fewer than two per-repo graphs on disk"}
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "merged.json"
        proc = subprocess.run([str(exe), "merge-graphs", *[str(p) for p, _ in cands], "--out", str(out)],
                              capture_output=True, text=True, timeout=900)
        if proc.returncode != 0 or not out.exists():
            return {"skipped": f"merge-graphs failed: {proc.stderr[-300:]}"}
        mg = load(out)
    before = {r.root.name: direction_truth(load(p), roots_by_tag, default_tag=r.root.name) for p, r in cands}
    after = direction_truth(mg, roots_by_tag)
    by_id = collections.defaultdict(set)
    for n in mg["nodes"]:
        by_id[n.get("community")].add(n.get("repo"))
    return {
        "inputs": [r.root.name for _, r in cands],
        "direction_before": {k: {"scored": v["scored"], "reversed": v["reversed"]} for k, v in before.items()},
        "direction_after": {"scored": after["scored"], "reversed": after["reversed"],
                            "reversed_fraction": after["reversed_fraction"]},
        "orientation_equals_node_order": orientation_vs_node_order(mg),
        "stored_community_ids": len(by_id),
        "ids_shared_by_2plus_repos": sum(1 for s in by_id.values() if len(s) > 1),
    }


# -------------------------------------------------------------- 5. abstraction

def partition_metrics(code: dict, label_of: dict) -> dict:
    """How a partition of the code nodes relates to files and subsystems.
    `label_of` maps node id -> hashable community identity; every code node must
    have one (graphify gives an isolate its own singleton community)."""
    ids = list(code)
    comm = [label_of[i] for i in ids]
    file_ = [(code[i]["repo"], norm(code[i]["source_file"])) for i in ids]
    sub = [(code[i]["repo"], levels.subsystem_of(code[i]["source_file"])) for i in ids]
    files_of, subs_of, size = collections.defaultdict(set), collections.defaultdict(set), collections.Counter()
    for c, f, s in zip(comm, file_, sub):
        files_of[c].add(f)
        subs_of[c].add(s)
        size[c] += 1
    ge2 = [c for c, k in size.items() if k >= 2]
    one = [c for c in ge2 if len(files_of[c]) == 1]
    fper = sorted(len(files_of[c]) for c in ge2)
    return {
        "code_nodes": len(ids),
        "communities_with_code": len(size),
        "singleton_communities": sum(1 for k in size.values() if k == 1),
        "communities_ge2_code_nodes": len(ge2),
        "ge2_wholly_in_one_file": len(one),
        "ge2_wholly_in_one_file_fraction": len(one) / max(len(ge2), 1),
        "code_nodes_in_single_file_ge2_fraction": sum(size[c] for c in one) / max(len(ids), 1),
        "files_per_community_ge2_median": fper[len(fper) // 2] if fper else None,
        "files_per_community_ge2_mean": (sum(fper) / len(fper)) if fper else None,
        "ge2_spanning_2plus_subsystems_fraction": sum(1 for c in ge2 if len(subs_of[c]) > 1) / max(len(ge2), 1),
        "nmi_vs_file": nmi(comm, file_),
        "nmi_vs_subsystem": nmi(comm, sub),
    }


def abstraction(g: dict) -> dict:
    nodes = {n["id"]: n for n in g["nodes"]}
    deg = collections.Counter()
    for e in g["links"]:
        deg[e["source"]] += 1
        deg[e["target"]] += 1
    code = code_nodes_of(g)

    # the stored partition, once with the bare id (what a consumer of the merged
    # file sees) and once with the id namespaced by repo (what was intended)
    stored = partition_metrics(code, {i: cid(n) for i, n in code.items()})
    stored_raw = partition_metrics(code, {i: n["community"] for i, n in code.items()})

    # locality of dependency edges
    loc, loc_calls = collections.Counter(), collections.Counter()
    for e in g["links"]:
        if e["relation"] not in DEPENDENCY:
            continue
        a, b = code.get(e["source"]), code.get(e["target"])
        if not a or not b:
            continue
        fa, fb = norm(a["source_file"]), norm(b["source_file"])
        kind = ("intra-file" if fa == fb else
                "cross-file, same subsystem" if levels.subsystem_of(fa) == levels.subsystem_of(fb)
                else "cross-subsystem")
        loc[kind] += 1
        if e["relation"] == "calls":
            loc_calls[kind] += 1

    # what each (namespaced) community is named after: its highest-degree member
    members = collections.defaultdict(list)
    for i, n in nodes.items():
        members[cid(n)].append(i)
    hub_kind, hub_is_test = collections.Counter(), 0
    for ms in members.values():
        hub = min(ms, key=lambda i: (-deg[i], i))
        hub_kind[shape(nodes[hub])] += 1
        hub_is_test += is_test_path(nodes[hub].get("source_file") or "")

    # layer mixing: test and production code in one community
    big = [c for c, ms in members.items() if len(ms) >= 10]
    mixed = 0
    for c in big:
        flags = {is_test_path(nodes[i].get("source_file") or "")
                 for i in members[c] if nodes[i].get("_origin") == "ast" and nodes[i].get("source_file")}
        mixed += (len(flags) == 2)
    code_nodes_test = sum(is_test_path(n["source_file"]) for n in code.values())

    # god nodes among code nodes: all edges vs dependency edges only
    dep_deg = collections.Counter()
    for e in g["links"]:
        if e["relation"] in DEPENDENCY and e["source"] in code and e["target"] in code:
            dep_deg[e["source"]] += 1
            dep_deg[e["target"]] += 1
    top_total = sorted(code, key=lambda i: (-deg[i], i))[:25]
    top_dep = sorted(dep_deg, key=lambda i: (-dep_deg[i], i))[:25]

    sizes = sorted((len(ms) for ms in members.values()), reverse=True)
    return {
        "communities_namespaced": len(members),
        "community_size": {"max": sizes[0], "median": sizes[len(sizes) // 2],
                           "ge100": sum(1 for s in sizes if s >= 100),
                           "singletons": sum(1 for s in sizes if s == 1)},
        "stored_partition_namespaced": stored,
        "stored_partition_as_raw_id": stored_raw,
        "dependency_edge_locality": dict(loc),
        "calls_edge_locality": dict(loc_calls),
        "community_hub_kind": dict(hub_kind.most_common()),
        "community_hub_is_test": hub_is_test,
        "communities_ge10": len(big),
        "communities_ge10_mixing_test_and_production": mixed,
        "code_nodes_in_test_files": code_nodes_test,
        "code_nodes_in_test_files_fraction": code_nodes_test / max(len(code), 1),
        "god_nodes": {
            "overlap_of_top25_total_vs_dependency_only": len(set(top_total) & set(top_dep)),
            "top_by_dependency_degree": [(nodes[i]["label"], dep_deg[i], deg[i], nodes[i].get("repo"),
                                          shape(nodes[i]), is_test_path(nodes[i].get("source_file") or ""))
                                         for i in top_dep[:12]],
            "top_by_total_degree": [(nodes[i]["label"], deg[i], dep_deg.get(i, 0), nodes[i].get("repo"),
                                     shape(nodes[i]), is_test_path(nodes[i].get("source_file") or ""))
                                    for i in top_total[:12]],
        },
    }


def partition_experiments(g: dict, cluster_fn, engine: str, keep_labels: bool = False) -> dict:
    """Re-cluster with graphify's own `cluster()` and compare with the stored one.

    Reproduction first: if `cluster()` on each repo's stored subgraph does not give
    back the stored communities, nothing below says anything about graphify. Then
    one-variable experiments on the code nodes, each run per repo (that is how the
    stored partition was made) unless the arm says otherwise:
      A        containment + dependency edges   (the structural core)
      B        dependency edges only            (containment removed)
      C        A plus the synthetic directory anchors
      A_union  A, but every repo clustered as ONE graph
    Edge attributes (weights) are carried through as stored.
    """
    import networkx as nx

    G = to_nx(g)
    code = code_nodes_of(g)
    repo_of = {n: d.get("repo") for n, d in G.nodes(data=True)}
    tags = sorted({t for t in repo_of.values()}, key=str)
    by_repo = {t: [n for n, r in repo_of.items() if r == t] for t in tags}
    anchors = {n for n, d in G.nodes(data=True) if d.get("_origin") == "directory_hierarchy"}

    # ---- reproduction of the stored partition
    repro, pooled = {}, {}
    for t in tags:
        keep = by_repo[t]
        H = G.subgraph(keep).copy()
        comms = cluster_fn(H)
        mine = {n: c for c, ms in comms.items() for n in ms}
        order = sorted(keep)
        stored_sets = collections.defaultdict(set)
        for n in keep:
            stored_sets[G.nodes[n].get("community")].add(n)
        mine_sets = {frozenset(m) for m in comms.values()}
        bare = G.subgraph([n for n in keep if n not in anchors]).copy()
        bare_mine = {n: c for c, ms in cluster_fn(bare).items() for n in ms}
        bare_order = sorted(bare_mine)
        repro[str(t)] = {
            "nodes": len(keep), "stored_communities": len(stored_sets), "reproduced_communities": len(comms),
            "nmi_stored_vs_reproduced": nmi([G.nodes[n].get("community") for n in order], [mine[n] for n in order]),
            "stored_communities_reproduced_exactly": sum(1 for s in stored_sets.values() if frozenset(s) in mine_sets),
            "nmi_if_directory_anchors_removed_first": nmi(
                [G.nodes[n].get("community") for n in bare_order], [bare_mine[n] for n in bare_order]),
        }
        for n in keep:
            pooled[n] = (t, mine[n])

    # ---- one-variable arms on code nodes
    def graph_of(node_set: set, relations: set):
        H = nx.Graph()
        H.add_nodes_from(node_set)
        for u, v, d in G.edges(data=True):
            if u != v and u in node_set and v in node_set and d.get("relation") in relations:
                H.add_edge(u, v, **d)
        return H

    def per_repo(H):
        label = {}
        for t in tags:
            sub = H.subgraph([n for n in by_repo[t] if n in H]).copy()
            if sub.number_of_nodes():
                for c, ms in cluster_fn(sub).items():
                    for n in ms:
                        label[n] = (t, c)
        return label

    def union(H):
        return {n: ("(one graph)", c) for c, ms in cluster_fn(H).items() for n in ms}

    code_ids = set(code)

    # Arm B strands every code node with no dependency edge as a singleton. To keep
    # the A/B comparison about edges rather than about stranded nodes, every arm is
    # also scored on just the code nodes that have at least one dependency edge.
    H_dep = graph_of(code_ids, DEPENDENCY)
    code_conn = {n: code[n] for n in code_ids if H_dep.degree(n) > 0}

    def with_connected(m: dict, label: dict) -> dict:
        c = partition_metrics(code_conn, label)
        m["connected_nodes"] = len(code_conn)
        m["connected_nmi_vs_file"] = c["nmi_vs_file"]
        m["connected_nmi_vs_subsystem"] = c["nmi_vs_subsystem"]
        return m

    repro_metrics = with_connected(partition_metrics(code, {i: pooled[i] for i in code}), pooled)
    arms = {}
    for name, node_set, rels, scope in (
            ("A", code_ids, CONTAINMENT | DEPENDENCY, per_repo),
            ("B", code_ids, DEPENDENCY, per_repo),
            ("C", code_ids | anchors, CONTAINMENT | DEPENDENCY | {"contained_in"}, per_repo),
            ("A_union", code_ids, CONTAINMENT | DEPENDENCY, union)):
        t0 = time.time()
        H = graph_of(node_set, rels)
        label = scope(H)
        m = with_connected(partition_metrics(code, label), label)
        m["code_nodes_with_no_edge_in_arm"] = sum(1 for n in code_ids if H.degree(n) == 0)
        m["edges"] = H.number_of_edges()
        m["seconds"] = round(time.time() - t0, 1)
        arms[name] = m
    out = {
        "engine": engine,
        "reproduction_per_repo": repro,
        "reproduced_partition": repro_metrics,
        "arms": arms,
    }
    if keep_labels:                      # for run-to-run comparison by the parent process
        out["reproduced_labels"] = {n: list(v) for n, v in pooled.items()}
    return out


def _spread(vals: list) -> dict | None:
    vals = [v for v in vals if v is not None]
    return {"mean": sum(vals) / len(vals), "min": min(vals), "max": max(vals)} if vals else None


def run_replicates(merged_path: Path, home: Path, n: int) -> dict:
    """Run `partition_experiments` in `n` fresh processes, each with its own
    PYTHONHASHSEED, and report the spread.

    graphify's `cluster()` seeds Louvain (seed=42) but its result still depends on
    the interpreter's string-hash order, so the *same* graph gives different
    partitions in different processes. Any difference between two arms smaller
    than that spread cannot be told apart from noise, and the spread is itself a
    finding about how well-defined "a community" is."""
    import itertools
    root = Path(__file__).resolve().parents[1]
    runs = []
    with tempfile.TemporaryDirectory() as td:
        for seed in range(n):
            out, t0 = Path(td) / f"r{seed}.json", time.time()
            proc = subprocess.run(
                [sys.executable, "-u", "-m", "code_intelligence.audit_graphify_graph", "--experiments-only",
                 "--merged", str(merged_path), "--graphify-home", str(home), "--out", str(out)],
                cwd=root, env=dict(os.environ, PYTHONHASHSEED=str(seed)),
                capture_output=True, text=True, timeout=1800)
            if proc.returncode != 0 or not out.exists():
                return {"skipped": f"replicate {seed} failed: {proc.stderr[-400:]}"}
            runs.append(json.loads(out.read_text(encoding="utf-8")))
            print(f"   replicate {seed} (PYTHONHASHSEED={seed}) {time.time() - t0:.0f}s", flush=True)

    keys = ("communities_ge2_code_nodes", "ge2_wholly_in_one_file_fraction", "files_per_community_ge2_median",
            "files_per_community_ge2_mean", "ge2_spanning_2plus_subsystems_fraction", "nmi_vs_file",
            "nmi_vs_subsystem", "connected_nmi_vs_file", "connected_nmi_vs_subsystem")
    agg = lambda pick: {k: _spread([pick(r)[k] for r in runs]) for k in keys}  # noqa: E731
    arms = {}
    for name in runs[0]["arms"]:
        arms[name] = agg(lambda r, name=name: r["arms"][name])
        arms[name]["code_nodes_with_no_edge_in_arm"] = runs[0]["arms"][name]["code_nodes_with_no_edge_in_arm"]
        arms[name]["edges"] = runs[0]["arms"][name]["edges"]

    tags = list(runs[0]["reproduction_per_repo"])
    repro, stability = {}, {}
    for tag in tags:
        rr = [r["reproduction_per_repo"][tag] for r in runs]
        repro[tag] = {
            "nodes": rr[0]["nodes"], "stored_communities": rr[0]["stored_communities"],
            "reproduced_communities": _spread([x["reproduced_communities"] for x in rr]),
            "nmi_stored_vs_reproduced": _spread([x["nmi_stored_vs_reproduced"] for x in rr]),
            "stored_communities_reproduced_exactly_fraction": _spread(
                [x["stored_communities_reproduced_exactly"] / max(x["stored_communities"], 1) for x in rr]),
            "nmi_if_directory_anchors_removed_first": _spread([x["nmi_if_directory_anchors_removed_first"] for x in rr]),
        }
        nodes_t = sorted(n for n, (t, _) in runs[0]["reproduced_labels"].items() if t == tag)
        nm, same = [], []
        for a, b in itertools.combinations(range(len(runs)), 2):
            la = [tuple(runs[a]["reproduced_labels"][x]) for x in nodes_t]
            lb = [tuple(runs[b]["reproduced_labels"][x]) for x in nodes_t]
            nm.append(nmi(la, lb))
            sa, sb = collections.defaultdict(set), collections.defaultdict(set)
            for x, p, q in zip(nodes_t, la, lb):
                sa[p].add(x)
                sb[q].add(x)
            fb = {frozenset(v) for v in sb.values()}
            same.append(sum(1 for v in sa.values() if frozenset(v) in fb) / max(len(sa), 1))
        stability[tag] = {"nodes": len(nodes_t), "pairs": len(nm), "nmi_between_runs": _spread(nm),
                          "communities_identical_between_runs": _spread(same)}
    return {
        "engine": runs[0]["engine"], "replicates": len(runs), "hash_seeds": list(range(len(runs))),
        "reproduction_per_repo": repro, "run_to_run_stability_per_repo": stability,
        "reproduced_partition": agg(lambda r: r["reproduced_partition"]), "arms": arms,
    }


# ------------------------------------------------------------------ 6. layering

def layering(path: Path, drop_tests: bool, granularity: str = "file") -> dict:
    """SCC condensation of the dependency digraph, quotiented to `granularity`
    ("file" or "subsystem"). The subsystem graph is the quotient of the file graph:
    an arc A -> B exists iff some file in A depends on some file in B. A quotient
    of an acyclic graph need not be acyclic, so each level has to be condensed
    on its own; running both is how this audit sees whether that happens here."""
    g = load(path)
    nodes = {n["id"]: n for n in g["nodes"]}
    adj: dict[str, set] = {}
    n_edges = 0
    for e in g["links"]:
        if e["relation"] not in DEPENDENCY:
            continue
        a, b = nodes.get(e["source"]), nodes.get(e["target"])
        if not a or not b:
            continue
        fa, fb = norm(a.get("source_file")), norm(b.get("source_file"))
        if not fa or not fb or fa == fb or ext_of(fa) not in CODE_EXTS or ext_of(fb) not in CODE_EXTS:
            continue
        if drop_tests and (is_test_path(fa) or is_test_path(fb)):
            continue
        if granularity == "subsystem":
            fa, fb = levels.subsystem_of(fa), levels.subsystem_of(fb)
            if fa == fb:
                continue
        adj.setdefault(fa, set())
        adj.setdefault(fb, set())
        if fb not in adj[fa]:
            adj[fa].add(fb)
            n_edges += 1
    sccs = tarjan(adj)
    comp_of = {f: i for i, comp in enumerate(sccs) for f in comp}
    depth: dict[int, int] = {}
    for i, comp in enumerate(sccs):           # reverse-topological: successors first
        best = 0
        for f in comp:
            for h in adj[f]:
                j = comp_of[h]
                if j != i:
                    best = max(best, depth[j])
        depth[i] = best + 1
    sizes = sorted((len(c) for c in sccs), reverse=True)
    nontrivial = [s for s in sizes if s > 1]
    layer_counts = collections.Counter(depth.values())
    return {
        "unit": granularity,
        "files": len(adj), "dependency_edges": n_edges, "sccs": len(sccs),
        "largest_scc": sizes[0] if sizes else 0,
        "largest_scc_fraction": (sizes[0] / len(adj)) if adj else None,
        "files_in_nontrivial_sccs": sum(nontrivial),
        "files_in_nontrivial_sccs_fraction": (sum(nontrivial) / len(adj)) if adj else None,
        "condensation_depth": max(depth.values()) if depth else 0,
        "sccs_per_layer": [layer_counts[k] for k in sorted(layer_counts)],
        # layer 1 = depends on nothing else in the repo; layer k = longest chain to
        # a layer-1 file has k-1 hops. Files inside one SCC share a layer.
        "layer_members": {str(k): sorted(f for f in adj if depth[comp_of[f]] == k) for k in sorted(layer_counts)},
    }


# ------------------------------------------------------------------------ main

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--merged", default=str(config.MERGED_GRAPH))
    ap.add_argument("--out", default=str(config.WORK / "graphify_audit.json"))
    ap.add_argument("--graphify-home", default=str(GRAPHIFY_HOME),
                    help="graphify's uv-tool directory (cluster.py and graphify.exe are found under it)")
    ap.add_argument("--skip-reclustering", action="store_true", help="skip the re-clustering experiments")
    ap.add_argument("--replicates", type=int, default=5,
                    help="re-clustering replicates; each runs in a fresh process with its own PYTHONHASHSEED")
    ap.add_argument("--skip-merge-repro", action="store_true", help="skip running `graphify merge-graphs`")
    ap.add_argument("--skip-clones", action="store_true", help="skip body-hash clone census")
    ap.add_argument("--experiments-only", action="store_true", help=argparse.SUPPRESS)  # replicate child
    args = ap.parse_args()

    if args.experiments_only:             # child of run_replicates(): one process, one hash seed
        fn, engine = load_cluster_fn(Path(args.graphify_home))
        res = partition_experiments(load(Path(args.merged)), fn, engine, keep_labels=True)
        Path(args.out).write_text(json.dumps(res, default=str), encoding="utf-8")
        return

    repos = config.load_repos()
    root_by_tag = {r.root.name: r.root for r in repos.values()}
    merged_path = Path(args.merged)
    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(merged_path.stat().st_mtime))
    print(f"merged graph: {merged_path}  (written {stamp})", flush=True)
    g = load(merged_path)

    report: dict = {"merged_graph": str(merged_path), "merged_graph_written": stamp}
    report["schema"] = schema(g)
    s = report["schema"]
    print(f"  {s['nodes']:,} nodes, {s['links']:,} links, directed={s['directed']}, "
          f"multigraph={s['multigraph']}", flush=True)
    print(f"  expected-but-absent node attributes: {s['expected_but_absent']}", flush=True)

    print("\n[2] direction", flush=True)
    d = {"merged_node_order": orientation_vs_node_order(g),
         "merged_truth": direction_truth(g, root_by_tag)}
    per_repo = {}
    for slug, r in repos.items():
        p = r.root / "graphify-out" / "graph.json"
        if not p.exists():
            per_repo[slug] = "graph missing"
            continue
        pg = load(p)
        per_repo[slug] = {"node_order": orientation_vs_node_order(pg),
                          "truth": direction_truth(pg, root_by_tag, default_tag=r.root.name)}
        t = per_repo[slug]["truth"]
        print(f"  per-repo {slug:<26} scored {t['scored']:>6,}  reversed {t['reversed']:>5,}", flush=True)
    d["per_repo"] = per_repo
    report["direction"] = d
    m = d["merged_truth"]
    print(f"  MERGED                      scored {m['scored']:>6,}  reversed {m['reversed']:>5,} "
          f"({m['reversed_fraction']:.1%})", flush=True)
    # like-for-like: the same repository, scored in the merged graph
    d["merged_truth_by_repo"] = {}
    for tag in sorted({n.get("repo") for n in g["nodes"] if n.get("repo")}, key=str):
        v = d["merged_truth_by_repo"][tag] = direction_truth(g, root_by_tag, only_tag=tag)
        print(f"   merged, repo {tag:<42} scored {v['scored']:>6,}  reversed {v['reversed']:>5,}", flush=True)

    print("\n[3] symbols", flush=True)
    report["symbols"] = symbols(g, root_by_tag, not args.skip_clones)
    sy = report["symbols"]
    print(f"  nodes sharing a label: {sy['nodes_sharing_a_label']:,} ({sy['nodes_sharing_a_label_fraction']:.1%}); "
          f"external stubs {sy['external_stubs']:,} ({sy['external_stub_fraction']:.1%}); "
          f"data/prose keys {sy['data_or_prose_keys_below_file']:,} ({sy['data_or_prose_keys_fraction']:.1%})", flush=True)
    if "clones" in sy:
        c = sy["clones"]
        print(f"  clones: {c['redundant_nodes']:,} of {c['function_nodes']:,} function nodes "
              f"({c['redundant_fraction']:.1%}) repeat another node's body", flush=True)

    print("\n[4] community namespace", flush=True)
    report["community_namespace"] = ns = community_namespace(g, repos)
    print(f"  stored ids {ns['stored_ids']:,}  namespaced (repo, id) {ns['namespaced_communities']:,}  "
          f"ids shared by >=2 repos {ns['ids_shared_by_2plus_repos']:,} "
          f"({ns['ids_shared_by_2plus_repos_fraction']:.1%})  edges crossing repos {ns['edges_crossing_repos']:,}", flush=True)
    for tag, v in ns["provenance_vs_per_repo_graph"].items():
        print(f"   vs per-repo graph  {tag:<42} {v}", flush=True)
    if not args.skip_merge_repro:
        print("  merge-graphs repro on the two smallest per-repo graphs...", flush=True)
        report["merge_repro"] = mr = merge_repro(repos, root_by_tag, Path(args.graphify_home))
        print(f"   {mr}", flush=True)

    print("\n[5] abstraction", flush=True)
    report["abstraction"] = a = abstraction(g)
    for k in ("stored_partition_as_raw_id", "stored_partition_namespaced"):
        v = a[k]
        print(f"  {k:<28} communities>=2 {v['communities_ge2_code_nodes']:>5,}  "
              f"one-file {v['ge2_wholly_in_one_file_fraction']:.1%}  NMI(file)={v['nmi_vs_file']:.3f}  "
              f"NMI(subsys)={v['nmi_vs_subsystem']:.3f}", flush=True)
    if not args.skip_reclustering:
        print(f"  re-clustering, {args.replicates} replicates (one process, one PYTHONHASHSEED each)...", flush=True)
        report["partition_experiments"] = pe = run_replicates(merged_path, Path(args.graphify_home), args.replicates)
        if "skipped" in pe:
            print(f"   {pe['skipped']}", flush=True)
        else:
            print(f"  engine: {pe['engine']}", flush=True)
            rng = lambda s, f="{:.3f}": f"{f.format(s['mean'])} [{f.format(s['min'])}-{f.format(s['max'])}]"  # noqa: E731
            for tag, v in pe["reproduction_per_repo"].items():
                st = pe["run_to_run_stability_per_repo"][tag]
                print(f"   {tag:<42} stored-vs-reproduced NMI {rng(v['nmi_stored_vs_reproduced'])}   "
                      f"run-vs-run NMI {rng(st['nmi_between_runs'])}   "
                      f"identical communities run-vs-run {st['communities_identical_between_runs']['mean']:.0%}", flush=True)
            for k, v in {"reproduced": pe["reproduced_partition"], **pe["arms"]}.items():
                print(f"   {k:<11} comms>=2 {v['communities_ge2_code_nodes']['mean']:>7.0f}  "
                      f"one-file {v['ge2_wholly_in_one_file_fraction']['mean']:.1%}  "
                      f"files/comm mean {v['files_per_community_ge2_mean']['mean']:.2f}  "
                      f"NMI(file) {rng(v['nmi_vs_file'])}  NMI(subsys) {rng(v['nmi_vs_subsystem'])}  "
                      f"[dependency-connected nodes only: file {rng(v['connected_nmi_vs_file'])} "
                      f"subsys {rng(v['connected_nmi_vs_subsystem'])}]", flush=True)

    print("\n[6] layering (per-repo graphs; direction verified there)", flush=True)
    lay = {}
    for slug, r in repos.items():
        p = r.root / "graphify-out" / "graph.json"
        if not p.exists():
            lay[slug] = "graph missing"
            continue
        lay[slug] = {"all_files": layering(p, drop_tests=False),
                     "without_tests": layering(p, drop_tests=True),
                     "subsystems_without_tests": layering(p, drop_tests=True, granularity="subsystem")}
        x, y = lay[slug]["all_files"], lay[slug]["subsystems_without_tests"]
        print(f"  {slug:<26} files {x['files']:>5,}  largest SCC {x['largest_scc']:>4,} "
              f"({(x['largest_scc_fraction'] or 0):.1%})  depth {x['condensation_depth']}   |  subsystems "
              f"{y['files']:>3}  largest SCC {y['largest_scc']:>3}  in cycles {y['files_in_nontrivial_sccs']:>3}  "
              f"depth {y['condensation_depth']}", flush=True)
    report["layering"] = lay

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(f"\nwrote {out}")


if __name__ == "__main__":
    sys.exit(main())
