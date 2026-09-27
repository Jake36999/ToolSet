"""Generate slicer bundles for every repo, driven from Python rather than shell.

A bash associative array holding Windows paths silently produced an empty
--base-dir, so the slicer rejected every manifest entry as "outside base-dir"
and reported "No valid files found" for all seven repos while still exiting 0.
Passing argv as a list removes the quoting layer entirely.

Bundles are written to a neutral directory. The slicer defaults its output into
the scanned repository when -o is omitted, and these repositories hold project
evidence that tooling must not deposit files into.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from . import config, discover

TOOLCHAIN = config.TOOLCHAIN
SLICER = TOOLCHAIN / "semantic_slicer_v7.0.py"
OUT = config.BUNDLES
MANIFESTS = OUT / "manifests"

# The registry is `repos.json`, read through `config`. This module used to keep
# its own copy, which was the kind of duplication that agrees right up until it
# does not: adding a repository to `repos.json` alone produced no bundle, and the
# pipeline reported "no_manifest" and exited 0. One source, one failure mode.
def _repos() -> dict[str, str]:
    return {slug: str(r.root) for slug, r in config.load_repos().items()}


REQUIRED_LAYERS = (
    "layer_2_intelligence", "layer_2_5_slice_dependency_graph",
    "layer_2_6_execution_flow", "layer_2_7_patch_collision_risk",
    "state_mutation_map",
)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    results = {}
    for slug, root in _repos().items():
        manifest = MANIFESTS / f"{slug}.txt"
        target = OUT / f"{slug}.json"

        # Derive the file list from the tree, every run. It used to be read from
        # a manifest nothing wrote: all seven were 43 days old by 2026-09-25, and
        # the `code_intelligence` package - 23 first-party modules - had never
        # been in one, so it was absent from the store it powers while three
        # superseded slicers stayed fully indexed. A list a person maintains is a
        # list that goes stale, silently, while every rebuild exits 0.
        root_path = Path(root)
        if not root_path.exists():
            results[slug] = {"status": "root_missing"}
            print(f"{slug}: root not reachable at {root}", flush=True)
            continue
        try:
            cfg = config.repo(slug)
            declared = cfg.exclude
        except Exception:  # noqa: BLE001
            declared = ()
        try:
            found = discover.write_manifest(root_path, manifest, declared)
        except RuntimeError as exc:
            # Loud, not skipped: an empty manifest reads downstream as "this
            # repository has no code", which is the failure mode this replaced.
            results[slug] = {"status": "discovery_empty", "detail": str(exc)}
            print(f"{slug}: {exc}", flush=True)
            continue
        print(f"{slug}: discovered {len(found.included)} files "
              f"({found.summary.split(';',1)[-1].strip() or 'nothing excluded'})", flush=True)
        for name, n in discover.suggestions(found):
            if n >= 50:
                print(f"   note: {name}/ holds {n} files and looks like a nested "
                      f"checkout - declare it in repos.json `exclude` if it is "
                      f"not yours", flush=True)

        print(f"=== {slug} ===", flush=True)
        proc = subprocess.run(
            [sys.executable, str(SLICER),
             "--manifest", str(manifest),
             "--base-dir", root,
             "--deterministic", "--format", "json",
             "-o", str(target)],
            cwd=str(TOOLCHAIN),          # aletheia_tool_core imports resolve from here
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        tail = (proc.stdout or "").strip().splitlines()[-2:] + \
               (proc.stderr or "").strip().splitlines()[-2:]
        for line in tail:
            print(f"   {line[:150]}", flush=True)

        if not target.exists():
            results[slug] = {"status": "no_output", "returncode": proc.returncode}
            continue

        # Verify the bundle actually carries the layers the tier store needs,
        # rather than trusting a zero exit code - the failed batch run exited 0.
        try:
            bundle = json.loads(target.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            results[slug] = {"status": "bad_json", "error": str(exc)[:120]}
            continue
        missing = [layer for layer in REQUIRED_LAYERS if not bundle.get(layer)]
        results[slug] = {
            "status": "ok" if not missing else "incomplete",
            "missing_layers": missing,
            "files": len(bundle.get("layer_2_intelligence") or []),
            "slices": sum(len(f.get("slices") or []) for f in bundle.get("layer_2_intelligence") or []),
            "flows": len(bundle.get("layer_2_6_execution_flow") or {}),
            "size_mb": round(target.stat().st_size / 1e6, 1),
            "bundle_hash": (bundle.get("verification") or {}).get("bundle_hash"),
        }
        r = results[slug]
        print(f"   -> {r['files']} files, {r['slices']} slices, {r['flows']} flows, "
              f"{r['size_mb']}MB, {r['status']}", flush=True)

    (OUT / "generation_summary.json").write_text(
        json.dumps(results, indent=2), encoding="utf-8")
    print("\n" + json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
