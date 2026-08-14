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

from . import config

TOOLCHAIN = config.TOOLCHAIN
SLICER = TOOLCHAIN / "semantic_slicer_v7.0.py"
OUT = config.BUNDLES
MANIFESTS = OUT / "manifests"

REPOS = {
    "network_management": r"F:\network_management",
    "quantule_mapper": r"F:\quantule_mapper",
    "knowledge_compiler_engine": r"F:\knowledge_compiler_engine (DAG Engine)",
    "mark_xlviii": r"F:\Mark-XLVIII-main\Mark-XLVIII-main",
    "remember_me": r"D:\remember_me",
    "toolset": r"D:\Aletheia_project\DEV_TOOLS\ToolSet",
    "agent_backend": r"C:\Users\jakem\Documents\Agent backend",
}

REQUIRED_LAYERS = (
    "layer_2_intelligence", "layer_2_5_slice_dependency_graph",
    "layer_2_6_execution_flow", "layer_2_7_patch_collision_risk",
    "state_mutation_map",
)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    results = {}
    for slug, root in REPOS.items():
        manifest = MANIFESTS / f"{slug}.txt"
        target = OUT / f"{slug}.json"
        if not manifest.exists():
            results[slug] = {"status": "no_manifest"}
            print(f"{slug}: no manifest", flush=True)
            continue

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
