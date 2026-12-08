"""What abstraction level is this, and what does it cost to go deeper?

The store held two kinds of node — file and symbol — and said so only through a
`tier` integer that means nothing outside this codebase. A result arrived with no
statement of what it *was*, so a reader could not tell whether they were holding a
900-line module or a four-line helper without opening it. That is the cost this
module removes.

**Levels are labels, not a gate.** The measured alternative was to make retrieval
descend them — search files, then search symbols only inside the files already
chosen. It was tested against flat search on 40 queries and lost decisively: 30.0%
recall@10 against 67.5% for symbols, 30.0% against 75.0% for files, nothing found
by the ladder that flat search missed, p < 0.0001 on both. The cause is structural
rather than fixable — a cascade cannot exceed its first stage's recall, and the
correct file was off the shortlist 58% of the time. Enriching the file vectors
lifted the first stage from 30% to 42% and flat still won at p ≤ 0.013.

So the level is recorded on every node and shown with every result, and no query
path filters by it unless the caller explicitly asks. The legibility was the part
worth having; the descent was the part that cost recall.

    0  repo        the whole repository
    1  subsystem   a directory grouping, as `export_subsystems` computes it
    2  file        one module
    3  symbol      a definition at module level
    4  member      a definition inside a class

Levels 3 and 4 became distinguishable only once the slicer recorded which class
owns a method; before that a method and a free function were the same thing.
"""
from __future__ import annotations

REPO, SUBSYSTEM, FILE, SYMBOL, MEMBER = 0, 1, 2, 3, 4

NAMES = {REPO: "repo", SUBSYSTEM: "subsystem", FILE: "file",
         SYMBOL: "symbol", MEMBER: "member"}

# What one level down is measured in. A file's cost of descent is the number of
# symbols it holds; a symbol's is the lines you would read.
UNITS = {FILE: "symbols", SYMBOL: "lines", MEMBER: "lines"}


def name(level: int) -> str:
    return NAMES.get(int(level), "unknown")


def level_of(rec: dict) -> int:
    """The level of a store record.

    Tier is the storage distinction; level is the semantic one. They agree for
    files and diverge for symbols, because a method inside a class sits one level
    below a module-level function and the tier column cannot say so.
    """
    if (rec.get("kind") or "") == "file":
        return FILE
    meta = rec.get("metadata") or {}
    return MEMBER if (meta.get("parent_type") or "") == "class" else SYMBOL


def subsystem_of(source_file: str) -> str:
    """Two directory levels, or one, or root.

    Duplicated from `export_subsystems` deliberately rather than imported: that
    module builds Obsidian notes and pulls in the whole export stack, and the
    vector builder should not depend on the note writer to label a node.
    """
    parts = str(source_file).replace("\\", "/").split("/")
    if len(parts) > 2:
        return "/".join(parts[:2])
    if len(parts) > 1:
        return parts[0]
    return "(root)"


def descent_cost(rec: dict) -> int:
    """How much sits one level below this node, in that level's own unit.

    Zero where the record cannot say. This is the honest answer for a file whose
    slice list was not stored, and it must not be confused with a file that
    genuinely holds no symbols — callers that care should check `level` first.
    """
    lvl = level_of(rec)
    if lvl == FILE:
        n = (rec.get("metadata") or {}).get("slice_count")
        if isinstance(n, int):
            return n
        return len(rec.get("children") or [])
    src = rec.get("source") or {}
    try:
        return max(0, int(src.get("end_line", 0)) - int(src.get("start_line", 0)) + 1)
    except (TypeError, ValueError):
        return 0


def address(rec: dict, repo: str) -> str:
    """Where this node sits, written out in full.

    `mark_xlviii / actions / jarvis_memory.py / MemoryStore.search` reads as a
    location. The node id it replaces does not.
    """
    src = (rec.get("source") or {}).get("file") or ""
    meta = rec.get("metadata") or {}
    parts = [repo, subsystem_of(src), str(src).replace("\\", "/").rsplit("/", 1)[-1]]
    if level_of(rec) != FILE:
        parts.append(str(meta.get("qualname") or rec.get("label") or ""))
    return " / ".join(p for p in parts if p)


def label(rec: dict, repo: str = "") -> dict:
    """The full level label for one record, as written to the store."""
    lvl = level_of(rec)
    cost = descent_cost(rec)
    return {
        "abstraction_level": lvl,
        "level_name": name(lvl),
        "subsystem": subsystem_of((rec.get("source") or {}).get("file") or ""),
        "descent_cost": cost,
        "descent_unit": UNITS.get(lvl, ""),
        "address": address(rec, repo) if repo else "",
    }


def describe_cost(rec: dict) -> str:
    """One human-readable phrase: what opening this would cost."""
    lvl = level_of(rec)
    cost = descent_cost(rec)
    if not cost:
        return name(lvl)
    return f"{name(lvl)}, {cost} {UNITS.get(lvl, '')}"
