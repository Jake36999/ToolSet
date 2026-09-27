# Workspace Orientation — why the tools were invisible, and the fix

Written 2026-09-25, after establishing that none of this toolchain had ever been
reachable from a working session.

---

## The diagnosis

Sessions are started **in the project being worked on** — `F:\Mark-XLVIII-main`,
`D:\Resource-Library`, `F:\quantule_mapper` — not in the repository that holds
the tooling. That is the natural thing to do and it is not the mistake.

The mistake was scoping. A `.mcp.json` in `ToolSet/` is only read by sessions
started in `ToolSet/`, which are precisely the sessions that least need a
cross-repository index. Every other session saw nothing.

Checked against `~/.claude.json` on 2026-09-25:

```
user-scope mcpServers:              headroom          (that is all)
projects declaring mcpServers:      none
projects with approved .mcp.json:   none
```

The Resource-Library's `.mcp.json`, added 2026-09-11, had **never been
approved** — `enabledMcpjsonServers` was empty for every project — so it had
never loaded either. Two well-built agent surfaces, neither reachable, for the
same reason.

**A cross-repository tool belongs at user scope.** It indexes eight
repositories; it should be reachable from all eight. Project scope is right for
a tool that only makes sense inside one checkout, which this is not.

---

## What to add

This has to be done by a person: editing `~/.claude.json` is configuration that
governs the assistant's own tooling, and the assistant is not permitted to
modify it. Back it up first.

Add to the top-level `mcpServers` object in `~/.claude.json`:

```json
{
  "mcpServers": {
    "code-intelligence": {
      "command": "python",
      "args": ["-m", "code_intelligence.mcp_server"],
      "cwd": "D:\\Aletheia_project\\DEV_TOOLS\\ToolSet\\aletheia_toolchain",
      "description": "Index of eight repositories: files, symbols, call edges, and which code was observed running under test. Call `orient` first - it says which repo this session is standing in and whether the index still matches the tree."
    },
    "resource-library": {
      "command": "python",
      "args": ["librarian_mcp.py", "--tier", "consult"],
      "cwd": "D:\\Resource-Library",
      "description": "A catalogue of open-source software someone has read, with the evidence attached. Ask it what to borrow before building."
    }
  }
}
```

Both use absolute `cwd`, because the working directory of a session is
whichever project it was started in.

A `ToolSet/.mcp.json` was written first and then **removed**. It declared a
server under the same name as the user-scope entry above, and two definitions of
one server name is ambiguity rather than redundancy — the kind that resolves
differently depending on load order and is then very hard to reason about. User
scope covers sessions started in `ToolSet/` as well as everywhere else, so the
project file bought nothing and cost clarity.

---

## Orientation: `orient`

Registration makes the tools *reachable*. It does not make a session *aware of
where it is*. A session in `F:\Mark-XLVIII-main` still has to work out which
repository that is in the store's terms, whether the index is current for it,
and what is worth asking.

`orient` answers all three in one call, which is why the server instructions ask
for it first:

```
session started in F:\Mark-XLVIII-main
   repo=mark_xlviii   199 files / 4051 symbols   built 2026-09-25T01:33
   runtime: 3648 of 4019 symbols observed running under test
   current: False — test_project_learning.py is newer than the manifest

session started in F:\network_management
   repo=network_management   1223 files / 3970 symbols
   runtime: not traceable from this machine — stack spans two machines over
            LAN with DMZ databridges
```

Three properties it holds to:

- **Staleness is stated, not implied.** An index behind its tree says so and
  names the file that proves it, because a confident answer from a stale index
  is the failure that actually happens.
- **A non-traceable repository explains the absence of runtime data.** Otherwise
  "no observations" reads as "nothing runs", which is a finding rather than the
  absence of a measurement.
- **An unknown directory still says what is indexed**, because a cross-repo
  search is useful from anywhere — silence would read as "nothing here can help".

It found its own first defect immediately: `D:\Resource-Library` was not an
indexed repository at all, despite being worked in constantly. It is now the
eighth.

---

## The duplication this exposed

Adding the eighth repository broke a registry that had been quietly duplicated:
`gen_bundles` kept its own `REPOS` dict alongside `repos.json`. Flagged on
2026-09-10 as *"they agree today; nothing keeps them in step"*, and the moment a
repository was added to one and not the other, it produced no bundle and the
pipeline exited 0.

`gen_bundles` now reads `config.load_repos()`. One source, one failure mode.

---

## What this does not fix

Registration and orientation make the tools reachable and self-describing. They
do not make a model *choose* to use them over reading files, and nothing here
measures whether it does.

The honest position: the store answers "which module should I open" at **88–92%
recall@10 and about 50% recall@1** over 25 non-circular queries. That is useful
and it is not authoritative — a result usually needs a glance at a few
candidates. Whether that beats grepping depends on the question, and the only
way to know is to watch what actually gets used over the next few sessions.
