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

### `observed_fraction` has a different denominator at each tier

| Tier | Numerator | Denominator | Reads as |
|---|---|---|---|
| file | statements coverage.py recorded as covered | that file's `num_statements` | `OBSERVED (43% of its statements)` |
| symbol | executed lines inside the slice's range | every line in that range, blanks and comments included | `OBSERVED (67% of its lines)` |

They are **not comparable**, so the display names the unit rather than implying it.
Unifying them was considered and rejected: recomputing the symbol fraction on
statements moves 320 of `toolset`'s 431 observed slices by a mean of 25 points, and
silently restating a published measurement is exactly the failure this store exists
to prevent.

A third state exists and matters. `observed = 1` with `observed_fraction = NULL`
means *a part of this ran, and how much was not recorded* — which is not the same
claim as zero. Rendering that absence as `0%` asserted that a file both ran and did
not, for all 311 observed files in the store, until it was fixed.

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

## Abstraction level

Every node states what it is and what opening it would cost:

```
0 repo    1 subsystem    2 file    3 symbol    4 member (inside a class)
```

`abstraction_level`, `subsystem`, `qualname` and `descent_cost` (symbols in a file,
lines in a symbol) live on the SQLite row and in the Chroma metadata, and every
query result prints them:

```
1. [mark_xlviii] load_api_keys   (sim 0.788)
   SYMBOL, 8 lines  |  memory
   memory/config_manager.py:37-44
```

**Level is a label, never a default filter.** Making retrieval descend the levels -
files first, then symbols within them - was measured against flat search on 40
queries and lost: 30.0% recall@10 against 67.5% for symbols and 75.0% for files,
nothing found by the ladder that flat search missed, p < 0.0001 on both. Enriching
the file vectors lifted the ladder's first stage from 30% to 42% and flat still won
at p <= 0.013, so the result is structural rather than fixable: a cascade cannot
exceed its first stage's recall. `--level file` exists as an opt-in for a caller who
already knows they want modules, which is the one case a gate does not cost recall.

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

Useful filters: `--repo` / `--repos`, `--observed` / `--unobserved` / `--fresh`,
`--no-tests` / `--tests-only`, `--risk HIGH`, `--confidence HIGH`, `--tier 2`,
`--entry-points`, `--json`.

Duplicates are **not embedded at all**. They are copies of code already indexed at
the repository root, every query filtered them out, and building them cost 4,067
vectors and seven minutes of every rebuild to produce results that could never be
returned. Their SQLite rows remain, with `canonical_of` pointing at the original,
so a suppressed copy is still traceable.

## Does the vector layer earn its keep?

Measured, not assumed:

```bash
python -m code_intelligence.benchmark_retrieval -n 40 --repo mark_xlviii
```

Over 40 queries on `mark_xlviii`, semantic search found the exact target function
first **42.5%** of the time against **12.5%** for keyword search (McNemar exact,
p = 0.013). Queries are written by a local model from the *function body* with
identifiers forbidden, and functions carrying docstrings are excluded, so neither
method can win on lexical overlap alone.

The comparison is biased toward the baseline — semantic search must place the exact
slice in its top 10 of 3,690 candidates, keyword search only the right file in its
top 10 of 185 — and it still loses. Roughly a third of queries were found by
neither, which is the honest ceiling.

**The complementary population.** That run excludes documented symbols, which made
it structurally unable to measure what indexing docstrings is worth: its targets had
none. `--documented` selects the other half and **strips the docstring from the body
before the query writer sees it**, so a sentence is never asked to retrieve its own
paraphrase:

```bash
python -m code_intelligence.benchmark_retrieval -n 40 --repo mark_xlviii --documented
```

37 queries: recall@10 **89.2%** semantic against 45.9% keyword, found by semantic
only 17 and by keyword only 1, McNemar p = 0.000145.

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
- `legacy: true` — for repositories no longer under development. They stay indexed
  and searchable, because the history is the point, but they are skipped by
  `run_runtime_trace` and excluded from remediation lists. This is a *different*
  reason to skip than `traceable: false`: one cannot be measured here, the other is
  not worth measuring. Keeping them separate preserves why.
- `display` — used verbatim as a note filename *and* a wikilink target, so
  `\ / : * ? " < > |` are rejected at load rather than midway through an export.

## Known caveats in the current store

- `agent_backend` was indexed with four git worktrees under `.claude/worktrees/`.
  4,067 nodes are copies of code already indexed at the repository root. They are
  flagged, not deleted — `is_dupe`, `in_worktree`, `canonical_of`. **Filter
  `is_dupe = 0` before any cross-repository count.** A further 898 worktree nodes
  match no root-level original: that is branch-only code, not duplication, and it
  stays visible.
- Node ids are **not stable across a rebuild** when code is renamed. Qualifying
  slice ids with their owning class moved every method's id in one build. A saved
  node id should be re-resolved by its body hash - see `benchmark_retrieval.remap_ids`
  - rather than assumed. Each build reports how many nodes it dropped.
- Git dates are never used. These repositories were committed in bulk, so commit
  dates record import time. `best_date` prefers dates written inside documents and
  falls back to filesystem mtime.
- Coverage is a snapshot, but it now has an expiry. `repos.traced_at` records when
  each coverage run happened and `nodes.observation_stale` marks observations whose
  file changed afterwards. **Stale is not the same as unobserved**: stale means the
  evidence expired and needs a re-trace; unobserved means the suite never reached it
  and needs a test. `--fresh` on a query demands both observed and unexpired.

## Component notes

One note per source file, published into the project's own vault folder:

```bash
python -m code_intelligence.export_components --repo mark_xlviii --repo toolset
```

Each note answers five things: what the file is, its **role** (derived from graph
position, never invented), what it imports and what imports it, the state it writes
that outlives a call, and — the part static analysis cannot supply — whether it was
**observed running** and how much of it.

Only repositories with a `vault_folder` in `repos.json` are exported; the rest are
skipped with a message rather than having a folder invented for them.

Two things the note generator gets right that are easy to get wrong:

- **Titles are disambiguated.** `mark_xlviii` has seven `__init__.py` files. Naming
  notes by basename collapses them into one with no error raised — six files simply
  absent. Colliding names grow leftward through parent directories until unique.
- **Local variables are not IO.** The slicer records every assignment, so a busy
  file reports over a hundred "mutations" of which most are `cfg`, `body`, `n`.
  Only state that outlives the call — module globals, attributes, container writes
  — is listed; locals are counted and named as bookkeeping.

## Purpose: asserted versus derived

Every stated purpose in the vault carries its provenance, because "a person said
this" and "a heuristic picked this sentence" are different claims and must not
look alike.

| Status | Means | Who stands behind it |
|---|---|---|
| `confirmed` | A person or an agent working in the project asserted it | **Someone, by name and date** |
| `authored` | The file's own module docstring | The author, at some past point |
| `documented` | A project document describes it; a heuristic chose the sentence | Nobody — it is a lead |
| `inferred` | Derived from graph position by this pipeline | Nobody |
| `unstated` | Nothing found | — |

The status appears three ways: as the note's callout type, as `purpose_status` in
front matter (so a vault query can filter on it), and as a `purpose/<status>` tag.

### Not every document may state a purpose

Documentation is not uniform, and treating it as though it were is how a plan
becomes a fact. Documents are classified before they are quoted:

| Class | What it is | May state a purpose |
|---|---|---|
| `live-project` | current working state | yes |
| `unclassified` | no convention matched | yes (the default) |
| `result-log` | one experiment — describes a *run*, not the file | no |
| `rfc-design` | a plan; may never have been executed | no |
| `static-log` | point-in-time snapshot | no |
| `external-theory` | theory/provenance, not the live system | no |
| `legacy` | superseded | excluded entirely |

Non-headline classes still appear under **Described in**, labelled with their kind
and its caveat, so a reader can weigh them.

Classification is by path and filename convention, overridden per repository by
[`doc_classes.json`](doc_classes.json). The overrides matter: measured against the
hand-drawn quantule_mapper document map, conventions alone agree on **52% of 220
documents, and 96 of the disagreements are unsafely permissive** — a document the
map forbids from stating a purpose that the conventions would allow. Conventions
are a floor for repositories with no map; an explicit map is what makes a corpus
safe.

### Correcting a purpose

When the stated purpose and the real role disagree — which is expected, since four
of the five statuses are derived — the sequence is one command:

```bash
python -m code_intelligence.roles confirm --repo mark_xlviii --file core/model_router.py --role "The single boundary every text generation crosses" --by "jake" --note "the README lists features, not the invariant"
```

Then re-export. The note flips to `confirmed`, carries the name and UTC timestamp,
and shows the `--note` as *why the previous description was wrong*.

Three properties make this worth using rather than editing the note directly:

- **It survives.** Notes are regenerated on every export and the tier store is
  rebuilt from scratch; an edit to either is destroyed by the next run. The
  register is version-controlled and read at export time.
- **It keeps the history.** A superseded role is retained, not overwritten. A
  wrong inference is evidence about where the pipeline misreads this codebase, and
  deleting it loses the only signal that a heuristic needs attention.
- **It refuses to be anonymous.** An empty role or an empty author raises. The
  whole value of `confirmed` is that someone is behind it.

`python -m code_intelligence.roles list` shows every confirmation and how many
times each has been corrected.

## Vault hygiene

The visible vault is **finished `.md` summaries a person would read**. Anything a
workflow needs to keep beside them — run manifests, sidecar JSON, caches — belongs
in a dot-prefixed folder, which Obsidian hides from its file tree, its search and
its graph. The vault already uses this convention (`.System`, `.obsidian`,
`.ocr-cache`).

This is not tidiness for its own sake: a stray JSON beside the notes shows up in
search results, gets indexed by plugins, and makes the graph view misrepresent what
is connected to what. The cost is paid on every look, not once on write.

```bash
python -m code_intelligence.vault_audit
python -m code_intelligence.vault_audit --fix
```

`--fix` moves **workflow residue only** (`.json`, `.log`, `.csv`, `.sqlite`, …).
Personal documents — PDFs, scans, certificates — are non-markdown too, but they are
filed content rather than tool output, so they are reported and left alone. Only you
can tell those apart. `pipeline --check` reports the same thing as a health line.

## Tests

```bash
python -m unittest discover -s tests -p "test_*.py"
```

`tests/test_code_intelligence.py` is weighted toward failures that occurred while
building this store — the ones that produce a quietly wrong store rather than an
exception.
