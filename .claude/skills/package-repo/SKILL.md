---
name: package-repo
description: Package repositories for local/cloud LLM services with semantic code extraction and multi-format output
---

# Aletheia Repository Packager Skill

**Package any Git repository into optimized formats for consumption by Claude, OpenAI, LM Studio, and other LLM services.**

This skill orchestrates the complete Aletheia toolchain to intelligently package repositories, extracting semantic structure, generating manifests, and producing output in multiple formats (JSON, XML, text) suitable for different LLM backends and constraints.

## What it does

The packager performs a complete analysis and bundling pipeline:

1. **Repository scanning** — Safely traverses the directory tree, detecting binary files and respecting ignore rules
2. **File analysis** — Extracts semantic structure (functions, classes, dependencies) when requested
3. **Smart filtering** — Supports manifest-driven selection, config-based exclusion rules, and size limits
4. **Format generation** — Produces JSON, XML, and text bundles suitable for different consumers
5. **Metadata export** — Includes repository maps, dependency graphs, and content summaries
6. **Security** — Automatically redacts sensitive patterns (API keys, passwords, certificates)

## Prerequisites

- Python 3.10+ (3.11+ recommended)
- Access to a Git repository to package
- Aletheia toolchain (`aletheia_toolchain/` directory with core tools)

## Agent usage

### Basic packaging

Package a repository with default settings:

```bash
cd <unit>/
python .claude/skills/package-repo/package_repo_driver.py \
  --repo /path/to/target/repo \
  --format json
```

Output: `aletheia_package_<timestamp>/workspace_bundle.json` (and metadata)

### Semantic extraction (intelligent slicing)

Extract only the semantically relevant code for a specific agent task:

```bash
python .claude/skills/package-repo/package_repo_driver.py \
  --repo /path/to/target/repo \
  --semantic \
  --format json
```

Output: Also includes `semantic_slices.json` with dependency-aware code slices.

### Multiple output formats

Generate bundles for different LLM backends (Claude, OpenAI, local):

```bash
python .claude/skills/package-repo/package_repo_driver.py \
  --repo /path/to/target/repo \
  --format json xml text
```

Generates: `workspace_bundle.json`, `workspace_bundle.xml`, `workspace_bundle.txt`

### Manifest-based selection

Package only files listed in a manifest CSV (headers: `abs_path`, `rel_path`):

```bash
python .claude/skills/package-repo/package_repo_driver.py \
  --repo /path/to/target/repo \
  --manifest files.csv \
  --format json
```

### With config profile

Apply exclusion rules and size limits from a semantic project config:

```bash
python .claude/skills/package-repo/package_repo_driver.py \
  --repo /path/to/target/repo \
  --config project_config.json \
  --format json
```

### Custom output directory

Route output to a specific location instead of auto-generated:

```bash
python .claude/skills/package-repo/package_repo_driver.py \
  --repo /path/to/target/repo \
  --output-dir /tmp/llm_packages \
  --format json
```

### Full pipeline example

Combine semantic slicing, manifest filtering, and all output formats:

```bash
python .claude/skills/package-repo/package_repo_driver.py \
  --repo /path/to/target/repo \
  --semantic \
  --manifest critical_files.csv \
  --config .aletheia/config.json \
  --output-dir ~/llm_packages \
  --format json xml text \
  --verbose
```

## Output formats

### JSON format (`workspace_bundle.json`)

Structured bundle with:
- Complete file tree with contents
- Metadata (timestamps, file sizes, language detection)
- Dependency information
- Security redaction markers

**Best for:** Claude, OpenAI, structured LLM processing, programmatic consumption

### XML format (`workspace_bundle.xml`)

Hierarchical XML representation:
- Nested file structure
- Attribute-based metadata
- Suitable for tools expecting XML input

**Best for:** Enterprise integrations, XML parsers, legacy systems

### Text format (`workspace_bundle.txt`)

Human-readable, line-delimited format:
- File paths and metadata as plaintext
- Raw source code concatenated with separators
- Suitable for simple text-based processing

**Best for:** CLI tools, grep-friendly inspection, legacy text processors

## Semantic slices output (`semantic_slices.json`)

When `--semantic` is enabled, generates intelligent code slices:
- Functions and classes with full dependency context
- Call graphs and data dependencies
- Heatmaps of frequently accessed code
- Size-optimized selections for different agent tasks

**Use case:** Agent needs to understand only the relevant subsystem without loading entire repository

## Metadata files

### `PACKAGE_METADATA.json`

Summary of packaging run:
```json
{
  "package": {
    "repo": "/path/to/repo",
    "repo_name": "example-repo",
    "created_at": "2026-06-17T23:20:17Z",
    "packager_version": "2.0"
  },
  "formats": ["json", "xml"],
  "semantic_slicing_enabled": true,
  "outputs": {
    "workspace_bundle": "workspace_bundle.json",
    "semantic_slices": "semantic_slices.json"
  }
}
```

### `packaging_results.json`

Detailed execution log with timing, file counts, and warnings.

## Gotchas

**Large repositories (>1GB):** Packaging may take minutes. Use manifest filtering to subset. Semantic slicing is optional and slower—disable for speed.

**Windows line endings:** JSON bundles preserve CRLF. If consuming on Unix, normalize with `dos2unix` or strip `\r` during parsing.

**Symlinks and recursive dirs:** Packager follows symlinks once per path. Circular links are detected and skipped.

**Python path (Linux containers):** If `python3.11` is not in `$PATH`, reference the full interpreter: `/usr/bin/python3.11 ./package_repo_driver.py ...`

**Redaction:** Sensitive patterns (API keys, passwords, certs) are replaced with `[REDACTED_SENSITIVE_PATTERN]`. Cannot be reversed. If you need raw content, disable with `--no-redaction` (not exposed in agent path—edit driver if required).

## Troubleshooting

### "Repository path does not exist"
Verify the path is correct and absolute, not relative. Use `realpath /path/to/repo` to confirm.

### "Timeout while packaging repository"
Repository is too large. Use `--manifest` to select a subset of files, or enable `--semantic` to filter by relevance.

### "Manifest validation failed" (warning, non-fatal)
Manifest CSV is malformed (missing headers or bad paths). Check that headers are `abs_path` and `rel_path`. Warnings don't stop packaging.

### Unicode/encoding errors
Ensure `PYTHONIOENCODING=utf-8` is set. On Windows, the driver sets this automatically; on Linux/Mac, export it explicitly:
```bash
export PYTHONIOENCODING=utf-8
python ./package_repo_driver.py ...
```

### "semantic_slicer timeout"
Semantic analysis hit complexity limit. Package still succeeds with workspace bundle only. Rerun without `--semantic` or use `--manifest` to reduce scope.

## For developers: understanding the pipeline

1. **Validation** — Confirm repo exists and is accessible
2. **Workspace Packager** — Runs `workspace_packager_v2.4.py` to scan and bundle files
3. **Semantic Slicer** (optional) — Runs `semantic_slicer_v7.0.py` to extract code structure
4. **Manifest Doctor** (optional) — Validates manifest CSV with `manifest_doctor.py`
5. **Metadata generation** — Creates summary and results JSON

Each stage is logged. Failures in semantic/manifest stages are non-fatal; workspace bundle is always the primary output.

## Human path (if needed for testing)

To run the driver directly from a terminal:

```bash
cd ToolSet/
python .claude/skills/package-repo/package_repo_driver.py --repo ~/my-project --semantic --format json --verbose
```

Output appears in `~/my-project/aletheia_package_<timestamp>/`. Ctrl-C cancels the run.

## Integration with LLM services

### For Claude (Anthropic)
Use JSON format with batching:
```bash
python .claude/skills/package-repo/package_repo_driver.py --repo . --format json
# Feed workspace_bundle.json to Claude's multi-file context
```

### For OpenAI / GPT
Use JSON or text; include manifest to stay within token limits:
```bash
python .claude/skills/package-repo/package_repo_driver.py \
  --repo . \
  --manifest important_files.csv \
  --format json
```

### For local LM Studio
Use text format for simpler parsing:
```bash
python .claude/skills/package-repo/package_repo_driver.py --repo . --format text
```

### For RAG / retrieval systems
Use semantic slices with manifest:
```bash
python .claude/skills/package-repo/package_repo_driver.py \
  --repo . \
  --semantic \
  --format json
# Index semantic_slices.json into vector store
```

## Testing the skill

Verify the driver works on a small test repo:

```bash
cd ToolSet/
python .claude/skills/package-repo/package_repo_driver.py \
  --repo ./local_tool_assist_mcp \
  --format json
```

Expected: `.local_tool_assist_mcp/aletheia_package_*/workspace_bundle.json` created in under 10s, ~0.5 MB size for this repo.

🤖 Generated with [Claude Code](https://claude.com/claude-code)
