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

from . import doc_classes, roles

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


def _is_self_naming(text: str, path: Path) -> bool:
    """Is this paragraph just the file restating its own name?

    A common docstring convention opens with the module's path — `jax_scout/
    physics.py` — before saying anything. Published as a purpose that reads as a
    confident statement carrying no information, which is worse than the honest
    "not stated". 18 quantule_mapper files and 4 toolset files did exactly this.
    """
    stripped = re.sub(r"[`'\"]", "", text).strip().rstrip(".")
    name = path.name
    return (stripped in {name, name.rsplit(".", 1)[0]}
            or stripped.endswith("/" + name))


def module_purpose(path: Path) -> str | None:
    """The module docstring's first meaningful paragraph.

    An opening paragraph that only names the file is skipped and the next one
    taken. If the whole docstring is just the name, there is no stated purpose
    and the caller is told so rather than handed the filename back.
    """
    try:
        doc = ast.get_docstring(ast.parse(path.read_text(encoding="utf-8",
                                                         errors="ignore")))
    except (OSError, SyntaxError, ValueError):
        return None
    if not doc:
        return None
    for para in doc.strip().split("\n\n"):
        flat = _flat(para)[:MAX_PURPOSE]
        if flat and not _is_self_naming(flat, path):
            return flat
    return None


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


def _extract_mention(text: str, lines: list[str], needle: str) -> tuple[str | None, str]:
    """What this document says about `needle`, and whether it is a table row."""
    for line in lines:
        said = _table_row_purpose(line, needle)
        if said:
            return said, "table"
    said = _sentence_around(text, needle)
    # Prose has to prove it is descriptive; a table row does not. The check
    # requires several long words, and a good short purpose - "Routes calls to
    # providers" - has three, so applying it to table rows silently discarded the
    # best source of one-line purposes in the corpus.
    if said and not is_descriptive(said, needle):
        return None, "prose"
    return said, "prose"


# Anything shaped like a path to a source or doc file, so a document's mentions
# can be found in one pass instead of being searched for once per candidate file.
_FILE_TOKEN = re.compile(
    r"[\w./\\-]*\w+\.(?:py|md|ts|tsx|js|jsx|rs|go|java|rb|sh|ps1|sql|ya?ml|json|toml)\b")


class DocIndex:
    """Every documented mention in a repository, built in a single pass.

    `doc_mentions` used to walk and read *all* documents for *every* file. On
    `quantule_mapper` that is 440 files x 535 documents = 235,400 document reads
    and 613 seconds for one export - the dominant cost of publishing.

    Inverting it reads each document once and indexes the files it names, which is
    O(documents) rather than O(files x documents). Candidate names come from a
    single regex pass over the text and are matched against the known file set by
    set lookup, so no document is scanned once per file either.

    Results are identical to the per-file version, including the full-path-beats-
    basename preference and the four-mention cap in document-name order.
    """

    def __init__(self, root: Path, source_files, limit: int = 4,
                 repo: str | None = None):
        self.limit = limit
        self.repo = repo
        self.mentions: dict[str, list[dict]] = {}
        by_name: dict[str, list[str]] = {}
        for sf in source_files:
            by_name.setdefault(Path(sf).name, []).append(str(sf).replace("\\", "/"))
        known = {p for paths in by_name.values() for p in paths}
        seen_text: dict[str, set[str]] = {}

        for doc in sorted(root.rglob("*.md")):
            if any(p.startswith(".") or p in SKIP_DIRS for p in doc.parts):
                continue
            try:
                text = doc.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if is_generated_doc(text):
                continue
            # One classification per document, not per mention. A superseded
            # document should not inform a current note at all.
            rel = doc.relative_to(root).as_posix()
            # Documentation belonging to a dependency describes someone else's
            # code, and basenames collide across projects - so it was supplying
            # purposes for the wrong project's files entirely.
            if doc_classes.is_vendored(rel):
                continue
            cls = doc_classes.classify(rel, text, repo)
            if doc_classes.excluded(cls):
                continue

            tokens = {t.replace("\\", "/") for t in _FILE_TOKEN.findall(text)}
            if not tokens:
                continue
            basenames = {t.rsplit("/", 1)[-1] for t in tokens}
            lines = text.splitlines()

            # Only files this document actually names are considered.
            candidates = {p for p in tokens if p in known}
            for base in basenames & by_name.keys():
                candidates.update(by_name[base])

            for sf in candidates:
                bucket = self.mentions.setdefault(sf, [])
                if len(bucket) >= limit:
                    continue
                needle = sf if sf in tokens else Path(sf).name
                said, kind = _extract_mention(text, lines, needle)
                if not said:
                    continue
                dedupe = seen_text.setdefault(sf, set())
                if said in dedupe:
                    continue
                dedupe.add(said)
                bucket.append({"doc": doc.name, "path": doc, "says": said,
                               "kind": kind, "class": cls,
                               "may_headline": doc_classes.may_headline(cls)})

    def get(self, rel_path: str) -> list[dict]:
        return self.mentions.get(str(rel_path).replace("\\", "/"), [])


def doc_mentions(root: Path, rel_path: str, limit: int = 4,
                 repo: str | None = None) -> list[dict]:
    """Mentions of one file. Convenience wrapper; prefer `DocIndex` in bulk.

    Matches the full relative path first and the bare filename second, because
    `models.py` appears in a dozen repositories' prose while
    `orchestrator/models.py` names one file.
    """
    return DocIndex(root, [rel_path], limit=limit, repo=repo).get(rel_path)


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
    # A document class that describes an intention, a past snapshot or a research
    # programme may be quoted under "Described in" but must never become the
    # headline: doing so states a plan or a retired theory as what the file *is*.
    if not mention.get("may_headline", True):
        return False
    if mention.get("kind") == "table":
        return True
    text = mention.get("says") or ""
    for needle in (rel_path, Path(rel_path).name):
        i = text.find(needle)
        if i >= 0:
            return i / max(1, len(text)) <= 0.45
    return False


def describe(root: Path, rel_path: str, repo: str | None = None,
             index: "DocIndex | None" = None) -> dict:
    """Everything that can be said about a file's purpose, and how strongly.

    Returns a `status` alongside the text, because the difference between "a
    person asserted this" and "a heuristic picked this sentence" is the whole
    point of publishing it. Statuses are ordered in `roles.STATUS_ORDER`.
    """
    p = root / rel_path
    purpose = module_purpose(p) if p.suffix == ".py" else None
    mentions = index.get(rel_path) if index else doc_mentions(root, rel_path,
                                                             repo=repo)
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
