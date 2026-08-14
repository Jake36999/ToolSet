"""The role register: where a human's account of a file outranks the pipeline's.

Every purpose in the vault carries one of five statuses, and the distinction that
matters most is the first one against the rest:

    confirmed   a person or an agent working in the project asserted this role,
                with a name and a timestamp. Outranks everything below it.
    authored    the file's own module docstring. The author wrote it about this
                file, but nobody has checked it is still true.
    documented  a project document describes the file. The words are human; the
                *choice* of which sentence to quote was made by a heuristic.
    inferred    derived by this pipeline from graph position. No human wrote it.
    unstated    nothing available. Recorded as a finding, not filled in.

Only `confirmed` is a claim someone stands behind. The middle three are quotations
and derivations that happen to be accurate more often than not, and labelling them
identically would be the same failure this project has avoided everywhere else -
presenting a reconstruction as a measurement.

**Why this file and not the store.** The tier store is derived and gets rebuilt;
the vault is generated output and gets overwritten. A correction written into
either is destroyed by the next run. This register is version-controlled,
diffable, and read at export time, so a confirmation survives every rebuild and
its history is visible in `git log`.

Correcting a purpose is one command:

    python -m code_intelligence.roles confirm \\
        --repo mark_xlviii --file core/model_router.py \\
        --role "Single boundary for text generation across providers" \\
        --by "jake"

The inference it replaces is kept alongside it, so the note can show what the
pipeline believed and what it got wrong.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from . import config

REGISTER = Path(__file__).with_name("roles.json")

# Ordered strongest first. `confirmed` is the only status backed by a person.
STATUS_ORDER = ("confirmed", "authored", "documented", "inferred", "unstated")

STATUS_LABEL = {
    "confirmed": "Confirmed by a person",
    "authored": "From the file's own docstring",
    "documented": "Quoted from project documentation",
    "inferred": "Inferred by the analysis pipeline",
    "unstated": "Not stated anywhere",
}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def key(repo: str, source_file: str) -> str:
    return f"{repo}::{str(source_file).replace(chr(92), '/')}"


def load() -> dict[str, dict]:
    if not REGISTER.exists():
        return {}
    try:
        return json.loads(REGISTER.read_text(encoding="utf-8")).get("roles", {})
    except (OSError, json.JSONDecodeError):
        return {}


def lookup(repo: str, source_file: str) -> dict | None:
    return load().get(key(repo, source_file))


def confirm(repo: str, source_file: str, role: str, by: str,
            supersedes: str | None = None, note: str | None = None) -> dict:
    """Record a human-asserted role, keeping what it replaced.

    The superseded text is stored rather than discarded: a wrong inference is
    evidence about where the pipeline misreads this codebase, and deleting it
    loses the only signal that the heuristic needs attention.
    """
    if not role.strip():
        raise ValueError("a confirmed role cannot be empty")
    if not by.strip():
        raise ValueError("a confirmation needs an author - it is the whole point")

    data = {"roles": load()}
    k = key(repo, source_file)
    previous = data["roles"].get(k)
    entry = {
        "repo": repo,
        "file": str(source_file).replace("\\", "/"),
        "role": role.strip(),
        "stated_by": by.strip(),
        "stated_at": _now(),
        "status": "confirmed",
    }
    if supersedes:
        entry["supersedes"] = supersedes
    if note:
        entry["note"] = note
    if previous:
        # Keep the correction history, not just the latest value.
        entry["previous"] = [p for p in previous.get("previous", [])] + [{
            "role": previous.get("role"),
            "stated_by": previous.get("stated_by"),
            "stated_at": previous.get("stated_at"),
        }]
    data["roles"][k] = entry

    REGISTER.write_text(
        json.dumps({"_comment": (
            "Human-asserted roles. Read at export time and outranking anything the "
            "pipeline extracts or infers. Edit via `python -m "
            "code_intelligence.roles confirm`, or by hand - it is plain JSON."),
            "roles": dict(sorted(data["roles"].items()))}, indent=2) + "\n",
        encoding="utf-8")
    return entry


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("confirm", help="record a human-asserted role")
    c.add_argument("--repo", required=True)
    c.add_argument("--file", required=True, help="repo-relative source path")
    c.add_argument("--role", required=True, help="what the file actually does")
    c.add_argument("--by", required=True, help="who is asserting this")
    c.add_argument("--note", help="why the previous purpose was wrong")

    sub.add_parser("list", help="show every confirmed role")

    s = sub.add_parser("show", help="show one entry")
    s.add_argument("--repo", required=True)
    s.add_argument("--file", required=True)

    args = ap.parse_args()

    if args.cmd == "list":
        roles = load()
        if not roles:
            print("no confirmed roles yet")
            print(f"register: {REGISTER}")
            return 0
        for k, v in roles.items():
            hist = f"  (superseded {len(v.get('previous', []))}x)" if v.get("previous") else ""
            print(f"{v['stated_at'][:10]}  {v['stated_by']:<12} {k}{hist}\n"
                  f"    {v['role']}")
        return 0

    if args.cmd == "show":
        v = lookup(args.repo, args.file)
        print(json.dumps(v, indent=2) if v else "no confirmed role for that file")
        return 0

    # confirm
    try:
        config.repo(args.repo)
    except config.ConfigError as exc:
        print(f"{exc}")
        return 1
    prev = lookup(args.repo, args.file)
    entry = confirm(args.repo, args.file, args.role, args.by, note=args.note)
    print(f"recorded: {entry['file']} in {entry['repo']}")
    print(f"  role     : {entry['role']}")
    print(f"  stated by: {entry['stated_by']} at {entry['stated_at']}")
    if prev:
        print(f"  replaces : {prev['role'][:80]}")
    print(f"\nRe-export to publish it:\n"
          f"  python -m code_intelligence.export_components --repo {args.repo}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
