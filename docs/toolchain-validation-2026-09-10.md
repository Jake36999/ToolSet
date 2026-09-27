# AI Toolchain — Validation Report

Written 2026-09-10. Every claim here was produced by running something, and each
one carries the command that reproduces it. Where a first measurement was wrong,
the correction is shown rather than the result quietly replaced.

**The headline is not that anything is broken.** All 17 tool entry points run,
521 tests pass, and the Resource-Library reports 0 integrity errors. The problem
is *coherence*: several tools describe the same repositories, disagree with each
other, and none of them can tell you which is currently right.

---

## Summary

| # | Finding | Severity | Evidence |
|---|---|---|---|
| F1 | The bundle manifest is frozen at 27 days old, and nothing regenerates it | **Critical** | 23 first-party modules invisible to their own store |
| F2 | Superseded code is indexed as live, and outranks live code | **High** | dead v5.2 at ranks 1–2, live v7.0 at rank 3 |
| F3 | graphify is 35 days stale with no staleness marker | **High** | 54% of its versioned symbols are superseded tools |
| F4 | Six memory stores, three different staleness disciplines | Medium | only 2 of 6 can say when they are stale |
| F5 | Two independent registries of the same seven repositories | Low (latent) | they agree today; nothing keeps them in step |
| F6 | 35% of the indexed corpus has no AST layer at all | Known | 788 of 2,224 files carry no symbols |

---

## F1 — The manifest is frozen, and the pipeline cannot tell

**Critical, and it is the cause of much of what follows.**

`gen_bundles.py` drives the slicer from a manifest file per repository. It
*reads* that manifest. Nothing in the codebase writes one:

```bash
grep -rn "manifests" --include=*.py aletheia_toolchain/code_intelligence/
# gen_bundles.py:24  MANIFESTS = OUT / "manifests"   <- the only reference
```

All seven manifests are dated **2026-08-13**, 27 days before this report. Every
"full rebuild" run since has faithfully re-analysed that frozen file list and
exited 0.

### The concrete consequence

The `code_intelligence` package — 23 modules, the most actively developed part
of the toolchain — **is not in the store it powers**:

```
aletheia_toolchain .py files on disk        66
in the toolset store                        37
absent                                      33   (23 of them code_intelligence/)
```

It is not gitignored, and it is tracked by git. It is simply absent from a list
written before it existed:

```bash
grep -c code_intelligence /d/work/bundles/manifests/toolset.txt   # 0
```

### Why this is the dangerous class of defect

`gen_bundles` prints `no_manifest` and continues when a manifest is *missing*.
A manifest that is merely *stale* produces no signal at all. This is the exact
failure mode the Resource-Library names `FAILURE_MUST_BE_LOUD`, and the ToolSet
has no equivalent rule.

### A correction worth recording

The first version of this measurement reported **71% of files missing across all
repositories**. That number was wrong: it counted `3rd-party-tools/` (1,444
vendored files under `toolset` alone), `.venv`, worktrees and vendored research
copies — all of which are *correctly* excluded. Filtering those out gives 36%,
and inspecting what remains shows most of it is also legitimately excludable.

The defensible finding is narrower and sharper than the first number suggested:
**one first-party package of 23 current modules is silently invisible.** The
inflated figure would have pointed at the wrong problem.

---

## F2 — Dead code is indexed as live, and ranks above live code

Three semantic slicers exist on disk. Two are superseded:

| File | Defs | Size | Status |
|---|---:|---:|---|
| `semantic_slicer_v5.2.py` | 70 | 103 KB | superseded |
| `semantic_slicer_v6.0.py` | 62 | 74 KB | superseded |
| `aletheia_toolchain/semantic_slicer_v7.0.py` | 76 | 100 KB | **current** |

5,989 lines across the family. v6.0 shares **100% of its definition names** with
v7.0 and 69% of its bodies are byte-identical. Nothing executable references
either old version — the only hits are `.cache/` and `.mypy_cache/` artefacts.

They are nonetheless fully indexed, and nothing marks them dead:

```
188 of 1,529 toolset nodes (12.3%) describe superseded code
```

### The demonstration

Asking the store for the current tool's core capability:

```bash
python -m code_intelligence.query_tier_store \
  "extract slices from python source using the AST" --repo toolset -k 6
```

```
1. ASTSliceExtractor                sim 0.800   semantic_slicer_v5.2.py    <- dead
2. ASTSliceExtractor._extract_code  sim 0.778   semantic_slicer_v5.2.py    <- dead
3. ASTSliceExtractor._extract_code  sim 0.773   semantic_slicer_v7.0.py       live
4. ASTSliceExtractor._extract_code  sim 0.767   semantic_slicer_v6.0.py    <- dead
5. ASTSliceExtractor._process_slice sim 0.750   semantic_slicer_v6.0.py    <- dead
6. ASTSliceExtractor._extract_args  sim 0.742   semantic_slicer_v7.0.py       live
```

**Four of the top six results are dead code, and the deadest ranks first.** An
agent given only this store to work from would read and potentially patch the
wrong implementation, with nothing in the result to warn it.

Worse, the dead version ranks *higher* partly because it is larger — v5.2's
`ASTSliceExtractor` is a 185-line class against v7.0's decomposed equivalents,
so it carries more matching text. Retrieval quality is inversely correlated with
refactoring here.

The same family problem exists for `workspace_packager` (v2.3 / v2.4),
`create_file_map` (v2 / v3) and `notebook_packager` (unversioned / v3.1).

---

## F3 — graphify is 35 days stale and cannot say so

CLAUDE.md lists graphify as memory store #2, for "structure: dependencies, call
paths, communities". Its analysis file was written **2026-08-05**.

```
graph holds 2,737 symbol nodes in 155 communities

symbol nodes by tool version:
    152  semantic_slicer_v7.0   (current)
    135  semantic_slicer_v5.2   (superseded)
     87  semantic_slicer_v6.0   (superseded)
     65  workspace_packager_v2.4 (current)
     30  workspace_packager_v2.3 (superseded)
```

**252 of 469 versioned symbol nodes — 54% — belong to superseded tools.**

And it has no knowledge whatsoever of the subsystem built since:

```
does the graph know about code_intelligence/ ?   False
```

Nothing in the graph or its report declares an age or a staleness state. A
structural question answered from it today returns a picture of the codebase as
it stood five weeks ago, stated with the same confidence as a fresh one.

### A correction worth recording

My first attempt at this measurement extracted file paths from the graph JSON
and reported "0 files known, 5,716 live". That was wrong twice over — the graph
stores *symbol* names rather than paths, and my "live" set wrongly included
`.venv`. The measurement above uses the actual schema (`communities`, `gods`,
`cohesion`, `surprises`, `questions`) and counts only what it really holds.

---

## F4 — Six stores, three staleness disciplines

| Store | Holds | Last built | Can it tell you it is stale? |
|---|---|---|---|
| auto-memory | 7 facts | 7d | no — hand-written |
| graphify graph | 2,737 symbols | **35d** | **no** |
| `docs/` | 5 documents | 7d | no — prose |
| tier store | 1,529 nodes (toolset) | 2026-09-02 | **yes** — `observation_stale` |
| lmstudio-scout RAG | 1 job | 30d | no |
| Resource-Library | 128 sources | 0d | **yes** — `integrity`, `freshness` |

Two of six can express their own expiry. The other four are consulted with the
same confidence as the two that can.

This is not an argument for six stores becoming one — they answer genuinely
different questions, and CLAUDE.md's precedence table is a reasonable response
to that. It is an argument that **a store which cannot state its own age should
not be cited as current**, and right now nothing prevents that.

---

## F5 — Two registries of the same seven repositories

`repos.json` (7 entries) and `gen_bundles.REPOS` (7 entries) independently
record the same repository roots. **They agree on every path today** — so this
is a latent risk rather than a live defect. But nothing keeps them in step, and
the failure is quiet: adding a repository to `repos.json` alone yields no bundle,
and the pipeline reports `no_manifest` and exits 0.

---

## F6 — A third of the corpus has no AST layer

Carried forward from the 2026-09-02 assessment and unchanged:

| Extension | Files | With extracted symbols |
|---|---:|---:|
| `.py` | 1,436 | 1,277 |
| `.js` | 442 | **0** |
| `.rs` | 151 | **0** |
| `.tsx` | 114 | **0** |
| `.ps1` | 53 | **0** |
| `.sh` | 28 | **0** |

788 files — 35% — exist as file nodes with a path and an import guess, and
nothing below. Every retrieval measurement in the toolchain docs describes the
Python 65%.

---

## What is working, and should not be disturbed

Stated because a report that lists only faults misrepresents the system.

- **Every entry point runs.** 17 of 17 answer `--help` and exit 0. (The one
  failure in my first pass was my own harness using the wrong working directory.)
- **521 tests pass**, including regression guards for the phantom-row, slice-id
  collision and observation-reporting defects fixed on 2026-09-02.
- **The tier store's staleness detection genuinely works** — `observation_stale`
  and per-tier denominators mean a coverage figure cannot silently mean two things.
- **The Resource-Library is the strongest-disciplined component here.** It runs
  23 integrity checks and — unusually — reports on its own blind spots: 9 of its
  13 warnings are `every_check_can_fail`, flagging checks that have never been
  demonstrated to fire. That is a system reporting the limits of its own
  assurance, which nothing else in the toolchain does.

**The ToolSet should adopt the Resource-Library's rules, not the reverse.**
`FAILURE_MUST_BE_LOUD` and `RUN_BEFORE_CLAIM` would each have caught F1 at the
moment it was introduced.

---

## Recommended order of work

Ordered by what unblocks the most, not by severity.

1. **Derive the manifest at scan time** (fixes F1, and much of F2 with it).
   A file list computed from the tree cannot go stale. Add a loud check: if a
   manifest is older than the newest file in its repository, fail rather than
   proceed. Research brief `…-5006637e` — the catalogue reports **uncovered**.
2. **Mark superseded implementations** (fixes F2's ranking damage without
   deleting anything). Research brief `…-9dcb8727` — **thin** coverage.
3. **Give graphify an expiry, or stop citing it** (F3). It needs either a
   regeneration step in the pipeline or a recorded build date that consumers check.
4. **Multi-language extraction** (F6). Research brief `…-7a166e69` — **thin**
   coverage, though `tree-sitter` in the catalogue looks like a direct answer.
5. **Collapse the duplicate registry** (F5) — cheap, and removes a trap.

---

## Note on the catalogue's own calibration

Worth flagging to the Resource-Library's maintainer rather than acting on.

`librarian coverage` returned **COVERED** for four questions where
`librarian query` on nearly identical wording said *"thin coverage — treat these
as leads, not answers"*, and where `brief open` subsequently graded the same need
**uncovered** or **thin**. Three surfaces over one engine gave three different
verdicts on the same question.

The `coverage --calibrate` flag exists for exactly this, and the divergence looks
like a threshold rather than a defect — but until it is reconciled, the `brief`
verdict is the one to trust, since it is the one computed against the full stated
need including its disqualifiers.
