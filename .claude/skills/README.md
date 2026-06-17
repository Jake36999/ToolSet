# Aletheia Claude Skills

This directory contains Claude skills that wrap Aletheia toolchain utilities for use by Claude and other agents.

## Available Skills

### `package-repo` — Repository Packaging for LLM Services

**Skill name:** `/package-repo`

Package any Git repository into optimized formats for consumption by Claude, OpenAI, LM Studio, and other LLM services.

**Features:**
- Multi-format output (JSON, XML, text)
- Semantic code extraction and slicing
- Manifest-driven file selection
- Automatic security redaction (API keys, passwords, certificates)
- Repository metadata and dependency extraction
- Support for both local and cloud LLM backends

**Quick start:**
```bash
python .claude/skills/package-repo/package_repo_driver.py \
  --repo /path/to/target/repo \
  --format json
```

See [package-repo/SKILL.md](package-repo/SKILL.md) for complete documentation.

## Using these skills with Claude

### In Claude Code (CLI)
When a skill's `description:` matches your request, it auto-loads:

```bash
claude
> /package-repo --help
> I need to package my project for Claude Cloud
```

### In the Claude API
Skills become available as MCP tools in code agents. The skill's `driver.mjs` or Python equivalent is invoked with parameters from your request.

### Sharing skills
Commit these skill directories to version control. They're auto-discovered from `.claude/skills/` in any repository.

## Creating new skills

Each skill lives in its own subdirectory with:

```
<skill-name>/
  SKILL.md            ← Frontmatter + agent-facing docs
  driver.mjs          ← (or driver.py, driver.sh) execution harness
  (supporting files)
```

The `SKILL.md` frontmatter tells Claude how to invoke the skill:
```yaml
---
name: skill-name
description: One-line hook for matching user requests
---
```

The driver is the executable that performs the work—it may call external tools, scripts, or orchestrate complex workflows.

## Philosophy

Skills bridge the gap between **user intent** and **tool invocation**. A skill:
- Is **discoverable** — Claude recognizes user requests that match the description
- Is **executable** — the driver script runs on a clean machine without setup
- Is **verifiable** — documented via tested examples in SKILL.md
- Is **composable** — multiple skills chain together for complex workflows

Skills are **not** documentation. If the driver is complex, invest in making it work reliably rather than writing longer prose to explain workarounds.
