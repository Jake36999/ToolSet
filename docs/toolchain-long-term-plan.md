# Toolchain Long-Term Plan

Written 2026-08-10. Supersedes nothing; extends
[`tool-skill-handover.md`](tool-skill-handover.md) (the *how to evaluate a plugin* checklist) and
[`tool-skill-inventory.md`](tool-skill-inventory.md) (the *what is installed* snapshot).

This document answers a different question from either of those: **given everything now installed,
what are the standing workflows, and what gets consolidated, deferred, or silenced?**

---

## 1. What changed this session

Two repos were evaluated (`3rd-party-tools/`, gitignored, see its
[`NOTES.md`](../3rd-party-tools/NOTES.md)). One was partially adopted; one was not.

### Adopted: headroom, MCP-only

| Step | Detail |
|---|---|
| Install | `uv tool install --python 3.13 "headroom-ai[proxy,code]"` → `C:\Users\jakem\.uv-bin\headroom.EXE` (v0.34.0) |
| MCP registration | `headroom mcp install --agent claude` → `~/.claude.json` `mcpServers.headroom`, absolute path, user scope |
| Global hook | `SessionStart` (`startup\|resume`) only, in a newly created `~/.claude/settings.json` |
| Backup | `~/.claude.json.bak-pre-headroom-20260810-144455` |

**Verified, not assumed.** Compression measured against real ToolSet files, in `tool`-role
messages (the default coding-agent profile deliberately skips `user` messages — testing with the
wrong message role reports a misleading 0%):

| Payload | Before | After | Saved | Router path |
|---|---:|---:|---:|---|
| `network_manifest.csv` (4k-line slice) | 432,024 | 3,802 | **99.1%** | `tabular` |
| 2,000-row JSON tool output | 112,040 | 60,069 | **46.4%** | `smart_crusher` |
| `network_doctor_report.json` | 378 | 296 | 21.7% | `smart_crusher` |
| `core.py` (1.5 MB source) | 412,520 | 412,520 | **0%** | `protected:recent_code` |

MCP handshake verified by direct stdio probe: `initialize` → `headroom 1.29.0`, `tools/list` → 3
tools (`headroom_compress`, `headroom_retrieve`, `headroom_stats`).

**Read the zeros as carefully as the wins.** Source code is *deliberately protected* by the
coding-agent profile — headroom is not a code-reading accelerator, and the 15–20% figure in its
README for coding agents comes from the full proxy path, not this one. The realistic win here is
**large structured tool output**: manifests, CSVs, JSON reports, search results. That happens to be
exactly what `aletheia_toolchain/` generates.

### Not adopted: awesome-claude-skills

A marketplace, not a plugin: 832 Composio skills (each needs a cloud API key; bulk-installing would
add roughly **80k tokens of session-start preamble**) plus 31 standalone skills, of which the
genuinely useful ones are already covered by installed equivalents. Vendored as reference only.
Per-skill verdicts are in [`NOTES.md`](../3rd-party-tools/NOTES.md).

### Environment finding worth keeping

This Claude Code runs inside an **MSIX/AppX container** (`Claude_pzs8sxrjxfjjc`). All `AppData`
writes are redirected to `C:\WpSystem\<SID>\...\LocalCache\`, and **atomic renames across that
boundary fail with `os error 17`**. Any future tool installed with uv needs its directories
redirected outside `AppData`:

```bash
UV_CACHE_DIR=C:\Users\jakem\.uv-cache UV_PYTHON_INSTALL_DIR=C:\Users\jakem\.uv-python UV_TOOL_DIR=C:\Users\jakem\.uv-tools UV_TOOL_BIN_DIR=C:\Users\jakem\.uv-bin uv tool install <pkg>
```

`C:\Users\jakem\.uv-bin` is **not on PATH**. Anything invoking these tools must use absolute paths —
which is why the MCP entry and the hook both do.

---

## 2. The actual problem: pathway sprawl

Roughly 62 skills are advertised, across families that were each installed for a good local reason
and never reconciled against each other. Four distinct clusters now answer overlapping questions.

### Cluster 1 — Repo comprehension (4 tools, no decision rule)

`graphify`, `scout-repo`, `package-repo`, `lmstudio-scout` all answer "help me understand this
codebase." They differ by an order of magnitude in cost and latency, and the choice is currently
made ad hoc per session. `lmstudio-scout`'s own description already warns it cost as much as
reading the source outright on a 69-file repo and took 15 minutes instead of seconds — that is a
pathway that actively loses when picked wrongly.

### Cluster 2 — Memory (six stores, no hierarchy)

1. Claude Code auto-memory — `~/.claude/projects/D--Aletheia-project-DEV-TOOLS-ToolSet/memory/` + `MEMORY.md`. **Active, 2 facts** (toolchain state, MSIX environment).
2. `anthropic-skills:consolidate-memory` — maintains (1).
3. `productivity:memory-management` — a *second, competing* two-tier CLAUDE.md + `memory/` convention.
4. Mark-XLVIII **`actions/jarvis_memory.py`** (not the repo root — corrected 2026-08-10) — 4,518 lines. **Verified once `F:` was mounted:** `sqlite3` ×12, `fts5`, `embedding` ×83, `vector` ×22, `project_id` ×37, `cosine` ×2. Still the strongest store here.
4b. Mark's **second** memory system — a separate `memory/` package (`memory_manager.py` + `long_term.json`), found during the Phase 5 survey. Mark has its own internal instance of exactly the sprawl problem this section describes. Out of scope here; flagged for whoever owns Mark.
5. `lmstudio-scout` project-local RAG at `<project>/.claude/scout/`.
6. graphify's knowledge graph — in **two** places, not one: `D:\work\graphify-out\` (the merged cross-repo graph) *and* `ToolSet/graphify-out/` (this repo's own). An earlier draft listed only the first.

Six stores, no defined precedence, and two of them (3 vs 1) actively disagree about where a fact
should live. The handover doc already caught this pattern once with `claude-code-memory-setup`; it
has simply reappeared from a different direction.

**Store 5 is an index, not a description — and not for the reason first assumed.** `lmstudio-scout`'s
SKILL.md reports that on one repo *11 of 30 stored snippets (37%) cited files that do not exist*, and
an earlier draft of this section took that as the live risk. **Measured here on 2026-08-10, path
fidelity was perfect: 36/36 brief citations and 12/12 stored snippets resolved to real files, 0%
fabricated.** Its allowlist mitigation works; the 37% is a pre-mitigation figure.

The real weakness is subtler: the *prose* is generic and sometimes overstates what a module does
(details in Phase 4). Its own warning still holds — "a wrong brief is read once, a wrong snippet is
recalled confidently for months" — but the failure mode to guard against is an inaccurate
*characterisation*, not a fictional *path*. Hence W2's rule: use it to find which file to read, then
read the file.

### Cluster 3 — Task tracking (3)

Built-in `TaskCreate`/`TaskList`, `productivity:task-management` (`TASKS.md`), and
`pkm-project`/`pkm-goal-tracking`.

### Cluster 4 — Visual output (4)

`mcp__visualize` (inline), the `Artifact` tool + `artifact-design`/`artifact-diagramming`,
`dataviz`, and the 8-skill `canvas` family (Obsidian JSON Canvas).

### The measurable cost — *measured 2026-08-10, and smaller than first claimed*

An earlier draft of this section asserted that the skill listing had overflowed its budget
(`skillListingBudgetFraction`, default 1% of the context window in characters) and that descriptions
were therefore being truncated, degrading trigger accuracy for everything. **That was measured and
found false.** Comparing delivered descriptions against their on-disk source:

| Skill | On disk | Delivered |
|---|---:|---|
| `lmstudio-scout` | 896 chars | complete |
| `canvas` | 746 chars | complete |
| `graphify` | 353 chars | complete |

No truncation is occurring. The correction matters, because it changes *why* Phase 1 is worth doing.

What is actually true:

- **Context cost is real but modest.** The 23 on-disk global skills cost ~7,600 chars (~1,900
  tokens) per session. The Phase 1 candidates — 13 `pkm-*` (595 tok), 7 secondary `canvas-*`
  (798 tok), 8 `finance:*` (~600 tok est., bundled so not measurable from disk) — total
  **≈2,000 tokens/session, about 1% of context.**
- **Mis-trigger risk is the stronger argument.** `finance:reconciliation`,
  `finance:variance-analysis` and `finance:close-management` are plausible false positives on
  data and reporting work in this repo; `pkm-search` and `pkm-project` on ordinary "search" and
  "project" phrasing. Removing 28 dormant candidates from the model's menu is the real win.

`skillOverrides` delivers both, needs no uninstalls, and is reversible per entry.

---

## 3. Target workflows

The goal is a **default path per intent**, so the choice is made once here rather than re-litigated
every session. Deviating is fine; deviating *by accident* is what this replaces.

### W1 · Understand an unfamiliar repo

```
graphify-out/ exists for it?  ──yes──►  graphify query first (already indexed, cheapest)
         │ no
         ▼
   under ~100 files?          ──yes──►  just read it (Glob/Grep/Read)
         │ no
         ▼
   under ~500 files?          ──yes──►  scout-repo  →  SCOUT_REPORT.md
         │ no
         ▼
   would blow context         ────────►  lmstudio-scout (local qwen3, source never enters context)
```

**Correction (2026-08-10): the last branch is a two-step pipeline, not a single tool.**
`lmstudio-scout` does **not** read raw sources. Dispatching it without `--bundle` fails outright:

> `"error": "no --bundle given"` — *"Produce one with ToolSet's semantic_slicer, then pass
> `--bundle`. Scouting reads the slicer bundle rather than raw sources, which is what keeps this
> affordable."*

So the large-repo path is:

```
package-repo --semantic  ->  semantic_slices.json  ->  lmstudio-scout dispatch --bundle <that>
```

This reframes `package-repo`: it is not only the "hand it to an external LLM" tool, it is a
**prerequisite of the lmstudio-scout branch**. Which also means the Windows exit-1 bug fixed in
Phase 4 was silently sitting under W1's most expensive path.

Orthogonal to all branches: **`headroom_compress`** — but see the W5 correction below before
assuming it saves context.

`scout-repo` already runs a `graphify-out/` presence check, so W1's first branch is partly
automated. Extending that check into an explicit routing recommendation is a Phase 2 item.

### W2 · Record what was learned

Precedence, highest first — write a fact **once**, at the narrowest scope that holds it:

| Scope | Store | Maintained by |
|---|---|---|
| Facts this project's agents need next session | Claude Code auto-memory + `MEMORY.md` | `anthropic-skills:consolidate-memory` |
| Cross-repo structure, dependencies, communities | graphify graph (`D:\work\graphify-out\`) | graphify re-ingest |
| Mark-XLVIII runtime knowledge | `jarvis_memory.py` (SQLite+FTS5+vectors) | Mark's own loop |
| Durable prose/reference for humans | `docs/` in-repo | by hand |

**Now enforced in [`CLAUDE.md`](../CLAUDE.md)** (loaded every session) rather than described only
here. As of 2026-08-10:

- **Retired:** `productivity:memory-management` — set to `off`; it duplicated row 1 under a
  different convention. Its bootstrappers (`start`, `update`) are `user-invocable-only` so they
  cannot silently recreate it.
- **Demoted to provisional, not a store:** `lmstudio-scout`'s `.claude/scout/` RAG. Findings must be
  verified against the real file, then promoted into rows 1–2. Justified by upstream's own measured
  37% fabricated-path rate — this is not a general suspicion of the tool, it is the number in its
  own SKILL.md.
- **Untouched:** `jarvis_memory.py` (handover rule 11; also `F:` unmounted, so unverifiable today).

### W3 · Produce a deliverable

| Need | Default |
|---|---|
| Explain something inline, disposable | `mcp__visualize` |
| Shareable page / report | `Artifact` + `artifact-design` (+ `artifact-diagramming` for diagrams) |
| Any chart, in any medium | `dataviz` **before** writing chart code |
| Obsidian vault visual | `canvas` family |
| `.docx` / `.pdf` / `.pptx` / `.xlsx` | `anthropic-skills:*` |

### W4 · Ship a change inside ToolSet

Unchanged and already working — recorded so it doesn't drift:
`aletheia_toolchain/` as CWD → `python -m unittest discover -s tests -p "test_*.py"` (289 tests) →
`scripts/run_ci_checks.py` → `simplify` → `security-review`. Never place managed files at ToolSet
root or DEV_TOOLS root.

### W5 · Context hygiene (new, standing)

1. `skillOverrides` to silence irrelevant families (§4, Phase 1).
2. `fewer-permission-prompts` once, to cut prompt churn on the read-only commands this repo uses constantly.
3. **`headroom_compress` — but read the limitation below before relying on it.**

> **Correction (2026-08-10): MCP-only headroom cannot reduce inbound context.**
> An earlier draft listed "`headroom_compress` on any tool output over ~10k tokens." That advice was
> wrong, and the reason is architectural, not a bug. To call `headroom_compress` the content must be
> passed to it **as a parameter** — meaning it has already entered the context window. The round trip
> therefore costs the original tokens *twice* (once receiving, once sending) and hands back a
> compressed copy. It cannot shrink what reaches the model.
>
> The headline 99.1% in §1 was measured through the **library** pipeline, where compression happens
> *before* content reaches the model. That is the proxy/wrap topology we deliberately did not adopt.
>
> What MCP-only mode is genuinely good for:
> - compressing content destined for **storage or handoff elsewhere** (a report, a file, another tool);
> - `headroom_retrieve`, for content the proxy compressed — which needs the proxy running.
>
> Measured evidence: a 505-token JSON payload through `headroom_compress` returned
> `router:noop`, 0% saved, while the **same 12 rows** through the library routed to `smart_crusher`
> for 25%. The library engages from ~1.6 KB upward (25% at 12 rows → ~47% plateau by 100 rows). The
> exact MCP-side gate was not pinned down; the `"too_small: < 500 tokens"` string in
> `ccr/mcp_server.py` is only a stats-display label, not the gate that fired.
>
> **Consequence for Phase 5:** if automatic context reduction is actually wanted, that requires the
> proxy — which is the `context-mode` vs `headroom` bake-off question in §7, not a settings tweak.

---

## 4. Roadmap

### Phase 1 — Trim the skill menu ✅ *(done 2026-08-10)*

Written to **`.claude/settings.json` (project scope, not global)** — deliberately: `finance:*` may
matter in other repos, and `pkm-*` becomes live once the `C:\personal` vault is adopted. Promote an
entry to `~/.claude/settings.json` only once a family is irrelevant *everywhere*.

| Mode | Count | Skills | Effect |
|---|---:|---|---|
| `off` | 8 | `finance:*` | Hidden from the model *and* from slash completion |
| `user-invocable-only` | 13 | `pkm-*` | Still runs via `/pkm-*`; invisible to the model |
| `name-only` | 7 | secondary `canvas-*` | Name listed, description dropped; `canvas` still routes |

**Post-restart verification (2026-08-10) — partially working.**

| Family | Result | Evidence |
|---|---|---|
| `pkm-*` (`user-invocable-only`) | ✅ **Works** | `Skill(pkm-check-links)` → *"disabled for model invocation in skillOverrides settings"* |
| `canvas-*` (`name-only`) | Assumed working | Same file, same mechanism; not separately probed |
| `finance:*` (`off`) | ❌ **Did not bind** | `Skill(finance:reconciliation)` loaded in full despite `"finance:reconciliation": "off"` |

The `pkm-*` result is the important one: it proves **the project `settings.json` is being read and
`skillOverrides` is functioning**. The failure is specific to plugin-provided skills.

**Why the plugin key is hard to guess.** Local skills key on their *directory* name, not frontmatter
— `pkm-check-links` bound successfully even though its frontmatter says `name: check-links` (the
previous session renamed directories but not frontmatter). For plugin skills the directory is
`reconciliation` while the listing displays `finance:reconciliation`, so both forms are plausible
and neither has been confirmed.

**Current state:** both forms are now written (16 `off` entries covering `X` and `finance:X`).
Unmatched keys are harmless no-ops, so whichever form is correct will bind on the next restart.

**Do not re-test by invoking the skill.** Two attempts were wasted that way: the second was served
from an in-session cache (*"Re-invocation — the skill instructions were previously loaded"*), and a
mid-session settings edit cannot be distinguished from a stale startup load. Check the skill listing
or `/finance:` autocomplete after a restart instead — cheap and unambiguous.

Also validated: file parses, **zero enum violations**, and all 20 local skill names resolve to real
directories on disk.

**Gotcha for future edits:** `skillOverrides` values are a strict enum
(`on` | `name-only` | `user-invocable-only` | `off`). Explanatory `_comment`-style keys placed
*inside* that object fail schema validation and can void the whole file. Keep commentary at the
top level, as the current file does.

Expected benefit, honestly stated: ~2,000 tokens/session and 28 fewer mis-trigger candidates —
**not** restored trigger accuracy, since nothing was being truncated.

### Phase 2 — Make W1 executable rather than documentary ✅ *(done 2026-08-10)*

`scout_repo_driver.py` gained a routing pre-flight (`preflight()` + `_walk_counts()`), wired into
`run_pipeline()` **before `scan()`** — the placement is the point. The pre-existing
`check_graphify()` runs *after* the whole pipeline, so anything it reported was a post-mortem; by
then the scout cost was already paid. Routing has to precede the work it routes.

- **New `--preflight-only` flag** — ~1s, no scan, no output directory. This is W1 as a runnable
  query rather than a diagram.
- **Recommends, never decides.** A full run continues even when the pre-flight points elsewhere; it
  prints the advice and records a note in the report. The caller may legitimately want architecture
  or runtime evidence that only this tool produces.
- **Thresholds are named constants** (`SMALL_REPO_MAX`, `SCOUT_REPO_MAX`) carrying a comment tying
  them to this document, so code and plan cannot drift apart silently.
- **The counting walk is independent of `create_file_map_v3.py`** — necessarily, since its job is
  deciding whether to pay for that scan. It prunes the usual heavy directories and caps at
  `WALK_FILE_CAP`.

Verified on real repos, all four branches exercised:

| Repo | Code files | Branch |
|---|---:|---|
| `local_tool_assist_mcp` / `aletheia_toolchain` / `awesome-claude-skills` | 31 / 39 / 65 | read directly |
| `headroom/proxy` | 103 | **scout-repo** |
| `headroom/` / `headroom/tests` / `headroom-main` | 520 / 780 / 1,716 | lmstudio-scout |
| ToolSet root (already graphed) | 100 | query graphify first |

Boundary behaviour confirmed exact: 99→read, 100→scout, 499→scout, 500→lmstudio. Full-pipeline
regression re-run clean (5 stages, gate WARN, matching the previously documented expectation), with
the new section rendering at the top of `SCOUT_REPORT.md` and `preflight` recorded in
`scout_results.json`.

Two Windows-specific defects were found and fixed during testing: an em-dash inside a `print()`
mangled to `?` on the cp1252 console (the driver forces UTF-8 on its *subprocesses*, not on its own
stdout), and `--preflight-only` printed an "Output Dir" it never creates. Console strings in
`preflight()` are now ASCII by rule; the report, being a UTF-8 file, is not constrained.

`aletheia_scout_*/` was added to `.gitignore` — generated output, and leftover scout dirs otherwise
get flagged as stray bundle artifacts by `manifest_doctor` on later runs.

### Phase 3 — Collapse the memory hierarchy ✅ *(done 2026-08-10)*

**The enforcement mechanism is a new `CLAUDE.md` at the repo root, not this document.** That is the
substance of the phase: a precedence rule written only here would be advisory, because nothing loads
this file automatically. `CLAUDE.md` loads every session, so the rule is actually in force. It is
kept deliberately short for the same reason — every line is a permanent context cost. Facts stay in
auto-memory; only *rules* go in `CLAUDE.md`. No project `CLAUDE.md` existed before this.

Skill overrides applied (project scope, dual-keyed bare + plugin-qualified):

| Skill | Mode | Reason |
|---|---|---|
| `memory-management` | `off` | Owns `CLAUDE.md` + `memory/` as a workplace-shorthand decoder (people, acronyms, deals). Competes directly with auto-memory, and there is no org shorthand in this repo to decode. It is `user-invocable: false`, so `off` is the *only* meaningful setting — `user-invocable-only` would make it wholly unreachable. |
| `start`, `update` | `user-invocable-only` | These bootstrap and refresh that same convention. Left model-invocable, they would simply recreate what `memory-management` was disabled to prevent. Still available on an explicit call. |
| `task-management` | **left on** | Belongs to Cluster 3 (task tracking), not the memory hierarchy. Out of scope for this phase; noted so the omission is deliberate rather than forgotten. |

**Graduation path for store 5.** `lmstudio-scout`'s `.claude/scout/` RAG is now explicitly
provisional: verify a finding against the real file, then promote it into auto-memory (facts) or
graphify (structure). It is never cited as settled fact. `.claude/scout/` was added to `.gitignore`
— it is generated, and must not be committed as though it were settled knowledge. (The 37%
fabricated-path figure that originally motivated this did not reproduce: Phase 4 measured 0%.
The gitignore still stands, on the prose-accuracy grounds recorded there.)

`jarvis_memory.py` was not touched, per handover rule 11. (`F:` was unmounted at the time of this
phase; it was later mounted for the Phase 5 survey, which inspected Mark read-only and still
changed nothing there.)

### Phase 4 — Exercise the unverified installs 🔶 *(partly done 2026-08-10)*

Policy unchanged: verify *as workflows reach them*, not by sweeping. A real run against real data is
the bar (handover rule 7); a tool no workflow reaches has not earned the effort. The first pass
therefore targeted only what W1 and W5 actually depend on.

| Tool | Result |
|---|---|
| `package-repo` (W1, external-LLM path) | ✅ **Now genuinely verified** — and a real bug was found and fixed. See below. |
| `headroom_compress` via MCP (W5) | ✅ Round trip works; **but the W5 correction above materially limits its usefulness.** |
| `lmstudio-scout` (W1, large-repo path) | ✅ **Verified end-to-end** once LM Studio was started — full `dispatch → status → collect → recall` cycle. See below. |
| `headroom_retrieve` | Not independently exercised — the store exists (`~/.headroom/ccr_store.db`) and a hash was returned, but retrieval was not round-tripped. |

**`package-repo` was broken on Windows the entire time, and the inventory's "active" status hid it.**
It prints `U+2713` and `U+2022` in its progress and summary output; on a cp1252 console these raise
`UnicodeEncodeError`. Consequences, in order of severity:

1. The process **exits 1 on every successful run** — any caller checking the exit code reads success
   as failure.
2. The crash lands *after* packaging but *before* `packaging_results.json` is written, so the run
   silently **loses an artifact**.

The failure is invisible if you only look at the output directory: four of five files were present
and valid. Fixed by reconfiguring `sys.stdout`/`sys.stderr` to UTF-8 at import (one guarded block
covering all 8 print sites and any added later), rather than ASCII-ing each glyph — the driver
already forces `PYTHONIOENCODING=utf-8` on its *subprocesses*, and this is the parent-process
equivalent it was missing. Re-verified: exit 0, glyphs render, all five artifacts written, three
stages `success`, valid bundle + semantic slices.

**Scope of the console-encoding bug — measured, and narrower than first claimed.** An earlier draft
called this "a standing class of bug in this toolchain." A scan of every `.py` under
`aletheia_toolchain/` and `.claude/skills/` for `print()` calls containing non-ASCII shows that is
wrong and unfair to the toolchain:

- **`aletheia_toolchain/` — zero occurrences.** All 13 tools are clean.
- The defect is confined to the two **skill drivers**, which are the newer, less-exercised code.

The scan did, however, find a third site I had missed: `scout_repo_driver.py:315` printed an
em-dash in **the fatal "scan did not produce a manifest — cannot continue" error**. That is the
worst possible place for it — the line reporting the real failure is itself what raises, so an
encoding traceback masks the actual cause. Pre-existing, not introduced by Phase 2.

Both drivers now carry the same guarded `sys.stdout/stderr.reconfigure(encoding="utf-8")` block at
import. Re-scan confirms zero unguarded sites remain. **The rule for new drivers:** if it prints
non-ASCII, it needs the guard — the toolchain scripts don't currently need it because they don't.

#### `lmstudio-scout` — verified end-to-end (2026-08-10)

`doctor` passed (19 models exposed, `qwen3-8b` available, `nomic-embed-text` at 768 dims), then a
real bounded run against `headroom/proxy`: `--quick`, 4 batches, 1,161 units, **4/4 succeeded, 0
failed**.

Three things worth carrying forward:

1. **Its ETA is honest about being wrong.** Predicted 5-7 min; actual **1,004 s (~17 min)** — almost
   exactly the "~3x low on a first run" caveat it prints. `timing_history.json` now exists, so
   subsequent estimates self-calibrate. Quote it to a user as a range, never as a deadline.
2. **Path fidelity is good — better than its own docs warn.** Every cited path was checked against
   disk: **36/36 in `SCOUT_BRIEF.md` and 12/12 stored snippets exist — 0% fabricated.** The
   allowlist mitigation described in its SKILL.md is doing its job. The 37% figure quoted in §2 is
   its *pre-mitigation* measurement and should not be read as the current rate.
3. **But the prose overstates, and that is the real caveat.** Spot-checking snippet claims against
   source: `auth_policy.py` was described as enforcing "access control" when its own docstring says
   *"Pure auth-mode and client classification policy"* — it classifies and enforces nothing;
   `forwarded_headers.py` was called "authentication header validation" when it is a trusted-gateway
   **CIDR allow-list** defending against `X-Forwarded-*` spoofing. Directionally right, mechanism
   lost.

**Therefore: treat the RAG as an index, not a description.** Use it to find *which file* to read,
then read the file. This is a materially different rule from "it hallucinates paths", and
[`CLAUDE.md`](../CLAUDE.md) now states it that way.

Still unverified: the `canvas-*` family, the 7 agents, the `coach` output-style, and the `pkm-*`
skills — none of which any current workflow reaches. Left deliberately.

### Phase 5 — MARK-XVLIII integration 📋 *(surveyed and designed 2026-08-10; not implemented)*

`F:` was mounted, so Mark could finally be inspected. **Nothing in Mark was modified** — it is a live
system, and the decision to route its traffic belongs to its owner. What follows is a costed design
against verified code, not speculation.

Routing was done by dogfooding W1: `--preflight-only` on Mark returned **184 code files, 3.0 MB,
graphify already ingested → query the graph first**, which is what was done.

#### Corrections to previously carried-over claims

| Claim (from handover doc / earlier drafts) | Verified reality |
|---|---|
| `jarvis_memory.py` at the repo root | It is at **`actions/jarvis_memory.py`**, 4,518 lines |
| SQLite + FTS5 + vectors + `project_id` | **Confirmed** — `sqlite3` ×12, `fts5`, `embedding` ×83, `vector` ×22, `project_id` ×37, `cosine` ×2. The description was right in substance. |
| Vault at `Jarvis_notes/.jarvis/memory.sqlite` | **Not found anywhere in the repo.** Either external to it or not yet created. Do not assume this path. |
| Mark has one memory system | It has **two**: `actions/jarvis_memory.py` *and* a separate `memory/` package (`memory_manager.py` + `long_term.json`). Mark has its own internal version of the sprawl problem in §2. |

#### Mark's actual tool-registration contract

Adding a tool to Mark is three edits, not one:

1. `main.py:427` — append to `TOOL_DECLARATIONS`
2. `actions/capability_registry.py:15` — add a `CAPABILITY_HELP` entry (`title`, `categories`, `summary`, `details`, `examples`, `safety`, `keywords`)
3. `main.py` ~3250+ — add a dispatch branch to the `if/elif` chain (`await loop.run_in_executor(None, lambda: fn(parameters=args, ...))`)

`build_registry(declarations=TOOL_DECLARATIONS, config=...)` merges 1 and 2.

#### The design decision — and a correction to §5 below

§5 previously argued that headroom's three MCP tools "are ordinary callable tools and slot into
that pattern." **That is now the worst of the three options**, for the same architectural reason as
the W5 correction: a tool can only compress content Mark's model has *already* pulled into context.

| Option | Cost | Verdict |
|---|---|---|
| **A. Point Mark's base URL at the headroom proxy** | **One config key.** `core/model_router.py:489` reads `cfg.get("lmstudio_url") or cfg.get("llm_url")`; set `"lmstudio_url": "http://127.0.0.1:8787/v1"` in `config/runtime.json`. | ✅ **Recommended.** Zero code change, fully reversible, and it is *exactly* the topology where the 99.1% was measured — compression happens before content reaches the model. |
| B. `compress(messages)` as a library in the send path | Edit `core/llm_client.py` / `core/model_router.py` | Viable, no extra process, but invasive and duplicates what the proxy does. |
| C. Register the MCP tools as Mark capabilities | 3 edits above | ❌ **Rejected.** Replicates the MCP-only limitation — cannot reduce inbound context, only re-compress what already arrived. |

#### Prerequisites and risks before anyone does Option A

- The **proxy must be running** (`headroom proxy --port 8787`); today only the MCP server is wired,
  and `headroom doctor` reports the proxy unreachable by design.
- Upstream marks the **Windows proxy path `partial`** in its own platform matrix. This is the one
  place that gap actually bites.
- Mark also routes **OpenAI and Anthropic** (`openai_url`, `anthropic_url`). Option A should start
  with `lmstudio_url` only — local, no cloud key, smallest blast radius.
- `config/runtime.json` currently has **no** `lmstudio_url` key, so Mark is falling back to
  `DEFAULT_LMSTUDIO_URL`. Adding the key is the whole change; removing it is the whole rollback.

---

## 5. The MARK-XVLIII seam

The `SessionStart` hook installed this session **is** the requested integration seam, and it is
honest to state its current status plainly:

> Today it is effectively a **no-op**. `headroom init hook ensure` is a best-effort "make sure the
> deployment profile is running" call. No profile is installed, so it exits 0 in ~527 ms having done
> nothing. It becomes meaningful the moment a headroom proxy profile is deployed for Mark.

That is the intended shape: the seam exists and is proven to execute, without asserting behaviour
that isn't there yet.

Why headroom fits Mark specifically, against the handover doc's Mark criteria:

- **No cloud key required.** Compression, retrieval and stats all run locally. It degrades to
  local-only cleanly — the exact property the handover doc says to check for.
- **OpenAI-compatible proxy** on `127.0.0.1:8787`, the same shape as Mark's LM Studio backend at
  `127.0.0.1:1234`. LM Studio was confirmed running on 2026-08-10 (19 models), so the pairing is
  now plausible — though the proxy itself has still never been started, so the pair remains
  untested end to end.
- **Additive, not duplicative.** It compresses *context in flight*; `jarvis_memory.py` stores
  *knowledge at rest*. They do not compete. This is the opposite of the
  `claude-code-memory-setup` mismatch.

> **Correction (2026-08-10): "fits the existing registration convention" was the wrong conclusion.**
> This section previously argued that `headroom_compress` / `_retrieve` / `_stats` "are ordinary
> callable tools and slot into that pattern." Registering them as Mark capabilities is in fact the
> **worst** of the three options, for the same architectural reason as the W5 correction: a tool can
> only act on content the model has *already* pulled into context, so it cannot reduce what arrives.
>
> The survey in Phase 4/5 found a far cheaper seam: Mark's `core/model_router.py:489` reads its
> backend URL from config (`cfg.get("lmstudio_url") or cfg.get("llm_url")`). Pointing that at the
> headroom proxy is a **one-key config change with no code edit** — and is precisely the topology
> where the 99.1% figure was measured. See Phase 5 for the full option comparison and prerequisites.

**Scope this honestly when it happens:** the *config* change is small, but standing up a reliable
proxy is not — upstream marks the Windows proxy path `partial` in its own platform matrix, and
today only the MCP server is wired. Phase 5, with its own session.

---

## 6. Open items

- **`/run-skill-generator` is a stale autocomplete entry — resolved 2026-08-10.** It offers itself
  in autocomplete because `~/.claude.json` carries
  `skillUsage["run-skill-generator"] = {usageCount: 3, lastUsedAt: 2026-08-09T12:15:04}`.
  Autocomplete draws on that usage history, but **no file matching `*skill-generator*` exists**
  anywhere under `~/.claude/`, `~/.claude.json`, `D:\Aletheia_project`, or the MSIX package root.
  So it was genuinely used three times on 2026-08-09 — the day of the previous tooling session —
  and has since been deleted. Invoking it now does nothing. Nearest live equivalent:
  `anthropic-skills:skill-creator`. Clearing the `skillUsage` entry would stop it being offered.
- **`~/.claude/settings.json` was created this session**, after the session started. Claude Code's
  settings watcher only watches directories that had a settings file at session start, so the
  `SessionStart` hook may not be picked up until the app is restarted. It is written correctly and
  its command is pipe-tested; if it does not fire next session, that watcher caveat is the reason.
- **Python 3.14 is still broken** (`python3` → orphaned launcher, `0x0003`). Not blocking: uv
  supplies its own 3.13, and system `python` is a working 3.11.3. Carried over from the previous
  session; still pending a decision.
- **The inventory files are now stale** — they predate headroom. Update
  `tool-skill-inventory.{md,json,csv}` when Phase 1 lands, so the status change and the
  `skillOverrides` decisions are recorded together rather than in two passes.
- **LM Studio was not running**, so the headroom ↔ LM Studio pairing central to Phase 5 is
  currently unverified.

---

## 7. Repository backlog triage *(2026-08-10)*

Assessed against the tracker at `C:\personal\efforts\projects\Toolset\plugin tracker and planning..md`.

**Headline: none of the nine "Not installed" repos help the consolidation goal.** They were found
while looking for "frameworks for consolidating tools and skills built for LLM models," but almost
all of them sit at a *different layer* — they are frameworks for **building an agent application**
or for **serving models**, not for organising the skills and tools a coding agent already has.

| Repo | Layer | Verdict |
|---|---|---|
| `langchain`, `llama_index` | Agent/RAG application framework | **Skip for this task.** Would introduce a competing abstraction over `jarvis_memory.py` — the exact mismatch handover rule 11 warns about. |
| `autogen`, `AutoGPT`, `Flowise` | Agent orchestration / end-user products | **Skip.** Alternative agent runtimes, not consolidators. Nothing to integrate into Claude Code's skill layer. |
| `ray`, `BentoML` | Distributed compute / model serving | **Skip.** Cluster-scale serving infra; enormous overkill for one Windows box. |
| `llama.cpp` | C/C++ inference engine | **Already present in effect** — LM Studio (Mark's backend at `127.0.0.1:1234`) embeds it. Direct use only if LM Studio is ever dropped. |
| `Agent-Reach` | Capability (web/social reading) | **Defer, not skip.** Genuinely free (Jina Reader, yt-dlp, browser sessions), no mandatory keys. But it is a *capability*, not a consolidator; Windows support is unstated; Reddit/Twitter paths want login credentials and reuse of an existing Chrome session — a credential surface to review before adopting. |
| `awesome-claude-skills` | Skill marketplace | **Done** — reference only, see §1. |
| `headroom` | Context compression | **Done** — adopted MCP-only, see §1. Tracker row says "Not installed" and is now stale. |

### The one on-target repo is filed under the wrong heading

[`mksglu/context-mode`](https://github.com/mksglu/context-mode) is listed as "reference material for
remember me," but it is **the single most relevant repository in the whole tracker** to this plan.
It is a direct alternative to the headroom decision just made:

- **Local-only, no cloud key. SQLite + FTS5. Windows supported** (prebuilt `better-sqlite3` binaries).
  Technically a clean fit.
- **Its compression mechanism is different, and covers headroom's gap.** headroom compresses payloads
  *after* they are produced and scored **0% on Python source** (protected by the coding-agent
  profile). context-mode instead *sandboxes execution* so raw output never enters context at all
  (56 KB log → 299 bytes), plus intent-driven FTS5 filtering and "one script replaces ten tool
  calls." That directly addresses the code-reading case headroom does not.
- **But it collides on two fronts.** It also persists session memory in its own SQLite store — a
  **seventh** memory store against §2's six — and its whole value depends on *routing enforcement*,
  which is the same job W1 assigns to `scout-repo`.
- **And its hook posture is the most aggressive yet seen.** The Claude Code plugin registers
  `PreToolUse`, `PostToolUse`, `UserPromptSubmit`, `PreCompact`, `SessionStart` and `Stop`, all
  auto-executing, **not opt-in after install**, and `PreToolUse` *redirects or blocks shell commands*.
  Both hooks excluded in §1 were milder than this.

**Recommendation:** treat it as a deliberate **headroom vs. context-mode bake-off**, run *after*
Phase 3 settles the memory hierarchy — not as a bolt-on. Installing both would put two systems in
charge of the same tool outputs and add a seventh memory store to a plan whose whole point is
reducing to one. If it wins, it likely *replaces* the headroom MCP rather than joining it.
