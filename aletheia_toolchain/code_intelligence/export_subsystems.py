"""Compiled subsystem reports — the layer a person actually reads.

One note per file is the wrong unit for a human. `remember_me` has 947 files of
which **659 define no symbols at all**, so 70% of those notes would be empty
shells; even in a dense repository like `mark_xlviii`, a note per `__init__.py`
says nothing anyone needed written down. Atomic notes are a good *store* and a
poor *document*.

So the vault gets a hub-and-spoke shape:

    repository summary   what runs, what does not, one page
      -> subsystem report   what this part of the system is and how it connects
        -> file note        only where the file earns one

A subsystem is a directory group, which is how these codebases are actually
organised — `actions/`, `core/`, `dashboard/`. Each report answers what a person
asks before opening any file in it: what is this part for, does it run, what does
it depend on, what depends on it, and where is the risk concentrated.

**The dependency section only became possible after the slicer's cross-file call
resolution was fixed.** Before that the store held zero cross-file edges, so
"`actions/` calls into `core/` 340 times" was unanswerable and this report would
have been a list of files with no architecture in it.
"""
from __future__ import annotations

import argparse
import collections
import sqlite3
from datetime import date
from pathlib import Path

from . import config
from .describe import DocIndex, describe
from .export_components import build_name_map, fm

TODAY = date.today().isoformat()
MIN_FILES = 3


def subsystem_of(source_file: str) -> str:
    """The group a file belongs to: two directory levels, or one, or root.

    Two levels because one is too coarse for a monorepo-shaped checkout - the 780
    files under `project-Mnemosyne-main/` are not one subsystem - and three is
    finer than anyone navigates by.
    """
    parts = str(source_file).replace("\\", "/").split("/")
    if len(parts) > 2:
        return "/".join(parts[:2])
    if len(parts) > 1:
        return parts[0]
    return "(root)"


def gather(con: sqlite3.Connection, repo: str) -> dict:
    files = con.execute(
        """SELECT source_file, is_entry_point, best_date FROM nodes
           WHERE repo=? AND tier=1 AND is_dupe=0""", (repo,)).fetchall()
    slices = con.execute(
        """SELECT source_file, label, observed, risk_level, is_test, node_id,
                  source_link, start_line FROM nodes
           WHERE repo=? AND tier=2 AND is_dupe=0""", (repo,)).fetchall()

    groups: dict[str, dict] = collections.defaultdict(
        lambda: {"files": [], "slices": 0, "observed": 0, "risky": 0,
                 "tests": 0, "entries": [], "untested": 0})
    for f in files:
        g = groups[subsystem_of(f["source_file"])]
        g["files"].append(f["source_file"])
        if f["is_entry_point"]:
            g["entries"].append(f["source_file"])
    for s in slices:
        g = groups[subsystem_of(s["source_file"])]
        g["slices"] += 1
        g["observed"] += 1 if s["observed"] else 0
        g["tests"] += 1 if s["is_test"] else 0
        if s["risk_level"] in ("CRITICAL", "HIGH"):
            g["risky"] += 1
        if not s["observed"] and not s["is_test"]:
            g["untested"] += 1

    # Cross-subsystem call traffic. This is the architecture, and it is only
    # visible because cross-file call resolution works.
    traffic: dict[tuple[str, str], int] = collections.Counter()
    for r in con.execute(
            """SELECT s.source_file src, t.source_file tgt FROM edges e
               JOIN nodes s ON s.node_id=e.source_id
               JOIN nodes t ON t.node_id=e.target_id
               WHERE e.repo=? AND e.tier=2 AND s.is_dupe=0 AND t.is_dupe=0""",
            (repo,)):
        a, b = subsystem_of(r["src"]), subsystem_of(r["tgt"])
        if a != b:
            traffic[(a, b)] += 1
    return {"groups": dict(groups), "traffic": traffic}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--repo", action="append", required=True)
    args = ap.parse_args()

    con = sqlite3.connect(config.STORE_DB)
    con.row_factory = sqlite3.Row

    for slug in args.repo:
        r = config.repo(slug)
        if not r.vault_folder:
            print(f"{slug}: no vault_folder - skipped")
            continue
        out = config.VAULT_PROJECTS / r.vault_folder
        out.mkdir(parents=True, exist_ok=True)
        data = gather(con, slug)
        groups = {k: v for k, v in data["groups"].items()
                  if len(v["files"]) >= MIN_FILES}
        all_files = [f["source_file"] for f in con.execute(
            "SELECT source_file FROM nodes WHERE repo=? AND tier=1 AND is_dupe=0",
            (slug,))]
        names = build_name_map(r.display, all_files)
        doc_index = DocIndex(r.root, all_files, repo=slug)

        written = []
        for gname, g in sorted(groups.items(), key=lambda kv: -kv[1]["slices"]):
            title = f"{r.display} — {gname}"
            safe = title.replace("/", " ")
            pct = 100 * g["observed"] / max(1, g["slices"])
            code_slices = g["slices"] - g["tests"]

            # Link the Components index only when one exists. A legacy repository
            # gets subsystem reports and no per-file notes, so linking it anyway
            # would leave a dead edge in the graph view.
            has_components = (out / f"{r.display} Components.md").exists()
            related = [f"Code Intelligence - {r.display}"]
            if has_components:
                related.insert(0, f"{r.display} Components")
            b = [fm(safe, "knowledge",
                    ["subsystem", slug.replace("_", "-"), "repo-graph"],
                    related,
                    [f"{r.display} Components"] if has_components
                    else ["Code Intelligence Index"]),
                 f"# {safe}\n\n",
                 f"> [!abstract] What this is\n"
                 f"> **{len(g['files'])} files, {g['slices']:,} symbols** under "
                 f"`{gname}/`. "
                 + (f"{g['tests']:,} of those symbols are test code. "
                    if g["tests"] else "")
                 + (f"**{g['observed']:,} ({pct:.0f}%) were observed executing.**"
                    if r.traceable else
                    "This repository cannot be traced from this machine, so nothing "
                    "here is marked observed.")
                 + "\n\n"]

            if g["entries"]:
                b.append("> [!info] Entry points\n> "
                         + ", ".join(f"`{Path(e).name}`" for e in g["entries"][:8])
                         + (f" and {len(g['entries'])-8} more" if len(g["entries"]) > 8 else "")
                         + "\n\n")

            # ---- architecture: who talks to whom -------------------------
            out_edges = [(t, n) for (s_, t), n in data["traffic"].items() if s_ == gname]
            in_edges = [(s_, n) for (s_, t), n in data["traffic"].items() if t == gname]
            b.append("## How it connects\n\n")
            if out_edges or in_edges:
                b.append("| Direction | Subsystem | Calls |\n|---|---|---:|\n")
                for t, n in sorted(out_edges, key=lambda x: -x[1])[:8]:
                    b.append(f"| calls into | `{t}/` | {n:,} |\n")
                for s_, n in sorted(in_edges, key=lambda x: -x[1])[:8]:
                    b.append(f"| called by | `{s_}/` | {n:,} |\n")
                b.append("\n")
                if not out_edges:
                    b.append("It calls nothing outside itself — a leaf of the "
                             "architecture.\n\n")
                elif not in_edges:
                    b.append("Nothing outside calls into it — it is driven directly, "
                             "or it is the top of the stack.\n\n")
            else:
                b.append("_No calls cross this subsystem's boundary in either "
                         "direction. It is self-contained, or reached some way the "
                         "parser cannot see (dynamic dispatch, subprocess, config)._\n\n")

            # ---- where the attention should go ---------------------------
            b.append("## Where the risk is\n\n")
            b.append(f"- **{g['risky']:,}** symbols carry CRITICAL or HIGH "
                     f"patch-collision risk.\n")
            if r.traceable:
                b.append(f"- **{g['untested']:,}** non-test symbols were never "
                         f"observed running")
                b.append(". Untested is not unused — a script invoked by hand looks "
                         "identical from here.\n" if g["untested"] else ".\n")

            # ---- the files worth opening ---------------------------------
            ranked = con.execute("""
                SELECT n.source_file,
                  (SELECT COUNT(*) FROM nodes s WHERE s.repo=n.repo AND s.tier=2
                     AND s.is_dupe=0 AND s.source_file=n.source_file) slices,
                  (SELECT COUNT(*) FROM nodes s WHERE s.repo=n.repo AND s.tier=2
                     AND s.is_dupe=0 AND s.source_file=n.source_file
                     AND s.observed=1) obs
                FROM nodes n WHERE n.repo=? AND n.tier=1 AND n.is_dupe=0""",
                (slug,)).fetchall()
            mine = [x for x in ranked if subsystem_of(x["source_file"]) == gname]
            mine.sort(key=lambda x: -x["slices"])
            # A purpose per row turns this from an inventory into a contents
            # page: the reader picks the file they want without opening any.
            b.append("\n## Files\n\n| File | What it is for | Symbols | Observed |\n"
                     "|---|---|---:|---:|\n")
            for x in mine[:20]:
                # Link only where a note was actually written. A file that
                # earned no note still belongs in this table - it is part of the
                # subsystem - but as plain text, not a link into nothing.
                link = names.get(x["source_file"])
                cell = (f"[[{link}]]" if link and (out / f"{link}.md").exists()
                        else f"`{Path(x['source_file']).name}`")
                d = describe(r.root, x["source_file"], slug, index=doc_index)
                why = (d["text"] or "").replace("|", "\\|")[:110] or "_not stated_"
                # A tick marks a purpose a person stood behind, so the reader can
                # see at a glance which rows are asserted and which are quotations
                # a heuristic chose.
                mark = " ✔" if d["status"] == "confirmed" else ""
                b.append(f"| {cell} | {why}{mark} | {x['slices']} | {x['obs']} |\n")
            if len(mine) > 20:
                tail = (f", listed in [[{r.display} Components]]"
                        if has_components else "")
                b.append(f"\n_…and {len(mine)-20} more{tail}. Every file is in the "
                         f"store and queryable whether or not it has a note._\n")

            p = out / f"{safe}.md"
            p.write_text("".join(b), encoding="utf-8")
            written.append(p)

        print(f"{slug:<14} {len(written)} subsystem reports -> {out}")
        for w in written:
            print(f"               {w.stem}")
    con.close()


if __name__ == "__main__":
    main()
