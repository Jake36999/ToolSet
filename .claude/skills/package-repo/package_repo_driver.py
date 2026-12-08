#!/usr/bin/env python3
"""package_repo_driver.py

Aletheia Repository Packaging Driver for Claude & Agents.

Orchestrates the complete repository packaging pipeline for consumption by
local and cloud-based LLM services (Claude, OpenAI, LM Studio, etc).

Workflow:
  1. Scan & validate target repository
  2. Extract semantic structure (functions, classes, dependencies)
  3. Generate workspace bundle (JSON/XML/text)
  4. Create manifest for selective file inclusion
  5. Output in formats optimized for different LLM backends

Usage:
  python package_repo_driver.py --repo /path/to/repo [--format json|xml|text]
  python package_repo_driver.py --repo /path/to/repo --semantic
  python package_repo_driver.py --repo /path/to/repo --output-dir /tmp/packages

Exit codes:
  0  — Packaging completed successfully
  1  — Input validation or packaging failure
  2  — File system or permission error
"""

import argparse
import datetime
import json
import os
import pathlib
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

# This driver prints U+2713 and U+2022 in its progress/summary output. On a
# Windows console defaulting to cp1252 those raise UnicodeEncodeError *after*
# the packaging has already succeeded, so the process exits 1 and every caller
# checking the exit code reads a successful run as a failure. Force UTF-8 on
# our own streams; the driver already sets PYTHONIOENCODING=utf-8 on the
# subprocesses it launches, and this is the parent-process equivalent.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    except (AttributeError, OSError, ValueError):
        pass  # exotic/replaced stream - fall through, output may still mangle

# Default configuration
DEFAULT_OUTPUT_FORMATS = ["json", "text"]
DEFAULT_WORKERS = 4

class PackageRepoDriver:
    """Orchestrates repository packaging pipeline."""

    def __init__(
        self,
        repo_path: str,
        output_dir: Optional[str] = None,
        formats: List[str] = None,
        use_semantic: bool = False,
        verbose: bool = False,
        config_file: Optional[str] = None,
        manifest_file: Optional[str] = None,
    ):
        self.repo_path = pathlib.Path(repo_path).resolve()
        self.output_dir = (
            pathlib.Path(output_dir).resolve()
            if output_dir
            else self.repo_path / f"aletheia_package_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"
        )
        self.formats = formats or DEFAULT_OUTPUT_FORMATS
        self.use_semantic = use_semantic
        self.verbose = verbose
        self.config_file = pathlib.Path(config_file).resolve() if config_file else None
        self.manifest_file = pathlib.Path(manifest_file).resolve() if manifest_file else None
        self.toolchain_root = pathlib.Path(__file__).parent.parent.parent.parent / "aletheia_toolchain"

        # Track results
        self.results: Dict[str, Any] = {
            "repo": str(self.repo_path),
            "output_dir": str(self.output_dir),
            "start_time": datetime.datetime.now().isoformat(),
            "stages": {},
            "status": "pending",
        }

    def validate_repo(self) -> bool:
        """Validate that the repository exists and is accessible."""
        if not self.repo_path.exists():
            print(f"Error: Repository path does not exist: {self.repo_path}")
            return False
        if not self.repo_path.is_dir():
            print(f"Error: Path is not a directory: {self.repo_path}")
            return False
        return True

    def create_output_dir(self) -> bool:
        """Create output directory."""
        try:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            if self.verbose:
                print(f"Output directory: {self.output_dir}")
            return True
        except Exception as e:
            print(f"Error creating output directory: {e}")
            return False

    def run_workspace_packager(self) -> bool:
        """Run workspace packager for each format."""
        if self.verbose:
            print("\n[Stage 1] Running Workspace Packager...")

        for fmt in self.formats:
            try:
                output_file = self.output_dir / f"workspace_bundle.{fmt}"
                cmd = [
                    sys.executable,
                    str(self.toolchain_root / "workspace_packager_v2.4.py"),
                    str(self.repo_path),
                    "--format", fmt,
                    "-o", str(output_file),
                ]

                if self.config_file and self.config_file.exists():
                    cmd.extend(["--config", str(self.config_file)])

                if self.manifest_file and self.manifest_file.exists():
                    cmd.extend(["--manifest", str(self.manifest_file)])

                if self.verbose:
                    print(f"  Running: {' '.join(cmd)}")

                env = os.environ.copy()
                env["PYTHONIOENCODING"] = "utf-8"
                result = subprocess.run(cmd, capture_output=True, timeout=300, env=env)

                if result.returncode != 0:
                    try:
                        stderr_str = result.stderr.decode("utf-8")
                    except (UnicodeDecodeError, AttributeError):
                        stderr_str = "(error message could not be decoded)"
                    print(f"Error running workspace packager ({fmt}): {stderr_str}")
                    return False

                if self.verbose:
                    print(f"  ✓ Generated: {output_file}")

                self.results["stages"]["workspace_packager"] = {
                    "status": "success",
                    "outputs": {fmt: str(output_file)},
                }

            except subprocess.TimeoutExpired:
                print(f"Timeout while packaging repository (format: {fmt})")
                return False
            except Exception as e:
                print(f"Error running workspace packager: {e}")
                return False

        return True

    def run_semantic_slicer(self) -> bool:
        """Run semantic slicer for intelligent code extraction."""
        if not self.use_semantic:
            return True

        if self.verbose:
            print("\n[Stage 2] Running Semantic Slicer...")

        try:
            output_file = self.output_dir / "semantic_slices.json"
            cmd = [
                sys.executable,
                str(self.toolchain_root / "semantic_slicer_v7.0.py"),
            ]

            if self.manifest_file and self.manifest_file.exists():
                cmd.extend([
                    "--manifest", str(self.manifest_file),
                    "--base-dir", str(self.repo_path),
                ])
            else:
                cmd.append(str(self.repo_path))

            cmd.extend([
                "--format", "json",
                "-o", str(output_file),
                "--deterministic",
                "--workers", str(DEFAULT_WORKERS),
            ])

            if self.config_file and self.config_file.exists():
                cmd.extend(["--config", str(self.config_file)])

            if self.verbose:
                cmd.append("--verbose")
                print(f"  Running: {' '.join(cmd)}")

            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            result = subprocess.run(cmd, capture_output=True, timeout=600, env=env)

            if result.returncode != 0:
                stderr_str = result.stderr.decode("utf-8", errors="replace")
                print(f"Warning: Semantic slicer failed: {stderr_str}")
                self.results["stages"]["semantic_slicer"] = {
                    "status": "failed",
                    "returncode": result.returncode,
                    "error": stderr_str[-1000:],
                }
                # Don't fail on semantic slicer errors; workspace bundle is primary
                return True

            if self.verbose:
                print(f"  ✓ Generated: {output_file}")

            self.results["stages"]["semantic_slicer"] = {
                "status": "success",
                "output": str(output_file),
            }

        except subprocess.TimeoutExpired:
            print("Warning: Semantic slicer timeout (continuing with workspace bundle)")
            self.results["stages"]["semantic_slicer"] = {"status": "timeout"}
            return True
        except Exception as e:
            print(f"Warning: Error running semantic slicer: {e}")
            self.results["stages"]["semantic_slicer"] = {"status": "error", "error": str(e)}
            return True

        return True

    def create_manifest_doctor_report(self) -> bool:
        """Validate and report on manifest using manifest_doctor."""
        if self.verbose:
            print("\n[Stage 3] Validating Manifest...")

        try:
            # Only run if manifest was provided
            if not self.manifest_file or not self.manifest_file.exists():
                if self.verbose:
                    print("  (No manifest provided, skipping validation)")
                return True

            report_file = self.output_dir / "manifest_report.json"
            cmd = [
                sys.executable,
                str(self.toolchain_root / "manifest_doctor.py"),
                "--manifest", str(self.manifest_file),
                "--out", str(report_file),
            ]

            if self.verbose:
                print(f"  Running: {' '.join(cmd)}")

            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            result = subprocess.run(cmd, capture_output=True, timeout=60, env=env)

            if not report_file.exists():
                stderr_str = result.stderr.decode("utf-8", errors="replace")
                print(f"Warning: Manifest validation failed: {stderr_str}")
                self.results["stages"]["manifest_validation"] = {
                    "status": "failed",
                    "returncode": result.returncode,
                    "error": stderr_str[-1000:],
                }
                # Non-fatal
                return True

            if self.verbose:
                print(f"  ✓ Generated: {report_file}")

            self.results["stages"]["manifest_validation"] = {
                "status": "success" if result.returncode == 0 else "blocked",
                "returncode": result.returncode,
                "output": str(report_file),
            }

        except Exception as e:
            print(f"Warning: Error validating manifest: {e}")
            return True

        return True

    def create_metadata_summary(self) -> bool:
        """Create metadata summary for the package."""
        if self.verbose:
            print("\n[Stage 4] Creating Metadata Summary...")

        try:
            summary = {
                "package": {
                    "repo": str(self.repo_path),
                    "repo_name": self.repo_path.name,
                    "created_at": datetime.datetime.now().isoformat(),
                    "packager_version": "2.0",
                },
                "formats": self.formats,
                "semantic_slicing_enabled": self.use_semantic,
                "config": {
                    "manifest_file": str(self.manifest_file) if self.manifest_file else None,
                    "config_file": str(self.config_file) if self.config_file else None,
                },
                "outputs": {
                    "workspace_bundle": f"workspace_bundle.{self.formats[0]}",
                },
            }

            if self.use_semantic:
                summary["outputs"]["semantic_slices"] = "semantic_slices.json"

            metadata_file = self.output_dir / "PACKAGE_METADATA.json"
            metadata_file.write_text(json.dumps(summary, indent=2))

            if self.verbose:
                print(f"  ✓ Generated: {metadata_file}")

            self.results["stages"]["metadata"] = {
                "status": "success",
                "output": str(metadata_file),
            }

        except Exception as e:
            print(f"Warning: Error creating metadata: {e}")
            return True

        return True

    def run_pipeline(self) -> bool:
        """Execute the complete packaging pipeline."""
        print(f"Aletheia Repository Packager\n{'='*50}")
        print(f"Repository: {self.repo_path}")
        print(f"Output Dir: {self.output_dir}")
        print(f"Formats:    {', '.join(self.formats)}")
        if self.use_semantic:
            print("Semantic:   Enabled")
        print('='*50)

        # Validation
        if not self.validate_repo():
            self.results["status"] = "failed"
            return False

        if not self.create_output_dir():
            self.results["status"] = "failed"
            return False

        # Execute pipeline stages
        stages = [
            ("workspace_packager", self.run_workspace_packager),
            ("semantic_slicer", self.run_semantic_slicer),
            ("manifest_validation", self.create_manifest_doctor_report),
            ("metadata", self.create_metadata_summary),
        ]

        for stage_name, stage_fn in stages:
            if not stage_fn():
                self.results["status"] = "failed"
                self.results["failed_stage"] = stage_name
                return False

        self.results["status"] = "success"
        self.results["end_time"] = datetime.datetime.now().isoformat()

        print(f"\n{'='*50}")
        print("✓ Packaging completed successfully!")
        print(f"Package location: {self.output_dir}")
        print(f"{'='*50}\n")

        # Print summary
        self._print_summary()

        return True

    def _print_summary(self):
        """Print packaging summary."""
        print("Generated artifacts:")
        for fmt in self.formats:
            bundle_file = self.output_dir / f"workspace_bundle.{fmt}"
            if bundle_file.exists():
                size_mb = bundle_file.stat().st_size / (1024 * 1024)
                print(f"  • workspace_bundle.{fmt} ({size_mb:.2f} MB)")

        if self.use_semantic:
            slices_file = self.output_dir / "semantic_slices.json"
            if slices_file.exists():
                size_mb = slices_file.stat().st_size / (1024 * 1024)
                print(f"  • semantic_slices.json ({size_mb:.2f} MB)")

        metadata_file = self.output_dir / "PACKAGE_METADATA.json"
        if metadata_file.exists():
            print(f"  • PACKAGE_METADATA.json")

    def save_results(self):
        """Save results to a JSON file."""
        try:
            results_file = self.output_dir / "packaging_results.json"
            results_file.write_text(json.dumps(self.results, indent=2))
            return True
        except Exception as e:
            print(f"Warning: Could not save results file: {e}")
            return False


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Aletheia Repository Packager for Claude & Agents",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Package repository in JSON format
  %(prog)s --repo /path/to/repo --format json

  # Package with semantic slicing for intelligent extraction
  %(prog)s --repo /path/to/repo --semantic --format json

  # Package with manifest to select specific files
  %(prog)s --repo /path/to/repo --manifest files.csv --output-dir /tmp/pkg

  # Package multiple formats for different LLM backends
  %(prog)s --repo /path/to/repo --format json xml text
        """,
    )

    parser.add_argument(
        "--repo",
        required=True,
        help="Path to repository to package",
    )
    parser.add_argument(
        "--output-dir",
        help="Output directory (default: auto-generated in repo root)",
    )
    parser.add_argument(
        "--format",
        nargs="+",
        choices=["json", "xml", "text"],
        default=DEFAULT_OUTPUT_FORMATS,
        help="Output format(s)",
    )
    parser.add_argument(
        "--semantic",
        action="store_true",
        help="Enable semantic slicing for intelligent code extraction",
    )
    parser.add_argument(
        "--config",
        help="Path to semantic project config JSON",
    )
    parser.add_argument(
        "--manifest",
        help="Path to manifest CSV (select specific files)",
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Enable verbose output",
    )

    args = parser.parse_args()

    # Create and run driver
    driver = PackageRepoDriver(
        repo_path=args.repo,
        output_dir=args.output_dir,
        formats=args.format,
        use_semantic=args.semantic,
        verbose=args.verbose,
        config_file=args.config,
        manifest_file=args.manifest,
    )

    success = driver.run_pipeline()
    driver.save_results()

    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
