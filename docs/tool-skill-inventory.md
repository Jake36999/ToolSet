# Tool & Skill Inventory

Generated 2026-08-09, **updated 2026-08-10** (headroom round — see §"headroom" below and the
[long-term plan](toolchain-long-term-plan.md)). Companion files:
[`tool-skill-inventory.json`](tool-skill-inventory.json) (full manifest),
[`tool-skill-inventory.csv`](tool-skill-inventory.csv) (compact, for cheap loading into a future session).

## At a glance

| Status | Count | Meaning |
|---|---:|---|
| **active** | 7 | Installed *and* directly verified working (graphify, scout-repo, package-repo, canvas, headroom CLI, headroom MCP, lmstudio-scout) |
| **installed_unverified** | 29 | Installed, discoverable by Claude Code, not individually exercised |
| **excluded** | 6 | Deliberately *not* installed anywhere (4 hooks/integrations, 1 redundant command, 1 skill bundle) |
| **reference_only** | 3 | Present on disk, deliberately *not* wired as a working skill |
| **unattributed** | 1 | Present in the environment; not installed by this session |

46 items total. All 7 "active" entries are now backed by a real run: graphify was used extensively, scout-repo and canvas were each verified against real data, the headroom CLI and MCP server were verified on 2026-08-10, and **`package-repo` was finally verified the same day — which immediately exposed a Windows bug that its previously assumed "active" status had been hiding** (see below). Everything else is present and discoverable but not individually exercised — see the per-source sections for what "not yet exercised" means for each.

**`lmstudio-scout` verified end-to-end** once LM Studio was started: `dispatch → status → collect → recall` against `headroom/proxy`, 4/4 batches, 0 failed, ~17 min. It is **not standalone** — it refuses raw sources and needs a `semantic_slicer` bundle, making W1's large-repo branch a two-step pipeline behind `package-repo --semantic`. Path fidelity measured perfect (0% fabricated); the real caveat is that its prose overstates — use the RAG as an index to the right file, not as a description of behaviour.

---

## graphify — *pre-existing, extensively used*

`~/.claude/skills/graphify/` — [safishamsi/graphify](https://github.com/safishamsi/graphify). Already installed before this session; not a new addition, but this session is the reason it's worth recording here. Used to:
- Ingest all 7 repos (remember-me, mark-xlviii, network-management, quantule-mapper, knowledge-compiler-engine, toolset, agent-backend) — code-only, gitignore-filtered, path-qualified IDs, directory-hierarchy anchored (no orphan nodes).
- Merge into one cross-repo graph at `D:\work\graphify-out\` — verified 0 mixed communities across 1,435 communities (strict repo-boundary purity).
- Mechanically enrich Mark-XLVIII's graph from its existing Jarvis vault RAG (91 notes, zero LLM cost — relations/wikilinks/doc-links from existing structured data, `semantically_similar_to` from existing embeddings via cosine similarity).
- Run one small LLM-based extraction pass on Mark-XLVIII's `docs/superpowers/` (12 files, one Claude subagent).

These are graphify **outputs**, not separate tools — not itemized individually in the manifest.

## ToolSet project skills

| Skill | Status | Notes |
|---|---|---|
| `scout-repo` | **active** | Built this session. Verified with a real run against `local_tool_assist_mcp` (produced a correct SCOUT_REPORT.md in <15s). Includes an automatic graphify-out/ presence check. |
| `package-repo` | **active, verified 2026-08-10** | Pre-existing, but never actually run until now. A real `--semantic` run against `local_tool_assist_mcp` produced valid output (3 stages success, 5 artifacts) **and exposed a live Windows bug**: it prints `U+2713`/`U+2022`, which raise `UnicodeEncodeError` on a cp1252 console *after* packaging succeeds. Effect: exit 1 on every successful run, and the crash landed before `packaging_results.json` was written, silently losing an artifact. Fixed by reconfiguring `sys.stdout`/`stderr` to UTF-8 at import. A follow-up scan measured the scope: **`aletheia_toolchain/`'s 13 tools are clean (zero non-ASCII `print()` sites)** — the defect is confined to the two newer skill drivers, and both are now guarded. |

## obsidian-claude-pkm — global plugin

[ballred/obsidian-claude-pkm](https://github.com/ballred/obsidian-claude-pkm), installed globally so it's usable against any vault (not just one project), per your instruction.

**Installed** (13 skills, all prefixed `pkm-`, all `installed_unverified` — read in full to confirm design, not individually run): `pkm-onboard` (first-run vault setup), `pkm-adopt` (scaffold onto an existing vault — the entry point for activating this against `C:\personal` later), `pkm-daily`, `pkm-weekly`, `pkm-monthly`, `pkm-review`, `pkm-project`, `pkm-goal-tracking`, `pkm-search`, `pkm-check-links`, `pkm-obsidian-vault-ops`, `pkm-upgrade`, `pkm-push` (has `disable-model-invocation:true` in its own frontmatter — the plugin author's own choice, works via explicit `/pkm-push`, won't self-trigger).

**Also installed**: 4 agents (`goal-aligner`, `inbox-processor`, `note-organizer`, `weekly-reviewer`), 1 output-style (`coach`, available but not activated), 4 reference-only rule docs (`markdown-standards`, `productivity-workflow`, `project-management`, `task-tracking` — not auto-applied; only make full sense once a vault has the plugin's own folder structure).

**Deliberately excluded, installed nowhere**: `settings.json` + its hooks — a `PostToolUse` hook that auto-commits to git after every Write/Edit, plus `SessionStart`/`UserPromptSubmit` hooks. Installing this globally would mean auto-committing in *any* project, not just an adopted PKM vault. It gets set up correctly — scoped to one vault — only via `/pkm-onboard` or `/pkm-adopt`, run deliberately against a specific vault when you're ready.

## claude-canvas — global plugin

[AgriciDaniel/claude-canvas](https://github.com/AgriciDaniel/claude-canvas), installed globally.

**Installed** (8 skills): `canvas` (**active** — main orchestrator, verified: ran its own `canvas_validate.py` against your real `D:\work\Tracker\August\Month - August 2026.canvas`, result `valid: true`, 44 nodes, 0 errors), plus `canvas-create`, `canvas-generate`, `canvas-layout`, `canvas-populate`, `canvas-present`, `canvas-template`, `canvas-export` (all `installed_unverified`). Each skill carries its own copy of `scripts/` + `templates/` so the docs' bare relative-path script references (`scripts/canvas_validate.py`) resolve correctly regardless of which skill directory is active.

**Also installed**: 3 agents (`canvas-composer`, `canvas-layout` — note this shares a name with the skill, they're different capability types, `canvas-media`).

**Deliberately excluded, installed nowhere**: the `PostToolUse` validation-reminder hook (lower risk than the PKM one — it's `type: prompt`, not `type: command`, so it can't auto-execute anything — excluded for noise/scope reasons: it would fire on every Write/Edit in every project, not just canvas work) and `commands/canvas.md` (redundant with the skill's own trigger-phrase list and command-routing table).

**Found in passing, unrelated to claude-canvas itself**: your default `python3` on PATH resolves to a broken Python 3.14 launcher shim (interrupted uninstall/upgrade, orphaned `.deleteme` folder). Diagnosis complete; cleanup command given to you to run (hard-deleting files is something you should trigger, not me); reinstalling 3.14 properly is pending your explicit go-ahead on downloading the official installer.

## claude-code-memory-setup — reference only, Mark-XLVIII

`F:\Mark-XLVIII-main\Mark-XLVIII-main\claude-code-memory-setup-REFERENCE\` — [lucasrosati/claude-code-memory-setup](https://github.com/lucasrosati/claude-code-memory-setup). Vendored as plain files (README + 2 scripts + LICENSE, `.git` stripped) at the repo root, per your instruction, so it's easy to find later — **not** integrated with `jarvis_memory.py` or the Jarvis vault. An accompanying `NOTES.md` records the methodology-mismatch finding: Mark's own SQLite+FTS5+vector-search memory system already exceeds this guide's flat-Zettelkasten approach; the one genuinely new piece this guide has that Mark's system doesn't is a chat-import pipeline specifically. Pick that up when there's a dedicated Mark-XLVIII memory workflow session.

## headroom — global CLI + MCP server *(added 2026-08-10)*

[chopratejas/headroom](https://github.com/chopratejas/headroom) v0.34.0, Apache-2.0. Context
compression for tool output. Installed **MCP-only** — deliberately *not* wrapped around Claude Code.

**Installed and verified:** the CLI (`C:\Users\jakem\.uv-bin\headroom.EXE`, via
`uv tool install --python 3.13 "headroom-ai[proxy,code]"`) and the MCP server registered at user
scope in `~/.claude.json` (`headroom_compress`, `headroom_retrieve`, `headroom_stats` — confirmed
by a direct stdio `initialize` + `tools/list` probe). Compression measured on real ToolSet data:
**99.1%** on a `network_manifest.csv` slice (432,024 → 3,802 tokens), 46.4% on a 2,000-row JSON tool
output, and **0% on Python source** — source is deliberately protected by the coding-agent profile.

**Installed, not yet proven to fire:** a `SessionStart` (`startup|resume`) hook in a newly created
`~/.claude/settings.json`. The command is pipe-tested (exit 0, ~527 ms) but SessionStart fires
outside the installing turn, and the settings watcher only watches directories that had a settings
file at session start — so it may need an app restart. Currently a **no-op** by design: it ensures a
deployment profile is running, and none is installed. It exists as the MARK-XVLIII seam.

**Deliberately excluded:** `headroom wrap claude` (sets `ANTHROPIC_BASE_URL`, which per headroom's
own source deterministically disables `/remote-control` on Claude Code ≥ 2.1.196, and installs
Serena MCP at user scope as a side effect) and the shipped `PreToolUse` hook (would fire before
every Bash/PowerShell call at ~527 ms each).

**Windows caveats**, from upstream's own `docs/platform-feature-matrix.json`: the install and proxy
paths are marked `partial`, and at runtime it falls back to a pure-Python content detector because
"native Magika/ONNX detector is unsafe by default on Windows."

## awesome-claude-skills — reference only, nothing installed *(added 2026-08-10)*

[ComposioHQ/awesome-claude-skills](https://github.com/ComposioHQ/awesome-claude-skills) — a
marketplace, not a plugin. 832 Composio skills (each needs a cloud `COMPOSIO_API_KEY`; bulk-installing
would add ~80k tokens of session-start preamble) plus 31 standalone skills containing **zero hooks**.
The useful standalone ones are already covered by installed equivalents (`anthropic-skills:*` for
docx/pdf/pptx/xlsx, mcp-builder, skill-creator; built-in `artifact-design` for artifacts-builder).
Vendored at `3rd-party-tools/` (gitignored); per-skill verdicts in
[`3rd-party-tools/NOTES.md`](../3rd-party-tools/NOTES.md).

## Found, not installed by this session

`~/.claude/skills/lmstudio-scout/` and `~/.claude/skills/lmstudio-scout-workspace/` exist in the global skills directory (timestamps predate this session's plugin-install work). I did not install these and have no record of doing so — flagging their presence for an accurate inventory rather than either claiming or omitting them. `lmstudio-scout` offloads large-repo scouting to local LM Studio (qwen3) models; `lmstudio-scout-workspace` is its runtime working directory.

## Related, not a skill/plugin

- `D:\Aletheia_project\DEV_TOOLS\ToolSet\.gitignore` — added `graphify-out/` (generated, not authored) and forward-looking patterns (`*-REFERENCE/`, `vendor/`, `third-party/`) for anything like the Mark-XLVIII reference-material pattern if it shows up in ToolSet itself.
- Python 3.14 on this machine — broken (see claude-canvas section above), fix in progress pending your input.
