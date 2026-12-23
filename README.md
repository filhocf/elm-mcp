<p align="center">
  <img src="docs/assets/elm-mcp-light.svg" alt="elm-mcp" width="360">
</p>

<p align="center"><strong>Bring IBM Engineering Lifecycle Management to your AI agent.</strong><br>
An MCP server that reads and writes requirements, work items and test cases in IBM ELM
over the open OSLC REST protocol — so an agent can work the ALM as a first-class tool.</p>

<p align="center">
  <a href="https://pypi.org/project/elm-mcp/"><img src="https://img.shields.io/pypi/v/elm-mcp" alt="PyPI"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B-blue" alt="Python 3.10+">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT"></a>
  <a href="https://github.com/filhocf/elm-mcp/actions/workflows/ci.yml"><img src="https://github.com/filhocf/elm-mcp/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
</p>

---

**elm-mcp** exposes IBM ELM's three OSLC domains — **DOORS Next (RM)**, **EWM/RTC (CCM)** and
**ETM (QM)** — as MCP tools. An AI assistant (Kiro, Claude, OpenCode, Hermes, …) can then list
projects, query and create requirements, work items and test cases, and move them through their
workflow, without a human clicking through the Jazz web UI.

It is an **independent implementation** over the open [OSLC](https://open-services.net/) REST
protocol — **not a fork** of IBM software, and it does **not** bundle any IBM client library.
The package is **vendor-neutral**: no organization-specific host, project or namespace is baked in;
those come from your own configuration at runtime.

## Why

ALM tools like IBM ELM hold the official record — requirements, backlog, tests, traceability — but
they live behind a web UI and OSLC APIs that an agent cannot use out of the box. elm-mcp is the
bridge: it lets an agentic workflow read context from the ALM and write artifacts back to it, over
the Model Context Protocol, so the agent and the traditional process share one source of truth.

## Install

Requires Python 3.10 or newer. **uv is optional**: every option below except `uvx` works without it, on Windows, Linux and macOS (CI installs and starts the server through each of them on Windows and Linux).

| Option | Install | Command to register in your MCP client |
|---|---|---|
| `uvx` (no install step) | [install uv](https://docs.astral.sh/uv/) | `"command": "uvx", "args": ["elm-mcp"]` |
| `pipx` (isolated, on your PATH) | `pipx install elm-mcp` | `"command": "elm-mcp"` |
| `pip` in a virtualenv | `python -m venv ~/.venvs/elm-mcp` then `~/.venvs/elm-mcp/bin/pip install elm-mcp` (Windows: `%USERPROFILE%\.venvs\elm-mcp\Scripts\pip`) | absolute path of the `elm-mcp` executable in that venv (`Scripts\elm-mcp.exe` on Windows) |
| From a clone (to contribute) | `pip install -e .` | the `elm-mcp` executable of the environment you installed into |

Check that it runs: `elm-mcp --help` prints the usage. With no argument (or `serve`) it starts the MCP server on stdio.

### Quick start (3 steps)

```bash
uvx elm-mcp login                          # 1. store your ELM credentials
uvx elm-mcp configure --client kiro        # 2. register the server (kiro | opencode | hermes)
uvx elm-mcp skills install --agent kiro    # 3. install the bundled skills (kiro | opencode | hermes)
```

Windows PowerShell (native, no WSL; `uv` from <https://docs.astral.sh/uv/>):

```powershell
uvx elm-mcp login
uvx elm-mcp configure --client kiro
uvx elm-mcp skills install --agent kiro
```

`configure` writes the server block (`uvx elm-mcp`, never a password) to `~/.kiro/settings/mcp.json`,
`~/.config/opencode/opencode.json` or `~/.hermes/config.yaml` (`$HERMES_HOME` is honoured; `%USERPROFILE%` is the home on
Windows). It keeps the rest of the file, saves a `.bak-<timestamp>` copy first, and `--dry-run` only prints the diff. An
existing, different `elm` entry is kept unless you pass `--force`. A `opencode.jsonc` with comments, or a Hermes
`mcp_servers` written inline, is not edited: the command prints the block to paste. Use `--file PATH` for another file.

`skills install` copies the skills to `~/.kiro/skills/`, `~/.config/opencode/skills/` or `~/.hermes/skills/`
(`--dest DIR` for another folder). A skill that differs from the installed one is skipped unless `--force`;
`elm-mcp skills list` shows what the package carries.

## Configure

One-time credential setup (interactive):

```bash
elm-mcp login
```

Or via environment variables:

```bash
export ELM_URL=https://elm.company.com
export ELM_USER=your_username
export ELM_PASSWORD=secret
```

`ELM_URL` must be exactly the public URL the server announces (same scheme, host and port that appear in the
URLs of its responses). The client only follows URLs, and redirects, on that origin; a server that announces
another host name (internal name, http vs https, different port) makes calls fail with "outside the configured
ELM server". Redirects are checked before being followed, so a 302 to another host is refused.

TLS certificates are verified. For a server with an internal CA, set `ELM_CA_BUNDLE` to the CA file (or `system` for the OS
trust store); `ELM_VERIFY_TLS=false` turns verification off (not recommended; logs a warning). `ELM_PASSWORD` is used as is
(`b64:<base64>` to pass it encoded; `b64:b64:x` is the literal text `b64:x`). **Breaking:** a base64 `ELM_PASSWORD` without the
`b64:` prefix is no longer decoded, and a plaintext `password` in `~/.elm_creds.json` is an error: run `elm-mcp login` again.

Optional settings: `ELM_READ_ONLY` (`1`/`true`/`yes`: the server registers only the read tools; see `docs/USAGE.md`), `ELM_ENABLE_ADMIN` (`1`/`true`/`yes`: adds 11 administration tools: 7 for teams, members, roles and categories, which change the whole team's configuration, and 4 that create and change iterations and releases, shared by the whole project area; off by default), `ELM_UPLOAD_DIR` (root `upload_attachment` and `upload_requirement_attachment` may read files from; unset means the tool is disabled; `/` allows everything; hardlinks and empty files are accepted; relative paths use the current directory; the POST timeout is the client's, 60 s) and `ELM_MAX_UPLOAD_MB` (its size cap, default 10), `ELM_MAX_DOWNLOAD_MB` (size cap of `download_attachment`, default 50), `ELM_DOWNLOAD_DIR` (root that confines its `dest`; the tool writes a local file, so it is not read only; 30 tools read only, 22 write; 52 in total), `ELM_DOWNLOAD_TIMEOUT` (its deadline in seconds, default 300), `ELM_CACHE_TTL` (seconds of the in-memory discovery cache, default 300, `0` turns it off) and
`ELM_MCP_PROFILE_DIR` (directory of the local profile, default `~/.elm-mcp/profiles/`). To start a profile from the
discovery of a project (read-only, JSON on stdout):

```bash
elm-mcp profile draft "MY PROJECT (KEY)" > ~/.elm-mcp/profiles/project-areas/<project area id>.json
```

Review the draft before using it; see `docs/TOOLS.md` for the profile format.

### Register with your MCP client

Use the command from the table in [Install](#install). With `uvx`:

```json
{
  "mcpServers": {
    "elm": {
      "command": "uvx",
      "args": ["elm-mcp"]
    }
  }
}
```

With `pipx` (or any install whose `elm-mcp` is on the PATH), use `"command": "elm-mcp"` and no `args`.
On Windows, give a full path in JSON with doubled backslashes (`C:\\Users\\you\\.venvs\\elm-mcp\\Scripts\\elm-mcp.exe`).

## Tools

**Read:** `list_projects` · `search_requirements` · `get_requirement` · `list_workitems` ·
`get_workitem` · `search_testcases` · `list_iterations` · `get_plan_items` ·
`list_qm_resources` · `get_qm_resource` · `get_test_coverage` · `get_test_results`

**Discovery:** `list_types` · `list_fields` · `inspect_workitem` · `list_folders`

**Write (RM requirements):** `create_requirement` · `update_requirement` · `delete_requirement`

**Write (CCM work items):** `create_workitem` · `update_workitem` · `add_child_workitem` ·
`transition_workitem` · `link_artifacts` · `unlink_artifacts`

Full reference with signatures: [docs/TOOLS.md](docs/TOOLS.md). Query syntax and examples:
[docs/USAGE.md](docs/USAGE.md).

```python
# Discover the shape and required fields before writing — nothing is hardcoded per project
list_types(domain="ccm", project="MY PROJECT (KEY)")
list_fields(domain="ccm", project="MY PROJECT (KEY)", type="Task")

# Create a task and run a workflow action (id or id suffix of an action of the item's workflow)
create_workitem(project="MY PROJECT (KEY)", title="Wire up OSLC discovery", type="task")
transition_workitem(id="12345", action="a27")
```

## How it works

```
MCP client → elm-mcp (MCPServer, stdio) → OSLC discovery + CRUD → IBM ELM (RM / CCM / QM)
```

Architecture, the generic-core vs. per-project adaptation layer, and design decisions are documented
under [docs/](docs/): [ARCHITECTURE](docs/ARCHITECTURE.md) · [ADRs](docs/adr/) ·
[roadmap](docs/roadmap.md).

## Develop

```bash
uv sync --group dev
uv run pytest tests/ -v --cov=elm_mcp
uvx ruff@latest check src/ tests/
```

Conventions (language, tenant-neutrality, EARS requirements, traceability) are in
[docs/CONVENTIONS.md](docs/CONVENTIONS.md).

## Status

Early but structured. Core read + CCM work-item write (including comments, work item links, field edits and workflow listing) is working; requirement write (RM), discovery
tools, OSLC links, test write (QM) and reporting are on the [roadmap](docs/roadmap.md).
Tested against IBM ELM 7.0.3.

## License

[MIT](LICENSE)
