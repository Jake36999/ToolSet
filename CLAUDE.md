# ToolSet — standing rules

Kept deliberately short: this file loads into **every** session, so every line costs context
forever. Facts live in auto-memory; only *rules* belong here.
Full reasoning: [`docs/toolchain-long-term-plan.md`](docs/toolchain-long-term-plan.md).

## Where a fact goes (memory precedence)

Six stores exist. Write each fact **once**, at the narrowest scope that holds it. Highest
precedence first:

| # | Store | Use it for |
|---|---|---|
| 1 | Claude Code auto-memory (`MEMORY.md` + `memory/`) | Facts the next session needs. **Default — start here.** |
| 2 | graphify graph | Structure: dependencies, call paths, communities |
| 3 | `docs/` in-repo | Durable prose for humans; decisions and rationale |
| 4 | Mark-XLVIII `actions/jarvis_memory.py` (on `F:`) | Mark's own runtime knowledge. **Do not replace or wrap it** — verified 2026-08-10: SQLite + FTS5 + embeddings + vectors + `project_id`, 4,518 lines. It exceeds every alternative here |

**Not terminal stores:**
- `lmstudio-scout`'s `.claude/scout/` RAG is **an index, not a description**. Measured here
  2026-08-10: its *paths* are reliable (36/36 brief citations and 12/12 stored snippets resolved —
  0% fabricated, so its allowlist mitigation works). Its *prose* is generic and sometimes
  overstates: it called a pure classification module one that "enforces access control", and a
  CIDR anti-spoofing gate "authentication header validation". So use it to find **which file** to
  read, then read the file. Never quote a snippet as a statement of behaviour, and verify before
  promoting anything to store 1 or 2.
- `productivity:memory-management` is disabled here (see `.claude/settings.json`) — it imposes a
  second, competing `CLAUDE.md` + `memory/` convention.

## Understanding an unfamiliar repo

Don't guess which tool. Ask:

```bash
python .claude/skills/scout-repo/scout_repo_driver.py --repo <path> --preflight-only
```

~1s, no side effects. It counts code files, checks for an existing graphify graph, and names the
right tool (read directly / scout-repo / lmstudio-scout / query graphify).

## Working in `aletheia_toolchain/`

- It is the canonical root — **never** place managed files at ToolSet root or DEV_TOOLS root.
- Run tests from there: `python -m unittest discover -s tests -p "test_*.py"` (289 tests).
- Its own docs have drifted from real CLI flags at least twice. **Verify against `--help`**, not the docs.

## Environment

Claude Code runs in an MSIX container: `AppData` writes are redirected and cross-boundary renames
fail with `os error 17`. `C:\Users\jakem\.uv-bin` is not on PATH — invoke installed tools by
absolute path. `python` is 3.11.3; `python3` is a broken 3.14 launcher.
