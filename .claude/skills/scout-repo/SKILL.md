---
name: scout-repo
description: "Scout a large or unfamiliar repository - scan it, validate the manifest, compile a semantic bundle, check architecture against that bundle, optionally trace a runtime command (tests/build/entrypoint) for real timing and memory evidence, and gate everything into one SCOUT_REPORT.md. Use when asked to map a codebase's architecture, capture runtime dynamics, snapshot/compile a repo on demand, or 'scout' / 'review' / 'map' an unfamiliar or messy project before working in it. Also the router for that whole decision: run it with --preflight-only to get a ~1s recommendation of which tool actually fits this repo (read directly / scout-repo / lmstudio-scout / query an existing graphify graph) before committing to any of them."
---

# Aletheia Repository Scout Skill

**Map what a repository actually is — structure, architecture health, and (optionally) real runtime behavior — before you start changing it.**

This wraps the Aletheia toolchain's own tools (the same ones behind `package-repo`) into a scouting pass: instead of packaging a repo for LLM consumption, it produces a verdict and an evidence-backed report about the repo's health and shape.

## What it does

1. **Scan** — walk the target repo into a manifest CSV (`create_file_map_v3.py`)
2. **Validate the manifest** — flag missing files, suspicious paths, stray bundle artifacts (`manifest_doctor.py`)
3. **Compile a semantic bundle** — the "on-demand compile" step: AST-derived slices/imports for every file (`semantic_slicer_v7.0.py`)
4. **Validate architecture** — check that compiled bundle against structural rules R-AV001–R-AV010 (`architecture_validator.py`)
5. **(optional) Trace a runtime command** — wrap a caller-given command (test suite, build, entrypoint) and capture timing/exit code/memory samples (`runtime_end_watcher.py`), then run OOM forensics and runtime-to-slice correlation on that trace
6. **Gate** — combine manifest + architecture (+ runtime, if traced) reports into one PASS/WARN/BLOCK verdict (`pipeline_gatekeeper.py`)
7. **Report** — synthesize everything into `SCOUT_REPORT.md` (Verdict, Technologies Used, Architecture Findings, Runtime Dynamics, Weaknesses/Risks) + `scout_results.json`

## Prerequisites

- Python 3.10+ (this repo's `aletheia_toolchain/` is stdlib-only — no `pip install` needed for the core pipeline)
- `psutil` optional — only improves `--metrics-mode full` runtime sampling; degrades gracefully without it

## Routing pre-flight — check this tool is the right one first

**scout-repo is not always the right answer, and it now says so itself.** Every run begins with a
routing pre-flight that counts code files, checks for a prior graphify ingestion, and names the tool
that actually fits. It runs *before* the scan, so the recommendation is actionable rather than a
post-mortem.

```bash
python .claude/skills/scout-repo/scout_repo_driver.py --repo /path/to/repo --preflight-only
```

`--preflight-only` does just the routing analysis and exits — no scan, no output directory, ~1s.
Use it as the cheap "which tool should I reach for?" query.

| Code files | Recommendation |
|---|---|
| `graphify-out/graph.json` exists | `/graphify` — query the existing graph first (checked before size) |
| < 100 | Read directly with Glob/Grep/Read — cheaper than any pipeline |
| 100–499 | **scout-repo** — its sweet spot |
| ≥ 500 | `lmstudio-scout` — offloads to local qwen3 so source never enters context. **Two-step: it needs a bundle first** (below) |

**The `lmstudio-scout` branch is a pipeline, not a single command.** It refuses to read raw sources
(`"error": "no --bundle given"`), so produce a slicer bundle first:

```bash
python .claude/skills/package-repo/package_repo_driver.py --repo <target> --semantic --output-dir <out>
python ~/.claude/skills/lmstudio-scout/scout.py dispatch --repo <target> \
  --bundle <out>/semantic_slices.json --project <YOUR project dir> --quick
```

Pass `--project` explicitly — scout memory belongs to the project you're *working in*, not the repo
being scouted. `--quick` caps it at 4 batches. Requires LM Studio running on `:1234`.

Thresholds live in `SMALL_REPO_MAX` / `SCOUT_REPO_MAX` at the top of the driver and deliberately
match the numbers in `docs/toolchain-long-term-plan.md` W1 and in lmstudio-scout's own description,
so code and doc cannot drift apart silently.

**The pre-flight advises; it never decides.** A full run continues even when the recommendation
points elsewhere — it just prints the advice and records a note in the report. That is intentional:
the caller may have a reason (wanting architecture or runtime evidence specifically, which only this
tool produces). Nothing is auto-routed or auto-aborted.

The counting walk is independent of `create_file_map_v3.py` — it has to be, since its whole purpose
is deciding whether to pay for the scan. It prunes the usual heavy directories (`.git`,
`node_modules`, `venv`, `dist`, `target`, `graphify-out`, prior `aletheia_scout_*` output…) so
vendored trees don't inflate the count, and caps at `WALK_FILE_CAP` files.

Verified across real repos: 31 / 39 / 65 files → read-directly; 103 → scout-repo; 520 / 780 / 1,716
→ lmstudio-scout; ToolSet root (already graphed) → graphify.

## Agent usage (primary path — run the driver)

### Static scout (always works, no command needed)

```bash
python .claude/skills/scout-repo/scout_repo_driver.py --repo /path/to/target/repo
```

Output lands in `<repo>/aletheia_scout_<timestamp>/SCOUT_REPORT.md` by default (override with `--output-dir`).

### Scout with a runtime trace

If you know a command that exercises the repo (its test suite, a build, an entrypoint), pass it with `--trace-cmd` to also capture real timing/exit-code/memory evidence:

```bash
python .claude/skills/scout-repo/scout_repo_driver.py \
  --repo /path/to/target/repo \
  --trace-cmd python -m pytest -x
```

**`--trace-cmd` MUST be the last flag.** It uses `argparse.REMAINDER` (same convention as `runtime_end_watcher.py`'s own `--cmd`) — every token after it, including any of the driver's own flags like `--verbose`, is swallowed into the traced command. Put `--verbose`/`--output-dir`/etc. *before* `--trace-cmd`.

Verified end-to-end against this repo's own `aletheia_toolchain/` (82 files) with:

```bash
python .claude/skills/scout-repo/scout_repo_driver.py \
  --repo aletheia_toolchain \
  --trace-cmd python -m unittest discover -s tests -p test_*.py
```

This traced the real test suite (**"Ran 289 tests in 49.174s ... OK"**, matching the README's claim), produced an architecture PASS, a manifest WARN (2 stray bundle artifacts — `tests/test_bundle_diff_auditor.py` name collision and a leftover `ToolSet_bundle_20260617_231808/` snapshot dir), an OOM risk of NONE, and an overall gate verdict of WARN. All 8 stages returned exit 0 (`scout_results.json` records real stdout/stderr per stage — check it if a stage looks off).

### With a project config profile

```bash
python .claude/skills/scout-repo/scout_repo_driver.py \
  --repo /path/to/target/repo \
  --config /path/to/semantic_project_config.json \
  --profile ci
```

Passed through to the scan, slice, and architecture-validate stages.

## Companion: `/graphify` for structural mapping

`graphify` is a separately-installed Claude Code skill (global, not part of this repo) that builds a community-detected knowledge graph of a codebase — complementary to this skill's rule-based architecture checks. It's easy to forget to run: graphify's own trigger phrase is tuned for *querying* a repo it has already graphed ("especially when `graphify-out/` exists"), not for prompting the first-time ingestion — so on a repo nobody has graphed yet, nothing nudges you to run it.

`scout_repo_driver.py` closes that gap itself instead of just documenting around it: every run does a read-only check for `<repo>/graphify-out/graph.json` (`check_graphify()`, called from `run_pipeline()` right before the report is written) and always emits a **"Structural Mapping (graphify)"** section in `SCOUT_REPORT.md`:

- **If already ingested** — pulls the God Nodes and Surprising Connections sections out of `graphify-out/GRAPH_REPORT.md` straight into the scout report.
- **If not** — prints an explicit, repo-path-specific line telling you to run `/graphify <repo>` before this section is going to have anything in it. Not a footnote you can miss — it's in every report, every time.

To actually ingest, run graphify as its own step (never from inside the driver — see below), then re-run `scout_repo_driver.py` to pick up the result:

```
/graphify /path/to/target/repo
```

Don't try to invoke `/graphify` from inside `scout_repo_driver.py` itself. Its first-time build step dispatches Claude subagents for semantic extraction of non-code files (see its own `SKILL.md`), which only an agent host can do, not a plain subprocess — and it's a third-party-managed skill (reinstalled/upgraded via its own `graphify install`), so this repo shouldn't assume anything about its internals beyond the two on-disk files it already reads. Keep the two composed at the skill layer: graphify ingests, scout-repo reads the result back.

## Human path (if needed for testing)

Same command, run from anywhere (the driver resolves the toolchain via its own file location, not CWD):

```bash
python ToolSet/.claude/skills/scout-repo/scout_repo_driver.py --repo ~/some-project --verbose
```

Ctrl-C cancels the run. `--verbose` echoes each stage's underlying command and captured stdout/stderr as it runs (unless swallowed by `--trace-cmd` — see Gotchas).

## Gotchas

**Two of the toolchain's own docs are wrong about CLI flags — the driver uses the real ones.** `aletheia_toolchain/docs/toolchain_overview.md` and `docs/agent_workflows.md` both document `architecture_validator.py --manifest <csv>` and `oom_forensics_reporter.py --metrics-json <file>`. Running `--help` on the actual scripts shows neither flag exists:
- `architecture_validator.py` takes `--bundle <slicer JSON>` (not a manifest CSV — it validates the *compiled* bundle, which is why slicing must run before architecture validation)
- `oom_forensics_reporter.py` takes `--runtime-report <DIR>` (the whole watcher output directory, not a single metrics file)

The driver was built against the verified `--help` output, not the docs. If you're extending this driver and reach for the docs, verify against `--help` first — they've drifted at least twice already.

**`local_tool_assist_mcp`'s tool registry has noop stubs for exactly the tools this skill needs.** `tool_registry.py`'s `REGISTRY` entries for `validate_architecture`, `watch_runtime_end`, `report_oom_forensics`, `correlate_runtime_slice`, and `package_runtime` all use `_noop_flags`/`_noop_artifacts` — meaning if you tried to reach them through `backend_api.py`'s session/policy flow (like `run_semantic_slice` or `scan_directory`), the underlying script would get invoked with no arguments and fail. That's why this driver calls the toolchain CLIs directly via `subprocess`, the same way `package-repo`'s driver does, instead of going through the MCP layer.

**`runtime_end_watcher.py` prints nothing to stdout on success.** Don't take silence as a hang or failure — check `<out-dir>/runtime_summary.md` or the exit code.

**`--trace-cmd`'s CWD is the target repo, not `aletheia_toolchain/`.** Every other stage uses absolute paths so CWD doesn't matter, but a traced command like `python -m pytest` needs to resolve its own relative paths (test discovery, config files) against the repo being scouted. The driver sets `cwd=<repo>` specifically for the `runtime_end_watcher.py` invocation — if you fork this driver, don't lose that override.

**Architecture findings are gated on the bundle being clean AST.** A WARN like `R-AV008a` ("N syntax error(s) in bundle") usually means a source file has a real problem, not that the validator is broken — e.g. this surfaced a genuine UTF-8 BOM (`U+FEFF`) at the top of `local_tool_assist_mcp/backend_api.py` during testing, which the standard `ast.parse` chokes on.

**Redaction false positives.** Same as `package-repo`: `sanitize_content` may redact high-entropy lines (e.g. lambdas with `"key"` in them) as `[REDACTED_HIGH_ENTROPY]` inside `bundle.json`. Source files are never touched — read the real file if a slice looks suspiciously redacted.

## Troubleshooting

### "scan did not produce a manifest — cannot continue" (exit 1)
The only stage the driver treats as fatal. Check `--repo` is an absolute, existing directory. Everything downstream (doctor/slice/architecture/gate) is non-fatal by design — a stage that fails to produce output is skipped and noted in `scout_results.json`, and the pipeline still finishes with whatever it has.

### Gate verdict is WARN and you're not sure why
Read `SCOUT_REPORT.md`'s Verdict section first — it lists `failed_gates`/`warning_gates` by `gate_id`. Then check the matching `*_report.md` (`doctor.md`, `arch_report.md`) for the actual finding.

### Unicode/encoding errors on Windows
The driver sets `PYTHONIOENCODING=utf-8` on every subprocess it launches. If you're invoking the toolchain scripts directly outside the driver, set it yourself.

## For developers: understanding the pipeline

`scout_repo_driver.py`'s `ScoutRepoDriver` runs six stages in order (`scan → doctor → slice → architecture → runtime_trace(optional) → gate`), then `write_report()` reads back the resulting JSON artifacts and synthesizes `SCOUT_REPORT.md`. Each stage is independent and non-fatal past `scan`; `self.results["stages"][label]` always records `status`/`returncode`/`stdout_tail`/`stderr_tail` regardless of success, so `scout_results.json` is a complete audit trail even on a partial run.

The report synthesis is deliberately mechanical — it only restates what the JSON reports say (statuses, counts, findings, the extension histogram from the manifest CSV). It does not invent maturity judgments, portfolio narrative, or "how good is this codebase" commentary. Add that on top, by hand, after reading the report — don't extend the driver to fabricate it.

## Testing the skill

```bash
cd ToolSet/
python .claude/skills/scout-repo/scout_repo_driver.py --repo ./local_tool_assist_mcp --verbose
```

Expected: `SCOUT_REPORT.md` in `local_tool_assist_mcp/aletheia_scout_*/` in under 15s, gate verdict WARN (1 architecture finding: a BOM character in `backend_api.py`), manifest PASS, and a "Structural Mapping (graphify)" section telling you it hasn't been ingested yet (it hasn't, unless you've run `/graphify` on this repo since).
