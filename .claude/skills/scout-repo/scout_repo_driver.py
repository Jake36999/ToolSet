#!/usr/bin/env python3
"""scout_repo_driver.py

Aletheia Repository Scouting Driver for Claude & Agents.

Chains the Aletheia toolchain into one scouting pass over an unfamiliar or
large repository: manifest scan, manifest validation, a semantic-slice
"compile" of the codebase, architecture validation against that compiled
bundle, an optional runtime trace of a caller-supplied command, and a final
pipeline-gatekeeper verdict. Results are synthesized into one
SCOUT_REPORT.md.

Workflow:
  1. Scan the target repo into a manifest CSV
  2. Validate the manifest (manifest_doctor)
  3. Compile a semantic bundle from the manifest (semantic_slicer)
  4. Validate architecture against that bundle (architecture_validator)
  5. (optional, --trace-cmd) Watch a caller-given command, then run OOM
     forensics and runtime/slice correlation on the trace
  6. Evaluate a PASS/WARN/BLOCK gate over all reports
  7. Write SCOUT_REPORT.md + scout_results.json

Usage:
  python scout_repo_driver.py --repo /path/to/repo
  python scout_repo_driver.py --repo /path/to/repo --config cfg.json --profile ci
  python scout_repo_driver.py --repo /path/to/repo --trace-cmd python -m pytest -x

Exit codes:
  0 — scouting completed (the gate verdict may still be WARN/BLOCK — that is
      a finding, not a driver failure; check SCOUT_REPORT.md)
  1 — input validation failed, or the scan stage produced no manifest
"""

import argparse
import csv
import datetime
import json
import os
import pathlib
import subprocess
import sys
from collections import Counter
from typing import Any, Dict, List, Optional

DEFAULT_PROFILE = "safe"

# Force UTF-8 on our own streams. This driver prints non-ASCII (notably the
# em-dash in the fatal "scan did not produce a manifest" error), and on a
# cp1252 Windows console that raises UnicodeEncodeError *while reporting the
# real failure* - so the encoding traceback masks the actual cause. The driver
# already sets PYTHONIOENCODING=utf-8 on the subprocesses it launches; this is
# the parent-process equivalent it was missing. Same guard as package-repo's.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    except (AttributeError, OSError, ValueError):
        pass  # exotic/replaced stream - fall through, output may still mangle

# ---- Routing pre-flight (W1 decision tree) -----------------------------
# Thresholds implement docs/toolchain-long-term-plan.md W1. They are
# deliberately the same numbers stated there and in lmstudio-scout's own
# description ("roughly under ~100 files" / "hundreds of files"), so the doc
# and the code cannot drift apart silently.
SMALL_REPO_MAX = 100      # below this: reading directly beats any tooling
SCOUT_REPO_MAX = 500      # below this: scout-repo is the right cost/benefit
WALK_FILE_CAP = 200_000   # stop counting; a repo this size is decided already

PREFLIGHT_PRUNE_DIRS = frozenset({
    ".git", ".hg", ".svn", ".tox", ".nox", ".idea", ".vscode",
    "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", ".cache", ".gradle", ".terraform",
    "venv", ".venv", "env", ".env", "site-packages", ".eggs",
    "dist", "build", "target", "out", "bin", "obj",
    ".next", ".nuxt", ".svelte-kit", "coverage", "htmlcov",
    "vendor", "third-party", "3rd-party-tools", "graphify-out",
})

CODE_EXTS = frozenset({
    ".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue",
    ".svelte", ".java", ".kt", ".scala", ".go", ".rs", ".rb", ".php",
    ".c", ".h", ".cpp", ".cc", ".hpp", ".cs", ".swift", ".m", ".mm",
    ".sh", ".bash", ".ps1", ".psm1", ".sql", ".r", ".lua", ".pl",
    ".ex", ".exs", ".clj", ".hs", ".ml", ".fs", ".dart",
})


class ScoutRepoDriver:
    """Orchestrates the repository scouting pipeline."""

    def __init__(
        self,
        repo_path: str,
        output_dir: Optional[str] = None,
        config_file: Optional[str] = None,
        profile: Optional[str] = None,
        trace_cmd: Optional[List[str]] = None,
        verbose: bool = False,
        preflight_only: bool = False,
    ):
        self.repo_path = pathlib.Path(repo_path).resolve()
        self.output_dir = (
            pathlib.Path(output_dir).resolve()
            if output_dir
            else self.repo_path / f"aletheia_scout_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"
        )
        self.config_file = pathlib.Path(config_file).resolve() if config_file else None
        self.profile = profile
        self.trace_cmd = trace_cmd or None
        self.verbose = verbose
        self.preflight_only = preflight_only
        # skills/scout-repo/ -> skills -> .claude -> <unit> -> aletheia_toolchain
        self.toolchain_root = pathlib.Path(__file__).parent.parent.parent.parent / "aletheia_toolchain"

        self.manifest_csv: Optional[pathlib.Path] = None
        self.doctor_json: Optional[pathlib.Path] = None
        self.bundle_json: Optional[pathlib.Path] = None
        self.arch_json: Optional[pathlib.Path] = None
        self.runtime_dir: Optional[pathlib.Path] = None
        self.oom_json: Optional[pathlib.Path] = None
        self.correlate_json: Optional[pathlib.Path] = None
        self.gate_json: Optional[pathlib.Path] = None
        self.graphify_info: Optional[dict] = None
        self.preflight_info: Optional[dict] = None

        self.results: Dict[str, Any] = {
            "repo": str(self.repo_path),
            "output_dir": str(self.output_dir),
            "start_time": datetime.datetime.now().isoformat(),
            "stages": {},
            "status": "pending",
        }

    def _log(self, msg: str) -> None:
        if self.verbose:
            print(msg)

    # ---- Routing pre-flight -------------------------------------------

    def _walk_counts(self) -> Dict[str, Any]:
        """Cheap pruned walk: how big is this repo, really?

        Deliberately independent of create_file_map_v3.py. The whole point of
        the pre-flight is to answer "should I even run the scan?" *before*
        paying for the scan, so it cannot depend on the scan's output.
        """
        code_files = 0
        other_files = 0
        code_bytes = 0
        exts: Counter = Counter()
        truncated = False

        for root, dirnames, filenames in os.walk(self.repo_path):
            # Prune in place so os.walk never descends into heavy dirs.
            dirnames[:] = [
                d for d in dirnames
                if d not in PREFLIGHT_PRUNE_DIRS
                and not d.startswith("aletheia_scout_")
                and not d.endswith(".egg-info")
            ]
            for fn in filenames:
                ext = os.path.splitext(fn)[1].lower()
                if ext in CODE_EXTS:
                    code_files += 1
                    exts[ext] += 1
                    try:
                        code_bytes += (pathlib.Path(root) / fn).stat().st_size
                    except OSError:
                        pass
                else:
                    other_files += 1
            if code_files + other_files > WALK_FILE_CAP:
                truncated = True
                break

        return {
            "code_files": code_files,
            "other_files": other_files,
            "code_bytes": code_bytes,
            "top_code_exts": exts.most_common(6),
            "truncated": truncated,
        }

    def preflight(self) -> Dict[str, Any]:
        """Recommend the right W1 tool for this repo — without picking it.

        Runs before scan() so the recommendation is actionable rather than a
        post-mortem. This never aborts the run: the plan's rule is "recommend,
        not silently pick", so an oversized repo still gets scouted if that is
        what the caller asked for. Use --preflight-only to get just this.
        """
        counts = self._walk_counts()
        n = counts["code_files"]
        graphed = (self.repo_path / "graphify-out" / "graph.json").exists()

        if graphed:
            rec, tool, why = (
                "query-graphify-first", "/graphify",
                "graphify-out/graph.json already exists - querying the existing "
                "graph is the cheapest way to answer structural questions. "
                "Scouting is still useful for architecture/runtime evidence.",
            )
        elif counts["truncated"] or n >= SCOUT_REPO_MAX:
            rec, tool, why = (
                "use-lmstudio-scout", "/lmstudio-scout",
                f"{n} code files is at or past the ~{SCOUT_REPO_MAX} mark where a "
                "direct read risks the context window. lmstudio-scout offloads to "
                "local qwen3 so the source never enters context. NOTE: it needs a "
                "slicer bundle first - run package-repo --semantic and pass the "
                "resulting semantic_slices.json via --bundle; it will not read raw "
                "sources.",
            )
        elif n < SMALL_REPO_MAX:
            rec, tool, why = (
                "read-directly", "Glob/Grep/Read",
                f"only {n} code files - reading them directly is faster and "
                "cheaper than any scouting pipeline.",
            )
        else:
            rec, tool, why = (
                "use-scout-repo", "scout-repo (this tool)",
                f"{n} code files sits in scout-repo's sweet spot "
                f"(~{SMALL_REPO_MAX}-{SCOUT_REPO_MAX}).",
            )

        info = {
            "recommendation": rec,
            "recommended_tool": tool,
            "rationale": why,
            "graphify_ingested": graphed,
            "thresholds": {"small_max": SMALL_REPO_MAX, "scout_max": SCOUT_REPO_MAX},
            **counts,
        }
        self.preflight_info = info
        self.results["preflight"] = info

        mb = counts["code_bytes"] / 1_048_576
        print("\nRouting pre-flight (W1)")
        print("-" * 50)
        print(f"  code files : {n:,}{' (walk truncated)' if counts['truncated'] else ''}")
        print(f"  code size  : {mb:.1f} MB")
        print(f"  other files: {counts['other_files']:,}")
        print(f"  graphify   : {'ingested' if graphed else 'not ingested'}")
        print(f"  -> RECOMMENDED: {tool}")
        print(f"     {why}")
        if rec != "use-scout-repo" and not self.preflight_only:
            print("     (proceeding with scout-repo anyway - pre-flight advises, "
                  "it does not decide)")
        print("-" * 50)
        return info

    def _run(self, label: str, script: str, args: List[str], timeout: int,
              cwd: Optional[pathlib.Path] = None) -> Optional[subprocess.CompletedProcess]:
        cmd = [sys.executable, str(self.toolchain_root / script)] + args
        self._log(f"  Running: {' '.join(cmd)}")
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            result = subprocess.run(cmd, capture_output=True, timeout=timeout, env=env,
                                     cwd=str(cwd or self.toolchain_root))
        except subprocess.TimeoutExpired:
            print(f"  Timeout running {script} (label={label})")
            self.results["stages"][label] = {"status": "timeout", "cmd": cmd}
            return None
        except Exception as exc:
            print(f"  Error running {script} (label={label}): {exc}")
            self.results["stages"][label] = {"status": "invocation_error", "error": str(exc), "cmd": cmd}
            return None

        stdout = result.stdout.decode("utf-8", errors="replace")
        stderr = result.stderr.decode("utf-8", errors="replace")
        self.results["stages"][label] = {
            "status": "ok" if result.returncode == 0 else "nonzero_exit",
            "returncode": result.returncode,
            "stdout_tail": stdout[-2000:],
            "stderr_tail": stderr[-2000:],
        }
        if stdout.strip():
            self._log(f"    {stdout.strip()}")
        if result.returncode != 0 and stderr.strip():
            self._log(f"    stderr: {stderr.strip()}")
        return result

    def validate_repo(self) -> bool:
        if not self.repo_path.exists():
            print(f"Error: Repository path does not exist: {self.repo_path}")
            return False
        if not self.repo_path.is_dir():
            print(f"Error: Path is not a directory: {self.repo_path}")
            return False
        if not self.toolchain_root.exists():
            print(f"Error: aletheia_toolchain not found at: {self.toolchain_root}")
            return False
        return True

    def create_output_dir(self) -> bool:
        try:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            self._log(f"Output directory: {self.output_dir}")
            return True
        except Exception as e:
            print(f"Error creating output directory: {e}")
            return False

    def _config_flags(self, profile_flag: str = "--profile") -> List[str]:
        flags: List[str] = []
        if self.config_file and self.config_file.exists():
            flags += ["--config", str(self.config_file)]
            if self.profile:
                flags += [profile_flag, self.profile]
        return flags

    # ---- Pipeline stages ---------------------------------------------

    def scan(self) -> bool:
        print("\n[1/6] Scanning repository...")
        out = self.output_dir / "manifest.csv"
        health = self.output_dir / "manifest_health.json"
        args = [
            "--roots", str(self.repo_path),
            "--out", str(out),
            "--hash",
            "--health-report", str(health),
            "--profile", self.profile or DEFAULT_PROFILE,
        ]
        self._run("scan", "create_file_map_v3.py", args, 300)
        if not out.exists():
            print("Error: scan did not produce a manifest — cannot continue.")
            return False
        self.manifest_csv = out
        return True

    def doctor(self) -> None:
        print("[2/6] Validating manifest...")
        out = self.output_dir / "doctor.json"
        md = self.output_dir / "doctor.md"
        args = ["--manifest", str(self.manifest_csv), "--out", str(out), "--markdown-out", str(md)]
        self._run("doctor", "manifest_doctor.py", args, 120)
        self.doctor_json = out if out.exists() else None

    def slice(self) -> None:
        print("[3/6] Compiling semantic bundle...")
        out = self.output_dir / "bundle.json"
        args = [
            "--manifest", str(self.manifest_csv),
            "--deterministic",
            "--format", "json",
            "-o", str(out),
            "--base-dir", str(self.repo_path),
        ] + self._config_flags("--task-profile")
        self._run("slice", "semantic_slicer_v7.0.py", args, 600)
        self.bundle_json = out if out.exists() else None

    def architecture(self) -> None:
        print("[4/6] Validating architecture...")
        if not self.bundle_json:
            self._log("  (no bundle produced — skipping architecture validation)")
            return
        out = self.output_dir / "arch_report.json"
        md = self.output_dir / "arch_report.md"
        args = ["--bundle", str(self.bundle_json), "--out", str(out), "--markdown-out", str(md)] + self._config_flags()
        self._run("architecture", "architecture_validator.py", args, 180)
        self.arch_json = out if out.exists() else None

    def runtime_trace(self) -> None:
        if not self.trace_cmd:
            self._log("[5/6] No --trace-cmd given — skipping runtime trace.")
            return
        print("[5/6] Tracing runtime command...")
        rdir = self.output_dir / "runtime"
        args = ["--name", "scout_trace", "--out-dir", str(rdir), "--metrics-mode", "full", "--cmd"] + self.trace_cmd
        # cwd=repo_path (not toolchain_root): the traced command belongs to the
        # target repo (e.g. "python -m pytest" resolves tests relative to CWD),
        # while runtime_end_watcher.py's own aletheia_tool_core import resolves
        # from its script path regardless of CWD, so this is safe either way.
        self._run("runtime_trace", "runtime_end_watcher.py", args, 1800, cwd=self.repo_path)
        self.runtime_dir = rdir if rdir.exists() else None
        if not self.runtime_dir:
            return

        oom_out = self.output_dir / "oom.json"
        oom_md = self.output_dir / "oom.md"
        oom_args = ["--runtime-report", str(self.runtime_dir), "--manifest", str(self.manifest_csv),
                    "--out", str(oom_out), "--markdown-out", str(oom_md)]
        if self.bundle_json:
            oom_args += ["--bundle", str(self.bundle_json)]
        self._run("oom_forensics", "oom_forensics_reporter.py", oom_args, 120)
        self.oom_json = oom_out if oom_out.exists() else None

        if self.bundle_json:
            corr_out = self.output_dir / "correlate.json"
            corr_md = self.output_dir / "correlate.md"
            corr_args = ["--runtime-report", str(self.runtime_dir), "--bundle-json", str(self.bundle_json),
                         "--out", str(corr_out), "--markdown-out", str(corr_md)]
            self._run("runtime_slice_correlate", "runtime_slice_correlator.py", corr_args, 120)
            self.correlate_json = corr_out if corr_out.exists() else None

    def gate(self) -> None:
        print("[6/6] Evaluating pipeline gate...")
        out = self.output_dir / "gate.json"
        md = self.output_dir / "gate.md"
        args = ["--out", str(out), "--markdown-out", str(md)]
        if self.doctor_json:
            args += ["--manifest-report", str(self.doctor_json)]
        if self.arch_json:
            args += ["--validator-report", str(self.arch_json)]
        if self.oom_json:
            args += ["--runtime-report", str(self.oom_json)]
        self._run("gate", "pipeline_gatekeeper.py", args, 60)
        self.gate_json = out if out.exists() else None

    def check_graphify(self) -> None:
        """Read-only check for a prior `/graphify` ingestion of this repo.

        graphify is a separate, already-installed skill for community-detected
        structural mapping (god nodes, communities) that complements the
        rule-based architecture_validator findings above. It is easy to miss
        because its own trigger phrase leans on graphify-out/ already
        existing (i.e. it's discoverable for *querying* an already-ingested
        repo, not for prompting the first-time ingestion). This check exists
        so scout-repo never has that same blind spot: pull graphify's
        highlights in when they exist, and say plainly when they don't.
        """
        gdir = self.repo_path / "graphify-out"
        graph_json = gdir / "graph.json"
        if not graph_json.exists():
            self.graphify_info = None
            return
        info: Dict[str, Any] = {"graph_json": str(graph_json)}
        report_md = gdir / "GRAPH_REPORT.md"
        if report_md.exists():
            text = report_md.read_text(encoding="utf-8", errors="replace")
            info["god_nodes"] = self._extract_md_section(text, "God Nodes")
            info["surprising_connections"] = self._extract_md_section(text, "Surprising Connections")
        self.graphify_info = info

    @staticmethod
    def _extract_md_section(text: str, heading: str) -> str:
        lines = text.splitlines()
        out: List[str] = []
        capture = False
        for line in lines:
            stripped = line.strip().lstrip("#").strip()
            if stripped.lower() == heading.lower():
                capture = True
                continue
            if capture and line.startswith("#"):
                break
            if capture:
                out.append(line)
        return "\n".join(out).strip()

    # ---- Report synthesis ---------------------------------------------

    @staticmethod
    def _load_json(path: Optional[pathlib.Path]) -> Optional[dict]:
        if not path or not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None

    def _ext_histogram(self, top_n: int = 12) -> List[tuple]:
        if not self.manifest_csv or not self.manifest_csv.exists():
            return []
        counts: Counter = Counter()
        sizes: Counter = Counter()
        with open(self.manifest_csv, "r", encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                ext = row.get("ext") or "(no ext)"
                counts[ext] += 1
                try:
                    sizes[ext] += int(row.get("size") or 0)
                except ValueError:
                    pass
        ranked = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)[:top_n]
        return [(ext, n, sizes[ext]) for ext, n in ranked]

    def write_report(self) -> pathlib.Path:
        doctor = self._load_json(self.doctor_json) or {}
        arch = self._load_json(self.arch_json) or {}
        gate = self._load_json(self.gate_json) or {}
        oom = self._load_json(self.oom_json) or {}
        runtime_summary_md = ""
        if self.runtime_dir and (self.runtime_dir / "runtime_summary.md").exists():
            runtime_summary_md = (self.runtime_dir / "runtime_summary.md").read_text(encoding="utf-8")

        lines: List[str] = []
        lines.append(f"# Repository Scouting Report: {self.repo_path.name}")
        lines.append("")
        lines.append(f"- **Repo path**: `{self.repo_path}`")
        lines.append(f"- **Scouted at**: {datetime.datetime.now().isoformat()}")
        lines.append(f"- **Manifest rows**: {doctor.get('summary', {}).get('row_count', 'unknown')}")
        lines.append(f"- **Gate verdict**: **{gate.get('status', 'UNKNOWN')}**")
        lines.append("")

        pf = self.preflight_info
        if pf:
            lines.append("## Routing Pre-flight (W1)")
            lines.append("")
            # The rationale is kept ASCII because preflight() also prints it to a
            # cp1252 console; don't prepend another dash to it here.
            lines.append(f"**Recommended tool for this repo: {pf['recommended_tool']}**")
            lines.append("")
            lines.append(pf["rationale"][0].upper() + pf["rationale"][1:])
            lines.append("")
            lines.append(
                f"- Code files: **{pf['code_files']:,}**"
                f"{' _(walk truncated)_' if pf['truncated'] else ''} "
                f"({pf['code_bytes'] / 1_048_576:.1f} MB), "
                f"other files: {pf['other_files']:,}"
            )
            if pf["top_code_exts"]:
                spread = ", ".join(f"`{e}` {c}" for e, c in pf["top_code_exts"])
                lines.append(f"- Language spread: {spread}")
            lines.append(
                f"- Thresholds: read directly < {pf['thresholds']['small_max']} "
                f"code files <= scout-repo < {pf['thresholds']['scout_max']} "
                f"<= lmstudio-scout"
            )
            if pf["recommendation"] != "use-scout-repo":
                lines.append(
                    "- **Note**: this report was produced by scout-repo even though "
                    "the pre-flight pointed elsewhere. The pre-flight advises; it "
                    "never overrides the caller."
                )
            lines.append("")

        lines.append("## Verdict")
        lines.append("")
        lines.append(gate.get("recommended_next_action", "No gate report available."))
        if gate.get("failed_gates"):
            lines.append("")
            lines.append("Blocking gates:")
            for g in gate["failed_gates"]:
                lines.append(f"- `{g.get('gate_id')}` ({g.get('label')}): {g.get('outcome')}")
        if gate.get("warning_gates"):
            lines.append("")
            lines.append("Warning gates:")
            for g in gate["warning_gates"]:
                lines.append(f"- `{g.get('gate_id')}` ({g.get('label')}): {g.get('outcome')}")
        lines.append("")

        lines.append("## Technologies Used")
        lines.append("")
        hist = self._ext_histogram()
        if hist:
            lines.append("| Extension | Files | Bytes |")
            lines.append("|---|---:|---:|")
            for ext, n, size in hist:
                lines.append(f"| `{ext}` | {n} | {size:,} |")
        else:
            lines.append("(manifest unavailable — no histogram)")
        lines.append("")

        lines.append("## Architecture Findings")
        lines.append("")
        lines.append(f"Status: **{arch.get('status', 'unknown')}** "
                      f"({arch.get('findings_count', 0)} finding(s) against "
                      f"`{pathlib.Path(arch.get('bundle', '')).name or 'n/a'}`)")
        for finding in arch.get("findings", [])[:15]:
            lines.append("")
            lines.append(f"- **[{finding.get('severity')}]** `{finding.get('id')}` — {finding.get('message')}")
            if finding.get("recommendation"):
                lines.append(f"  - *Recommendation*: {finding['recommendation']}")
        lines.append("")

        lines.append("## Structural Mapping (graphify)")
        lines.append("")
        if self.graphify_info:
            lines.append(f"Ingested — `{self.graphify_info['graph_json']}`.")
            if self.graphify_info.get("god_nodes"):
                lines.append("")
                lines.append("**God Nodes**")
                lines.append("")
                lines.append(self.graphify_info["god_nodes"])
            if self.graphify_info.get("surprising_connections"):
                lines.append("")
                lines.append("**Surprising Connections**")
                lines.append("")
                lines.append(self.graphify_info["surprising_connections"])
        else:
            lines.append("Not yet ingested. `architecture_validator` above is rule-based only — "
                          "run `/graphify " + str(self.repo_path) + "` separately for community-detected "
                          "structural mapping (subsystem boundaries, hub files) and fold its God Nodes / "
                          "Surprising Connections sections in here by hand. This is a distinct, one-time "
                          "ingestion step, easy to skip because graphify's own trigger is tuned for "
                          "*querying* a repo it has already graphed, not for prompting that first ingestion.")
        lines.append("")

        lines.append("## Runtime Dynamics")
        lines.append("")
        if runtime_summary_md:
            lines.append(runtime_summary_md.strip())
            lines.append("")
            if oom:
                lines.append(f"OOM risk: **{oom.get('overall_memory_risk', 'unknown')}** "
                              f"({len(oom.get('findings', []))} finding(s))")
        else:
            lines.append("Not traced. Re-run with `--trace-cmd <command>` (e.g. the repo's test suite) "
                          "to capture timing, exit code, and memory metrics for a real invocation.")
        lines.append("")

        lines.append("## Weaknesses / Risks")
        lines.append("")
        doctor_findings = doctor.get("findings", {})
        risk_lines = []
        for key in ("missing_files", "suspicious_paths", "bundle_artifacts", "oversize_files"):
            items = doctor_findings.get(key) or []
            if items:
                risk_lines.append(f"- Manifest: {len(items)} {key.replace('_', ' ')}")
        for finding in arch.get("findings", []):
            if finding.get("severity") in ("WARN", "FAIL"):
                risk_lines.append(f"- Architecture [{finding.get('severity')}]: {finding.get('message')}")
        for finding in oom.get("findings", []) if oom else []:
            risk_lines.append(f"- Runtime: {finding}")
        lines.append("\n".join(risk_lines) if risk_lines else "No WARN/BLOCK findings surfaced.")
        lines.append("")

        lines.append("---")
        lines.append("*Generated by scout-repo. Findings above are mechanical (scan/validator/gate output) — "
                      "add any subjective maturity/portfolio narrative on top of this, don't invent it here.*")

        report_path = self.output_dir / "SCOUT_REPORT.md"
        report_path.write_text("\n".join(lines), encoding="utf-8")
        return report_path

    def save_results(self) -> None:
        try:
            results_file = self.output_dir / "scout_results.json"
            results_file.write_text(json.dumps(self.results, indent=2), encoding="utf-8")
        except Exception as e:
            print(f"Warning: could not save results file: {e}")

    def run_pipeline(self) -> bool:
        print(f"Aletheia Repository Scout\n{'=' * 50}")
        print(f"Repository: {self.repo_path}")
        if self.preflight_only:
            print("Mode:       pre-flight only (no scan, no output written)")
        else:
            print(f"Output Dir: {self.output_dir}")
        if self.trace_cmd:
            print(f"Trace cmd:  {' '.join(self.trace_cmd)}")
        print("=" * 50)

        if not self.validate_repo():
            self.results["status"] = "failed"
            return False

        # Before the scan, not after: a routing recommendation that arrives
        # once the pipeline has already run is a post-mortem, not routing.
        self.preflight()
        if self.preflight_only:
            self.results["status"] = "preflight_only"
            self.results["end_time"] = datetime.datetime.now().isoformat()
            return True

        if not self.create_output_dir():
            self.results["status"] = "failed"
            return False
        if not self.scan():
            self.results["status"] = "failed"
            self.results["failed_stage"] = "scan"
            self.save_results()
            return False

        self.doctor()
        self.slice()
        self.architecture()
        self.runtime_trace()
        self.gate()
        self.check_graphify()

        report_path = self.write_report()
        self.results["status"] = "complete"
        self.results["end_time"] = datetime.datetime.now().isoformat()
        self.results["report"] = str(report_path)
        self.save_results()

        print(f"\n{'=' * 50}")
        print("Scouting complete.")
        print(f"Report: {report_path}")
        print("=" * 50)
        return True


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Aletheia Repository Scout for Claude & Agents",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Static scout (scan, validate, compile, architecture, gate)
  %(prog)s --repo /path/to/repo

  # With a runtime trace of the repo's own test command
  %(prog)s --repo /path/to/repo --trace-cmd python -m pytest -x

  # With a project config profile
  %(prog)s --repo /path/to/repo --config cfg.json --profile ci

Note: --trace-cmd MUST be the last option — every token after it is passed
as the command to trace, exactly like runtime_end_watcher.py's own --cmd.
        """,
    )
    parser.add_argument("--repo", required=True, help="Path to repository to scout")
    parser.add_argument("--output-dir", help="Output directory (default: auto-generated in repo root)")
    parser.add_argument("--config", help="Path to semantic project config JSON")
    parser.add_argument("--profile", help="Named profile (scan default: 'safe')")
    parser.add_argument("--trace-cmd", nargs=argparse.REMAINDER,
                         help="Command to trace with runtime_end_watcher. MUST be last.")
    parser.add_argument("--preflight-only", action="store_true",
                        help="Run only the W1 routing pre-flight (file counts + "
                             "graphify check + tool recommendation) and exit. "
                             "Cheap: no scan, no output directory written.")
    parser.add_argument("--verbose", "-v", action="store_true", help="Enable verbose output")

    args = parser.parse_args()

    driver = ScoutRepoDriver(
        repo_path=args.repo,
        output_dir=args.output_dir,
        config_file=args.config,
        profile=args.profile,
        trace_cmd=args.trace_cmd,
        verbose=args.verbose,
        preflight_only=args.preflight_only,
    )

    success = driver.run_pipeline()
    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
