"""Per-file component notes: what a file is, how it connects, and whether it runs.

One note per source file, answering the five things worth knowing before you open
it:

    the file        identity, path, when it was last touched, how big
    its role        derived from graph position - entry point, hub, leaf, internal
    its connections what it imports from this repo, and what imports it
    its IO          state it mutates, what it calls outward, declared side effects
    its context     whether it was *observed running*, and how much of it

That last one is what a static export cannot give you and is usually the question
actually being asked. A file that imports cleanly and looks central but has never
been observed executing is a different thing from one the suite drives constantly,
and only runtime evidence separates them.

Roles are **derived, never invented**. Every claim here traces to a measurement or
a graph property; nothing is a model's impression of what the code seems to do.
Where evidence is absent the note says so rather than filling the space.

    python -m code_intelligence.export_components --repo mark_xlviii
    python -m code_intelligence.export_components --repo toolset --repo mark_xlviii
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import date
from pathlib import Path

from . import config, levels
from .describe import DocIndex, describe
from .doc_classes import CLASS_NOTE

TODAY = date.today().isoformat()
MAX_LIST = 25


def fm(title: str, ntype: str, tags: list[str], related: list[str],
       maps: list[str], extra: dict | None = None) -> str:
    def block(name, items):
        if not items:
            return f"{name}: []\n"
        return f"{name}:\n" + "".join(f'  - "[[{i}]]"\n' for i in items)
    return ("---\n"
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
            # Extra keys carry the epistemic status of the note's claims, so a
            # vault query can separate what a person asserted from what the
            # pipeline derived without reading the prose.
            + "".join(f"{k}: {v}\n" for k, v in (extra or {}).items())
            + block("related", related) + block("maps", maps) + "---\n\n")


def build_name_map(display: str, source_files: list[str]) -> dict[str, str]:
    """Map each source path to a unique, wikilink-safe note title.

    A note is named for its file, not its full path, because `/` is a folder
    separator in a wikilink and an illegal filename character. Basenames are not
    unique though: mark_xlviii has **seven** `__init__.py` files and toolset has
    four, plus real collisions like `manifest_doctor.py` existing both in place and
    under `_quarantine/`. Naming on basename alone would have silently collapsed
    seven files into one note - no error, just six files quietly missing.

    So each colliding name grows leftward through its parent directories until it
    is unique, and only as far as needed. Segments join with a space because that
    survives both the filesystem and the wikilink parser.
    """
    groups: dict[str, list[str]] = {}
    for sf in source_files:
        groups.setdefault(Path(sf).name, []).append(sf)

    names: dict[str, str] = {}
    for base, paths in groups.items():
        if len(paths) == 1:
            names[paths[0]] = f"{display} - {base}"
            continue
        for depth in range(1, 8):
            trial = {}
            for sf in paths:
                parts = Path(sf).parts
                trial[sf] = " ".join(parts[max(0, len(parts) - depth - 1):])
            if len(set(trial.values())) == len(paths):
                for sf, stem in trial.items():
                    names[sf] = f"{display} - {stem}"
                break
        else:
            # Two paths identical for eight levels is not something to paper over
            # with a guess; a stable short digest keeps them distinct and traceable.
            import hashlib
            for sf in paths:
                h = hashlib.sha1(sf.encode()).hexdigest()[:6]
                names[sf] = f"{display} - {base} ({h})"
    return names


def resolve_imports(imports: list[str], by_path: dict[str, str]) -> list[str]:
    """Map dotted module names onto files that actually exist in this repository.

    The slicer records imports as written (`orchestrator.memory.snapshots`), which
    says nothing about whether the target is in this repo or on PyPI. Resolving
    against the file index is what separates an internal dependency - a real edge
    in this system - from a third-party one, and only the former belongs in a
    "connections" section.
    """
    out = []
    for imp in imports:
        parts = str(imp).replace("/", ".").split(".")
        # Longest prefix first: orchestrator.memory.snapshots before orchestrator.
        for n in range(len(parts), 0, -1):
            cand = "/".join(parts[:n])
            for suffix in (f"{cand}.py", f"{cand}/__init__.py"):
                if suffix in by_path:
                    out.append(by_path[suffix])
                    break
            else:
                continue
            break
    return sorted(set(out))


def classify_mutation(var: str) -> str:
    """Separate real state from local bookkeeping.

    The slicer records every assignment, so a busy function contributes dozens of
    local names (`cfg`, `body`, `candidate`). Listing those as "state and IO" is
    actively misleading - `core/model_router.py` showed 128 mutations of which one
    was a module global. What a reader wants is the state that outlives the call:
    module-level globals, attributes on objects, and subscript writes into shared
    containers.
    """
    if "[" in var:
        return "container"
    if "." in var:
        return "attribute"
    stripped = var.lstrip("_")
    if stripped and stripped.isupper():
        return "module-global"
    return "local"


def slice_types(store: Path, rows) -> dict[str, str]:
    """function vs class, read from the node records.

    SQLite's `kind` column is `slice` for every tier-2 node - the distinction lives
    only in the JSON. Without this every class was labelled a function in its note,
    which is wrong on roughly one symbol in ten.
    """
    out: dict[str, str] = {}
    for r in rows:
        try:
            rec = json.loads((store / r["json_path"]).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        out[r["node_id"]] = (rec.get("metadata") or {}).get("type") or "symbol"
    return out


def derive_role(is_entry: bool, n_in: int, n_out: int, is_test: bool) -> str:
    """Position in the dependency graph, stated as a role.

    Structural only. "Hub" means many files import it, not that it is important;
    "leaf" means nothing here imports it, which for a CLI script is normal and for
    a library module is a smell. The note reports the shape and lets the reader
    judge.
    """
    if is_test:
        return "test suite"
    if is_entry and n_in == 0:
        return "entry point - nothing here imports it, so it is run directly"
    if is_entry:
        return "entry point, also imported by other modules"
    if n_in >= 5:
        return f"shared dependency - {n_in} files here import it"
    if n_in == 0 and n_out > 0:
        return "leaf / driver - imports others, nothing here imports it"
    if n_in == 0 and n_out == 0:
        return "isolated - no internal imports either way"
    return "internal module"


def earns_a_note(slices: int, is_entry: bool, observed: int, risky: int) -> bool:
    """Does this file have anything worth a page of its own?

    A note per file is the wrong unit for a reader: 659 of `remember_me`'s 947
    files define no symbols at all, so most of those notes would be empty shells
    carrying a heading and four "none" sections. The atomic data stays in the
    store and stays queryable; the vault gets a page only where a page has
    content.

    Anything with real structure qualifies, and so does anything an entry point,
    an observation or a risk score makes interesting regardless of size — a
    two-line `main()` earns its note.
    """
    return slices >= 3 or is_entry or observed > 0 or risky > 0


def build(repo_slug: str, out_dir: Path, con: sqlite3.Connection,
          include_tests: bool = True) -> list[Path]:
    r = config.repo(repo_slug)
    store = config.STORE_DIR

    files = con.execute("""SELECT * FROM nodes WHERE repo=? AND tier=1 AND is_dupe=0
                           ORDER BY source_file""", (repo_slug,)).fetchall()
    by_path = {f["source_file"]: f["source_file"] for f in files}
    names = build_name_map(r.display, [f["source_file"] for f in files])

    # Forward and reverse internal dependency edges, resolved once.
    forward: dict[str, list[str]] = {}
    reverse: dict[str, list[str]] = {}
    slices: dict[str, list[sqlite3.Row]] = {}
    for f in files:
        rec = json.loads((store / f["json_path"]).read_text(encoding="utf-8"))
        deps = resolve_imports((rec.get("connections") or {}).get("imports") or [],
                               by_path)
        deps = [d for d in deps if d != f["source_file"]]
        forward[f["source_file"]] = deps
        for d in deps:
            reverse.setdefault(d, []).append(f["source_file"])

    tier2 = con.execute("""SELECT * FROM nodes WHERE repo=? AND tier=2 AND is_dupe=0
                           ORDER BY start_line""", (repo_slug,)).fetchall()
    for s in tier2:
        slices.setdefault(s["source_file"], []).append(s)
    stypes = slice_types(store, tier2)

    # Purpose extraction, once per repository. Reads each file and the repo's
    # documentation, so it is the slowest part of the export and is done in one
    # pass rather than per note.
    # One pass over the repository's documentation, shared by every file. Doing
    # it per file was O(files x documents) - 235,400 document reads and ten
    # minutes on quantule_mapper alone.
    doc_index = DocIndex(r.root, [f["source_file"] for f in files], repo=repo_slug)
    described: dict[str, dict] = {}
    for f in files:
        described[f["source_file"]] = describe(r.root, f["source_file"], repo_slug,
                                               index=doc_index)

    muts: dict[str, set[str]] = {}
    for m in con.execute("SELECT file_path, variable FROM mutations WHERE repo=?",
                         (repo_slug,)):
        muts.setdefault(m["file_path"], set()).add(m["variable"])

    traced_at = con.execute("SELECT traced_at FROM repos WHERE repo=?",
                            (repo_slug,)).fetchone()[0]

    out_dir.mkdir(parents=True, exist_ok=True)
    # Which files will get a note, decided before any are written, so a note can
    # link its dependencies correctly on the first pass.
    written_titles = {
        names[f["source_file"]] for f in files
        if (include_tests or not f["is_test"])
        and earns_a_note(
            len(slices.get(f["source_file"], [])),
            bool(f["is_entry_point"]),
            sum(1 for s in slices.get(f["source_file"], []) if s["observed"]),
            sum(1 for s in slices.get(f["source_file"], [])
                if s["risk_level"] in ("CRITICAL", "HIGH")))}
    index_name = f"{r.display} Components"
    written = []

    skipped = 0
    for f in files:
        sf = f["source_file"]
        if f["is_test"] and not include_tests:
            continue
        my = slices.get(sf, [])
        if not earns_a_note(len(my), bool(f["is_entry_point"]),
                            sum(1 for s in my if s["observed"]),
                            sum(1 for s in my if s["risk_level"] in ("CRITICAL", "HIGH"))):
            skipped += 1
            continue
        title = names[sf]
        my_slices = slices.get(sf, [])
        obs_slices = [s for s in my_slices if s["observed"]]
        deps, rdeps = forward.get(sf, []), sorted(set(reverse.get(sf, [])))
        role = derive_role(bool(f["is_entry_point"]), len(rdeps), len(deps),
                           bool(f["is_test"]))

        desc = described.get(sf) or {}
        status = desc.get("status", "unstated")
        extra = {"purpose_status": status}
        if desc.get("source"):
            extra["purpose_source"] = json.dumps(desc["source"])
        if desc.get("confirmed"):
            extra["purpose_confirmed_at"] = desc["confirmed"]["stated_at"]
            extra["purpose_confirmed_by"] = json.dumps(desc["confirmed"]["stated_by"])

        b = [fm(title, "knowledge",
                ["component", repo_slug.replace("_", "-"), "repo-graph",
                 f"purpose/{status}"]
                + (["test-suite"] if f["is_test"] else []),
                [index_name], [index_name], extra),
             f"# {title}\n\n"]

        # ---- where this sits, and what opening it costs -------------------
        # One line, before anything else, because it is what a reader needs to
        # decide whether to keep reading. The vault is a memory store, and the
        # cost being reduced is the cost of finding out where something is - so
        # a note that cannot say what it is or how big it is has not paid for
        # itself. The level is stated, never used to hide anything.
        # No line count: a tier-1 row has no start_line or end_line, so a
        # `lines` clause here would be a branch that never fires.
        n_sym = f["descent_cost"] or 0
        b.append(f"*{f['subsystem'] or '(root)'} · "
                 f"{levels.name(f['abstraction_level'] or levels.FILE)} · "
                 f"{n_sym} symbol{'' if n_sym == 1 else 's'}*\n\n")

        # ---- what it is for, before what it is made of --------------------
        # A note that opens with symbol counts leaves the reader no better off
        # than an `ls`: they still have to open the file to learn what it does,
        # which makes the note redundant. Purpose comes first, and it is quoted
        # from the author - a docstring or a document - never composed here.
        # The callout type encodes the status, so the standing of the claim is
        # visible before the claim is read. `confirmed` is the only one a person
        # has stood behind; the rest are quotations chosen by a heuristic, or
        # nothing at all.
        if status == "confirmed":
            c = desc["confirmed"]
            b.append(f"> [!success] What it is for — confirmed\n> {desc['text']}\n>\n"
                     f"> — stated by **{c['stated_by']}** on {c['stated_at'][:10]}. "
                     f"A person asserted this; it is not pipeline output.\n")
            if c.get("note"):
                b.append(f">\n> *Why the previous description was wrong:* {c['note']}\n")
            if c.get("previous"):
                b.append(f">\n> Corrected {len(c['previous'])} time(s) before this.\n")
            b.append("\n")
        elif status == "authored":
            b.append(f"> [!abstract] What it is for — from the source\n"
                     f"> {desc['text']}\n>\n"
                     f"> — the file's own module docstring. Written by the author, "
                     f"but nobody has confirmed it is still true.\n\n")
        elif status == "documented":
            b.append(f"> [!abstract] What it is for — quoted from documentation\n"
                     f"> {desc['text']}\n>\n"
                     f"> — from `{desc['source']}`. The words are the author's; "
                     f"*which* sentence to quote was chosen by a heuristic, so treat "
                     f"this as a lead rather than a definition.\n\n")
        else:
            b.append("> [!question] No stated purpose\n"
                     "> No module docstring, and no document describes this file. "
                     "What it does has to be read from the code — which is a finding "
                     "about the documentation, not a gap in this note.\n\n")
        if status != "confirmed":
            b.append(f"> [!tip]- Found this wrong?\n"
                     f"> ```bash\n"
                     f"> python -m code_intelligence.roles confirm --repo {repo_slug} "
                     f"\\\n>     --file \"{sf}\" --role \"<what it actually does>\" "
                     f"--by \"<you>\"\n"
                     f"> ```\n"
                     f"> Then re-export. A confirmed role outranks anything the "
                     f"pipeline extracts, survives every rebuild, and is recorded "
                     f"with your name and the date.\n\n")

        # ---- how it works, in the author's words --------------------------
        sym_docs = desc.get("symbols") or []
        if sym_docs:
            b.append("## How it works\n\nDocumented symbols, quoted from the "
                     "source:\n\n")
            b += [f"- **`{n}`** — {d}\n" for n, d in sym_docs]
            b.append("\n")

        b.append(f"> [!info] Shape\n"
                 f"> `{sf}` — **{len(my_slices)}** function(s)/class(es). "
                 f"Imports **{len(deps)}** file(s) here; **{len(rdeps)}** import it. "
                 f"Role: *{role}*.\n\n")

        # ---- context of use: the part static analysis cannot supply -------
        if not r.traceable:
            b.append("> [!warning] Runtime unknown\n"
                     f"> This repository cannot be traced from this machine, so no "
                     f"file in it is marked observed. {r.trace_note}\n\n")
        elif obs_slices:
            frac = [s["observed_fraction"] or 0 for s in obs_slices]
            b.append(f"> [!success] Observed running\n"
                     f"> **{len(obs_slices)} of {len(my_slices)}** slices executed "
                     f"under the test suite"
                     + (f" (traced {traced_at[:10]})" if traced_at else "") +
                     f", averaging {100*sum(frac)/len(frac):.0f}% of their lines. "
                     f"This is measured, not inferred.\n\n")
        else:
            b.append("> [!warning] Never observed running\n"
                     "> No traced run reached any part of this file. That means the "
                     "**test suite does not exercise it** — not that it is unused. "
                     "Scripts and CLI tools run by hand look exactly like this.\n\n")

        touched = f["best_date"]
        if touched:
            b.append(f"> [!info] Last touched\n> {touched[:10]} "
                     f"(source: {f['date_source']}). Git dates are not used for this "
                     f"repository — it was committed in bulk, so commit dates record "
                     f"import time rather than when the work happened.\n\n")

        # ---- connection to the system -------------------------------------
        b.append("## Connections\n\n### Imports from this repository\n\n")
        if deps:
            # A dependency without a note is still a real dependency. Name it
            # plainly rather than linking into a page that does not exist.
            b += [(f"- [[{names[d]}]]\n" if names[d] in written_titles
                   else f"- `{d}`\n") for d in deps[:MAX_LIST]]
            if len(deps) > MAX_LIST:
                b.append(f"- …and {len(deps)-MAX_LIST} more\n")
        else:
            b.append("_None — it depends only on the standard library or "
                     "third-party packages._\n")

        b.append("\n### Imported by\n\n")
        if rdeps:
            b += [(f"- [[{names[d]}]]\n" if names[d] in written_titles
                   else f"- `{d}`\n") for d in rdeps[:MAX_LIST]]
            if len(rdeps) > MAX_LIST:
                b.append(f"- …and {len(rdeps)-MAX_LIST} more\n")
        else:
            b.append("_Nothing in this repository imports it._"
                     + (" Expected for an entry point.\n" if f["is_entry_point"]
                        else " It is either dead, or reached some other way "
                             "(dynamic import, subprocess, config).\n"))

        # ---- IO relationships ---------------------------------------------
        buckets: dict[str, list[str]] = {}
        for v in sorted(muts.get(sf, ())):
            buckets.setdefault(classify_mutation(v), []).append(v)
        persistent = (buckets.get("module-global", []) + buckets.get("attribute", [])
                      + buckets.get("container", []))
        n_local = len(buckets.get("local", []))

        b.append("\n## State and IO\n\n")
        if persistent:
            b.append(f"Writes **{len(persistent)}** piece(s) of state that outlive "
                     f"the call — module globals, object attributes and shared "
                     f"containers:\n\n")
            b += [f"- `{v}`\n" for v in persistent[:MAX_LIST]]
            if len(persistent) > MAX_LIST:
                b.append(f"- …and {len(persistent)-MAX_LIST} more\n")
        else:
            b.append("_No state outside local scope is written here._\n")
        if n_local:
            b.append(f"\n{n_local} local variable assignment(s) are also recorded by "
                     f"the slicer. They are bookkeeping inside a call rather than IO, "
                     f"so they are counted but not listed.\n")

        # ---- the file's own parts -----------------------------------------
        if my_slices:
            b.append("\n## What it defines\n\n"
                     "| Symbol | Kind | Lines | Ran? | Risk |\n|---|---|---|---|---|\n")
            for s in my_slices[:60]:
                kind = stypes.get(s["node_id"], "symbol")
                ran = (f"yes ({int(round(100*(s['observed_fraction'] or 0)))}%)"
                       if s["observed"] else "—")
                risk = s["risk_level"] or "—"
                line = f"[{s['start_line']}]({s['source_link']})" if s["source_link"] \
                    else str(s["start_line"])
                b.append(f"| `{s['label']}` | {kind} | {line} | {ran} | {risk} |\n")
            if len(my_slices) > 60:
                b.append(f"\n_…and {len(my_slices)-60} more._\n")

        # Where the documentation talks about this file. Being described in
        # several places is itself informative - it usually means the file sits
        # on a boundary someone had to explain more than once.
        mentions = desc.get("mentions") or []
        if len(mentions) > 1:
            b.append("\n## Described in\n\n"
                     f"Named in **{len(mentions)}** documents. The *kind* of "
                     "document matters: a result log describes one run rather than "
                     "the file, a design document describes an intention that may "
                     "never have been executed, and a static log is a point-in-time "
                     "snapshot. Only current-state documents were allowed to supply "
                     "the purpose above.\n\n"
                     "| Document | Kind | What it says |\n|---|---|---|\n")
            for m in mentions:
                cls = m.get("class", "unclassified")
                note = CLASS_NOTE.get(cls, "")
                kind = f"`{cls}`" + (f"<br><sub>{note}</sub>" if note else "")
                b.append(f"| `{m['doc']}` | {kind} | "
                         f"{m['says'].replace('|', chr(92) + '|')} |\n")

        b.append(f"\n## Source\n\n[Open {Path(sf).name}]({f['source_link']})\n\n")
        b.append("## Review\n\n"
                 "- [ ] Does the derived role match how you actually use this file?\n"
                 "- [ ] If never observed, is that expected (a script) or a gap "
                 "(untested logic)?\n")

        p = out_dir / f"{title}.md"
        p.write_text("".join(b), encoding="utf-8")
        written.append(p)

    if skipped:
        print(f"               {skipped} files had nothing to say and got no note",
              flush=True)
    return written


def write_index(repo_slug: str, out_dir: Path, con: sqlite3.Connection,
                notes: list[Path]) -> Path:
    generated = {p.stem for p in notes}
    r = config.repo(repo_slug)
    title = f"{r.display} Components"
    files = con.execute("""SELECT * FROM nodes WHERE repo=? AND tier=1 AND is_dupe=0
                           ORDER BY source_file""", (repo_slug,)).fetchall()
    names = build_name_map(r.display, [f["source_file"] for f in files])
    counts = {f["source_file"]: 0 for f in files}
    obs = dict(counts)
    for s in con.execute("""SELECT source_file, observed FROM nodes
                            WHERE repo=? AND tier=2 AND is_dupe=0""", (repo_slug,)):
        if s["source_file"] in counts:
            counts[s["source_file"]] += 1
            obs[s["source_file"]] += 1 if s["observed"] else 0

    code = [f for f in files if not f["is_test"]]
    tests = [f for f in files if f["is_test"]]
    n_obs = sum(1 for f in code if obs.get(f["source_file"], 0))

    b = [fm(title, "moc", ["index", "component", repo_slug.replace("_", "-")],
            [f"Code Intelligence - {r.display}"],
            ["Code Intelligence Index", "Efforts Index"]),
         f"# {title}\n\n",
         f"> [!abstract] Summary\n"
         f"> One note per source file in **{r.display}** — what it is, how it "
         f"connects, what state it touches, and whether it was observed running. "
         f"{len(code)} implementation files and {len(tests)} test files. "
         f"{n_obs} of {len(code)} implementation files have been seen executing.\n\n",
         "> [!info] How to read the Ran column\n"
         "> *Observed* means measured by coverage during a real test run, not "
         "inferred. A file that never ran is not thereby unused — scripts and CLI "
         "tools invoked by hand look identical to dead code from here.\n\n",
         ]
    # Compiled reports first. A reader wants the shape of a subsystem before a
    # list of its files, and a list of 163 files is not a document.
    subs = sorted(out_dir.glob(f"{r.display} — *.md"))
    if subs:
        b.append("## Read these first\n\n"
                 "One compiled report per subsystem — what that part of the system "
                 "is, whether it runs, and what calls into it.\n\n")
        b += [f"- [[{x.stem}]]\n" for x in subs]
        b.append("\n")
    b.append("## Every file with something to say\n\n"
             "A file defining no symbols, with no entry point, no observation and no "
             "risk score gets no note — an empty page is worse than an absent one. "
             "Its data stays in the store and stays queryable.\n\n"
             "| File | Symbols | Observed | Role |\n|---|---:|---:|---|\n")

    fwd_note = f"[[Code Intelligence - {r.display}]]"
    # Link only files that actually got a note. Listing every indexed file made
    # the index the largest source of broken links in the vault the moment thin
    # files stopped earning a page.
    for f in sorted(code, key=lambda x: -counts.get(x["source_file"], 0)):
        sf = f["source_file"]
        if names.get(sf) not in generated:
            continue
        b.append(f"| [[{names[sf]}]] | {counts.get(sf,0)} | "
                 f"{obs.get(sf,0)} | {'entry point' if f['is_entry_point'] else ''} |\n")
    listed_tests = [f for f in tests if names.get(f["source_file"]) in generated]
    if listed_tests:
        b.append("\n## Test suites\n\n| File | Symbols | Observed |\n|---|---:|---:|\n")
        for f in sorted(listed_tests, key=lambda x: -counts.get(x["source_file"], 0)):
            sf = f["source_file"]
            b.append(f"| [[{names[sf]}]] | {counts.get(sf,0)} | "
                     f"{obs.get(sf,0)} |\n")
    n_skipped = len(code) + len(tests) - len(generated)
    if n_skipped > 0:
        b.append(f"\n_{n_skipped} further indexed files define no symbols and have "
                 f"no entry point, observation or risk score, so they have no note. "
                 f"They remain in the store and are returned by queries._\n")
    # Anything else already in this folder. These are hand-written notes that
    # predate the export and, before this index existed, were reachable from
    # nowhere in the vault - orphans in the graph view despite being the most
    # considered writing in the folder. Listed, not absorbed: they keep their own
    # voice and this index just makes them findable.
    others = sorted(p.stem for p in out_dir.glob("*.md")
                    if p.stem not in generated and p.stem != title)
    if others:
        b.append("\n## Also in this folder\n\n"
                 "Hand-written notes that are not generated from the code graph:\n\n")
        b += [f"- [[{o}]]\n" for o in others]

    b.append(f"\nRepository-level summary: {fwd_note}.\n")

    p = out_dir / f"{title}.md"
    p.write_text("".join(b), encoding="utf-8")
    return p


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--repo", action="append", required=True,
                    help="repository slug (repeatable)")
    ap.add_argument("--no-tests", action="store_true",
                    help="skip test-suite files")
    args = ap.parse_args()

    con = sqlite3.connect(config.STORE_DB)
    con.row_factory = sqlite3.Row
    for slug in args.repo:
        r = config.repo(slug)
        if not r.vault_folder:
            print(f"{slug}: no vault_folder in repos.json - skipped. Name the "
                  f"project there and re-run.")
            continue
        out = config.VAULT_PROJECTS / r.vault_folder
        notes = build(slug, out, con, include_tests=not args.no_tests)
        idx = write_index(slug, out, con, notes)
        print(f"{slug:<14} {len(notes)} component notes + index -> {out}")
        print(f"               {idx.name}")
    con.close()


if __name__ == "__main__":
    main()
