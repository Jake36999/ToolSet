# Handover: Tool/Skill Installation — Read Before Scouting More Plugins

Written 2026-08-09 for a fresh session picking up plugin scouting/installation work. Companion files: [`tool-skill-inventory.md`](tool-skill-inventory.md) (human report), [`tool-skill-inventory.json`](tool-skill-inventory.json) (full manifest), [`tool-skill-inventory.csv`](tool-skill-inventory.csv) (compact).

## Current state, in brief

Two plugins installed globally this session (`obsidian-claude-pkm`, `claude-canvas`), one repo vendored as inactive reference material into Mark-XLVIII (`claude-code-memory-setup`). Of 39 total inventoried items, **only 4 are directly verified working**: `graphify`, `scout-repo`, `package-repo`, `canvas`. The other 28 installed items (13 `pkm-*` skills, 8 `canvas-*` skills, 7 agents, 1 output-style) are installed and discoverable but not individually exercised — read but not run.

Both plugins shipped hooks that would auto-fire on tool use; both were deliberately excluded from the global install (details below) — none of that hook material is installed anywhere on this machine.

Two skills (`lmstudio-scout`, `lmstudio-scout-workspace`) were found already present in `~/.claude/skills/` that this session did not install and cannot attribute. If you find more unattributed items, record them the same way — don't claim them, don't silently drop them.

---

## Considerations when installing a new Claude Code plugin/skill

Distilled from actually doing this twice this session. Apply these to the 2 new candidates.

1. **Clone and read the real files before trusting a README/summary.** A high-level fetch (stars, description) tells you almost nothing about risk. `claude-code-memory-setup` looked like a ready tool from its README; it turned out to be mostly manual-setup prose plus 2 scripts. You only find that by cloning and reading.

2. **Sort every file into a capability type, because risk varies enormously by type:**
   - `skills/*/SKILL.md`, `agents/*.md` — invoke-on-demand, low risk, generally safe to install globally.
   - `output-styles/*.md` — needs explicit activation, low risk.
   - `commands/*.md` — check whether it duplicates a skill's own trigger-phrase list before installing both (claude-canvas's `commands/canvas.md` was redundant with `skills/canvas/SKILL.md` and was skipped).
   - **`hooks/` + `settings.json` hook registrations — highest risk, read every one individually.** Distinguish `type: "command"` (auto-executes a shell command, no human in the loop — PKM's `auto-commit.sh` fired on every Write/Edit) from `type: "prompt"` (just injects a reminder into context, can't act on its own — claude-canvas's validation hook). Even the low-risk `prompt` type was still excluded from the *global* install, because it would fire on every tool call in every unrelated project, not just when relevant.

3. **Global vs. per-project scope is a real decision, not a formality.** A plugin's `skills/`/`agents/` are usually safe to put in `~/.claude/skills/` — they only act when invoked. Its `hooks/`/`settings.json`/folder-structure assumptions are usually **not** safe to apply globally, because they encode assumptions about one specific place (a vault, a repo) and would misfire everywhere else. Well-designed plugins anticipate this: `obsidian-claude-pkm` ships its own `/onboard` and `/adopt` skills specifically so the stateful setup happens deliberately, per-vault, not as a silent global default. If a plugin doesn't have that separation built in, you have to impose it yourself — install the stateless parts globally, leave the stateful parts uninstalled until there's a specific target to point them at.

4. **Bare relative-path references break outside the plugin's original invocation context.** Both plugins' skills referenced their own scripts as `scripts/foo.py` (not an absolute path, not a `${PLUGIN_ROOT}`-style variable). That assumes a `claude plugin install` mechanism that sets a consistent working directory — which isn't what's actually running in this environment (see next point). Fix: bundle a copy of `scripts/`/`templates/` inside *every* skill directory that references them, so the relative path resolves no matter which skill fires. (Cheap — a few hundred KB of duplication — and far more robust than hoping a future session infers the shared location.)

5. **Verify what actually works in *this* environment before assuming a formal mechanism exists.** No `claude` CLI, no `~/.claude/plugins/` directory, no marketplace flow were found here — despite both plugins shipping a proper `.claude-plugin/plugin.json`. What actually works: pure directory presence under `~/.claude/skills/<name>/SKILL.md`. Confirm this is still true before assuming otherwise; it may have changed.

6. **Run the plugin's own environment/setup check before assuming dependencies are satisfied — but don't blindly run its optional installers.** `claude-canvas`'s `bin/setup.sh` surfaced a genuinely broken system Python (3.14 launcher pointing at an orphaned, half-deleted install) that had nothing to do with the plugin itself. Running the check-only path was safe; the script's own `--with-playwright` install step was correctly left opt-in.

7. **Do a real smoke test against real data, not a dry read-through.** `canvas_validate.py` was run against an actual `.canvas` file from `D:\work\Tracker\` before calling the install "verified" — that's the difference between `active` and `installed_unverified` in the manifest. Prefer the smallest real test that touches the user's actual files over a synthetic example.

8. **Namespace when names are generic; don't bother when they're already distinctive.** PKM's skill names (`daily`, `weekly`, `project`, `search`...) got a `pkm-` prefix to avoid collision risk. claude-canvas's names (`canvas-create`, `canvas-generate`...) were already self-namespaced and didn't need it.

9. **Flag third-party dependencies the plugin pulls in, don't install them silently.** `claude-code-memory-setup` depends on `pip install claude-conversation-extractor`, an unvetted third-party PyPI package — noted in the reference material, not installed.

10. **Check OS assumptions.** Cron-based automation (common in these guides) doesn't exist on Windows; needs Task Scheduler or an equivalent trigger. Don't assume a guide's automation section is portable as-is.

11. **Before adopting a new methodology, check whether it's actually better than what's already there.** `claude-code-memory-setup`'s vault/memory approach is flat Zettelkasten markdown with no query layer — genuinely *weaker* than Mark-XLVIII's existing SQLite+FTS5+vector-search `jarvis_memory.py`. Adopting it wholesale would have been a regression dressed up as an upgrade because it was new. The only piece worth taking was the one component that didn't already exist elsewhere (chat-import). Always ask "does this replace something we already have, and is it actually better?" before "is this new and does it look useful?"

12. **Respect explicit "not yet" instructions literally — placement is not the same as integration.** Vendoring reference material somewhere discoverable (a repo's root, not buried in `.claude/skills/`) is a different, much lower commitment than wiring it into a live system. Keep those two steps visibly separate, and don't quietly do the second one because it seemed convenient while doing the first.

---

## Mark-XLVIII as the reference case for local-model tooling

When evaluating the 2 new candidates, weigh them against Mark-XLVIII's actual architecture specifically, not just "is this a good Claude Code plugin in general." Mark is the concrete example on hand of what local-model-capable agentic tooling looks like in practice here:

- **Local inference backend already live**: LM Studio at `http://localhost:1234/v1` (OpenAI-compatible), used for embeddings (`text-embedding-nomic-embed-text-v1.5@q4_k_m`) and available as a semantic-extraction backend for graphify too. **Check whether a new plugin requires a cloud API key (Anthropic/OpenAI) for its "smart" features, or can it degrade to local-only / work with no key at all.** Tools that hard-require a cloud key for core functionality are a worse fit here than tools that treat it as optional.
- **Existing memory backbone**: `jarvis_memory.py` + `Jarvis_notes/.jarvis/memory.sqlite` — SQLite + FTS5 lexical search + brute-force vector search, rich typed-relation frontmatter (`depends_on`/`implements`/`related`/etc.), `project_id`-based compartmentalization across multiple projects' vault folders. **A new plugin that wants to manage "memory" or "notes" should be checked against this — does it complement it, or does it impose a second, competing note/tagging system in the same vault?** (This is exactly the mismatch found with `claude-code-memory-setup`.)
- **Windows-native**: no cron, no assumed POSIX toolchain. Anything with Linux/macOS-only automation needs a translation plan before it's viable here, not just a caveat.
- **Existing agent-tool registration pattern**: Mark's own tools are registered in `main.py` and dispatched via a thread executor (`jarvis_memory` is one such registered tool). A plugin that wants deep Mark integration (not just "available in any Claude Code session," but "callable by Mark's own agent loop") would need to fit this existing registration convention — that's a materially bigger integration step than installing a global Claude Code skill, and should be scoped and flagged as such, not conflated with it.
- **Compartmentalization already exists** (`Projects/<repo>/` folders in the vault, `project_id`/`project_key` frontmatter) — a new tool that wants to organize work by project should be checked for whether it can slot into this existing structure rather than inventing a parallel one.

Practical output expected from the fresh session: for each of the 2 new candidates, a verdict on (a) local-model viability specifically (works without a cloud key, or doesn't), (b) whether it's additive to or duplicative of what Mark-XLVIII already has, and (c) whether it's a same-tier install to today's two (global skill, invoke-on-demand) or something that would need deeper, Mark-specific integration work — matching how `claude-code-memory-setup` got explicitly separated into "vendor as reference now" vs. "integrate later, deliberately."
