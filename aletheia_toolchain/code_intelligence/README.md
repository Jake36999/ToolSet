# code_intelligence

A cross-repository store of what your code **is** and what it **does when it runs**,
built from the semantic slicer and upgraded with real coverage observations.

Nothing here writes into a repository. The repositories are the evidence; derived
artefacts live under `ALETHEIA_CI_WORK` (default `D:\work`) and published summaries
go to the Obsidian vault.

## The one distinction everything rests on

A **measurement** and a **reconstruction** never share a field.

| Field | Source | Means |
|---|---|---|
| `observed`, `observed_fraction` | `coverage.py` | this line ran, in a recorded run |
| `flow_confidence` (HIGH/MEDIUM/LOW) | static analysis | the slicer could reconstruct a path to it |

They are near-orthogonal in practice — HIGH-confidence slices are observed 15.4% of
the time versus 74.6% for MEDIUM, an inversion that holds in 6 of 6 repositories.
The cause is that straight-line scripts are both the easiest thing to trace
statically and the least likely thing for pytest to invoke. Collapsing the two into
a single "confidence" number would therefore point effort at the wrong code.

Two further things `observed` does **not** claim: coverage proves execution but not
*order*, and a slice that never ran is not thereby dead — it only means this suite
did not reach it. *Untested* and *unused* call for opposite responses.

## Layout

```
store.sqlite     canonical: tier-1 file nodes, tier-2 slice nodes, all facts
nodes/*.json     one record per node, each with a file:///…#L12-L34 source link
chroma/          768-dim embeddings, one collection per repository
```

Isolation is **structural**, not a filter. 1,626 non-generic symbol names appear in
more than one repository, so a single collection with a `repo` field would leak the
moment a caller forgot it. Separate collections make a project-scoped query
incapable of returning another project's code; cross-repository search must name
the repositories it spans.

## Usage

Run from `aletheia_toolchain/`.

```bash
python -m code_intelligence.pipeline --check
```

Reports what exists per layer and builds nothing. This is the right first move
after a gap — a store that looks present can still be missing observations or
vectors, and a partially built store answers queries confidently with incomplete
data.

```bash
python -m code_intelligence.pipeline --list
python -m code_intelligence.pipeline --from build_tier_store
python -m code_intelligence.pipeline --only run_runtime_trace
```

Steps run in dependency order and stop on the first failure, because each consumes
the previous one's output. There is no bare "run everything" default: the full
chain re-slices every repository, which is an hour of work you rarely want.

Querying — facts filter first, similarity only ranks what survives:

```bash
python -m code_intelligence.query_tier_store "where session state is persisted" --repo mark_xlviii --observed --no-tests
```

Useful filters: `--repo` / `--repos`, `--observed` / `--unobserved`, `--no-tests` /
`--tests-only`, `--risk HIGH`, `--confidence HIGH`, `--tier 2`, `--entry-points`,
`--json`. Duplicates are suppressed by default; `--include-duplicates` opts back in.

## Adding a repository

Edit [`repos.json`](repos.json) — a data edit, not a code edit. Required is `root`;
the rest have defaults.

- `test_root` — set this when the suite only imports correctly from a package
  subdirectory. The store keys paths against `root`, so coverage gathered from a
  different directory must be re-relativised. Getting it wrong produces **zero
  matches**, which is indistinguishable from "nothing executed" — treat any zero as
  a path-mapping fault until proven otherwise.
- `pytest_serial` — set when the suite's `pytest.ini` uses `-n auto`. xdist workers
  are subprocesses that `coverage run` does not trace; `mark_xlviii` reported 0
  executed lines while 1,192 tests passed.
- `traceable: false` — for stacks that cannot be honestly characterised from this
  machine. `network_management` runs across two computers over LAN with DMZ
  databridges, so local coverage would be structurally incomplete rather than
  merely partial.
- `display` — used verbatim as a note filename *and* a wikilink target, so
  `\ / : * ? " < > |` are rejected at load rather than midway through an export.

## Known caveats in the current store

- `agent_backend` was indexed with four git worktrees under `.claude/worktrees/`.
  4,067 nodes are copies of code already indexed at the repository root. They are
  flagged, not deleted — `is_dupe`, `in_worktree`, `canonical_of`. **Filter
  `is_dupe = 0` before any cross-repository count.** A further 898 worktree nodes
  match no root-level original: that is branch-only code, not duplication, and it
  stays visible.
- Git dates are never used. These repositories were committed in bulk, so commit
  dates record import time. `best_date` prefers dates written inside documents and
  falls back to filesystem mtime.
- Coverage is a **snapshot**. Nothing currently records when a trace was taken
  against when the code last changed, so an `observed` flag has no expiry.

## Tests

```bash
python -m unittest discover -s tests -p "test_*.py"
```

`tests/test_code_intelligence.py` is weighted toward failures that occurred while
building this store — the ones that produce a quietly wrong store rather than an
exception.
