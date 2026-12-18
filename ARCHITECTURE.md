# mcpweave Architecture

`mcpweave` is structured as a **library-first core** with a thin CLI presentation layer and a **plugin-based adapter architecture**, making it straightforward to open-source the core CLI while building commercial or team products on top (macOS menu-bar app, encrypted team sync, enterprise policy packs, or SaaS control plane).

```
┌──────────────────────────────────────────────────────────────────────┐
│ Frontends (Thin Presentation Layer)                                  │
│   • CLI (`mcpweave.cli`, Typer + Rich + `--json`)                    │
│   • Future: macOS/Windows Menu-Bar App (Tauri/Swift calling --json)  │
│   • Future: Team Sync Daemon / Cloud Control Plane                   │
└──────────────────────────────────┬───────────────────────────────────┘
                                   │ Typed Pydantic API
┌──────────────────────────────────▼───────────────────────────────────┐
│ Core Engine (`mcpweave.core`)                                        │
│   • `models.py`  – Canonical schema, profiles, per-target overrides  │
│   • `secrets.py` – `${VAR}` parsing, `.env` loading, diff redaction  │
│   • `state.py`   – Ownership manifest & SHA-256 drift detection      │
│   • `backups.py` – Atomic writes (`fsync` + `os.replace`) & rollback │
│   • `engine.py`  – `plan()`, `sync()`, `status()`, `adopt()`,        │
│                    `doctor()`, shared-file grouping (`.mcp.json`)    │
└──────────────────────────────────┬───────────────────────────────────┘
                                   │ HarnessAdapter ABC + entry_points
┌──────────────────────────────────▼───────────────────────────────────┐
│ Pluggable Harness Adapters (`mcpweave.adapters`)                     │
│   Built-in:                                                          │
│     • `claude-code`    (surgical JSON merge, explicit http/sse type) │
│     • `claude-desktop` (OS path, auto `mcp-remote` HTTP/SSE bridge)  │
│     • `codex`          (lossless `tomlkit`, native `env_vars` &      │
│                         `bearer_token_env_var` / `env_http_headers`) │
│     • `antigravity`    (Streamable HTTP, auto SSE `mcp-remote`)      │
│     • `minimax`        (`schemaVersion`, user/project interop)       │
│     • `zai`            (nested `mcp.servers`, `server_url`)          │
│   External plugins:                                                  │
│     • `[project.entry-points."mcpweave.adapters"]`                   │
└──────────────────────────────────────────────────────────────────────┘
```

## Key Design Decisions

1. **Zero Secret Leakage in State & Diffs:**
   - `state.json` stores only truncated SHA-256 hashes of compiled entries—never raw secret values.
   - `FileSyncPlan.new_content` is excluded from JSON serialization (`exclude=True`) so `--json` output can be safely logged or sent to telemetry/UI layers.
   - `SecretResolver.redact()` masks resolved secret values from unified diffs before display.
2. **Shared Target File Coordination:**
   - In project scope, both `claude-code` and `minimax` target `<project>/.mcp.json`.
   - `SyncEngine.plan()` groups adapters by resolved physical path so shared files are planned, drift-checked, backed up, and written atomically once.
3. **Open-Core / Productization Path:**
   - **Open Source (MIT):** CLI, canonical schema, all local adapters, `adopt`, `doctor`, `watch`, `rollback`, entry-point plugin API.
   - **Pro / Team Extensions (cleanly layered on top of `mcpweave.core`):**
     - Native menu-bar app with live harness health & one-click profile switching.
     - End-to-end encrypted multi-machine & team registry sync (1Password / macOS Keychain / Vault secret providers via a `SecretProvider` protocol).
     - Org-wide MCP allowlists, pinning package versions, and compliance audit logs.
