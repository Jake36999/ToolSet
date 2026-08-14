# Semantic Slicer — Test Results and Fit for Purpose

Written 2026-08-14. Tests live in
[`aletheia_toolchain/tests/test_semantic_slicer.py`](../aletheia_toolchain/tests/test_semantic_slicer.py)
(32 tests, 5 marked `expectedFailure` and keyed to the defects below).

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

This is also the reason the "HIGH static confidence is observed 15.4% of the time"
inversion looks as stark as it does — part of that gap is genuine (scripts are not
unit-tested) and part is the slicer being unable to see past a file boundary.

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

`_classify_component` does `if keyword in name.lower()`, so `latest_snapshot`,
`contest_results` and `fastest_path` all classify as `testing`. Same failure mode found
and fixed in the code-intelligence package's own test detection. Low impact — the field
is metadata rather than a filter — but it is wrong wherever it appears.

### DEFECT-4 — Dynamism counted per slice, not per occurrence (minor)

`_build_execution_paths` counts *slices containing* dynamic behaviour, not the amount of
it. A file where one function uses `eval`, `exec` and `getattr` scores MEDIUM; a file
where two functions each use one scores LOW. More dynamism concentrated in one place
rates as **more** trustworthy, which is backwards.

### DEFECT-5 — Provenance is deliberately incomplete (design trade-off)

`"generated_at": None if self.deterministic else self.timestamp` — in deterministic
mode, which is the mode used, the bundle records no time at all. That is why
`traced_at` in the store had to be recovered from coverage artefact mtimes rather than
read from the bundle.

File fingerprints are `sha1(...)[:8]` — 32 bits. Across 2,224 files the collision
probability is around 0.06%: small, but a fingerprint that can collide is not a
fingerprint.

---

## 3. Fit for purpose

**As a slice extractor and identity scheme: yes.** Boundaries, ranges, signatures,
mutations and stable ids are correct, and coverage mapping onto its line ranges works.
That is the majority of what the store consumes.

**As a call-graph and execution-flow engine: no.** DEFECT-1 makes those two layers
intra-file summaries wearing the name of a workspace graph. They should be read as
"what happens inside this file", and any downstream claim that depends on cross-file
reachability is currently unsupported.

**As a risk model: partially.** The shape is reasonable — connectivity, mutations,
side effects, log-scaled — but two of its four inputs are compromised (connectivity by
DEFECT-1, side effects by DEFECT-2).

The honest framing: it is a **good file-level semantic extractor** that has been
consumed as though it were a workspace-level graph engine.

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
