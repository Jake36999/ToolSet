"""What to analyse, derived from the tree rather than remembered.

`gen_bundles` drove the slicer from a hand-written manifest per repository, and
nothing wrote one. On 2026-09-10 all seven were 28 days old; on 2026-09-25 they
were 43. Every rebuild in between faithfully re-analysed a frozen list and exited
0, so the `code_intelligence` package - 23 first-party modules, the most active
part of the toolchain - was absent from the store it powers, while three
superseded slicers that no longer run remained fully indexed and outranked the
live one in search.

A list a person maintains is a list that goes stale. This derives it instead, and
refuses to let a stale one be used quietly:

    discover()          walk the tree, returning what to analyse and why the
                        rest was left out
    write_manifest()    persist that list where the slicer expects it
    staleness()         compare a manifest against the tree it claims to describe

**Exclusion reasons are returned, not just applied.** A file silently missing
from a store is the defect this module exists to fix, so "excluded because
vendored" is recorded and countable rather than inferred from an absence.

The vocabulary here is authoritative. `describe` and `benchmark_retrieval` each
carry their own `SKIP_DIRS` and `doc_classes` its own `VENDORED`; those predate
this module and are left alone rather than changed underneath their tests, but
nothing new should add a fifth.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .doc_classes import VENDORED

# A checked-out copy of somebody else's project, nested inside one of ours.
#
# `doc_classes.VENDORED` is the shared vocabulary and it misses these: its name
# part is `[\w.]+`, which stops at the first hyphen, so `sozu-main` matches but
# `linux-80211n-csitool-master` does not. That one directory is a complete Linux
# kernel tree - 46,000 .c and .h files, which is 97% of everything discovery
# found under `network_management`.
#
# It is deliberately NOT fixed in `doc_classes`. The same widened pattern would
# match `Mark-XLVIII-main` and `project-Mnemosyne-main`, which are the user's own
# repositories whose folders merely look like downloaded archives, and silently
# reclassifying a whole repository's documentation is a worse failure than the
# one being fixed. Applied here only to directories *below* a repository root,
# where the root's own name is never tested.
NESTED_CHECKOUT = re.compile(r"^[\w.]+([-.][\w.]+)*-(main|master)$", re.I)

# Directories that never hold first-party source. Union of the sets already in
# `describe` and `benchmark_retrieval`, plus the ones this corpus actually needs.
SKIP_DIRS = {
    ".git", ".hg", ".svn", "__pycache__", ".venv", "venv", ".env",
    "node_modules", "site-packages", "dist", "build", ".tox",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".cache",
    "3rd-party-tools", "third_party", "vendor", "vendored",
    ".ipynb_checkpoints", "htmlcov", ".eggs",
}

# Analysed extensions. The AST layer is Python-only today; the others are
# recorded as file nodes so a path exists to hang a symbol layer off later.
CODE_EXTS = {".py", ".js", ".jsx", ".ts", ".tsx", ".rs", ".go", ".rb",
             ".java", ".cs", ".c", ".h", ".cpp", ".ps1", ".sh"}

# A single file larger than this is a generated artefact or a data blob, not
# something a person wrote and a reader will open.
MAX_BYTES = 2_000_000


@dataclass
class Discovery:
    root: Path
    included: list[Path] = field(default_factory=list)
    excluded: dict[str, int] = field(default_factory=dict)

    def note(self, reason: str) -> None:
        self.excluded[reason] = self.excluded.get(reason, 0) + 1

    @property
    def summary(self) -> str:
        parts = ", ".join(f"{n} {r}" for r, n in
                          sorted(self.excluded.items(), key=lambda x: -x[1]))
        return f"{len(self.included)} included" + (f"; excluded {parts}" if parts else "")


def exclusion_reason(rel: str, size: int | None = None,
                     declared: tuple[str, ...] = ()) -> str | None:
    """Why this path is not analysed, or None if it is. Reason, never a bool."""
    posix = rel.replace("\\", "/")
    for prefix in declared:
        pre = str(prefix).replace("\\", "/").strip("/")
        if pre and (posix == pre or posix.startswith(pre + "/")):
            return f"declared exclude: {pre}"
    parts = posix.split("/")
    for p in parts[:-1]:
        if p in SKIP_DIRS:
            return f"in {p}/"
        # A checked-out copy of someone else's project: `sozu-main`, `hip-develop`.
        if VENDORED.search(p + "/"):
            return "vendored"
    # Worktree handling lives in `discover()`, not here: whether a worktree file
    # is a duplicate depends on whether the root has an equivalent, and this
    # function cannot see the root. Excluding all of them unconditionally - as an
    # earlier version did - dropped 44 files that exist *only* on a branch
    # (`approvals/`, `deep_research/`, `agent_workflow/trace.py`), which is
    # branch-only work rather than duplication.
    # Bundles this toolchain itself emitted. Indexing our own output is the
    # circularity the documentation scan already had to be fixed for.
    if any("bundle_" in p for p in parts[:-1]):
        return "generated bundle"
    if Path(posix).suffix.lower() not in CODE_EXTS:
        return "not a code extension"
    if size is not None and size > MAX_BYTES:
        return "oversized"
    return None


def discover(root: Path, declared: tuple[str, ...] = ()) -> Discovery:
    """Every first-party source file under `root`, with the rest accounted for.

    `declared` are repo-relative prefixes a person has confirmed hold somebody
    else's code. Nothing is guessed: `suggestions()` reports what *looks* like a
    nested checkout, and a person promotes it into `repos.json`.
    """
    root = Path(root)
    out = Discovery(root=root)
    for dirpath, dirnames, filenames in os.walk(root):
        # Prune in place so os.walk does not descend into excluded trees at all;
        # `.venv` alone is tens of thousands of files.
        #
        # Pruned directories are counted as directories, not as the files inside
        # them - counting those would mean walking the tree the prune exists to
        # avoid. They are counted at all because a prune is still an exclusion,
        # and an exclusion nothing records is the silent absence this module was
        # written to stop.
        keep = []
        for name in dirnames:
            if name in SKIP_DIRS:
                out.note(f"in {name}/")
            elif VENDORED.search(name + "/"):
                out.note("vendored")
            else:
                keep.append(name)
        dirnames[:] = keep
        here = Path(dirpath)
        for name in filenames:
            p = here / name
            try:
                rel = p.relative_to(root).as_posix()
            except ValueError:
                continue
            try:
                size = p.stat().st_size
            except OSError:
                out.note("unreadable")
                continue
            reason = exclusion_reason(rel, size, declared)
            if not reason and "/.claude/worktrees/" in "/" + rel:
                # A copy of something the root already has is indexed twice and
                # then flagged after the fact; a file only this branch has is
                # real work that belongs in the store.
                parts = rel.split("/")
                try:
                    i = parts.index("worktrees")
                    inner = "/".join(parts[i + 2:])
                except (ValueError, IndexError):
                    inner = ""
                if inner and (root / inner).exists():
                    reason = "worktree copy of a root file"
            if reason:
                out.note(reason)
            else:
                out.included.append(p)
    out.included.sort()
    return out


def suggestions(d: Discovery, threshold: int = 50) -> list[tuple[str, int]]:
    """Nested trees large enough to be somebody else's project, for a person to rule on.

    Reported, never applied. The name heuristic that would apply them
    automatically excluded `project-Mnemosyne-main/backend` - 359 files of this
    user's own code - because it is shaped exactly like a downloaded archive.
    Scale is evidence; it is not a verdict.
    """
    counts: dict[str, int] = {}
    for p in d.included:
        parts = p.relative_to(d.root).as_posix().split("/")[:-1]
        # Any depth, not only the top level: the largest nested checkout in this
        # corpus sits two directories down, under a folder with a space in its
        # name, and a top-level-only scan reported nothing at all for it.
        for i, seg in enumerate(parts):
            if NESTED_CHECKOUT.match(seg):
                key = "/".join(parts[:i + 1])
                counts[key] = counts.get(key, 0) + 1
                break
    return sorted(counts.items(), key=lambda x: -x[1])


def write_manifest(root: Path, manifest: Path, declared: tuple[str, ...] = ()) -> Discovery:
    """Derive and persist the list. One absolute path per line, as the slicer reads it.

    Raises rather than writing an empty manifest: a zero-file manifest is
    indistinguishable downstream from a repository that genuinely has no code,
    and the slicer would report "No valid files found" and exit 0 - which is how
    an earlier quoting bug went unnoticed across all seven repositories.
    """
    d = discover(root, declared)
    if not d.included:
        raise RuntimeError(
            f"discovery found no analysable files under {root} - refusing to write "
            f"an empty manifest ({d.summary})")
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text("\n".join(str(p) for p in d.included) + "\n", encoding="utf-8")
    return d


def staleness(manifest: Path, root: Path,
              declared: tuple[str, ...] = ()) -> tuple[bool, str]:
    """Is this manifest older than the tree it claims to describe?

    Returns (stale, why). Used as a guard rather than a report: the whole defect
    was that nothing asked this question, so the answer has to reach a caller
    that can refuse.
    """
    if not manifest.exists():
        return True, "no manifest"
    m_time = manifest.stat().st_mtime
    newest, newest_path = 0.0, ""
    for p in discover(root, declared).included:
        try:
            t = p.stat().st_mtime
        except OSError:
            continue
        if t > newest:
            newest, newest_path = t, p.name
    if newest > m_time:
        days = (newest - m_time) / 86400
        return True, (f"{newest_path} is newer than the manifest by "
                      f"{days:.1f} day(s)")
    return False, "manifest is at least as new as the tree"
