#!/usr/bin/env python3
"""MCP server for Aletheia Repository Packager.

Exposes package_repo_driver as an MCP tool for Claude and other agents.
Enables discovery and use across sessions via Model Context Protocol.

Run standalone:
    python package_repo_mcp.py

Or register in Claude Code settings for automatic loading.
"""

import json
import subprocess
import sys
from pathlib import Path
from typing import Optional

def _load_mcp_server_class():
    for modpath, clsname in (
        ("mcp.server.fastmcp", "FastMCP"),
        ("mcp.server.mcpserver", "MCPServer"),
        ("fastmcp", "FastMCP"),
    ):
        try:
            mod = __import__(modpath, fromlist=[clsname])
            return getattr(mod, clsname)
        except ImportError:
            continue
    return None


FastMCP = _load_mcp_server_class()
if FastMCP is None:
    print("Error: FastMCP/MCPServer not installed. Install with: pip install mcp", file=sys.stderr)
    sys.exit(1)

# Initialize MCP server
mcp = FastMCP("Aletheia Repository Packager")

# Get the skill driver path
TOOLSET_ROOT = Path(__file__).parent
DRIVER_PATH = TOOLSET_ROOT / ".claude" / "skills" / "package-repo" / "package_repo_driver.py"


@mcp.tool()
def package_repository(
    repo_path: str,
    output_format: str = "json",
    enable_semantic: bool = False,
    manifest_file: Optional[str] = None,
    config_file: Optional[str] = None,
    output_dir: Optional[str] = None,
) -> dict:
    """Package a repository for consumption by LLM services.

    This tool orchestrates the Aletheia packaging pipeline to bundle a repository
    into optimized formats for Claude, OpenAI, LM Studio, and other LLM services.

    Args:
        repo_path: Absolute path to the repository to package.
        output_format: Output format: "json", "xml", or "text" (default: "json").
        enable_semantic: Enable semantic code slicing for intelligent extraction (default: False).
        manifest_file: Path to CSV manifest file for selective file inclusion.
        config_file: Path to semantic project config JSON for filter rules.
        output_dir: Output directory (default: auto-generated in repo root).

    Returns:
        dict with keys:
            - status: "success" or "error"
            - package_location: Path to generated package
            - files: List of generated files
            - size_mb: Total size in MB
            - metadata: Package metadata dict
    """
    if not DRIVER_PATH.exists():
        return {
            "status": "error",
            "message": f"Driver not found at {DRIVER_PATH}",
        }

    # Build command
    cmd = [
        sys.executable,
        str(DRIVER_PATH),
        "--repo", repo_path,
        "--format", output_format,
    ]

    if enable_semantic:
        cmd.append("--semantic")

    if manifest_file:
        cmd.extend(["--manifest", manifest_file])

    if config_file:
        cmd.extend(["--config", config_file])

    if output_dir:
        cmd.extend(["--output-dir", output_dir])

    # Execute driver
    try:
        env = dict(__import__("os").environ)
        env["PYTHONIOENCODING"] = "utf-8"

        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=600,
            env=env,
        )

        if result.returncode != 0:
            return {
                "status": "error",
                "message": f"Packaging failed: {result.stderr}",
                "exit_code": result.returncode,
            }

        # Parse results JSON if it exists
        # The driver creates packaging_results.json in the output directory
        output_path = Path(output_dir) if output_dir else None
        if not output_path and "Output Dir:" in result.stdout:
            # Extract output dir from stdout
            for line in result.stdout.split("\n"):
                if "Output Dir:" in line:
                    output_path = Path(line.split("Output Dir:")[1].strip())
                    break

        results_file = None
        if output_path:
            results_file = output_path / "packaging_results.json"

        response = {
            "status": "success",
            "message": "Repository packaged successfully",
            "stdout": result.stdout[-500:] if result.stdout else "",  # Last 500 chars
        }

        if results_file and results_file.exists():
            try:
                with open(results_file) as f:
                    response["results"] = json.load(f)
            except Exception as e:
                response["results_parse_error"] = str(e)

        return response

    except subprocess.TimeoutExpired:
        return {
            "status": "error",
            "message": "Packaging timeout (exceeded 10 minutes). Repository may be too large.",
        }
    except Exception as e:
        return {
            "status": "error",
            "message": f"Error running packager: {str(e)}",
        }


@mcp.tool()
def get_package_info(output_dir: str) -> dict:
    """Get information about a generated package.

    Args:
        output_dir: Path to the package output directory.

    Returns:
        dict with package metadata and file listing.
    """
    output_path = Path(output_dir)

    if not output_path.exists():
        return {
            "status": "error",
            "message": f"Package directory not found: {output_dir}",
        }

    # Read metadata
    metadata_file = output_path / "PACKAGE_METADATA.json"
    files = {}

    if metadata_file.exists():
        try:
            with open(metadata_file) as f:
                metadata = json.load(f)
        except Exception as e:
            metadata = {"error": str(e)}
    else:
        metadata = {}

    # List generated files
    try:
        for file_path in output_path.glob("*"):
            if file_path.is_file():
                files[file_path.name] = {
                    "size_bytes": file_path.stat().st_size,
                    "size_mb": round(file_path.stat().st_size / (1024 * 1024), 2),
                }
    except Exception as e:
        files["_error"] = str(e)

    return {
        "status": "success",
        "package_dir": str(output_path),
        "metadata": metadata,
        "files": files,
    }


@mcp.tool()
def list_output_packages(base_dir: str = None) -> dict:
    """List all generated packages in the default or specified directory.

    Args:
        base_dir: Base directory to search (default: TOOLSET_ROOT).

    Returns:
        dict with list of package directories and their info.
    """
    if base_dir:
        search_root = Path(base_dir)
    else:
        search_root = TOOLSET_ROOT

    packages = {}

    try:
        # Find all aletheia_package_* directories
        for pkg_dir in search_root.rglob("aletheia_package_*"):
            if pkg_dir.is_dir():
                metadata_file = pkg_dir / "PACKAGE_METADATA.json"
                if metadata_file.exists():
                    try:
                        with open(metadata_file) as f:
                            metadata = json.load(f)
                        packages[str(pkg_dir)] = metadata
                    except Exception:
                        pass

    except Exception as e:
        return {
            "status": "error",
            "message": f"Error listing packages: {str(e)}",
        }

    return {
        "status": "success",
        "search_root": str(search_root),
        "packages_found": len(packages),
        "packages": packages,
    }


def run_stdio():
    """Run the MCP server in stdio mode (for Claude integration)."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    import sys

    if "--help" in sys.argv or "-h" in sys.argv:
        print("""
Aletheia Repository Packager MCP Server

Usage:
    python package_repo_mcp.py          # Run stdio server (for Claude)
    python package_repo_mcp.py --test   # Test the tools
    python package_repo_mcp.py --help   # Show this help

The server exposes these tools:
    - package_repository    Package a repo for LLM services
    - get_package_info      Get info about a generated package
    - list_output_packages  List all generated packages

For Claude integration, register in .claude/settings.json:
    {
      "mcpServers": {
        "package-repo": {
          "command": "python",
          "args": ["/path/to/package_repo_mcp.py"]
        }
      }
    }
        """)
        sys.exit(0)

    if "--test" in sys.argv:
        # Quick test of the tools
        print("Testing package_repository tool...")
        result = package_repository(
            repo_path=str(TOOLSET_ROOT / "local_tool_assist_mcp"),
            output_format="json",
        )
        print(f"Result: {json.dumps(result, indent=2)}")
        sys.exit(0)

    # Default: run stdio server
    run_stdio()
