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

import argparse
import json
import re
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

# Per-repository quirks now live in repos.json rather than here: `traceable` for
# stacks no local run can characterise, `test_root` for suites that only import
# from a package subdirectory, `pytest_serial` for suites whose own config defeats
# coverage. Encoding them as data is what stops this file from drifting back into
# a hand-maintained list of special cases.
class ConfigTargetError(RuntimeError):
    """A registry entry that cannot be traced, named before any suite is run."""


def targets(include_legacy: bool = False) -> list[tuple[str, str, str, str]]:
    """Which repositories to trace, from the registry rather than a hardcoded list.

    Legacy repositories are skipped by default. They stay indexed and searchable —
    the history is the point — but re-running their suites spends time on code that
    is not being developed, and refreshes an observation nobody is going to act on.
    Pass --include-legacy to trace them anyway.
    """
    out = []
    for slug, r in config.traceable_repos(include_legacy=include_legacy).items():
        # Checked here rather than discovered by subprocess. A bad `test_root`
        # previously surfaced as `NotADirectoryError: [WinError 267]` from deep
        # inside a pytest invocation, naming neither the repository nor the path,
        # and it halted the whole pipeline eight minutes in.
        if not r.test_root.is_dir():
            raise ConfigTargetError(
                f"{slug}: test_root {r.test_root} is not a directory. A relative "
                f"value in repos.json resolves against the repository root "
                f"({r.root}); an absolute one is used as given.")
        if not r.test_path.is_dir():
            raise ConfigTargetError(
                f"{slug}: no test directory at {r.test_path} "
                f"(test_root={r.test_root}, test_dir={r.test_dir!r}). Fix the "
                f"entry in repos.json, or set \"traceable\": false if this "
                f"repository has no suite that can run here.")
        out.append((slug, str(r.test_root), r.test_dir, str(r.root)))
    return out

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
    ]
    # Force serial execution only where the suite's own config would parallelise.
    # mark_xlviii's pytest.ini sets `addopts = -n auto`, so pytest-xdist runs tests
    # in worker subprocesses that `coverage run` does not trace - it measured the
    # orchestrating parent and reported 0 executed lines across 97 files while
    # 1,192 tests passed. A zero from an untraced subprocess is indistinguishable
    # from real absence, so it has to be prevented rather than detected.
    #
    # Passing it unconditionally is not safe: `-n` is an unrecognised argument when
    # pytest-xdist is absent, which would turn a working suite into a collection
    # error. So it is opt-in per repository via `pytest_serial`.
    if config.repo(slug).pytest_serial:
        env_cmd += ["-n", "0"]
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
    # Statement counts straight from coverage's own per-file summary, kept
    # separately from `executed` because they answer a different question - see
    # the file-level update below for why the two must not be conflated.
    statements: dict[str, tuple[int, int]] = {}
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
        summary = info.get("summary") or {}
        got, total = summary.get("covered_lines"), summary.get("num_statements")
        if isinstance(got, int) and isinstance(total, int):
            # Summed rather than replaced: two raw paths can resolve to one
            # repo-relative path, and overwriting would report the last one.
            a, b = statements.get(rel, (0, 0))
            statements[rel] = (a + got, b + total)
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

    # ...and how much of it ran. This was previously left NULL, so every observed
    # file reported `observed=1` with a fraction of nothing - rendered as
    # "OBSERVED (0% of lines)", which claims the file ran and that none of it did.
    #
    # The denominator is coverage's own `num_statements`, not the file's line
    # count, so this is **statement coverage** - a different quantity from the
    # tier-2 fraction, which is executed lines over the slice's whole line span.
    # They are deliberately not unified here: recomputing tier-2 on statements
    # would move 320 of toolset's 431 observed slices by a mean of 25 points, and
    # silently restating a published measurement is the failure this store exists
    # to avoid. Each tier's denominator is named at the point of display instead.
    #
    # A file with no statements is skipped rather than recorded: coverage reports
    # `percent_covered: 100.0` for an empty file, and inheriting that would assert
    # full coverage of something that cannot run.
    file_fractions = [
        (round(got / total, 3), slug, rel)
        for rel, (got, total) in statements.items() if total > 0
    ]
    con.executemany(
        "UPDATE nodes SET observed_fraction=? "
        "WHERE repo=? AND tier=1 AND source_file=? AND observed=1", file_fractions)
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
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--include-legacy", action="store_true",
                    help="also trace repositories marked legacy in repos.json")
    ap.add_argument("--repo", help="trace only this repository")
    args, _ = ap.parse_known_args()

    OUT.mkdir(parents=True, exist_ok=True)
    todo = targets(include_legacy=args.include_legacy)
    if args.repo:
        todo = [t for t in todo if t[0] == args.repo]
        if not todo:
            print(f"{args.repo}: not traceable, unknown, or legacy "
                  f"(use --include-legacy)")
            return
    skipped = [s for s, r in config.load_repos().items()
               if r.legacy and not args.include_legacy]
    if skipped:
        print(f"skipping legacy: {', '.join(skipped)}", flush=True)

    report = []
    for entry in todo:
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
            # Record the outcome on the repo row. A red suite still executes code,
            # so its coverage is a floor rather than nothing - `traced_partial`
            # says exactly that, and keeps it distinct from a clean run.
            status = "traced" if res.get("returncode") == 0 else "traced_partial"
            # Pull pytest's own result line rather than the raw tail. The tail
            # carries "====" banners and truncated tracebacks, which end up
            # verbatim in a published vault note - readable output is part of
            # the artefact, not a nicety applied later.
            outcome = ""
            for line in reversed(res.get("tail", [])):
                if re.search(r"\b\d+ (passed|failed|error)", line):
                    outcome = re.sub(r"\s+", " ", line).strip(" =")
                    break
            note = (f"{res.get('files_covered', 0)} files covered in "
                    f"{res.get('elapsed_s')}s"
                    + (f"; {outcome}" if outcome else ""))
            con = sqlite3.connect(STORE / "store.sqlite")
            con.execute("UPDATE repos SET trace_status=?, trace_note=? WHERE repo=?",
                        (status, note, slug))
            con.commit()
            con.close()
        report.append(res)
    (OUT / "runtime_trace_summary.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8")
    print("\n" + json.dumps(report, indent=2)[:1500])


if __name__ == "__main__":
    main()
