# Setting up the Package-Repo MCP Server

This guide explains how to register the repository packager as an MCP (Model Context Protocol) server so it's discoverable and usable by Claude across sessions.

## What is MCP?

Model Context Protocol (MCP) is a standard for connecting Claude and other AI models to external tools and data sources. Once registered, Claude can:
- Discover your tools automatically
- Call them in multi-step workflows
- Remember context across sessions
- Share access with other agents

## Prerequisites

Ensure you have MCP dependencies installed:

```bash
pip install mcp fastmcp
```

## Option 1: Register in Claude Code Settings (Recommended)

This makes the tool available whenever you work in this project.

### Step 1: Open Claude Code settings

In Claude Code desktop/CLI, run:
```bash
/config
```

Or edit directly:
- **macOS/Linux:** `~/.claude/settings.json`
- **Windows:** `%APPDATA%\.claude\settings.json`

### Step 2: Add the MCP server configuration

Add this to your `settings.json`:

```json
{
  "mcpServers": {
    "aletheia-package-repo": {
      "command": "python",
      "args": ["/absolute/path/to/D:\\Aletheia_project\\DEV_TOOLS\\ToolSet\\package_repo_mcp.py"],
      "disabled": false,
      "autoStart": true
    }
  }
}
```

**Important:** Use the absolute path to the `package_repo_mcp.py` file.

### Step 3: Restart Claude Code

Restart Claude Code (CLI or desktop app). The MCP server will auto-start and tools will be discoverable.

Verify it loaded:
```bash
claude
> I want to package my repository
# Claude should recognize and offer to use the package-repo tool
```

## Option 2: Project-level configuration

For team-wide setup, add to `.claude/settings.json` in the ToolSet directory:

```json
{
  "mcpServers": {
    "aletheia-package-repo": {
      "command": "python",
      "args": ["./package_repo_mcp.py"],
      "disabled": false,
      "autoStart": true
    }
  }
}
```

The relative path `./package_repo_mcp.py` works when Claude runs from the ToolSet directory.

## Option 3: Cloud Claude (claude.ai/code)

For cloud-based Claude Code:

1. Push the MCP server to your repository (already done)
2. In claude.ai/code, connect to your repo
3. Create `.claude/settings.json` with the configuration above
4. Claude Cloud will read and load the MCP server

## Testing the MCP Server

### Quick test
```bash
cd /path/to/ToolSet
python package_repo_mcp.py --test
```

Expected output: Shows a successful package_repository call on `local_tool_assist_mcp`.

### Interactive test
```bash
python package_repo_mcp.py --help
```

### Full integration test

Once registered in Claude Code:

```bash
claude
> Package the local_tool_assist_mcp repository for Claude
# Claude will use the MCP tool to call package_repository
```

## What tools are exposed?

The MCP server exposes these tools to Claude:

### `package_repository`
Main tool for packaging repositories.

**Parameters:**
- `repo_path` (string, required): Path to repository
- `output_format` (string, default: "json"): "json", "xml", or "text"
- `enable_semantic` (boolean, default: false): Enable semantic code extraction
- `manifest_file` (string, optional): Path to CSV manifest for file selection
- `config_file` (string, optional): Path to semantic config JSON
- `output_dir` (string, optional): Output directory (auto-generated if not set)

**Returns:**
- `status`: "success" or "error"
- `message`: Human-readable message
- `results`: Packaging results with file listing and metadata

### `get_package_info`
Retrieve information about a generated package.

**Parameters:**
- `output_dir` (string, required): Path to package output directory

**Returns:**
- `metadata`: Package metadata
- `files`: List of generated files with sizes

### `list_output_packages`
Find and list all generated packages.

**Parameters:**
- `base_dir` (string, optional): Base directory to search

**Returns:**
- `packages`: Dict of found packages and their metadata

## Troubleshooting

### "MCP server not found" or "tool unavailable"

1. Check that `package_repo_mcp.py` exists at the configured path
2. Verify the path in settings.json is absolute (not relative) for user-level settings
3. Restart Claude Code after editing settings
4. Check logs: `claude` CLI shows MCP startup logs

### "FastMCP not installed"

Install it:
```bash
pip install mcp fastmcp
```

### "tool doesn't work as expected"

1. Run the test: `python package_repo_mcp.py --test`
2. Check the driver works: `python .claude/skills/package-repo/package_repo_driver.py --repo . --format json`
3. Review logs in Claude Code output panel

### MCP server crashes on startup

Check Python compatibility:
```bash
python --version  # Should be 3.10+
pip list | grep mcp  # Should show mcp and fastmcp installed
```

## For developers: extending the MCP server

The `package_repo_mcp.py` file uses FastMCP's `@mcp.tool()` decorator to expose functions as MCP tools.

To add a new tool:

```python
@mcp.tool()
def my_new_tool(param1: str, param2: bool = False) -> dict:
    """Tool description shown to Claude."""
    # Implementation
    return {"status": "success", "data": ...}
```

Restart Claude Code and the tool is auto-discovered.

## Security considerations

- The MCP server runs with the same permissions as your Python environment
- Repository contents are read and packaged locally (no external uploads unless configured)
- Sensitive patterns (API keys, passwords) are auto-redacted by the packager
- Review generated bundles before sharing; they contain full source code

## Next steps

1. Install MCP: `pip install mcp fastmcp`
2. Register in settings.json (Option 1 above)
3. Restart Claude Code
4. Test with: "I want to package my repository"

Questions? Check the skill documentation: [`.claude/skills/package-repo/SKILL.md`](./.claude/skills/package-repo/SKILL.md)
