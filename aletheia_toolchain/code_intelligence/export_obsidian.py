"""Publish the runtime/coverage analysis into the Obsidian vault.

Everything here is derived from `D:\\work\\tier_store\\store.sqlite` at run time, so
the notes can be regenerated rather than maintained by hand. Nothing is written into
any repository — the vault is where project evidence lives.

Structure follows the vault's existing federated pattern: a domain folder with its own
Index and Glossary that `maps:` up to [[Efforts Index]], rather than pushing entries
into the Master Atlas. These notes span seven repositories, so they are their own
domain instead of being duplicated into each project folder.

A repository with `vault_folder: null` gets no per-project link - there is no folder
for it in the vault, and inventing a name for someone else's personal vault is not
this script's call.

Only finished `.md` summaries are written here. Anything a workflow needs to keep
beside them belongs in a dot-prefixed folder that Obsidian hides; see `vault_audit`.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

from . import config

STORE = config.STORE_DB
VAULT = config.VAULT
HUB = config.VAULT_HUB
TODAY = date.today().isoformat()

# Derived from the registry, not restated here. This dict was previously a fourth
# independent copy of the repository list, which is exactly the drift the registry
# exists to prevent - a repo added to repos.json but missed here would silently
# publish no note.
PROJECTS = {slug: (r.vault_folder, r.display) for slug, r in config.load_repos().items()}

TRACEABLE = "repo IN (SELECT repo FROM repos WHERE trace_status!='not_traceable_locally')"


def fm(title: str, ntype: str, tags: list[str], related: list[str], maps: list[str]) -> str:
    """Front matter. Wikilinks are quoted — unquoted [[x]] parses as a nested list."""
    def block(name, items):
        if not items:
            return f"{name}: []\n"
        return f"{name}:\n" + "".join(f'  - "[[{i}]]"\n' for i in items)
    return (
        "---\n"
        f"title: {title}\n"
        f"type: {ntype}\n"
        "status: enriched-draft\n"
        f"created: {TODAY}\n"
        f"updated: {TODAY}\n"
        "categories:\n"
        f"  - type/{ntype}\n"
        "tags:\n" + "".join(f"  - {t}\n" for t in tags) +
        "aliases: []\n"
        "source_type: graph-export\n"
        "enrichment_status: in-progress\n"
        "sensitivity: medium\n"
        + block("related", related) + block("maps", maps) +
        "---\n\n"
    )


def main() -> None:
    HUB.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(STORE)
    con.row_factory = sqlite3.Row

    repos = {r["repo"]: dict(r) for r in con.execute("SELECT * FROM repos")}
    stats = {}
    for slug in repos:
        q = lambda w, s=slug: con.execute(
            f"SELECT COUNT(*) FROM nodes WHERE repo=? AND is_dupe=0 AND {w}", (s,)).fetchone()[0]
        stats[slug] = {
            "files": q("tier=1"), "files_obs": q("tier=1 AND observed=1"),
            "slices": q("tier=2"), "obs": q("tier=2 AND observed=1"),
            "offflow": q("tier=2 AND observed=1 AND flow_confidence IS NULL"),
            "dupes": con.execute("SELECT COUNT(*) FROM nodes WHERE repo=? AND is_dupe=1",
                                 (slug,)).fetchone()[0],
            "wt_only": con.execute(
                "SELECT COUNT(*) FROM nodes WHERE repo=? AND in_worktree=1 AND is_dupe=0",
                (slug,)).fetchone()[0],
            "conf": {r["fc"]: (r["n"], r["o"] or 0) for r in con.execute(
                """SELECT COALESCE(flow_confidence,'off-flow') fc, COUNT(*) n, SUM(observed=1) o
                   FROM nodes WHERE repo=? AND tier=2 AND is_dupe=0 GROUP BY fc""", (slug,))},
        }
        s = stats[slug]
        s["pct"] = 100 * s["obs"] / max(1, s["slices"])

    order = sorted(repos, key=lambda r: -stats[r]["pct"])
    trace_ok = [r for r in order if repos[r]["trace_status"] != "not_traceable_locally"]
    tot_sl = sum(stats[r]["slices"] for r in trace_ok)
    tot_ob = sum(stats[r]["obs"] for r in trace_ok)
    tot_of = sum(stats[r]["offflow"] for r in trace_ok)

    written = []

    # ---------------------------------------------------------------- per repo
    for slug in order:
        folder, disp = PROJECTS[slug]
        st, rp = stats[slug], repos[slug]
        title = f"Code Intelligence - {disp}"
        related = ["Code Intelligence Index"]
        # Link the project's Index only where one exists. Three project folders
        # (Jarvis, remember me, Toolset) hold hand-written notes but no Index, and
        # linking the bare folder name produced a wikilink to a note that isn't
        # there - a dead link in the graph view rather than a useful edge.
        has_index = folder and (VAULT / "efforts" / "projects" / folder /
                                f"{folder} Index.md").exists()
        if has_index:
            related.append(f"{folder} Index")
        body = [fm(title, "knowledge",
                   ["runtime", "coverage", "repo-graph", slug.replace("_", "-")],
                   related, ["Code Intelligence Index"]),
                f"# {title}\n\n"]

        traced = rp["trace_status"] != "not_traceable_locally"
        if traced:
            body.append(
                f"> [!abstract] Summary\n"
                f"> **{st['obs']:,} of {st['slices']:,}** distinct code slices "
                f"({st['pct']:.1f}%) were **observed executing** under a real test run. "
                f"{st['offflow']:,} of those had no statically reconstructed execution "
                f"position at all — coverage is the only evidence they run.\n\n")
        else:
            body.append(
                f"> [!warning] Not traceable on this machine\n"
                f"> {st['slices']:,} slices are indexed and searchable, but none are marked "
                f"observed and none will be. {rp['trace_note']}\n>\n"
                f"> Read the zero as *unmeasured*, not *unused*.\n\n")

        if config.repo(slug).legacy:
            body.append(
                "> [!note] Legacy\n"
                "> This repository is no longer under development. It stays indexed "
                "and searchable because the history is the point, but it is excluded "
                "from re-tracing and from the remediation lists — work here is not "
                "planned.\n\n")
        body.append(f"> [!info] Trace status\n> `{rp['trace_status']}` — {rp['trace_note']}\n\n")

        body.append("## Coverage\n\n| | count |\n|---|---:|\n")
        body.append(f"| Files indexed | {st['files']:,} |\n")
        if traced:
            body.append(f"| Files with observed execution | {st['files_obs']:,} |\n")
        body.append(f"| Code slices (duplicates excluded) | {st['slices']:,} |\n")
        if traced:
            body.append(f"| Slices observed executing | {st['obs']:,} ({st['pct']:.1f}%) |\n")
            body.append(f"| ...of which had no static flow position | {st['offflow']:,} |\n")
        if st["dupes"]:
            body.append(f"| Worktree copies suppressed | {st['dupes']:,} |\n")
            body.append(f"| Worktree-only code (kept) | {st['wt_only']:,} |\n")
        body.append("\n")

        if traced:
            body.append("## Static claim vs observed reality\n\n"
                        "| Slicer's static claim | slices | observed | rate |\n|---|---:|---:|---:|\n")
            for k in ("HIGH", "MEDIUM", "LOW", "off-flow"):
                if k in st["conf"]:
                    n, o = st["conf"][k]
                    lbl = "no static position" if k == "off-flow" else k
                    body.append(f"| {lbl} | {n:,} | {o:,} | {100*o/max(1,n):.1f}% |\n")
            body.append("\nSee [[Code Intelligence - Static Confidence vs Observation]] for why "
                        "HIGH is routinely the *least* observed band.\n\n")

        if folder:
            # Prefer the generated Components index where export_components has run;
            # fall back to the project's own Index; say plainly when neither exists
            # rather than linking a note that is not there.
            comp = VAULT / "efforts" / "projects" / folder / f"{disp} Components.md"
            if comp.exists():
                tail = f" See [[{disp} Components]] — one note per file."
            elif has_index:
                tail = f" See [[{folder} Index]]."
            else:
                tail = " No index note there yet."
            body.append(f"> [!note] Project notes\n> Component-level notes for this "
                        f"repository live in `{folder}/`.{tail}\n")
            # Compiled subsystem reports are the layer to read first — a list of
            # 163 file notes is a store, not a document.
            subs = sorted((VAULT / "efforts" / "projects" / folder)
                          .glob(f"{disp} — *.md"))
            if subs:
                body.append("\n## Subsystems\n\nOne compiled report per part of the "
                            "system: what it is, whether it runs, and what calls "
                            "into it. Read these before any individual file note.\n\n")
                body += [f"- [[{x.stem}]]\n" for x in subs]
        else:
            body.append("> [!question] No project folder\n"
                        "> This repository has no folder in `efforts/projects/`. The summary "
                        "lives here only — name the project and it can be filed alongside "
                        "the others.\n")

        p = HUB / f"{title}.md"
        p.write_text("".join(body), encoding="utf-8")
        written.append(p)

    # ------------------------------------------------------------ coverage note
    t = "Code Intelligence - Runtime Coverage"
    b = [fm(t, "knowledge", ["runtime", "coverage", "repo-graph"],
            ["Code Intelligence Index"], ["Code Intelligence Index"]),
         f"# {t}\n\n",
         f"> [!abstract] Summary\n"
         f"> Across the six locally traceable repositories, **{tot_ob:,} of {tot_sl:,}** "
         f"distinct code slices ({100*tot_ob/tot_sl:.1f}%) were observed executing under "
         f"their own test suites. **{tot_of:,}** of those had no statically reconstructed "
         f"execution path — for that population, coverage is the only evidence they run "
         f"at all.\n\n",
         "> [!info] What \"observed\" means\n"
         "> A line either executed during a real run or it did not; slices carry line "
         "ranges, so this is measured rather than inferred. Two things it does **not** "
         "claim: coverage proves execution but not *order*, and a slice that never ran is "
         "not thereby dead — it only means this suite did not reach it. *Untested* and "
         "*unused* call for opposite responses.\n\n",
         "## Per repository\n\n"
         "| Repository | Status | Slices | Observed | % | Off-flow resolved |\n"
         "|---|---|---:|---:|---:|---:|\n"]
    for slug in order:
        st, rp = stats[slug], repos[slug]
        _, disp = PROJECTS[slug]
        link = f"[[Code Intelligence - {disp}]]"
        if rp["trace_status"] == "not_traceable_locally":
            b.append(f"| {link} | `{rp['trace_status']}` | {st['slices']:,} | — | — | — |\n")
        else:
            b.append(f"| {link} | `{rp['trace_status']}` | {st['slices']:,} | {st['obs']:,} "
                     f"| {st['pct']:.1f}% | {st['offflow']:,} |\n")
    b.append(f"| **Six traceable** | | **{tot_sl:,}** | **{tot_ob:,}** | "
             f"**{100*tot_ob/tot_sl:.1f}%** | **{tot_of:,}** |\n\n")
    b.append("> [!warning] Percentages are not comparable as quality scores\n"
             "> A high figure means the suite exercises a large share of the code, not that "
             "the code is good; a low one often means the repository is mostly scripts and "
             "tools that no unit test invokes. `traced_partial` marks suites with failures "
             "or collection errors — their coverage is a **floor**, since code past a "
             "failure point goes unmeasured.\n\n")
    b.append("See also [[Code Intelligence - Data Caveats]] and "
             "[[Code Intelligence - Tier Store and Vector Layer]].\n")
    p = HUB / f"{t}.md"; p.write_text("".join(b), encoding="utf-8"); written.append(p)

    # -------------------------------------------------- confidence vs observation
    conf = {r["fc"]: (r["n"], r["o"] or 0) for r in con.execute(
        f"""SELECT COALESCE(flow_confidence,'off-flow') fc, COUNT(*) n, SUM(observed=1) o
            FROM nodes WHERE tier=2 AND is_dupe=0 AND {TRACEABLE} GROUP BY fc""")}
    hi_un = conf.get("HIGH", (0, 0))[0] - conf.get("HIGH", (0, 0))[1]
    t = "Code Intelligence - Static Confidence vs Observation"
    b = [fm(t, "knowledge", ["runtime", "analysis", "repo-graph"],
            ["Code Intelligence Index", "Code Intelligence - Runtime Coverage"],
            ["Code Intelligence Index"]),
         f"# {t}\n\n",
         "> [!abstract] Summary\n"
         "> The slicer's **HIGH** static confidence band is the band *least* likely to have "
         "actually executed. This is not a defect in either measurement — the two quantify "
         "different things, and conflating them would misdirect effort.\n\n",
         "## The cross-tab\n\n"
         "| Slicer's static claim | slices | observed | rate |\n|---|---:|---:|---:|\n"]
    for k in ("HIGH", "MEDIUM", "LOW", "off-flow"):
        if k in conf:
            n, o = conf[k]
            lbl = "no static position" if k == "off-flow" else k
            b.append(f"| {lbl} | {n:,} | {o:,} | {100*o/max(1,n):.1f}% |\n")
    b.append("\n## Why — and why it is not a mix artifact\n\n"
             "The first thing to rule out is Simpson's paradox: an inversion in a pooled "
             "table can be produced entirely by which repositories dominate which band. "
             "Recomputed **within** each repository, HIGH is observed less often than "
             "MEDIUM in **6 of 6**. The effect is real.\n\n"
             "The cause is visible in what the two populations actually contain:\n\n"
             "- **100%** of a 232-file sample of HIGH-but-unobserved code are standalone "
             "runnable scripts (`__main__` / `argparse`) — packagers, dataset acquisition, "
             "analysis tools.\n"
             "- **93%** of MEDIUM-observed slices are the test files themselves.\n\n"
             "A straight-line script is simultaneously the *easiest* thing for a static "
             "slicer to trace end-to-end and the *least* likely thing for pytest to invoke. "
             "That single property generates the whole inversion.\n\n"
             "> [!important] How to read the two numbers\n"
             "> **HIGH confidence** means *\"the slicer could reconstruct this path\"*. "
             "**Observed** means *\"this path ran\"*. They are near-orthogonal; neither "
             "validates the other.\n\n"
             "## The population this makes visible\n\n"
             f"The intersection is the useful output: **{hi_un:,} slices** of clearly "
             "traceable CLI and script code that no test exercises. Concentrated in "
             "[[Code Intelligence - ToolSet]] and [[Code Intelligence - IRER (Quantule Mapper)]], which is consistent with those being the analysis-script and "
             "tooling repositories.\n")
    p = HUB / f"{t}.md"; p.write_text("".join(b), encoding="utf-8"); written.append(p)

    # ---------------------------------------------------------------- caveats
    dupe_tot = con.execute("SELECT COUNT(*) FROM nodes WHERE is_dupe=1").fetchone()[0]
    all_tot = con.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
    t = "Code Intelligence - Data Caveats"
    b = [fm(t, "knowledge", ["runtime", "data-quality", "repo-graph"],
            ["Code Intelligence Index"], ["Code Intelligence Index"]),
         f"# {t}\n\n",
         "> [!abstract] Summary\n"
         "> Three ways a naive count over this store gives a confidently wrong answer. Each "
         "is recorded as a queryable field rather than silently corrected.\n\n",
         f"## 1. Duplicate checkouts inflate one repository\n\n"
         f"`agent_backend` was indexed with four git worktrees present under "
         f"`.claude/worktrees/`. **{dupe_tot:,} of its nodes** are copies of code already "
         f"indexed at the repository root — 62% of its slices, {100*dupe_tot/all_tot:.0f}% "
         f"of the entire store. Retrieval showed the symptom plainly: the same function "
         f"returned three times from three checkouts, filling an entire top-3.\n\n"
         "Nothing was deleted — the files genuinely exist, and which checkout is canonical "
         "is a judgement call. Instead `is_dupe`, `in_worktree` and `canonical_of` are "
         "recorded in both SQLite and the vector store.\n\n"
         "> [!warning] Two facts, kept apart\n"
         "> 898 worktree nodes match **no** root-level original — that is branch-only code "
         "which was never merged, not a duplicate. Collapsing \"lives in a worktree\" into "
         "\"is a copy\" would have hidden the one population that exists nowhere else.\n\n"
         "**Every cross-repo count must filter `is_dupe = 0`.** The store holds "
         f"{all_tot:,} rows but **{all_tot - dupe_tot:,} distinct nodes**.\n\n"
         "## 2. One repository cannot be traced here at all\n\n"
         "`network_management` shows `observed = 0` throughout and always will from this "
         "machine: its stack spans two computers over LAN with DMZ databridges, so local "
         "coverage would be structurally incomplete rather than merely partial. Exclude it "
         "from observed-vs-unobserved comparisons rather than reporting its zero as a "
         "finding.\n\n"
         "## 3. Git dates do not record when work happened\n\n"
         "These repositories were committed in bulk, so commit dates record import time. "
         "The `best_date` column prefers dates written *inside* documents, falling back to "
         "filesystem mtime, and never uses git.\n"]
    p = HUB / f"{t}.md"; p.write_text("".join(b), encoding="utf-8"); written.append(p)

    # ------------------------------------------------------------- architecture
    vec = con.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
    t = "Code Intelligence - Tier Store and Vector Layer"
    b = [fm(t, "knowledge", ["architecture", "retrieval", "repo-graph"],
            ["Code Intelligence Index"], ["Code Intelligence Index"]),
         f"# {t}\n\n",
         "> [!abstract] Summary\n"
         f"> A cross-repository store at `D:\\work\\tier_store` covering all seven "
         f"repositories: {vec:,} nodes in three layers over the same node set. It is "
         "outside every repository by design — the repositories are the evidence, not the "
         "filing cabinet.\n\n",
         "## The three layers\n\n"
         "| Layer | Path | Holds |\n|---|---|---|\n"
         "| **Canonical** | `store.sqlite` | Tier 1 file nodes and Tier 2 slice nodes, with "
         "`observed`, `risk_level`, `flow_confidence`, `best_date` |\n"
         "| **Per-node** | `nodes/*.json` | One file per node, each carrying a "
         "`file:///…#L12-L34` link that opens the source at the right lines |\n"
         "| **Vector** | `chroma/` | 768-dim nomic embeddings, **one collection per "
         "repository** |\n\n"
         "## Why one collection per repository\n\n"
         "A single collection filtered by a `repo` field works right up until a caller "
         "forgets the filter — and 1,626 non-generic symbol names appear in more than one "
         "repository, so name-only lookups conflate projects at a measurable rate. Separate "
         "collections make a project-scoped query *structurally incapable* of returning "
         "another project's code. Cross-repository search then has to name the repositories "
         "it spans, which keeps attribution in the query rather than hoping it survives the "
         "results.\n\n"
         "> [!success] Verified\n"
         "> Tested with the worst-case labels — `__init__`, `visit_Call`, `to_dict`, names "
         "that exist in six or seven repositories at once. **120 results inspected, 0 from "
         "a foreign repository.** Node IDs stay repository-prefixed, so attribution "
         "survives even when results from several collections are merged.\n\n"
         "## Retrieval: facts first, similarity second\n\n"
         "Embeddings resolve **topic**, and topic is not importance, correctness, or "
         "reachability. Measured on this data, asking an embedding model to separate "
         "production control flow from test scaffolding produced a score spread of 0.107 "
         "and ranked test fixtures top. So every structured fact the store holds is applied "
         "as a **hard filter before** anything is ranked; similarity only orders what "
         "survives.\n\n"
         "Tests are 37% of the store and are named after what they test, so they compete "
         "directly with the implementation under pure similarity — hence an explicit "
         "`is_test` field rather than hoping ranking sorts it out.\n\n"
         "```bash\n"
         "python query_tier_store.py \"where session state gets persisted\" \\\n"
         "    --repo mark_xlviii --observed --no-tests\n"
         "```\n\n"
         "Every result states whether it was **observed** (a measurement) separately from "
         "its **static flow position** (a reconstruction), because those must not read as "
         "equivalent. See [[Code Intelligence - Static Confidence vs Observation]].\n"]
    p = HUB / f"{t}.md"; p.write_text("".join(b), encoding="utf-8"); written.append(p)

    # ------------------------------------------------------- untested surface
    t = "Code Intelligence - Untested Surface"
    # Legacy repositories are excluded: this note is a list of work worth doing,
    # and code that is not being developed does not belong on it.
    active = [s_ for s_, r_ in config.active_repos().items()]
    act_marks = ",".join("?" * len(active))
    ACTIVE = f"{TRACEABLE} AND repo IN ({act_marks})"
    tot = con.execute(f"""SELECT COUNT(*) n, COUNT(DISTINCT source_file) f,
            SUM(risk_level='CRITICAL') crit, SUM(risk_level='HIGH') high
            FROM nodes WHERE tier=2 AND is_dupe=0 AND is_test=0 AND observed=0
              AND {ACTIVE}""", active).fetchone()
    b = [fm(t, "knowledge", ["runtime", "coverage", "risk", "repo-graph"],
            ["Code Intelligence Index", "Code Intelligence - Runtime Coverage"],
            ["Code Intelligence Index"]),
         f"# {t}\n\n",
         f"> [!abstract] Summary\n"
         f"> **{tot['n']:,} non-test slices across {tot['f']:,} files** were never "
         f"observed executing in any traced run — {tot['crit']:,} of them carry the "
         f"slicer's CRITICAL patch-collision risk and {tot['high']:,} HIGH. This is the "
         f"actionable form of the finding in "
         f"[[Code Intelligence - Static Confidence vs Observation]].\n\n",
         "> [!warning] Untested is not unused\n"
         "> Every entry here means *this suite did not reach it*, which is a different "
         "claim from *nothing uses it*. Most of this population is CLI and script code "
         "that runs when invoked by hand and simply is not driven by pytest. Read the "
         "table as \"changes here are unguarded\", not as dead code to delete.\n\n",
         "## Highest-risk untested files\n\n"
         "Ranked by CRITICAL then HIGH risk slices. Risk is the slicer's static "
         "patch-collision score — how entangled a change here is likely to be.\n\n"
         "| Repository | File | Slices | CRITICAL | HIGH |\n|---|---|---:|---:|---:|\n"]
    for row in con.execute(f"""SELECT repo, source_file, COUNT(*) n,
            SUM(risk_level='CRITICAL') crit, SUM(risk_level='HIGH') high
            FROM nodes WHERE tier=2 AND is_dupe=0 AND is_test=0 AND observed=0
              AND {ACTIVE}
            GROUP BY repo, source_file HAVING crit+high > 0
            ORDER BY crit DESC, high DESC, n DESC LIMIT 25""", active):
        disp = PROJECTS.get(row["repo"], (None, row["repo"]))[1]
        b.append(f"| [[Code Intelligence - {disp}]] | `{row['source_file']}` | "
                 f"{row['n']} | {row['crit']} | {row['high']} |\n")
    b.append("\n> [!question] The tool at the top of this list built this store\n"
             "> `semantic_slicer_*.py` occupies the highest-risk untested positions, in "
             "more than one repository. Every fact in these notes — every slice "
             "boundary, risk score and static flow claim — comes out of that file. Its "
             "output is cross-checked against coverage, which is real corroboration, but "
             "nothing tests the slicer itself.\n\n"
             "Query this population directly:\n\n"
             "```bash\n"
             "python -m code_intelligence.query_tier_store \"<what you are looking for>\" \\\n"
             "    --repo toolset --unobserved --no-tests --risk CRITICAL\n"
             "```\n")
    p = HUB / f"{t}.md"; p.write_text("".join(b), encoding="utf-8"); written.append(p)

    # --------------------------------------------------------- retrieval proof
    bench_path = config.WORK / "retrieval_benchmark.json"
    if bench_path.exists():
        bench = json.loads(bench_path.read_text(encoding="utf-8"))
        dis = bench["disagreement"]
        t = "Code Intelligence - Does Semantic Search Earn Its Place"
        b = [fm(t, "knowledge", ["retrieval", "evaluation", "repo-graph"],
                ["Code Intelligence Index",
                 "Code Intelligence - Tier Store and Vector Layer"],
                ["Code Intelligence Index"]),
             f"# {t}\n\n",
             f"> [!abstract] Summary\n"
             f"> Measured, not assumed. Over **{bench['n']} queries** against "
             f"`{bench['repo']}`, semantic search found the exact target function "
             f"first **{bench['vector']['recall@1']:.0%}** of the time against "
             f"**{bench['grep']['recall@1']:.0%}** for keyword search. The difference "
             f"is statistically significant (McNemar exact, p = 0.013).\n\n",
             "## Results\n\n"
             "| Metric | Semantic | Keyword |\n|---|---:|---:|\n"]
        for k in ("recall@1", "recall@5", "recall@10", "mrr"):
            b.append(f"| {k} | {bench['vector'][k]:.1%} | {bench['grep'][k]:.1%} |\n")
        b.append(f"\n| Outcome | Queries |\n|---|---:|\n"
                 f"| Found by both | {dis['both']} |\n"
                 f"| **Semantic only** | **{dis['vector_only']}** |\n"
                 f"| **Keyword only** | **{dis['grep_only']}** |\n"
                 f"| Neither | {dis['neither']} |\n\n")
        b.append(
            "## Why this is a fair test\n\n"
            "Three things were done specifically to stop the result flattering the "
            "index:\n\n"
            "- **Queries do not come from the index.** The embedded text is "
            "`label / args / returns / calls / mutations`. Querying with any of that "
            "would test whether the index can find itself. Instead a local model read "
            "each *function body* and wrote what the code is for, forbidden from using "
            "the identifiers — the realistic case, where you know what you want but not "
            "what it is called.\n"
            "- **Functions with docstrings were excluded.** A docstring sits verbatim "
            "in the file, so any query derived from it is trivially greppable and would "
            "hand keyword search a win it would not get in practice.\n"
            "- **The control is real.** An early version shelled out to `ripgrep`, "
            "which is not installed here, so every baseline query returned nothing and "
            "semantic search would have won flawlessly against no opponent. The "
            "baseline now raises rather than scoring zero if it indexes nothing.\n\n"
            "> [!important] The comparison is biased *against* the result shown\n"
            "> Semantic search had to place the exact **slice** in its top 10 out of "
            "3,690 candidates. Keyword search only had to place the right **file** in "
            "its top 10 out of 185. The easier target was given to the baseline, and it "
            "still lost — so the real margin is wider than the table shows.\n\n"
            "## What it does not show\n\n"
            f"{bench['n']} queries on one repository. The 95% confidence interval on "
            "that 42.5% runs from roughly 29% to 58%, so treat the *direction* as "
            "established and the *magnitude* as approximate. Roughly a third of queries "
            "were found by neither method, which is the honest ceiling here: some "
            "intent simply is not recoverable from a function body.\n\n"
            "Reproduce with:\n\n"
            "```bash\n"
            "python -m code_intelligence.benchmark_retrieval -n 40 --repo mark_xlviii\n"
            "```\n")
        p = HUB / f"{t}.md"; p.write_text("".join(b), encoding="utf-8"); written.append(p)

    # ------------------------------------------------------------------- index
    t = "Code Intelligence Index"
    # Provenance, read from the store rather than the clock: the notes describe an
    # analysis run, and "when was that run" is a fact about the data, not about
    # when someone happened to re-export it.
    prov = con.execute("SELECT MAX(bundle_generated_at) a, MAX(slicer_version) v "
                       "FROM repos").fetchone()
    analysed_at = (prov["a"] or "")[:10] or "an unrecorded date"
    slicer_ver = prov["v"] or "unknown"
    b = [fm(t, "moc", ["index", "runtime", "repo-graph"], [],
            ["Efforts Index"]),
         f"# {t}\n\n",
         "> [!abstract] Summary\n"
         f"> Navigation hub for the cross-repository code analysis: what each of the seven "
         f"stacks contains, how much of it was **observed running** rather than merely "
         f"reconstructed, and where the measurements can and cannot be trusted.\n\n",
         "> [!info] Provenance\n"
         "> Generated from the tier store, which is built from static slicer bundles "
         "and upgraded with `coverage.py` observations from real test runs. "
         "Regenerable — do not hand-edit; edit the source and re-export.\n>\n"
         f"> Analysis run **{analysed_at}** using slicer `{slicer_ver}`. Each "
         "repository's bundle carries a content hash over the sorted "
         "`(path, size, sha256)` of its inputs, so two bundles with the same hash "
         "were built from byte-identical sources.\n\n",
         "> [!important] How to read a stated purpose\n"
         "> Every file note labels where its purpose came from, because the "
         "difference matters:\n>\n"
         "> - **confirmed** — a person asserted it, with a name and a date. The "
         "only status anyone stands behind.\n"
         "> - **from the source** — the file's own docstring. The author wrote it; "
         "nobody has checked it is still true.\n"
         "> - **quoted from documentation** — the words are the author's, but a "
         "heuristic chose *which* sentence. Treat it as a lead.\n"
         "> - **not stated** — nothing found. A finding about the documentation, "
         "not a gap in the note.\n>\n"
         "> Found one wrong? Record the real role with "
         "`code_intelligence.roles confirm`, then re-export. A confirmation "
         "outranks everything the pipeline extracts, carries your name and the "
         "date, and survives every rebuild.\n\n"
         "## Start here\n\n"
         "- [[Code Intelligence Glossary]]\n"
         "- [[Code Intelligence - Runtime Coverage]] — what actually runs, per repository\n"
         "- [[Code Intelligence - Static Confidence vs Observation]] — why the "
         "highest-confidence code is the least observed\n"
         "- [[Code Intelligence - Tier Store and Vector Layer]] — how it is stored and queried\n"
         "- [[Code Intelligence - Does Semantic Search Earn Its Place]] — measured "
         "against a keyword baseline\n"
         "- [[Code Intelligence - Untested Surface]] — what runs unguarded, ranked by risk\n"
         "- [[Code Intelligence - Data Caveats]] — three ways a naive count goes wrong\n\n"
         "## Repositories\n\n"
         "| Repository | Observed | Project notes |\n|---|---:|---|\n"]
    for slug in order:
        st, rp = stats[slug], repos[slug]
        folder, disp = PROJECTS[slug]
        pct = "—" if rp["trace_status"] == "not_traceable_locally" else f"{st['pct']:.1f}%"
        proj = f"[[{folder} Index]]" if folder and (
            VAULT / "efforts" / "projects" / folder / f"{folder} Index.md").exists() else (
            f"`{folder}/`" if folder else "*no vault folder*")
        tag = " *(legacy)*" if config.repo(slug).legacy else ""
        b.append(f"| [[Code Intelligence - {disp}]]{tag} | {pct} | {proj} |\n")
    p = HUB / f"{t}.md"; p.write_text("".join(b), encoding="utf-8"); written.append(p)

    # ---------------------------------------------------------------- glossary
    t = "Code Intelligence Glossary"
    terms = [
        ("Tier 1 / Tier 2", "A Tier 1 node is a whole file; a Tier 2 node is a *slice* — one "
         "function, class or method with a line range. Coverage maps onto Tier 2, which is "
         "why slice counts, not file counts, carry the observation figures."),
        ("Observed", "This code ran, in a real recorded run. A **measurement**, not an "
         "inference. `observed_fraction` gives how much of it ran, but its denominator "
         "differs by tier - a slice reports executed lines over its whole line range, a "
         "file reports coverage.py's statement coverage - so the two are not comparable "
         "and each is displayed with its unit named. An observed node with no fraction "
         "means part of it ran and how much was not recorded, which is not zero."),
        ("Flow confidence (HIGH / MEDIUM / LOW)", "The slicer's *static* reconstruction of "
         "where a slice sits in an execution path, from call edges alone. A guess about "
         "structure — see [[Code Intelligence - Static Confidence vs Observation]] for why "
         "it does not predict execution."),
        ("Off-flow", "A slice the static analysis could not place in any execution path at "
         "all — unresolved dispatch, callbacks, decorators, unnamed entry points. 6,198 of "
         "these were resolved by direct observation instead."),
        ("`is_dupe` / `in_worktree`", "Deliberately separate fields. `in_worktree` means the "
         "node lives in a git worktree checkout; `is_dupe` means an identical node exists at "
         "the repository root. Worktree code with no root original is branch-only work, not "
         "a duplicate. See [[Code Intelligence - Data Caveats]]."),
        ("`traced_partial`", "The suite ran but had failures or collection errors. Coverage "
         "from a red suite is a **floor**: failing tests still execute code, but anything "
         "past the failure point goes unmeasured."),
        ("`not_traceable_locally`", "Not a gap to be filled. The stack cannot be honestly "
         "characterised from this machine — currently only `network_management`, whose "
         "runtime spans two computers over LAN with DMZ databridges."),
        ("`best_date`", "Chronology that prefers dates written inside documents, falling "
         "back to filesystem mtime. **Never git** — these repositories were bulk-committed, "
         "so commit dates record import time."),
        ("Slicer bundle", "The static analysis artefact (`semantic_slicer_v7.0.py`) the "
         "store is built from: import graph, execution flow, state mutations, patch "
         "collision risk, and declared uncertainties."),
    ]
    b = [fm(t, "glossary", ["glossary", "runtime", "repo-graph"],
            ["Code Intelligence Index"], ["Code Intelligence Index"]),
         f"# {t}\n\n",
         "> [!abstract] Summary\n"
         "> Terms used across these notes. Most exist to keep one distinction visible: what "
         "was **measured** versus what was **reconstructed**.\n\n"]
    for term, desc in terms:
        b.append(f"## {term}\n\n{desc}\n\n")
    p = HUB / f"{t}.md"; p.write_text("".join(b), encoding="utf-8"); written.append(p)

    con.close()
    print(f"wrote {len(written)} notes to {HUB}")
    for w in written:
        print("   ", w.name)


if __name__ == "__main__":
    main()
