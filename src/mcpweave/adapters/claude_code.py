"""Claude Code CLI harness adapter (`~/.claude.json` and project `.mcp.json`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcpweave.adapters.base import AdapterCapabilities, safe_exists
from mcpweave.adapters.json_base import JsonHarnessAdapter, parse_jsonc
from mcpweave.core.models import CompatibilityNote, Scope, ServerSpec, TargetConfig
from mcpweave.core.secrets import SecretResolver


class ClaudeCodeAdapter(JsonHarnessAdapter):
    """Adapter for Anthropic Claude Code (`~/.claude.json`, project `.mcp.json`)."""

    id = "claude-code"
    display_name = "Claude Code"
    cli_binaries = ("claude",)
    json_key_path = ("mcpServers",)
    capabilities = AdapterCapabilities(
        supports_user_scope=True,
        supports_project_scope=True,
        supports_stdio=True,
        supports_http=True,
        supports_sse=True,
        supports_env_expansion=True,
        format="json",
        mixed_state_file=True,
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        return (home or Path.home()) / ".claude.json"

    def default_project_path(self, project_dir: Path) -> Path:
        return project_dir / ".mcp.json"

    def compile_server(
        self,
        name: str,
        spec: ServerSpec,
        target_cfg: TargetConfig,
        resolver: SecretResolver,
        *,
        resolve_secrets: bool = False,
        scope: Scope = "user",
    ) -> tuple[dict[str, Any] | None, list[CompatibilityNote]]:
        notes: list[CompatibilityNote] = []

        if spec.transport == "stdio":
            entry: dict[str, Any] = {
                "type": "stdio",
                "command": spec.command,
                "args": [resolver.resolve_str(a, resolve=resolve_secrets) for a in spec.args],
            }
            if spec.env:
                entry["env"] = resolver.resolve_mapping(spec.env, resolve=resolve_secrets)
            return entry, notes

        # Claude Code REQUIRES explicit `type: "http"` or `"sse"` for remote servers
        entry = {
            "type": spec.transport,
            "url": resolver.resolve_str(spec.url or "", resolve=resolve_secrets),
        }
        if spec.headers:
            entry["headers"] = resolver.resolve_mapping(spec.headers, resolve=resolve_secrets)
        return entry, notes

    def parse_server(self, name: str, raw: dict[str, Any]) -> ServerSpec | None:
        raw_type = str(raw.get("type", "")).lower()
        if "command" in raw or raw_type == "stdio":
            cmd = raw.get("command")
            if not cmd:
                return None
            return ServerSpec(
                transport="stdio",
                command=str(cmd),
                args=[str(a) for a in raw.get("args", [])],
                env={str(k): str(v) for k, v in raw.get("env", {}).items()},
            )

        url = raw.get("url")
        if url:
            transport = "sse" if raw_type == "sse" else "http"
            return ServerSpec(
                transport=transport,
                url=str(url),
                headers={str(k): str(v) for k, v in raw.get("headers", {}).items()},
            )
        return None

    def _short_project_label(self, project_path: str, home_dir: Path) -> str:
        home_str = str(home_dir.resolve())
        if project_path.rstrip("/") == home_str.rstrip("/"):
            return "local:~"
        if project_path.startswith(home_str + "/"):
            return f"project:{project_path[len(home_str) + 1:]}"
        return f"project:{project_path}"

    def _parse_mcp_map(
        self,
        raw_map: Any,
        origin: str,
        out: list[tuple[str, ServerSpec, str]],
    ) -> None:
        if not isinstance(raw_map, dict):
            return
        for sname, raw_entry in raw_map.items():
            if not isinstance(raw_entry, dict):
                continue
            parsed = self.parse_server(str(sname), raw_entry)
            if parsed is not None:
                out.append((str(sname), parsed, origin))

    def discover_secondary_servers(
        self,
        scope: Scope,
        target_cfg: TargetConfig,
        *,
        home: Path | None = None,
        project_dir: Path | None = None,
        include_local_projects: bool = True,
    ) -> list[tuple[str, ServerSpec, str]]:
        """
        Discover Claude Code MCP servers stored outside top-level `mcpServers`:
        1. `~/.claude.json -> projects.<path>.mcpServers` (Claude Code's default local scope)
        2. `~/.claude/settings.json -> mcpServers` and `~/.claude/mcp.json -> mcpServers`
        3. Enabled Claude Code plugins (`~/.claude/plugins/installed_plugins.json` -> `.mcp.json`)
        """
        base_home = (home or Path.home()).resolve()
        claude_json_path = self.default_user_path(home=base_home)
        found: list[tuple[str, ServerSpec, str]] = []

        # Project scope: also pick up local-scope entries stored in `~/.claude.json` for this repo
        if scope == "project":
            proj_root = (project_dir or Path.cwd()).expanduser().resolve()
            if safe_exists(claude_json_path):
                try:
                    doc = parse_jsonc(claude_json_path.read_text(encoding="utf-8"))
                    projects = doc.get("projects", {}) if isinstance(doc, dict) else {}
                    if isinstance(projects, dict):
                        pdata = projects.get(str(proj_root))
                        if isinstance(pdata, dict):
                            self._parse_mcp_map(pdata.get("mcpServers"), "claude.json:local", found)
                except Exception:
                    pass
            return found

        # User scope:
        # 1. `~/.claude.json -> projects.<path>.mcpServers`
        if safe_exists(claude_json_path):
            try:
                doc = parse_jsonc(claude_json_path.read_text(encoding="utf-8"))
                projects = doc.get("projects", {}) if isinstance(doc, dict) else {}
                if isinstance(projects, dict):
                    home_str = str(base_home)
                    # Check $HOME bucket first (highest priority among local buckets)
                    home_entry = projects.get(home_str)
                    if isinstance(home_entry, dict):
                        self._parse_mcp_map(home_entry.get("mcpServers"), "local:~", found)

                    if include_local_projects:
                        for proj_path, pdata in sorted(projects.items()):
                            if proj_path.rstrip("/") == home_str.rstrip("/"):
                                continue
                            if isinstance(pdata, dict) and pdata.get("mcpServers"):
                                label = self._short_project_label(str(proj_path), base_home)
                                self._parse_mcp_map(pdata.get("mcpServers"), label, found)
            except Exception:
                pass

        # 2. `~/.claude/settings.json` and `~/.claude/mcp.json`
        claude_dir = base_home / ".claude"
        for extra_file, label in (
            (claude_dir / "settings.json", "settings.json"),
            (claude_dir / "mcp.json", "claude/mcp.json"),
        ):
            if safe_exists(extra_file):
                try:
                    doc = parse_jsonc(extra_file.read_text(encoding="utf-8"))
                    if isinstance(doc, dict) and doc.get("mcpServers"):
                        self._parse_mcp_map(doc.get("mcpServers"), label, found)
                except Exception:
                    pass

        # 3. Enabled Claude Code plugins bundling `.mcp.json`
        settings_path = claude_dir / "settings.json"
        installed_path = claude_dir / "plugins" / "installed_plugins.json"
        if safe_exists(settings_path) and safe_exists(installed_path):
            try:
                settings_doc = parse_jsonc(settings_path.read_text(encoding="utf-8"))
                enabled_plugins = {
                    str(k)
                    for k, v in (settings_doc.get("enabledPlugins") or {}).items()
                    if v
                }
                installed_doc = parse_jsonc(installed_path.read_text(encoding="utf-8"))
                plugins_map = (
                    installed_doc.get("plugins", installed_doc)
                    if isinstance(installed_doc, dict)
                    else {}
                )
                if isinstance(plugins_map, dict):
                    for pid in sorted(enabled_plugins):
                        entries = plugins_map.get(pid)
                        if not entries:
                            continue
                        items = entries if isinstance(entries, list) else [entries]
                        for item in items:
                            install_path = item.get("installPath") if isinstance(item, dict) else None
                            if not install_path:
                                continue
                            mcp_file = Path(str(install_path)) / ".mcp.json"
                            if safe_exists(mcp_file):
                                mcp_doc = parse_jsonc(mcp_file.read_text(encoding="utf-8"))
                                if isinstance(mcp_doc, dict):
                                    srvs = mcp_doc.get("mcpServers", mcp_doc)
                                    short_pid = pid.split("@", 1)[0]
                                    self._parse_mcp_map(srvs, f"plugin:{short_pid}", found)
            except Exception:
                pass

        return found

    def remove_servers_from_document(
        self,
        existing_text: str,
        server_names: set[str],
        target_cfg: TargetConfig,
        *,
        include_secondary: bool = True,
        scope: Scope = "user",
        project_dir: Path | None = None,
    ) -> tuple[str, list[str], list[str]]:
        """Surgically delete `server_names` from top-level `mcpServers` and (optionally) `projects.<dir>.mcpServers`."""
        import json as _json

        if not existing_text.strip():
            return existing_text, [], []
        doc = parse_jsonc(existing_text)
        if not isinstance(doc, dict):
            return existing_text, [], []

        removed_names: set[str] = set()
        removed_locations: list[str] = []

        # 1. Top-level mcpServers
        top_servers = doc.get("mcpServers")
        if isinstance(top_servers, dict):
            for name in sorted(server_names):
                if name in top_servers:
                    del top_servers[name]
                    removed_names.add(name)
                    removed_locations.append(f"claude-code:{name}")

        # 2. Nested `projects.<dir>.mcpServers` inside ~/.claude.json
        if include_secondary and isinstance(doc.get("projects"), dict):
            projects = doc["projects"]
            if scope == "project" and project_dir is not None:
                target_keys = [str(project_dir.resolve())]
            else:
                target_keys = sorted(projects.keys())

            for proj_key in target_keys:
                pdata = projects.get(proj_key)
                if not isinstance(pdata, dict):
                    continue
                proj_servers = pdata.get("mcpServers")
                if not isinstance(proj_servers, dict):
                    continue
                for name in sorted(server_names):
                    if name in proj_servers:
                        del proj_servers[name]
                        removed_names.add(name)
                        removed_locations.append(f"claude-code({proj_key}):{name}")

        if not removed_names:
            return existing_text, [], []

        rendered = _json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
        return rendered, sorted(removed_names), removed_locations
