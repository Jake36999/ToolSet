# Code Intelligence — What Was Built, and Why

Written 2026-08-14. Companion to
[`aletheia_toolchain/code_intelligence/README.md`](../aletheia_toolchain/code_intelligence/README.md),
which covers *how to run it*. This document covers **the decisions and the reasoning**,
including the ones that were wrong first.

---

## 1. The problem

Seven repositories, built over months, with no shared way to answer three questions:

- **What is in them?** Static structure — files, symbols, dependencies.
- **What actually runs?** Not what a parser thinks might run; what was observed.
- **Where is anything?** Finding code by describing what it does, not naming it.

Several tools each answered part of this and none answered all of it. The work was
to combine them without letting one tool's guesses be reported as another tool's
measurements.

## 2. What was combined

| Tool | Contributes | Does **not** provide |
|---|---|---|
| `graphify` | AST graph, Louvain communities, doc↔code links | Anything about runtime |
| `semantic_slicer_v7.0.py` | Slices, risk scores, reconstructed flow, state mutations | Whether any of it executes |
| `coverage.py` | Line-level execution, per real test run | Execution *order* |
| nomic + Chroma | Similarity retrieval over 22,963 nodes | Importance, correctness, reachability |
| SQLite | Canonical facts, filterable | Fuzzy matching |
| Obsidian | Human-readable publishing | Being a database |

The composition is deliberate: each tool is used only for what it can actually
establish, and the seams between them are where the design effort went.

## 3. The store

Three layers over one node set, at `D:\work\tier_store` — outside every repository,
because the repositories are the evidence and not the filing cabinet.

```
store.sqlite   canonical: tier-1 file nodes, tier-2 slice nodes, every fact
nodes/*.json   one record per node, each with a file:///…#L12-L34 source link
chroma/        768-dim embeddings, one collection per repository
```

| Measure | Value |
|---|---:|
| Rows in store | 22,963 |
| **Distinct nodes** (duplicates excluded) | **18,896** |
| Tier-1 files / tier-2 slices | 2,224 / 16,672 |
| Dependency edges | 32,764 |
| ...of which cross-file | 10,991 |
| Reconstructed flow steps | 25,654 |
| State mutations | 86,612 |
| Slicer-declared uncertainties | 491 |
| Embeddings | 22,963 across 7 collections |

Figures are from the rebuild of 2026-08-14, after the five slicer defects in
[`semantic-slicer-assessment.md`](semantic-slicer-assessment.md) were fixed. The
edge and flow counts roughly doubled because cross-file call resolution was broken
until then: the store held **0 cross-file edges out of 18,019**.

## 4. Six principles, each earned

### 4.1 A measurement and a reconstruction never share a field

`observed` comes from coverage.py and means a line ran. `flow_confidence` comes from
static analysis and means the slicer could reconstruct a path. They are stored
separately, displayed separately, and never averaged into a single "confidence".

This is not fastidiousness. Measured across the six traceable repositories:

| Slicer's static claim | Slices | Observed | Rate |
|---|---:|---:|---:|
| HIGH | 2,825 | 496 | **17.6%** |
| MEDIUM | 4,432 | 3,442 | 77.7% |
| LOW | 841 | 504 | 59.9% |
| no static position | 7,307 | 4,521 | 61.9% |

**The highest-confidence band is the least likely to have run.** The inversion holds
in 6 of 6 repositories individually, so it is not a mix artifact. The cause was found
by inspecting the populations: 100% of a 232-file sample of HIGH-but-unobserved code
are standalone runnable scripts (`__main__`/argparse), while 93% of MEDIUM-observed
slices are the test files themselves. A straight-line script is simultaneously the
easiest thing to trace statically and the least likely thing for pytest to invoke.

Collapsing these into one score would have pointed effort at precisely the wrong code.

One plausible explanation for the inversion turned out to be wrong, and is recorded
because it was tested. The slicer could not resolve calls across file boundaries, so
it seemed likely that some of the gap was blindness rather than reality. Fixing it
moved HIGH from 15.4% to 17.6% — about two points. The inversion is essentially all
the script-versus-test property.

### 4.2 Isolation is structural, not a filter

1,626 non-generic symbol names appear in more than one repository. A single vector
collection with a `repo` metadata field would work until one caller forgot the filter.
Instead there is **one collection per repository**, which makes a project-scoped query
incapable of returning another project's code.

Verified adversarially, using the labels most likely to break it — `__init__`,
`visit_Call`, `to_dict`, names existing in six or seven repositories at once:
**120 results inspected, 0 from a foreign repository.**

### 4.3 Facts filter before similarity ranks

Embeddings resolve *topic*. Topic is not importance, correctness, or reachability.
Measured on this data, asking an embedding model to separate production control flow
from test scaffolding produced a score spread of 0.107 and ranked test fixtures top.

So every structured fact — `observed`, `risk_level`, `is_test`, `tier`,
`flow_confidence`, `observation_stale` — is applied as a hard filter *before* anything
is ranked. Similarity only orders what survives.

### 4.4 Four kinds of "no", kept apart

Conflating these loses the reason, and the reason determines the response:

| State | Means | Response |
|---|---|---|
| **unobserved** | The suite never reached it | Write a test |
| **stale** | It ran, but the file changed since | Re-trace |
| **not traceable** | No local run can characterise it | Nothing — architectural |
| **legacy** | Not worth measuring; not being developed | Nothing — deliberate |

`network_management` is *not traceable*: its stack spans two machines over LAN with
DMZ databridges, so local coverage would be structurally incomplete rather than merely
partial. `agent_backend` and `remember_me` are *legacy*. Reporting either as "0%
coverage" would be false in a way that invites wasted work.

### 4.5 Derived, never invented

Every claim in a published note traces to a measurement or a graph property. A file's
"role" comes from resolved import edges — `shared dependency - 22 files here import
it` — not from a model's impression of what the code seems to do. Where evidence is
absent, notes say so rather than filling the space.

### 4.6 A zero is a fault until proven otherwise

Applied twice, and it paid both times.

`mark_xlviii` reported **0 executed lines while 1,192 tests passed**. The cause was
`addopts = -n auto` in its `pytest.ini`: pytest-xdist runs tests in worker subprocesses
that `coverage run` does not trace, so it measured the orchestrating parent. A zero
from an untraced subprocess is indistinguishable from real absence.

Later, staleness detection reported 0 expired observations. Rather than accept it, the
detector was rehearsed against a copy of the real schema: five nodes edited after the
trace flagged, a control node predating it did not, unobserved nodes never flagged.
The zero was real — but that was established, not assumed.

## 5. What was measured

### Runtime

**8,963 of 15,405** traceable slices (58.2%) were observed executing. **4,521** of
those had no statically reconstructed execution position at all — for that population,
coverage is the only evidence they run.

### Retrieval

The vector layer was verified for mechanics long before it was verified for its job.
Closing that gap:

| Metric | Semantic | Keyword |
|---|---:|---:|
| recall@1 | **42.5%** | 12.5% |
| recall@5 | 60.0% | 25.0% |
| MRR | 50.1% | 18.8% |

40 queries on `mark_xlviii`, McNemar exact **p = 0.013**. Three things were done so the
result could not flatter the index: queries are written by a local model from the
*function body* with identifiers forbidden (not from the embedded text, which would
test whether the index can find itself); functions carrying docstrings are excluded
(a docstring is verbatim in the file and trivially greppable); and the baseline raises
rather than scoring zero if it indexes nothing.

The comparison is **biased toward the baseline** — semantic search must place the exact
slice in its top 10 of 3,690 candidates, keyword search only the right file in its top
10 of 185 — and it still loses.

### Untested surface

**5,146** non-test slices across 611 files have never been observed running. The uncomfortable entry at the top of that list is
`semantic_slicer_*.py` — the tool that produced every slice boundary, risk score and
flow claim in this store. Its output is cross-checked against coverage, which is real
corroboration, but nothing tests the slicer itself.

## 6. Failure modes catalogued

Every one of these produced a **wrong result without raising anything**. They are the
reason the test suite is weighted the way it is.

| Failure | Consequence |
|---|---|
| `rg` absent, baseline shelled out to it | Every control query returned empty; semantic search would have "won" against no opponent |
| Chroma treats a missing metadata key as non-matching | `--fresh` returned *nothing at all*, not everything |
| Note titles taken from basenames | Seven `__init__.py` files collapse into one note; six silently absent |
| Local variables counted as "state and IO" | 128 reported mutations, of which one was real state |
| `kind` column is `slice` for every tier-2 node | Every class labelled a function — ~1 symbol in 10 |
| Worktree checkouts indexed as distinct code | `agent_backend` weighed 4×; one function filled an entire top-3 |
| "Lives in a worktree" merged with "is a copy" | Would have hidden 898 nodes of branch-only code existing nowhere else |
| Repository list duplicated across four files | A repo added in one place is missing from the store, not erroring |
| Timestamp snapshot listing four repos of seven | 1,588 file nodes with no chronology at all |
| Substring match on "test" | `latest/`, `contest/`, `fastest_path.py` claimed as tests |
| `-n 0` passed unconditionally | Unrecognised argument without xdist; turns a working suite into a collection error |
| Git dates used for chronology | Repos were bulk-committed; commit dates record import time |

## 7. Standing rules that came out of it

- **Nothing is written into a repository.** Repos are evidence; derived artefacts live
  under `ALETHEIA_CI_WORK`, published summaries in the vault.
- **The visible vault is finished `.md` summaries only.** Workflow residue goes in a
  dot-prefixed folder Obsidian hides. Personal documents are *not* residue and are
  reported rather than moved.
- **Registration is data, not code.** [`repos.json`](../aletheia_toolchain/code_intelligence/repos.json)
  holds the seven repositories and their quirks — `test_root`, `pytest_serial`,
  `traceable`, `legacy`. Adding a repository is a data edit.
- **`is_dupe = 0` before any cross-repository count.** The store holds 22,957 rows but
  18,890 distinct nodes.
- **Chronology never comes from git.**

## 8. Current state

| | |
|---|---|
| Package | `aletheia_toolchain/code_intelligence/`, 18 modules |
| Pipeline | 9 steps, dependency-ordered, `--check` reports without building |
| Tests | 380 passing (289 pre-existing + 91 new, incl. 52 for the slicer) |
| Vault | 553 visible notes: 15 cross-repo summaries, 180 Jarvis components, 78 ToolSet components |

**Open, and blocked on something other than effort:**

- `network_management` needs a trace from its second machine; nothing local will do.
- `remember_me` component notes would add ~947 files to the vault. Registered and
  one command away, deliberately not run.
- ~~The slicer that underpins the store remains untested.~~ Tested and fixed;
  see [`semantic-slicer-assessment.md`](semantic-slicer-assessment.md).
