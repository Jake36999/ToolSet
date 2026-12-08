# Semantic Slicer — Test Results and Fit for Purpose

Written 2026-08-14. Tests live in
[`aletheia_toolchain/tests/test_semantic_slicer.py`](../aletheia_toolchain/tests/test_semantic_slicer.py)
(41 tests, 2 marked `expectedFailure`).

> **Status: all five defects are fixed.** Cross-file call edges went from
> **0 to 10,991**; see §6. 52 slicer tests, none expected to fail.

`semantic_slicer_v7.0.py` produces every slice boundary, risk score, call edge and
flow claim in the code-intelligence store. Nothing tested it until now. Its output
was cross-checked against coverage, which corroborates only the *observed* subset
and says nothing about the static claims that make up the rest.

---

## 1. What is sound

27 of 32 tests pass, covering the parts the store depends on most heavily.

| Behaviour | Result |
|---|---|
| Functions, classes, async, methods, nested defs | All captured |
| Line ranges (`start_line`/`end_line`) | Exact — coverage maps onto these, so an error here would silently mis-attribute executed lines |
| Slice identity across formatting and comment changes | Stable — structural `ast.dump` hash, not text |
| Slice identity across behaviour changes | Changes correctly |
| Signature extraction incl. `*args`/`**kwargs`/pos-only | Correct |
| Missing return annotation | Reports `unknown` rather than guessing |
| Mutations: plain, augmented, annotated, attribute, subscript | Correct; reads are not counted |
| Unicode content, empty files, deep nesting | Handled |
| Dynamic behaviour recorded as declared uncertainty | Works |

The identity scheme is the strongest part of the design. A structural hash over the
AST means reformatting a file does not churn the store, while a real edit does — that
is what makes incremental rebuilds trustworthy, and it is easy to get wrong.

The slicer also **declares what it could not resolve** (`layer_x_uncertainties`,
491 entries). A tool that reports its own blind spots is doing the single most
important thing an analysis tool can do.

---

## 2. Defects

### DEFECT-1 — Cross-file call edges never resolve (severe)

`CallVisitor` records each call prefixed with the **calling** file's path
(`b.py::helper`). `_build_slice_dependency_graph` looks that key up in a map keyed by
the **defining** file's path (`a.py::helper`). The two can only match when caller and
callee are in the same file.

Measured on the live store: **0 cross-file edges out of 18,019.**

On `toolset` alone, a name-based resolver would find 7,373 edges where the slicer
found 1,642 — **5,731 missing, all cross-file**. 53% of slices have no outgoing edge
at all.

This propagates into everything downstream:

- **Execution flow cannot leave a file.** Every reconstructed path is intra-file, which
  is why only 36% of slices sit on any path.
- **`callers_count` / `callees_count` understate connectivity** for every shared helper
  in every repository.
- **Risk scores are computed from those counts** (`callers × 20 + callees × 10`), so a
  widely-used cross-file utility scores as if nothing called it.

I expected this to be part of why the "HIGH static confidence is observed 15.4% of
the time" inversion looks so stark. **Fixing it showed otherwise**: with cross-file
edges resolving, HIGH moved only 15.4% → 17.6% and MEDIUM 74.6% → 77.1%. The
inversion is essentially all the script-versus-test property, not file-boundary
blindness. Worth recording, because the plausible explanation was wrong.

### DEFECT-2 — Ordinary collection methods read as IO (moderate)

`_extract_side_effects` matches bare call names against keyword sets.
`{"get", "post", ...}` → `network_io`; `{"add", "session", "query", ...}` →
`database_io`. But `.get()` and `.add()` are dict and set methods.

Measured on `toolset`: of 196 slices labelled `network_io`, **176 were triggered by
`.get()`** (90%). Of 44 labelled `database_io`, **43 by `.add()`** (98%).

Each false effect adds 15 points of risk. Recomputing without them moves **49 of 1,414
slices** down a risk level (9 CRITICAL→HIGH, 16 HIGH→MEDIUM, 24 MEDIUM→LOW). The log
scaling limits the damage, so this inflates rather than invalidates.

### DEFECT-3 — Component classification matches substrings (minor)

`_classify_component` did `if keyword in name.lower()`, so `latest_snapshot`,
`contest_results` and `fastest_path` all classified as `testing`. Same failure mode
found and fixed in the code-intelligence package's own test detection.

**Fixed.** Identifiers are split into words first (snake_case and camelCase), and a
keyword must match a whole word or a word that starts with it — so `services` and
`verifier` still land while `latest` no longer does. After the rebuild, **zero** names
classify as `testing` without an actual test word in them.

### DEFECT-4 — Dynamism counted per slice, not per occurrence (minor)

`_build_execution_paths` counted *slices containing* dynamic behaviour, not the amount
of it. A file where one function used `eval`, `exec` and `getattr` scored MEDIUM; a file
where two functions each used one scored LOW. More dynamism concentrated in one place
rated as **more** trustworthy, which is backwards.

**Fixed.** Each uncertainty record now carries a `count` of occurrences and the flow
builder sums them, so confidence falls with how much the parser could not resolve
regardless of where it sits. Counting reads the raw call list rather than the
deduplicated one, which would otherwise flatten three `eval()` calls to one. 36 slices
moved MEDIUM → LOW on rebuild.

### DEFECT-5 — Provenance is deliberately incomplete (design trade-off)

`"generated_at": None if self.deterministic else self.timestamp` — in deterministic
mode, which is the mode used, the bundle recorded no time at all. Reproducibility was
bought by discarding the answer to "when was this built?".

File fingerprints were `sha1(...)[:8]` — 32 bits. Across 2,224 files the collision
probability is around 0.06%: small, but a fingerprint that can collide is not a
fingerprint.

**Fixed, by adopting `notebook_packager_v4`'s primitive.** The two never actually
conflicted:

- `content_hash` is a full sha256 over the sorted `(path, size_bytes, sha256)` of the
  inputs. It is independent of key ordering, of serialisation, and of the clock — so
  the timestamp can sit beside it without ever entering the digest.
- `generated_at` is now always a real UTC timestamp, alongside `slicer_version` and
  `ast_cache_version`. Those last two exist because of the stale-cache incident: two
  bundles with the same `content_hash` were built from identical inputs, but whether
  they were built by the same *analyser* is a separate question that now has an
  answer in the artefact.
- Per-file fingerprints are full sha256 (the 8-char value is retained under the old
  `sha1` key so existing readers keep working), and mtimes are UTC rather than naive
  local time.

`--deterministic` still guarantees byte-identical bundles apart from the generation
timestamp line. The pre-existing test asserting raw byte-identity was passing only
when both runs landed in the same second — it now normalises that one line and
additionally asserts the bundle hash is stable, which is the guarantee that matters.

The store carries this through: `repos.content_hash`, `repos.slicer_version` and
`repos.bundle_generated_at`. Backfilled surgically rather than by rebuilding, since a
rebuild would have discarded 8,963 observations to populate three columns.

---

## 3. Fit for purpose

**As a slice extractor and identity scheme: yes.** Boundaries, ranges, signatures,
mutations and stable ids are correct, and coverage mapping onto its line ranges works.
That is the majority of what the store consumes.

**As a call-graph and execution-flow engine: now yes, with a stated resolution
policy.** Before the fix these were intra-file summaries wearing the name of a
workspace graph. Resolution now runs most-specific-first — same file, then a module
the file actually imports, then a bare call to a name defined in exactly one place —
and returns nothing when a name is ambiguous rather than linking every candidate.

**As a risk model: yes, with the caveat that risk is structural.** All four inputs are
now sound. Note that risk scores *rose* after the fix (CRITICAL 1,059 → 1,513): a
widely-used cross-file helper previously scored as if nothing called it.

The framing that held before the fix — a good file-level extractor consumed as a
workspace-level graph engine — no longer applies to the call graph. It still applies
to `component.type` (DEFECT-3) and to provenance (DEFECT-5).

---

## 4. What the neighbouring scripts offer

Two scripts were flagged as possibly useful. Their descriptions are worth correcting
because the capability sits in the opposite one from where it was remembered.

### `notebook_packager_v4.py` — this is the directory rebuilder

Not primarily a semantic tool. It builds a **deterministic, self-extracting Colab
notebook**: files base64-embedded, then `mkdir(parents=True)` + `write_bytes` to
reconstruct the tree. Its genuinely valuable parts:

| Feature | Why it is worth taking |
|---|---|
| `canonical_bundle_hash` over sorted `(path, size, sha256)` | A content identity for a whole bundle that is independent of ordering and of when it ran — **strictly better than DEFECT-5's trade-off**: determinism *and* a timestamp, because the timestamp sits outside the hash |
| Full `sha256` per file | Fixes the 32-bit fingerprint |
| `packager_version` + `generated_at_utc` recorded as metadata | Provenance that does not compromise reproducibility |
| `safe_dest` path-traversal guard | Refuses to write outside the job root — the right instinct for anything that reconstructs a tree |
| Post-extraction verification | Re-reads every file and checks it against the manifest before the job runs |

**Recommendation: adopt the provenance primitive.** Replacing v7.0's `bundle_hash` +
truncated sha1 + null timestamp with this pattern is a contained change that fixes
DEFECT-5 outright and makes bundles self-identifying.

### `tools/Semantic_slicer.py` — a domain-specialised fork, not a packager

Roughly 1,000 lines of Gemini agent prompt followed by the same class structure as
v7.0. It emits text or JSON only — **no notebook, no directory reconstruction**. What
it adds over v7.0 is domain analysis:

- `_build_gpu_kernel_registry`, `_classify_gpu_profile`
- `_build_numerical_operator_registry`, `_classify_operator`
- `_build_simulation_execution_model`
- `_classify_code_role`, `_build_code_classification`

These are aimed at numerical/simulation code — the `quantule_mapper` and `jax_scout`
kind of work. **It carries the same DEFECT-1**, so it is not a fix for the call graph.

**Recommendation: do not merge wholesale.** It is a fork that has drifted, with a large
prompt payload embedded in a source file. If the GPU and numerical-operator registries
are wanted, port those functions specifically.

---

## 5. Recommended order of work

1. **Fix DEFECT-1.** Resolve calls by bare name with import-aware scoping, falling back
   to name matching. This is the change that makes the graph and flow layers mean what
   they claim. **It requires a store rebuild**, since every risk score and call edge
   changes.
2. **Fix DEFECT-2** at the same time — require stronger evidence than a bare method
   name (a matching import, a qualified receiver) before asserting `network_io` or
   `database_io`. Same rebuild pays for both.
3. **Adopt the provenance primitive** from `notebook_packager_v4`. Independent of the
   rebuild, no downstream churn.
4. DEFECT-3 and DEFECT-4 are cheap and can ride along.

Until 1 and 2 land, the store's `flow_confidence`, `callers_count`, `callees_count` and
`risk_level` should be read as **within-file** measures. Everything derived from
coverage — `observed`, `observed_fraction`, `observation_stale` — is unaffected, because
it never depended on the slicer's graph.

---

## 6. What the fix changed

DEFECT-1 and DEFECT-2 were fixed and the store rebuilt from fresh bundles on
2026-08-14.

| Measure | Before | After |
|---|---:|---:|
| Tier-2 call edges | 18,019 | **30,111** |
| ...of which cross-file | **0** | **10,991** |
| Execution-flow steps | 6,143 | 25,653 |
| Slices on any flow path | 6,002 (36%) | 10,630 (63%) |
| CRITICAL risk slices | 1,059 | 1,513 |
| Observed slices | 8,889 | 8,962 |

**Resolution policy.** Same-file definitions win, then a module the file actually
imports, then — only for a *bare* call — a name defined in exactly one file anywhere.
Three guards keep precision: dotted method calls never fall through to the
workspace-wide tier (`con.close()` must not match a `close` defined elsewhere),
builtins are excluded (a workspace defining `set` once should not capture every
`set()` call), and an ambiguous module name resolves using the caller's own directory
(this workspace has two `config.py`, and picking the wrong one lost the edge entirely).

**Side effects** are now inferred from the call's *receiver* rather than its method
name, which required recording the full dotted target. `requests.get` and
`payload.get` are finally distinguishable. Serialisation is not filesystem access —
an early version of the fix put `json` in the filesystem roots and took one repo's
`file_io` count from 126 to 608 before that was caught.

### The lesson that cost the most time

The first rebuild produced **byte-identical stale bundles**. The slicer's `ASTCache`
keys on file *content*, so unchanged source replayed the pre-fix analysis: the fix was
correct, the tests passed, and the output was unchanged. `AST_CACHE_VERSION` exists to
prevent exactly this, but nothing forces it to be bumped when analysis logic changes.

It is now commented to say so. This belongs in the same family as every other entry in
the failure catalogue: **the tool cached its own output keyed on its input, and a
change of logic without a change of key is invisible.**

---

## 7. Second pass: the authored layer

The assessment above holds, with one omission it did not catch. Everything §1 called
sound is *inference from structure* — boundaries, calls, mutations, ranges. The
slicer recorded none of what the author had written.

Measured across 2,446 Python files: **8,366 symbol docstrings (33% of symbols)** and
**946 module docstrings (39% of files)**, all discarded. The string `docstring` did
not appear anywhere in the file. Nor did decorators, base classes, or the exception
surface — each an explicit declaration of role that no amount of call-graph analysis
recovers. `@pytest.fixture` says "test scaffolding" in a way that a function's body
never will.

### 7.1 Identity was not unique

`_canonical_slice_id` built `file::name@body_hash` from the **bare** name. Two
identically-bodied methods in different classes of one file collide, and the second
overwrites the first — **467 symbols (1.8%) lost silently** across the seven
repositories. Names are now qualified through the enclosing class or function, using
a scope stack maintained around `generic_visit` and popped in its own `finally` so a
child that raises cannot corrupt its siblings' scope.

This is the same class of defect as DEFECT-1: a claim built on a key that is not
specific enough to carry it.

### 7.2 What was added

| Field | Kind | Note |
|---|---|---|
| `docstring` | authored | capped at `MAX_DOCSTRING_CHARS` so one essay cannot dominate a bundle |
| `decorators` | declared | target only; arguments are configuration, not claim |
| `bases` | declared | dotted bases resolve (`mixins.Loggable`) |
| `raises` | declared | **nested definitions excluded** — an inner `raise` is not the outer function's risk |
| `qualname`, `parent`, `parent_type` | structural | `parent_type` separates a method from a closure |
| `signature.arg_types` | declared | additive; `args` is unchanged for existing consumers |
| `module_docstring`, `exports` | authored | file level; `__all__` is the author naming the interface |

`AST_CACHE_VERSION` was bumped to `agnostic-stage4-v7.4-docstrings-qualnames`,
which is the lesson from §6 applied rather than re-learned.

### 7.3 Revised verdict

**As a semantic extractor: now yes.** The earlier verdict — sound on structure —
was accurate and incomplete. A slicer that reads a file and throws away the one
sentence explaining it is not extracting semantics, whatever its call graph does.
It now records what the author declared alongside what the AST implies, and keeps
the two distinguishable: `docstring` is quoted, never paraphrased, and every other
field remains inference.

### 7.4 Project-agnostic is not language-agnostic

The stated goal for these scripts was that they stop being project-specific. On that
narrow claim the analysis layer passes: the only project names left in
`semantic_slicer_v7.0.py` are provenance comments recording where a measurement came
from, the component vocabulary is generic software English (`test`, `model`,
`service`, `handler`, `util`, `route`, `dao`, `audit`), and the extractor imports and
runs against seven unrelated repositories with no configuration. The one coupling is
the CLI's `aletheia_tool_core` config helper, which the analysis path does not touch.

But **project-agnostic and language-agnostic are different claims**, and the second
is not true. Measured over the 2,224 indexed files:

| Extension | Files | With extracted symbols |
|---|---:|---:|
| `.py` | 1,436 | 1,277 |
| `.js` | 442 | **0** |
| `.rs` | 151 | **0** |
| `.tsx` | 114 | **0** |
| `.ps1` | 53 | **0** |
| `.sh` | 28 | **0** |

**788 files — 35% of the store — have no AST layer at all.** They exist as tier-1
nodes with a path and an import guess, and nothing below: no slices, no call edges,
no docstrings, no risk score, and no abstraction level finer than `file`. Every
measurement in this document describes the Python 65%.

That is a scope decision rather than a defect — `ast` is Python's, and nothing
equivalent ships in the standard library. It is recorded here because "agnostic" is
otherwise easy to read as a stronger claim than the evidence supports, and because
a JS/TS extractor would bring 556 files (25% of the corpus) into the layer that
everything else in this system consumes.
