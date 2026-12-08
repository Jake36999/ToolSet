"""Single source of truth for paths and repository registration.

Before promotion these constants were copy-pasted across four scripts, and the
seven repository roots existed in three of them independently. That is the failure
mode this module exists to close: a repository added in one place and missed in
another produces a store that is silently partial rather than obviously broken.

Everything is overridable by environment variable so the pipeline can run against
a scratch copy without editing code — which is also what makes it testable.

    ALETHEIA_CI_WORK    where derived artefacts live      (default D:\\work)
    ALETHEIA_CI_VAULT   Obsidian vault root               (default C:\\personal)
    ALETHEIA_CI_REPOS   path to a repos.json              (default: alongside this file)
    ALETHEIA_CI_EMBED_URL / _MODEL   LM Studio embedding endpoint

Note the deliberate split between `root` and `test_root`. The tier store keys every
path relative to the *repository* root, but two suites only import correctly when
pytest runs from a package subdirectory. Mapping coverage output against the wrong
one yields zero matches, which is indistinguishable from "nothing executed" — the
single most expensive mistake this pipeline can make, because it looks like a
finding rather than a fault.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

# Characters that are illegal in a Windows filename or ambiguous in a wikilink.
# A `display` value is used verbatim as both, so it is validated on load rather
# than failing halfway through an export with a half-written note folder.
ILLEGAL_DISPLAY_CHARS = set('\\/:*?"<>|')


def _env_path(name: str, default: str) -> Path:
    return Path(os.environ.get(name, default))


WORK = _env_path("ALETHEIA_CI_WORK", r"D:\work")
VAULT = _env_path("ALETHEIA_CI_VAULT", r"C:\personal")

BUNDLES = WORK / "bundles"
STORE_DIR = WORK / "tier_store"
STORE_DB = STORE_DIR / "store.sqlite"
NODES_DIR = STORE_DIR / "nodes"
CHROMA_DIR = STORE_DIR / "chroma"
RUNTIME_DIR = WORK / "runtime"
GRAPH_DIR = WORK / "graphify-out"
TIMESTAMP_DB = GRAPH_DIR / "timestamps.sqlite"
MERGED_GRAPH = GRAPH_DIR / "graph.json"

TOOLCHAIN = Path(__file__).resolve().parent.parent
SLICER = TOOLCHAIN / "semantic_slicer_v7.0.py"
WATCHER = TOOLCHAIN / "runtime_end_watcher.py"

VAULT_PROJECTS = VAULT / "efforts" / "projects"
VAULT_HUB = VAULT_PROJECTS / "Code Intelligence"
# The vault holds finished, human-readable summaries and nothing else. Anything a
# workflow needs to keep beside them - run manifests, sidecar JSON, caches - goes
# in a dot-prefixed folder, which Obsidian hides from its file tree and search.
# Following the convention the vault already uses (.System, .ocr-cache).
VAULT_SIDECAR = VAULT_HUB / ".exports"
# Files a vault audit should never flag: Obsidian's own config and any existing
# hidden folder are already invisible by the same rule.
VAULT_ALLOWED_SUFFIXES = {".md"}

EMBED_URL = os.environ.get("ALETHEIA_CI_EMBED_URL", "http://localhost:1234/v1/embeddings")
EMBED_MODEL = os.environ.get(
    "ALETHEIA_CI_EMBED_MODEL", "text-embedding-nomic-embed-text-v1.5@q4_k_m")
# Measured against LM Studio on this host: throughput is flat from batch 16 to 64
# and rises with larger batches and a few concurrent requests, which indicates
# per-request overhead rather than saturated compute.
EMBED_BATCH = int(os.environ.get("ALETHEIA_CI_EMBED_BATCH", "192"))
EMBED_WORKERS = int(os.environ.get("ALETHEIA_CI_EMBED_WORKERS", "3"))


@dataclass(frozen=True)
class Repo:
    slug: str
    root: Path
    display: str
    vault_folder: str | None
    traceable: bool
    legacy: bool
    test_dir: str
    test_root: Path
    pytest_serial: bool
    trace_note: str
    # Directories inside this repository that hold somebody else's code, as
    # repo-relative prefixes. Declared rather than guessed: a nested folder named
    # `project-Mnemosyne-main` is this user's own backend, and one named
    # `linux-80211n-csitool-master` is a vendored kernel tree, and no naming rule
    # can tell them apart. Discovery reports candidates; a person confirms them
    # here once.
    exclude: tuple[str, ...] = ()

    @property
    def test_path(self) -> Path:
        return self.test_root / self.test_dir


class ConfigError(ValueError):
    """Raised for a repos.json that would produce a silently wrong store."""


def _resolve_test_root(value: str | None, root: Path) -> Path:
    """Absolute stays absolute; relative resolves against the repository root.

    Both forms are natural to write and both now mean something. Silently
    treating `".utility"` as a path from the current working directory is how a
    trace came to look for tests in a directory that exists from nowhere.
    """
    if not value:
        return root
    p = Path(value)
    return p if p.is_absolute() else root / p


@lru_cache(maxsize=1)
def load_repos(path: str | None = None) -> dict[str, Repo]:
    p = Path(path or os.environ.get("ALETHEIA_CI_REPOS")
             or Path(__file__).with_name("repos.json"))
    if not p.exists():
        raise ConfigError(f"repository registry not found: {p}")
    raw = json.loads(p.read_text(encoding="utf-8")).get("repos") or {}
    if not raw:
        raise ConfigError(f"{p} declares no repositories")

    out: dict[str, Repo] = {}
    seen_display: dict[str, str] = {}
    for slug, d in raw.items():
        display = d.get("display") or slug
        bad = ILLEGAL_DISPLAY_CHARS & set(display)
        if bad:
            raise ConfigError(
                f"{slug}: display {display!r} contains {sorted(bad)}, which cannot be "
                f"used as a filename or wikilink target")
        if display in seen_display:
            raise ConfigError(
                f"{slug} and {seen_display[display]} share display name {display!r}; "
                f"their vault notes would overwrite each other")
        seen_display[display] = slug

        root = Path(d["root"])
        out[slug] = Repo(
            slug=slug,
            root=root,
            display=display,
            vault_folder=d.get("vault_folder"),
            traceable=bool(d.get("traceable", True)),
            # Legacy repositories stay indexed and searchable - the history is
            # the point - but are excluded from work that implies ongoing
            # investment: re-tracing, vault authoring, remediation lists.
            legacy=bool(d.get("legacy", False)),
            test_dir=d.get("test_dir", "tests"),
            # A relative `test_root` resolves against the repository root. It used
            # to be taken as absolute whatever it looked like, so writing the
            # natural thing - `".utility"` for a tool that lives in a subfolder -
            # produced the bare relative path `.utility/librarian/tests`, which
            # exists from nowhere. The trace then failed with WinError 267 and no
            # mention of which repository or which path was wrong.
            test_root=_resolve_test_root(d.get("test_root"), root),
            pytest_serial=bool(d.get("pytest_serial", False)),
            trace_note=d.get("trace_note", ""),
            exclude=tuple(d.get("exclude", []) or []),
        )
    return out


def repo(slug: str) -> Repo:
    repos = load_repos()
    if slug not in repos:
        raise ConfigError(f"unknown repository {slug!r}; known: {', '.join(sorted(repos))}")
    return repos[slug]


def traceable_repos(include_legacy: bool = True) -> dict[str, Repo]:
    return {s: r for s, r in load_repos().items()
            if r.traceable and (include_legacy or not r.legacy)}


def active_repos() -> dict[str, Repo]:
    """Repositories still under development - excludes legacy."""
    return {s: r for s, r in load_repos().items() if not r.legacy}


def collection_name(slug: str) -> str:
    """One Chroma collection per repository - isolation is structural, not a filter."""
    return f"tier_{slug}"[:60]
