"""Execute test suites under coverage, then upgrade tier-store confidences with observed facts.

The tier store currently records where a slice *would* sit in an execution path,
reconstructed statically from call edges. The slicer is honest that this is a
guess: only 28% of slices land on any reconstructed path, and just 24% of those
are HIGH confidence. Everything else is unresolved dispatch, callbacks,
decorators, or entrypoints the parser could not name.

Coverage resolves that population directly. A line either executed or it did not,
and slices carry line ranges, so observed execution maps onto them without
inference. The result replaces a reconstruction with a fact:

    OBSERVED   this code ran, in this run, and here is the proportion of it
               that ran
    HIGH/MED/LOW   the slicer's static reconstruction, unchanged where nothing
               was observed

Two things this deliberately does NOT claim. Coverage proves execution, not
*order* — so flow position stays static and stays labelled as such. And a slice
that never executed is not thereby dead: it only means this suite did not reach
it. That distinction is recorded rather than collapsed, because "untested" and
"unused" call for opposite responses.

`runtime_end_watcher` runs alongside for process evidence (wall time, exit code,
memory), which coverage does not provide.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from . import config

STORE = config.STORE_DIR
OUT = config.RUNTIME_DIR
WATCHER = config.WATCHER

# network_management is excluded for a structural reason, not caution: its stack
# runs across two machines over LAN with DMZ databridges, so coverage gathered on
# this host alone would be systematically incomplete rather than merely risky. No
# local trace can characterise that repo honestly.
# Some suites must be run from a package root rather than the repository root:
# agent_backend's tests import `orchestrator`, which sits beside them under
# backend/python-daemon (the copy under generated_files/ is a packaged artefact
# and cannot resolve it). `store_root` is therefore tracked separately, because
# the tier store keys source_file relative to the REPO root — mapping coverage
# paths against the package root would match nothing and report a clean zero.
#
# Neither of these repos needs a running service. An earlier note recording that
# they did was inferred from what the repos contain, not from what the suites
# actually require: both collect (450 and 274 tests) with nothing running.
TARGETS = [
    ("agent_backend",
     r"C:\Users\jakem\Documents\Agent backend\backend\python-daemon", "tests",
     r"C:\Users\jakem\Documents\Agent backend"),
    ("remember_me",
     r"D:\remember_me\project-Mnemosyne-main\backend", "tests",
     r"D:\remember_me"),
]

PYTEST_TIMEOUT = 1800


def run_suite(slug: str, root: str, testdir: str) -> dict:
    repo = Path(root)
    workdir = OUT / slug
    workdir.mkdir(parents=True, exist_ok=True)
    cov_file = workdir / ".coverage"
    cov_json = workdir / "coverage.json"

    env_cmd = [
        sys.executable, "-m", "coverage", "run",
        f"--data-file={cov_file}",
        f"--source={repo}",
        "-m", "pytest", str(repo / testdir),
        "-q", "--no-header", "-p", "no:cacheprovider",
        # Keep going past failures: a red suite still executes code, and coverage
        # of a failing run is still evidence of what ran.
        "--continue-on-collection-errors",
        # Force serial execution. mark_xlviii's pytest.ini sets `addopts = -n auto`,
        # so pytest-xdist runs tests in worker subprocesses that `coverage run`
        # does not trace - it measured the orchestrating parent and reported 0
        # executed lines across 97 files while 1,192 tests passed. Slower, but a
        # zero from an untraced subprocess is indistinguishable from real absence.
        "-n", "0",
    ]
    started = time.time()
    try:
        proc = subprocess.run(env_cmd, cwd=str(repo), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=PYTEST_TIMEOUT)
        rc, timed_out = proc.returncode, False
        tail = [l for l in (proc.stdout or "").strip().splitlines() if l.strip()][-3:]
    except subprocess.TimeoutExpired:
        rc, timed_out, tail = -1, True, ["TIMEOUT"]
    elapsed = time.time() - started

    if not cov_file.exists():
        return {"repo": slug, "status": "no_coverage_data", "returncode": rc,
                "elapsed_s": round(elapsed, 1), "tail": tail}

    subprocess.run([sys.executable, "-m", "coverage", "json",
                    f"--data-file={cov_file}", "-o", str(cov_json)],
                   cwd=str(repo), capture_output=True, text=True)

    if not cov_json.exists():
        return {"repo": slug, "status": "no_coverage_json", "returncode": rc,
                "elapsed_s": round(elapsed, 1), "tail": tail}

    data = json.loads(cov_json.read_text(encoding="utf-8"))
    return {"repo": slug, "status": "ok", "returncode": rc, "timed_out": timed_out,
            "elapsed_s": round(elapsed, 1), "tail": tail,
            "files_covered": len(data.get("files", {})),
            "coverage_json": str(cov_json)}


def upgrade_confidences(slug: str, root: str, cov_json: Path,
                        store_root: str | None = None) -> dict:
    """Map executed lines onto slices and record what was actually observed.

    `root` is where the suite ran (possibly a package root); `store_root` is the
    repository root the tier store keys paths against. When a suite must run from
    a subdirectory, coverage reports paths relative to that subdirectory while the
    store holds repo-relative ones — resolving both to absolute and re-relativising
    against the store root is what keeps them comparable. Getting this wrong
    produces zero matches, which is indistinguishable from "nothing executed".
    """
    run_root = Path(root).resolve()
    key_root = Path(store_root or root).resolve()
    data = json.loads(cov_json.read_text(encoding="utf-8"))

    executed: dict[str, set[int]] = {}
    unmapped = 0
    for raw, info in (data.get("files") or {}).items():
        p = Path(raw)
        absolute = p if p.is_absolute() else (run_root / p)
        try:
            rel = absolute.resolve().relative_to(key_root).as_posix()
        except ValueError:
            unmapped += 1
            continue
        lines = set(info.get("executed_lines") or [])
        if lines:
            executed[rel] = executed.get(rel, set()) | lines
    if unmapped:
        print(f"   note: {unmapped} covered file(s) fell outside {key_root.name} "
              f"and were ignored", flush=True)

    con = sqlite3.connect(STORE / "store.sqlite")
    con.row_factory = sqlite3.Row
    cols = {r[1] for r in con.execute("PRAGMA table_info(nodes)")}
    if "observed" not in cols:
        con.execute("ALTER TABLE nodes ADD COLUMN observed INTEGER DEFAULT 0")
        con.execute("ALTER TABLE nodes ADD COLUMN observed_fraction REAL")
        con.execute("ALTER TABLE nodes ADD COLUMN evidence TEXT")

    rows = con.execute(
        "SELECT node_id, source_file, start_line, end_line FROM nodes WHERE repo=? AND tier=2",
        (slug,)).fetchall()

    updates, observed_n = [], 0
    for r in rows:
        sf, s, e = r["source_file"], r["start_line"], r["end_line"]
        if not sf or not s:
            continue
        hit = executed.get(sf)
        if not hit:
            continue
        span = set(range(int(s), int(e or s) + 1))
        ran = span & hit
        if ran:
            observed_n += 1
            updates.append((1, round(len(ran) / max(1, len(span)), 3), "coverage.py", r["node_id"]))

    con.executemany(
        "UPDATE nodes SET observed=?, observed_fraction=?, evidence=? WHERE node_id=?", updates)

    # File-level: a file is observed if any of its slices ran.
    con.execute("""UPDATE nodes SET observed=1, evidence='coverage.py'
                   WHERE tier=1 AND repo=? AND node_id IN (
                       SELECT DISTINCT parent_id FROM nodes
                       WHERE repo=? AND tier=2 AND observed=1 AND parent_id IS NOT NULL)""",
                (slug, slug))
    con.commit()

    total2 = con.execute("SELECT COUNT(*) FROM nodes WHERE repo=? AND tier=2", (slug,)).fetchone()[0]
    was_static = con.execute(
        "SELECT COUNT(*) FROM nodes WHERE repo=? AND tier=2 AND observed=1 AND flow_confidence IS NULL",
        (slug,)).fetchone()[0]
    con.close()
    return {"repo": slug, "tier2_total": total2, "observed": observed_n,
            "newly_resolved_off_flow": was_static,
            "observed_pct": round(100 * observed_n / max(1, total2), 1)}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    report = []
    for entry in TARGETS:
        slug, root, testdir = entry[0], entry[1], entry[2]
        store_root = entry[3] if len(entry) > 3 else root
        print(f"=== {slug} ===", flush=True)
        res = run_suite(slug, root, testdir)
        print(f"   run: {res['status']} rc={res.get('returncode')} "
              f"{res.get('elapsed_s')}s  {' | '.join(res.get('tail', []))[:110]}", flush=True)
        if res["status"] == "ok":
            up = upgrade_confidences(slug, root, Path(res["coverage_json"]), store_root)
            res.update(up)
            print(f"   observed: {up['observed']}/{up['tier2_total']} slices "
                  f"({up['observed_pct']}%), of which {up['newly_resolved_off_flow']} "
                  f"had no static flow at all", flush=True)
            if up["observed"] == 0:
                print("   WARNING: zero observed - treat as a path-mapping fault "
                      "until proven otherwise, not as evidence nothing ran.", flush=True)
        report.append(res)
    (OUT / "runtime_trace_summary.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8")
    print("\n" + json.dumps(report, indent=2)[:1500])


if __name__ == "__main__":
    main()
