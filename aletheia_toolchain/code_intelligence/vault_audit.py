"""Keep the vault to finished summaries, and nothing else.

The rule: **the visible vault is `.md` files a person would read.** Everything a
workflow needs to keep beside them — run manifests, sidecar JSON, caches,
intermediate exports — goes in a dot-prefixed folder, which Obsidian hides from
its file tree, its search and its graph. The vault already uses this convention
(`.System`, `.obsidian`, `.ocr-cache`), so this enforces an existing habit rather
than inventing one.

It matters because clutter in a vault is not merely untidy: a JSON manifest sitting
beside the notes shows up in search results, gets indexed by plugins, and makes the
graph view lie about what is connected to what. The cost is paid every time you
look at the vault, not once when the file is written.

This audits rather than moves. Personal documents — certificates, a CV, scans —
are non-`.md` and would be swept up by a literal reading of the rule, but they are
deliberately filed content, not workflow residue. Only the caller can tell those
apart, so they are reported and left alone.

    python -m code_intelligence.vault_audit
    python -m code_intelligence.vault_audit --fix   # move workflow residue only
"""
from __future__ import annotations

import argparse
import shutil
from pathlib import Path

from . import config

# Extensions that are workflow residue wherever they appear in a vault. Personal
# document formats (.pdf, .jpg, .png, .docx) are deliberately absent: those are
# things a person filed, and moving them would be reorganising someone's records
# rather than cleaning up after a tool.
RESIDUE_SUFFIXES = {".json", ".jsonl", ".csv", ".tsv", ".log", ".tmp", ".bak",
                    ".sqlite", ".db", ".pkl", ".cache", ".lock"}


def scan(vault: Path) -> tuple[list[Path], list[Path]]:
    """Return (workflow residue, other non-markdown) among *visible* files."""
    residue, other = [], []
    for p in vault.rglob("*"):
        if not p.is_file():
            continue
        # Anything already inside a dot-folder is hidden and compliant.
        if any(part.startswith(".") for part in p.relative_to(vault).parts[:-1]):
            continue
        if p.name.startswith("."):
            continue
        if p.suffix.lower() in config.VAULT_ALLOWED_SUFFIXES:
            continue
        (residue if p.suffix.lower() in RESIDUE_SUFFIXES else other).append(p)
    return residue, other


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fix", action="store_true",
                    help="move workflow residue into a dot-prefixed sidecar folder")
    ap.add_argument("--vault", default=None)
    args = ap.parse_args()

    vault = Path(args.vault) if args.vault else config.VAULT
    if not vault.exists():
        print(f"vault not found: {vault}")
        return 1

    md = sum(1 for p in vault.rglob("*.md")
             if not any(x.startswith(".") for x in p.relative_to(vault).parts[:-1]))
    residue, other = scan(vault)

    print(f"vault: {vault}")
    print(f"  visible .md summaries : {md:,}")
    print(f"  workflow residue      : {len(residue)}")
    print(f"  other non-markdown    : {len(other)}")

    if residue:
        print("\nworkflow residue (safe to hide):")
        for p in residue:
            print(f"  {p.relative_to(vault)}")
        if args.fix:
            config.VAULT_SIDECAR.mkdir(parents=True, exist_ok=True)
            for p in residue:
                # Preserve the relative path inside the sidecar so a moved file
                # stays traceable to where it came from.
                dest = config.VAULT_SIDECAR / p.relative_to(vault)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(p), str(dest))
                print(f"  moved -> {dest.relative_to(vault)}")
        else:
            print("  (run with --fix to move these into a hidden sidecar folder)")

    if other:
        # ASCII only in console output: this toolchain runs under a Windows
        # console whose default codepage mangles em dashes into replacement
        # characters. Prose in files keeps them; anything printed does not.
        print("\nnon-markdown, NOT touched - these look like filed documents "
              "rather than workflow output, and deciding is yours:")
        for p in other:
            print(f"  {p.relative_to(vault)}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
