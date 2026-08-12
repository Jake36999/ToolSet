# ToolSet

[![License](https://img.shields.io/github/license/Jake36999/ToolSet)](LICENSE)
[![Python](https://img.shields.io/badge/language-Python-blue.svg)](https://www.python.org/)
[![Dependencies](https://img.shields.io/badge/dependencies-stdlib--only-green.svg)](#aletheia_toolchain--the-managed-suite)

A workspace-analysis toolchain for feeding large or messy repositories to LLM
agents safely: manifest and mapping, architecture and runtime validation, and
a policy-checked MCP layer that exposes it all to a host model without
handing over a general-purpose filesystem tool.

## What's actually here

This repo has grown in three distinct layers, on purpose — not by accident:

1. **Legacy tools (repo root, frozen)** — `create_file_map_v2.py`,
   `semantic_slicer_v6.0.py`, `workspace_packager_v2.3.py`,
   `notebook_packager.py`. Superseded by the managed toolchain below, but
   deliberately kept unmodified for backward compatibility. Don't edit these.
2. **`aletheia_toolchain/` — the managed suite.** A 12-phase rebuild of the
   same tool family plus new ones (architecture validation, runtime
   forensics), each phase gated behind passing tests and explicit approval.
   289/289 tests passing as of Phase 12.
3. **`local_tool_assist_mcp/` + `.claude/skills/package-repo/`** — the MCP
   layer. Wraps the toolchain behind a narrow, policy-checked tool surface so
   a host model (LM Studio, Claude, or another MCP client) can call it
   directly instead of a human running scripts by hand.

## `aletheia_toolchain/` — the managed suite

Two-root model: `ToolSet/` (frozen legacy) vs. `ToolSet/aletheia_toolchain/`
(managed, current). Never mix them — commands run from `aletheia_toolchain/`
as the working directory.

| Phase | Tool | Does |
|---|---|---|
| 1 | `aletheia_tool_core/` | Shared config/manifest/report/security helpers used by every tool below. |
| 2 | `create_file_map_v3.py` | Builds a manifest CSV (`root, rel_path, abs_path, ext, size, mtime_iso, sha1`) of a project. |
| 3 | `manifest_doctor.py` | Validates a manifest CSV before downstream tools trust it. |
| 4 | `tool_command_linter.py` | Lints tool invocations against rules R001–R007. |
| 5 | `semantic_project_config.schema.json` | Config schema + profile resolution (`python`, `polyglot_runtime`, `training_pipeline`, etc). |
| 6 | `semantic_slicer_v7.0.py` | Config-integrated semantic slicing — the current slicer version. |
| 7 | `architecture_validator.py` | Validates project architecture against rules R-AV001–R-AV010. |
| 8 | `runtime_end_watcher.py` | Watches a run to completion, emits a 7-artifact output bundle. |
| 9 | `oom_forensics_reporter.py`, `runtime_slice_correlator.py`, `runtime_packager.py` | Out-of-memory forensics and runtime-slice correlation. |
| 10 | `pipeline_gatekeeper.py`, `bundle_diff_auditor.py` | Gates a pipeline run; audits diffs between bundles. |
| 11 | `workspace_packager_v2.4.py`, `notebook_packager_v3.1.py` | Current packager versions (supersede the frozen root copies). |
| 12 | `scripts/run_ci_checks.py` + `tests/test_e2e_pipeline.py` | CI driver and end-to-end regression suite. |

Run tests from `aletheia_toolchain/`:

```bash
python -m unittest discover -s tests -p "test_*.py" -v
```

CI runs this matrix on push/PR across Windows and Ubuntu, Python 3.10 and 3.11.

### Process discipline

A phase can't start until the prior phase's tests pass and an authorized user
approves it in writing. Hard rules for anyone (human or agent) working in
this tree: Python files contain only Python, no stray output artifacts land
outside `test_artifacts/`, legacy tools stay at the repo root untouched, and
unapproved code goes to `_quarantine/` — never straight to deletion.

This is enforced by a custom Copilot chat layer in `.github/`: a
`@gatekeeper` agent that rejects any change lacking actual terminal-verified
proof (editor diagnostics don't count), a `manifest-schema-guardian` skill
that blocks CSV schema drift, and a `scaffold-regression-fixtures` skill that
rejects fixtures containing prose instead of real data. See
`.github/CUSTOMIZATIONS.md` for the full workflow.

## `local_tool_assist_mcp/` — the MCP wrapper

A backend-only control layer around the toolchain above — explicitly **not**
a UI, chat interface, or general-purpose command runner. The non-goals are
written down and enforced: no autonomous background agent loop, no broad
filesystem read/write/delete tools, no generic file browser. It exposes a
narrow, policy-checked action surface (session handling, guided workflow
orchestration, tool registry) that a host model can call safely, documented
in `local_tool_assist_mcp/docs/backend_contract.md`.

## `package-repo` — Claude Code skill + MCP server

The newest layer (June 2026): packages a repository for LLM consumption,
available both as a Claude Code skill (`.claude/skills/package-repo/`) and as
a standalone MCP server (`package_repo_mcp.py`) for direct registration in
Claude Code or another MCP-capable client.

## `scout-repo` — Claude Code skill

A sibling to `package-repo` (`.claude/skills/scout-repo/`): instead of
packaging a repo for LLM consumption, it scouts one — scan, validate,
compile a semantic bundle, validate architecture against that bundle,
optionally trace a runtime command (tests/build/entrypoint) for real
timing and memory evidence, then gate everything into one
`SCOUT_REPORT.md`. Built for mapping an unfamiliar or large repository's
structure and health before working in it, not for packaging output.

## Status & scope

**Actively used, not abandoned.** This predates the move to local
agent-driven development, and most day-to-day use has shifted into the
Mark-XLVIII/Jarvis system — but the `aletheia_toolchain/` rebuild and the
`package-repo` MCP work both happened well after that shift, so treat this as
a maintained dependency, not a dead repo.

**Not a standalone product.** This is developer infrastructure that supports
other projects (Mark-XLVIII embeds a working copy; Agent_backend's
`TOOLSET_ROOT` env var points at it for Tool Assist). It's a strong example
of process discipline for a portfolio, not something to package and sell on
its own.

## Installation

```bash
git clone https://github.com/Jake36999/ToolSet.git
cd ToolSet
```

The managed toolchain is stdlib-only by design — no `pip install` required
for `aletheia_toolchain/`. The MCP layer needs the `mcp` package
(`pip install mcp`) to run `package_repo_mcp.py` or `local_tool_assist_mcp/`.

## License

[MIT](LICENSE).
