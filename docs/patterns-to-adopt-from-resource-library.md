# Patterns Worth Taking From The Resource Library

Written 2026-09-10, after using `D:\Resource-Library` as an outside agent and
assessing this toolchain the same day. Companion to
[`toolchain-validation-2026-09-10.md`](toolchain-validation-2026-09-10.md).

The library is a catalogue of sources, not a plugin — but its *own* construction
holds several disciplines this toolchain lacks, and each one below maps onto a
defect measured here rather than to a general preference.

Ordered by the size of the gap they close.

---

## 1. A staleness invariant on **inputs**, not only on observations

**Closes: F1, the critical finding.**

This toolchain already tracks staleness well — in one direction. `observation_stale`
knows when a coverage measurement has expired, `traced_at` records when, and
`--fresh` demands both. That is genuine and it works.

It has no equivalent for its own **inputs**. `pipeline --check` reports freshness
of *observations*; nothing asks whether the bundle, or the manifest that produced
it, is older than the tree it claims to describe. That is exactly how a 27-day-old
manifest silently determined the contents of seven repositories while every
rebuild exited 0.

The library states the rule this violates:

> `FAILURE_MUST_BE_LOUD` — An operation that can fail must be unable to fail
> silently. A check ships with a demonstration that it fires.

### The smallest adoption

One guard in `gen_bundles`, before the slicer is invoked:

```
if manifest.mtime < newest_source_file.mtime:
    fail loudly — do not analyse a list older than the tree it describes
```

`gen_bundles` already prints `no_manifest` and continues when a manifest is
*missing*. The asymmetry is the whole defect: absent is noisy, stale is silent.

---

## 2. Tool descriptions that say **when** to use them

**Closes: a gap I demonstrated on myself.**

`local_tool_assist_mcp` exposes eight tools as bare names:

```
archive_session_yaml   compile_handoff_report   create_session
lint_tool_command      read_report              run_semantic_slice
scan_directory         validate_manifest
```

Occurrences of `use_when` or equivalent guidance: **0**. The library's MCP server
has **20**, and its capability payload reads:

```
catalogue_status
  purpose  : "What the index holds and how stale it is"
  use_when : "before trusting an answer about coverage"

find_donor
  purpose  : "What could I take, given what I can actually run"
  note     : "constraints eliminate; they do not re-rank"
```

This is not documentation polish. Working against the library today I picked the
wrong surface repeatedly and reconstructed by hand what that payload states
outright — because I never connected to the server that would have told me. A
model connecting to *this* toolchain's MCP gets eight names and must guess the
same way.

`run_semantic_slice` in particular deserves a `note:` — nothing in its name says
it analyses a manifest rather than a directory, which is the misunderstanding
that F1 grew out of.

---

## 3. The brief: a request that must state what would disqualify an answer

**Closes: no mechanism exists here at all.**

`librarian brief open` refuses to accept a research request without at least one
`--rules-out`. The reasoning, from the library's workflow document, is that a
brief without a disqualifier is a topic list — and a topic list cannot be closed,
because nothing can fail it.

It then does two things this toolchain has no analogue for:

- **Answers coverage immediately.** Opening the three briefs today returned
  `uncovered`, `thin`, `thin` before any search happened — so effort went to the
  one that needed it.
- **Refuses to close while a candidate is undecided**, which is what makes
  negative results accumulate instead of evaporating.

### Why this toolchain needs it

Look at what happened in the last three sessions. Hierarchical descent was
measured and rejected (p < 0.0001). Statement-based tier-2 coverage was
considered and rejected (would move 320 of 431 slices). Unifying `observed_fraction`
across tiers was considered and rejected. **All three live only in prose**, in
documents someone has to already know to read. A fourth session may re-propose
any of them.

`roles.py` already implements the hard half of this — a human-asserted record
with author, timestamp and superseded history. A `decisions` register reusing
that shape, with a mandatory "what would have changed this", is a small addition
with a large memory effect.

---

## 4. Layer permissions: what each layer is *allowed* to assert

**Already present here in substance — worth naming explicitly.**

The library's rule:

| Layer | May assert |
|---|---|
| Data (`surveys/`) | facts about a repository; **may not draw a conclusion** |
| Information (`01-Resources/`) | what it does, with evidence cited |
| Knowledge (`03-Patterns/`) | what worked, generalised |

This toolchain enforces the same idea under a different name — measurement never
shares a field with reconstruction, `observed` never averages with
`flow_confidence`, and `describe.py` grades purpose as
`confirmed`/`authored`/`documented`/`inferred`/`unstated`.

The transferable part is the *framing*: stating the permission as a property of
the layer rather than of each field. `doc_classes.py` already does this for
documents (`MAY_HEADLINE`). Extending the same vocabulary to the store's tiers
would make the existing discipline legible to someone who has not read the code.

---

## 5. Reporting the limits of your own assurance

**Smaller gap than it first appeared — recorded honestly.**

`librarian integrity` runs 23 checks and reports 13 warnings, of which 9 are
`every_check_can_fail`: checks that have never been *demonstrated* to fire, and
so cannot be distinguished from checks that detect nothing.

My first measurement suggested this toolchain was far behind — a crude grep for
failure-asserting idioms found 3 of 32 tests in `test_architecture_validator.py`
and 1 of 20 in `test_pipeline_gatekeeper.py`. **That measurement was wrong.**
Counting by test *name* instead gives 16 of 32 and 11 of 20 named for a negative
case, and spot-checking confirms the second count. The validators here are
reasonably exercised against failure.

What remains worth taking is narrower: **a machine-checkable assertion that every
check has at least one test proving it fires**, rather than trusting that the
50% figure stays where it is. That is a meta-test, not a testing campaign.

---

## What not to take

- **A second catalogue.** The library's value is that a person read each source
  and formed a view. Pointing an automated ingester at it would produce the thing
  it was built to replace.
- **`LOCATE_DO_NOT_ADJUDICATE` as-is.** Right for a catalogue, wrong for a code
  store — when a query returns superseded code (F2), the store *should* say so
  rather than report it neutrally and let the reader decide.
- **The staging airlock**, for now. It exists because outside agents contribute
  to the library. Nothing outside contributes to this store yet.

---

## Order of work

1. **Staleness guard on `gen_bundles`** — closes the critical finding, is a
   handful of lines, and is the only one on this list that is currently losing data.
2. **`use_when` on the eight MCP tools** — cheap, and the failure it prevents is
   the one I demonstrated on myself today.
3. **Decision register** — reuse `roles.py`'s shape; start by recording the three
   rejections listed in §3 before they are lost.
4. **Layer-permission vocabulary** — documentation, no code.
5. **Meta-test for check coverage** — worth doing, smallest gap.
