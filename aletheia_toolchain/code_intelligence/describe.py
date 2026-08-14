"""Recover what a file is *for*, in prose, without inventing any of it.

The structural notes were a catalogue: symbol counts, import lists, observation
percentages. Accurate, and useless for the thing a note is for — a reader (or a
model) given only those still has to open the file to learn what it does, which
makes the note redundant.

What was missing is purpose, and purpose already exists in the repository in three
places nobody was reading:

1. **The module docstring.** The author's own statement, present in 39-77% of files
   depending on the repository.
2. **Documentation that names the file.** 101 of 170 `mark_xlviii` files are named
   in at least one document. A README table row `| core/model_router.py | the
   single text-generation boundary |` is a purpose statement written by the person
   who built it.
3. **Symbol docstrings.** Only ~15-20% of symbols carry one, but the ones that do
   are usually the ones that matter.

Everything here is extraction. Nothing is generated, paraphrased or inferred: if a
file has no stated purpose anywhere, the note says so rather than composing a
plausible-sounding sentence, because a confident invention is worse than an
admitted gap.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from . import roles

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist",
             "build", ".mypy_cache", ".pytest_cache", "site-packages",
             # Output of this toolchain and its neighbours. Reading our own
             # generated reports back in as "documentation" is circular: the note
             # would cite an analysis derived from the same source it describes,
             # and present it as the author's account of the file.
             "graphify-out", "graphify_out", "scout-out", ".scout", "tier_store"}

# Content signatures of generated reports, for artefacts that escape the directory
# rule by sitting at a repository root.
_GENERATED_MARKERS = ("# Graph Report", "Cohesion:", "SLICE_ID:",
                      "BUNDLE_SCHEMA_VERSION", "Community Hubs (Navigation)")


MAX_PURPOSE = 400
MAX_MENTION = 260


def is_generated_doc(text: str) -> bool:
    return any(m in text[:4000] for m in _GENERATED_MARKERS)


def _flat(text: str) -> str:
    """Collapse whitespace and neutralise Obsidian link syntax.

    Quoted prose is not markup. A docstring that mentions `[[wikilinks]]` - and
    several here do, because these tools write into a vault - becomes a live link
    the moment it is pasted into a note, pointing at a page that does not exist.
    The text must read as the author wrote it without acting as markup.
    """
    flat = re.sub(r"\s+", " ", str(text)).strip()
    return flat.replace("[[", "\[\[").replace("]]", "\]\]")


def module_purpose(path: Path) -> str | None:
    """The module docstring's first paragraph — the author's own summary."""
    try:
        doc = ast.get_docstring(ast.parse(path.read_text(encoding="utf-8",
                                                         errors="ignore")))
    except (OSError, SyntaxError, ValueError):
        return None
    if not doc:
        return None
    first = doc.strip().split("\n\n")[0]
    return _flat(first)[:MAX_PURPOSE] or None


def symbol_docs(path: Path, limit: int = 8) -> list[tuple[str, str]]:
    """Documented top-level symbols, in source order.

    Restricted to the module's own top level: a documented method on a private
    helper class is rarely what a reader needs first, and including everything
    turns "how it works" back into a catalogue.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
    except (OSError, SyntaxError, ValueError):
        return []
    out = []
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        doc = ast.get_docstring(node)
        if not doc:
            continue
        out.append((node.name, _flat(doc.split("\n\n")[0])[:MAX_MENTION]))
        if len(out) >= limit:
            break
    return out


def _table_row_purpose(line: str, needle: str) -> str | None:
    """A markdown table row naming the file, reduced to its description cell.

    `| Path | Purpose |` tables are the single richest source of one-line purpose
    statements in these repositories, and reading the whole table as one blob -
    which the first attempt did - buries the one row that matters in forty others.
    """
    if not line.lstrip().startswith("|") or needle not in line:
        return None
    cells = [c.strip().strip("`") for c in line.strip().strip("|").split("|")]
    if len(cells) < 2:
        return None
    # The description is the longest cell that is not the one naming the file.
    named = min(range(len(cells)),
                key=lambda i: (needle not in cells[i], len(cells[i])))
    others = [c for i, c in enumerate(cells) if i != named and c and set(c) != {"-"}]
    if not others:
        return None
    best = max(others, key=len)
    return _flat(best)[:MAX_MENTION] or None


_PATHY = re.compile(r"[\w./\\-]+\.(py|md|ts|tsx|js|rs|json|ya?ml|sh|ps1)\b")


def is_descriptive(sentence: str, needle: str) -> bool:
    """Does this mention actually say something about the file?

    Two kinds of mention prove only that the name occurs somewhere, and both were
    getting through: a navigation list (`## Community Hubs - dual_orchestrator.py
    - jarvis_canvas.py - ...`) and a shell block (`python -m pytest
    tests/test_model_router.py -q`). Neither describes a role, and printing them
    under a "what the docs say" heading actively misleads.
    """
    s = sentence.strip()
    if "```" in s or s.count("$ ") or re.search(r"\b(pytest|python -m|npm |cargo )", s):
        return False
    paths = _PATHY.findall(s)
    words = [w for w in re.split(r"\s+", s) if w]
    if not words:
        return False
    # A line that is mostly filenames is an index, not a description.
    if len(paths) >= 3 and len(paths) / len(words) >= 0.2:
        return False
    # Needs some prose beyond the name itself.
    without = s.replace(needle, " ")
    return len(re.findall(r"[A-Za-z]{3,}", without)) >= 5


def _sentence_around(text: str, needle: str) -> str | None:
    """The sentence naming the file, not the paragraph containing it."""
    for para in re.split(r"\n\s*\n", text):
        if needle not in para:
            continue
        flat = _flat(para)
        for sent in re.split(r"(?<=[.!?])\s+", flat):
            if needle in sent and is_descriptive(sent, needle):
                return sent[:MAX_MENTION]
    return None


def doc_mentions(root: Path, rel_path: str, limit: int = 4) -> list[dict]:
    """Where documentation describes this file, and what it says.

    Matches the full relative path first and the bare filename second, because
    `models.py` appears in a dozen repositories' prose while
    `orchestrator/models.py` names one file. Mentions carrying no description —
    a bare bullet `- core/model_router.py` — are skipped: they prove the file is
    referenced, which the reader can already see, and say nothing about its role.
    """
    name = Path(rel_path).name
    found: list[dict] = []
    seen: set[str] = set()
    for doc in sorted(root.rglob("*.md")):
        if any(p.startswith(".") or p in SKIP_DIRS for p in doc.parts):
            continue
        try:
            text = doc.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if is_generated_doc(text):
            continue
        needle = rel_path if rel_path in text else (name if name in text else None)
        if not needle:
            continue

        said, kind = None, "prose"
        for line in text.splitlines():
            said = _table_row_purpose(line, needle)
            if said:
                kind = "table"
                break
        if not said:
            said = _sentence_around(text, needle)
        # Prose has to prove it is descriptive; a table row does not. The check
        # requires several long words, and a good short purpose - "Routes calls to
        # providers" - has three, so applying it to table rows silently discarded
        # the best source of one-line purposes in the corpus.
        if said and kind == "prose" and not is_descriptive(said, needle):
            said = None
        if not said or said in seen:
            continue
        seen.add(said)
        found.append({"doc": doc.name, "path": doc, "says": said, "kind": kind})
        if len(found) >= limit:
            break
    return found


def is_about(mention: dict, rel_path: str) -> bool:
    """Is this sentence *about* the file, or does it merely name it?

    A table row is about it by construction. For prose, position is the usable
    signal: a sentence that opens by naming the file is describing it, while one
    that names it two-thirds of the way through is usually describing something
    else that happens to touch it. Without this, `mcp_server.py` was headlined
    with the README's project attribution and `tool_dispatcher.py` with a
    changelog entry - both true sentences, neither a purpose.

    Mentions failing this still appear under "Described in": they genuinely are
    references, and the reader can judge. They just do not get to be the headline.
    """
    if mention.get("kind") == "table":
        return True
    text = mention.get("says") or ""
    for needle in (rel_path, Path(rel_path).name):
        i = text.find(needle)
        if i >= 0:
            return i / max(1, len(text)) <= 0.45
    return False


def describe(root: Path, rel_path: str, repo: str | None = None) -> dict:
    """Everything that can be said about a file's purpose, and how strongly.

    Returns a `status` alongside the text, because the difference between "a
    person asserted this" and "a heuristic picked this sentence" is the whole
    point of publishing it. Statuses are ordered in `roles.STATUS_ORDER`.
    """
    p = root / rel_path
    purpose = module_purpose(p) if p.suffix == ".py" else None
    mentions = doc_mentions(root, rel_path)
    # A `| file | purpose |` row is a purpose statement by construction; a sentence
    # that happens to name the file may only be describing a change to it. Order
    # accordingly, so the headline quote is the best available rather than the
    # alphabetically-first document.
    mentions.sort(key=lambda m: (m.get("kind") != "table",))
    # Only mentions that are *about* the file may headline it.
    headline = next((m for m in mentions if is_about(m, rel_path)), None)

    # A human assertion outranks everything the pipeline can extract or derive.
    confirmed = roles.lookup(repo, rel_path) if repo else None
    if confirmed:
        status, text = "confirmed", confirmed["role"]
        source = f"{confirmed['stated_by']}, {confirmed['stated_at'][:10]}"
    elif purpose:
        status, text, source = "authored", purpose, "the file's own module docstring"
    elif headline:
        status, text, source = "documented", headline["says"], headline["doc"]
    else:
        status, text, source = "unstated", None, None

    return {
        "status": status,
        "text": text,
        "source": source,
        "confirmed": confirmed,
        "purpose": purpose,
        "purpose_source": "module docstring" if purpose else None,
        "headline": headline,
        "mentions": mentions,
        "symbols": symbol_docs(p) if p.suffix == ".py" else [],
        # A file described nowhere is a real finding, not an empty field: it is
        # either self-evident, or it is the undocumented part of the system.
        "undescribed": not purpose and not headline,
    }
