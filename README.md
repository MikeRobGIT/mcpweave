# mcpweave

**Define your MCP servers once. Weave them safely into every AI coding harness.**

`mcpweave` is a local-first, zero-daemon CLI and Python library that compiles one canonical YAML registry (`~/.config/mcpweave/servers.yaml` or project `.mcpweave.yaml`) into each AI coding harness's native configuration format—surgically, non-destructively, and with full rollback safety.

---

## Supported Harnesses (28 Out of the Box)

### Core & Multi-Model Harnesses
| Target ID | Harness | User Config | Project Config | Format & Schema Details |
| :--- | :--- | :--- | :--- | :--- |
| `claude-code` | Claude Code | `~/.claude.json` | `.mcp.json` | Surgical JSON merge (`mcpServers`); explicit `type: http\|sse`; native `${VAR}` |
| `claude-desktop` | Claude Desktop | OS-native `claude_desktop_config.json` | — | Surgical JSON merge; auto-bridges remote HTTP/SSE via `npx -y mcp-remote` |
| `codex` | OpenAI Codex | `~/.codex/config.toml` | `.codex/config.toml` | **Lossless TOML** (`tomlkit`); compiles `${VAR}` to `env_vars`, `bearer_token_env_var`, `env_http_headers` |
| `antigravity` | Google Antigravity | `~/.gemini/config/mcp_config.json` | — | Streamable HTTP (`url`); auto-bridges legacy `sse` via `mcp-remote` |
| `minimax` | MiniMax Code (`mcode`) | `~/.minimax/mcp.json` | `.mcp.json` | `schemaVersion: 1`, `streamable-http` (user) / `http` (shared `.mcp.json`) |
| `zai` | Z.ai ZCode | `~/.zcode/cli/config.json` | `.zcode/config.json` | Surgical JSON merge into nested `mcp.servers` with `server_url` |

### IDEs & Code Editors
| Target ID | Harness | User Config | Project Config | Format & Schema Details |
| :--- | :--- | :--- | :--- | :--- |
| `cursor` | Cursor | `~/.cursor/mcp.json` | `.cursor/mcp.json` | JSON `mcpServers`; translates `${VAR}` ↔ `${env:VAR}` natively |
| `windsurf` | Windsurf / Devin Desktop | `~/.codeium/windsurf/mcp_config.json` | — | JSON `mcpServers`, remote `serverUrl` + `headers` |
| `vscode` | VS Code (Copilot) | OS `Code/User/mcp.json` | `.vscode/mcp.json` | JSONC surgical merge under root **`servers`**; `${env:VAR}` support |
| `zed` | Zed | `~/.config/zed/settings.json` | `.zed/settings.json` | JSONC surgical merge under **`context_servers`** (`command: {path, args, env}`) |
| `kiro` | AWS Kiro | `~/.kiro/settings/mcp.json` | `.kiro/settings/mcp.json` | JSON `mcpServers`, `disabled: false` |
| `trae` | ByteDance Trae | `~/.trae/mcp.json` | `.trae/mcp.json` | JSON `mcpServers` |

### Editor Extensions
| Target ID | Harness | User Config | Project Config | Format & Schema Details |
| :--- | :--- | :--- | :--- | :--- |
| `cline` | Cline | VS Code `globalStorage/.../cline_mcp_settings.json` (or CLI) | — | JSON `mcpServers`, `type: stdio\|streamableHttp\|sse` |
| `roo-code` | Roo Code | VS Code `globalStorage/.../mcp_settings.json` | `.roo/mcp.json` | JSON `mcpServers`, `type: streamable-http\|sse` |
| `kilo-code` | Kilo Code | `~/.config/kilo/kilo.json` | `kilo.json` | JSONC surgical merge under `mcp`, `type: local\|remote`, `command: [...]`, `environment` |
| `continue` | Continue | `~/.continue/config.yaml` | `.continue/mcpServers/mcpweave.yaml` | **YAML list** surgical merge under `mcpServers` keyed by `name` |

### CLI & Terminal Coding Agents
| Target ID | Harness | User Config | Project Config | Format & Schema Details |
| :--- | :--- | :--- | :--- | :--- |
| `gemini-cli` | Google Gemini CLI | `~/.gemini/settings.json` | `.gemini/settings.json` | Surgical JSON merge (`mcpServers`), **`httpUrl`** (HTTP) & `url` (SSE) |
| `copilot-cli` | GitHub Copilot CLI | `~/.copilot/mcp-config.json` | `.mcp.json` | JSON `mcpServers`, explicit `type: stdio\|http\|sse` |
| `opencode` | OpenCode | `~/.config/opencode/opencode.json` | `opencode.json` | JSONC surgical merge (`mcp` / `mcp.servers`), `type: local\|remote`, translates `${VAR}` ↔ `{env:VAR}` |
| `goose` | Block Goose | `~/.config/goose/config.yaml` | — | **YAML dict** surgical merge under `extensions:` (`cmd`, `envs`, `streamable_http`, `uri`) |
| `amp` | Sourcegraph Amp | `~/.config/amp/settings.json` | `.amp/settings.json` | Surgical JSON merge under **`amp.mcpServers`** |
| `factory` | Factory Droid | `~/.factory/mcp.json` | `.factory/mcp.json` | JSON `mcpServers`, native `${VAR}` expansion |
| `qwen-code` | Qwen Code | `~/.qwen/settings.json` | `.qwen/settings.json` | Surgical JSON merge (`mcpServers`), `httpUrl` (HTTP) & `url` (SSE) |
| `amazon-q` | Amazon Q Developer | `~/.aws/amazonq/mcp.json` | `.amazonq/mcp.json` | JSON `mcpServers` |
| `augment` | Augment / Auggie | `~/.augment/settings.json` | — | Surgical JSON merge (`mcpServers`) |
| `crush` | Charmbracelet Crush | `~/.config/crush/crush.json` | `.crush.json` | Surgical JSON merge under `mcp`, native `${VAR}` expansion |
| `kimi` | Kimi Code CLI | `~/.kimi-code/mcp.json` | `.kimi-code/mcp.json` | JSON `mcpServers`, `transport: http\|sse` |
| `mistral-vibe` | Mistral Vibe CLI | `~/.vibe/config.toml` | `.vibe/config.toml` | **Lossless TOML** `[[mcp_servers]]` array-of-tables, `auth.api_key_env` |

Need a custom or internal enterprise harness? `mcpweave` discovers custom adapters automatically via Python entry points (`mcpweave.adapters`).

---

## Why `mcpweave` Instead of Symlinks or Gateways?

- **No broken symlinks:** Codex uses TOML, ZCode nests under `mcp.servers`, and `~/.claude.json` mixes app state with MCP servers. `mcpweave` performs surgical, lossless merges per format.
- **No background daemon required:** Zero runtime proxy overhead, zero single point of failure, and native OAuth flows keep working in every harness.
- **Ownership tracking & drift protection:** `mcpweave` tracks which entries it manages (`state.json`). Removing a server cleanly prunes it across all harnesses while leaving manual/plugin servers untouched. If you edit a managed server directly in a harness, `mcpweave` detects drift and refuses to clobber it unless you pass `--force` or run `mcpweave adopt`.
- **Safe secrets by default:** Reference `${VAR}` in your git-tracked YAML. Codex gets native `env_vars` / `bearer_token_env_var` / `env_http_headers` with zero secrets on disk; diffs automatically redact resolved secrets (`***REDACTED***`).
- **Atomic writes + instant rollback:** Every sync creates a timestamped snapshot before writing. Run `mcpweave rollback` to restore any previous state.

---

## Quick Start

### Install

```bash
# With uv (recommended)
uv tool install -e .

# Or into a local venv
uv venv && source .venv/bin/activate
uv pip install -e .
```

### 1. Discover & Interactively Select Which Servers to Sync (Fastest Start!)

```bash
# Audit every MCP server currently defined across all 28 harnesses
mcpweave discover

# Interactive TUI wizard (mouse click, scroll wheel, arrow keys, Space, / to filter):
# lists all discovered servers, lets you pick which ones to unify, resolves conflicts,
# picks targets, and syncs!
mcpweave onboard
# (also available via `mcpweave discover --select`, `mcpweave adopt -i`, or `mcpweave delete`)
```

Or initialize non-interactively and adopt everything at once:

```bash
mcpweave init --adopt
```

### 2. Add a Server Once

```bash
# Local stdio server
mcpweave add github \
  --command npx \
  --arg -y --arg @modelcontextprotocol/server-github \
  --env GITHUB_PERSONAL_ACCESS_TOKEN='${GITHUB_PERSONAL_ACCESS_TOKEN}'

# Remote Streamable HTTP server
mcpweave add linear \
  --url https://mcp.linear.app/mcp \
  --header Authorization='Bearer ${LINEAR_API_KEY}'
```

### 3. Preview & Sync Across All 6 Harnesses

```bash
mcpweave sync --dry-run
mcpweave sync
```

### 4. Project-Scoped Sync (Git-Friendly)

```bash
mcpweave init --project
mcpweave add project-db --project --command npx --arg -y --arg @modelcontextprotocol/server-postgres --arg '${DB_URL}'
mcpweave sync --project
```

This coordinates `.mcp.json` (shared cleanly between Claude Code and MiniMax Code), `.codex/config.toml`, and `.zcode/config.json` in one pass.

---

## CLI Reference

| Command | Description |
| :--- | :--- |
| `mcpweave discover [--table] [--project] [--dir PATH] [--json]` | Interactive Explorer TUI (mouse & arrows): click/Enter any server to see npm/PyPI/GitHub maintenance health, probe live MCP tools & token cost (`[p]`), sync (`[s]`), or delete (`[d]`) |
| `mcpweave onboard [--project] [--dir PATH]` | Interactive wizard: scan all harnesses, select servers to unify, resolve conflicts, pick targets, and sync |
| `mcpweave init [--project] [--adopt] [--all-targets]` | Initialize global (`~/.config/mcpweave/servers.yaml`) or project (`.mcpweave.yaml`) registry |
| `mcpweave adopt [--interactive] [--select NAME] [--sync]` | Import all or selected existing MCP servers from installed harnesses |
| `mcpweave sync [--dry-run] [--project] [--profile NAME] [--target ID] [--resolve-secrets] [--force]` | Compile and surgically sync all enabled targets with automatic backup |
| `mcpweave status [--project] [--json]` | Show installed harnesses, managed/unmanaged counts, pending changes, and drift |
| `mcpweave doctor [--project] [--json]` | Validate schema, local binaries in `$PATH`, unset env vars, `.env` permissions, transport compatibility, and drift |
| `mcpweave add <name> ... [--sync]` | Add or update a server in the canonical registry |
| `mcpweave delete [names...] [--target ID] [--dry-run] [-y]` | Surgically delete server(s) directly from any harness config (managed or unmanaged) with automatic backup (omit names for interactive picker; alias: `rm`) |
| `mcpweave remove <name> [--sync]` | Remove a server from the canonical registry (and prune managed entries with `--sync`) |
| `mcpweave inspect <name> [--health] [--probe] [--project] [--dir PATH]` | Inspect a server across every harness, check npm/PyPI/GitHub maintenance (`--health`), and probe live MCP tools & token cost (`--probe`) |
| `mcpweave enable / disable <name> [--sync]` | Toggle a canonical server on/off without losing its configuration |
| `mcpweave rename <old> <new> [--sync]` | Rename a canonical server (useful for consolidating duplicates) |
| `mcpweave list [--profile NAME] [--json]` | List canonical servers |
| `mcpweave targets [--project] [--json]` | List registered adapters, capabilities, and resolved file paths |
| `mcpweave rollback [snapshot-id] [--list]` | List snapshots or restore a previous pre-sync backup |
| `mcpweave watch [--project]` | Watch `servers.yaml` and `.env` and auto-sync on save |

Every inspection and sync command supports `--json` for CI pipelines, editor integrations, or desktop UI wrappers.

---

## Extending `mcpweave` (Plugins & Commercial Architecture)

See [ARCHITECTURE.md](./ARCHITECTURE.md) for the library/adapter boundary, entry-point plugin contract, and roadmap for open-core / commercial extensions (menu-bar app, encrypted team vault sync, policy packs, and enterprise audit trails).
