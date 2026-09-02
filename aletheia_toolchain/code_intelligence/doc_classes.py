"""What kind of document is this, and may it speak for a file's purpose?

Documentation is not uniform, and treating it as though it were is how a plan
becomes a fact. The taxonomy here is the one the quantule_mapper document map
already uses, because it was arrived at by someone reading their own corpus:

    live-project     the current working state
    result-log       one experiment or run. Describes a *run*, not a file, and
                     its verdict is only current if the catalog says so
    rfc-design       a plan or design contract. An **intention**, which may never
                     have been executed
    static-log       frozen ledgers, manifests, handoffs, audits. Point-in-time
    external-theory  theory and provenance. Not a description of the live system
    legacy           superseded, kept for the record

Only some of those may supply the headline "what it is for". Quoting an
`rfc-design` sentence as a file's purpose states an intention as a fact; quoting
`external-theory` describes a research programme rather than code. Both are the
measured-versus-reconstructed conflation this store avoids everywhere else, and
both were happening before this module existed.

Classification is by convention over path and filename, so it works for every
repository rather than only the one with a hand-drawn map. Where a repository has
an explicit map, `doc_classes.json` overrides the conventions.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

OVERRIDES = Path(__file__).with_name("doc_classes.json")

# Documentation belonging to a *different* project that happens to sit inside this
# one: vendored dependencies, GitHub archive extractions, research copies. It
# describes someone else's code, and file basenames collide across projects - so
# `aletheia_tool_core/__init__.py` was given a purpose from a vendored document
# about `headroom/transforms/__init__.py`, and a network_management file from
# sozu-main's Rust LIFECYCLE.md. Same class of error as reading our own generated
# reports, but sourced from a third party rather than from ourselves.
VENDORED = re.compile(
    r"(^|/)(vendor|vendored|third_party\w*|3rd[-_]party[\w-]*|node_modules"
    r"|site-packages|bower_components|\.?venv|[\w.]+-(main|master))(/|$)", re.I)


def is_vendored(rel_path: str) -> bool:
    """Is this document part of a dependency rather than of this project?"""
    return bool(VENDORED.search(str(rel_path).replace("\\", "/")))

# May a document of this class supply the single headline purpose for a file?
# `unclassified` is permitted deliberately: it is the default for repositories
# with no convention at all, and excluding it would silence them entirely.
MAY_HEADLINE = {"live-project", "unclassified"}

# Documents whose content should not inform a current note at all.
EXCLUDE_ENTIRELY = {"legacy"}

CLASS_NOTE = {
    "live-project": "current working state",
    "result-log": "record of one run — describes an experiment, not the file",
    "rfc-design": "a plan; may never have been executed",
    "static-log": "point-in-time snapshot — not current",
    "external-theory": "theory/provenance — not a description of the live system",
    "legacy": "superseded",
    "unclassified": "",
}

# Ordered most-specific first: a file matching several rules takes the first.
_RULES: list[tuple[str, re.Pattern]] = [
    ("legacy", re.compile(
        r"(^|/)(legacy|deprecated|superseded|_archive|archive)/"
        r"|provenance_transcript_extraction|expanded_declaration", re.I)),
    ("external-theory", re.compile(
        r"(^|/)(theory_synthesis|irer_archive|provenance)/"
        r"|declaration[_ ]of[_ ]intellectual|_declaration", re.I)),
    ("static-log", re.compile(
        r"(^|/)(logs?|journals?)/|workflow[-_]log|dev[-_]log"
        r"|handoff|handover|ledger|manifest|snapshot|_register|coverage_register"
        r"|_audit\b|audit_|frozen", re.I)),
    ("rfc-design", re.compile(
        # Directory placement counts as much as the filename:
        # `docs/superpowers/plans/2026-07-23-mark-vram-admission.md` is a plan and
        # nothing in its name says so.
        r"(^|/)(plans?|specs?|designs?|proposals?|rfcs?|adr)/"
        r"|\brfc\b|_rfc|design_contract|_design|_plan\b|plan\.md|proposal"
        r"|_spec\b|spec\.md|roadmap_draft", re.I)),
    ("result-log", re.compile(
        r"_results|_result\b|results\.md|_findings?|_diagnostic|_dossier"
        r"|(^|/)(sweep_runs|runs|gravity_maturity)/|_run_\d|_rerun|_review\b", re.I)),
    ("live-project", re.compile(
        r"(^|/)(readme|status|index|contributing|architecture|overview)\.md$"
        r"|catalog|run_queue|roadmap\.md|current_state", re.I)),
]

# Content signatures, checked only when the path says nothing.
_CONTENT = [
    ("result-log", re.compile(r"^\s*\*?\*?(verdict|result)\*?\*?\s*[:|]", re.I | re.M)),
    ("rfc-design", re.compile(r"^#+\s*(proposed|design|plan|rfc)\b", re.I | re.M)),
]


def _load_overrides() -> dict[str, str]:
    if not OVERRIDES.exists():
        return {}
    try:
        return json.loads(OVERRIDES.read_text(encoding="utf-8")).get("documents", {})
    except (OSError, json.JSONDecodeError):
        return {}


def classify(rel_path: str, text: str = "", repo: str | None = None) -> str:
    """Best available class for a document. `unclassified` when nothing applies."""
    rel = str(rel_path).replace("\\", "/")
    name = rel.rsplit("/", 1)[-1]

    over = _load_overrides()
    for k in (f"{repo}::{rel}" if repo else None, f"{repo}::{name}" if repo else None,
              rel, name):
        if k and k in over:
            return over[k]

    for cls, pattern in _RULES:
        if pattern.search(rel):
            return cls
    if text:
        for cls, pattern in _CONTENT:
            if pattern.search(text[:4000]):
                return cls
    return "unclassified"


def may_headline(cls: str) -> bool:
    return cls in MAY_HEADLINE


def excluded(cls: str) -> bool:
    return cls in EXCLUDE_ENTIRELY
