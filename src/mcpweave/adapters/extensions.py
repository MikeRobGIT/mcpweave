"""Editor extension MCP adapters (Cline, Roo Code, Kilo Code, Continue)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from mcpweave.adapters.base import AdapterCapabilities, check_unexpanded_env_warning, safe_exists
from mcpweave.adapters.json_base import JsonHarnessAdapter, vscode_user_dir
from mcpweave.adapters.yaml_base import YamlListHarnessAdapter
from mcpweave.core.models import CompatibilityNote, Scope, ServerSpec, TargetConfig
from mcpweave.core.secrets import SecretResolver


class ClineAdapter(JsonHarnessAdapter):
    """Adapter for Cline (VS Code extension globalStorage or Cline CLI)."""

    id = "cline"
    display_name = "Cline"
    cli_binaries = ("cline",)
    json_key_path = ("mcpServers",)
    capabilities = AdapterCapabilities(
        supports_user_scope=True,
        supports_project_scope=False,
        supports_stdio=True,
        supports_http=True,
        supports_sse=True,
        supports_env_expansion=False,
        format="json",
        mixed_state_file=False,
        category="extension",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        if home is None and os.environ.get("CLINE_MCP_SETTINGS_PATH"):
            return Path(os.environ["CLINE_MCP_SETTINGS_PATH"]).expanduser()
        ext_path = (
            vscode_user_dir(home)
            / "globalStorage"
            / "saoudrizwan.claude-dev"
            / "settings"
            / "cline_mcp_settings.json"
        )
        cli_path = (home or Path.home()) / ".cline" / "data" / "settings" / "cline_mcp_settings.json"
        if not safe_exists(ext_path) and safe_exists(cli_path):
            return cli_path
        return ext_path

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
            env = resolver.resolve_mapping(spec.env, resolve=resolve_secrets) if spec.env else {}
            notes.extend(
                check_unexpanded_env_warning(
                    self.id, name, env, supports_env_expansion=False, resolve=resolve_secrets
                )
            )
            entry: dict[str, Any] = {
                "type": "stdio",
                "command": spec.command,
                "args": [resolver.resolve_str(a, resolve=resolve_secrets) for a in spec.args],
                "disabled": False,
            }
            if env:
                entry["env"] = env
            return entry, notes

        url = resolver.resolve_str(spec.url or "", resolve=resolve_secrets)
        headers = resolver.resolve_mapping(spec.headers, resolve=resolve_secrets) if spec.headers else {}
        notes.extend(
            check_unexpanded_env_warning(
                self.id, name, headers, supports_env_expansion=False, resolve=resolve_secrets
            )
        )
        entry = {
            "type": "sse" if spec.transport == "sse" else "streamableHttp",
            "url": url,
            "disabled": False,
        }
        if headers:
            entry["headers"] = headers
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
        if raw.get("url"):
            return ServerSpec(
                transport="sse" if raw_type == "sse" else "http",
                url=str(raw["url"]),
                headers={str(k): str(v) for k, v in raw.get("headers", {}).items()},
            )
        return None


class RooCodeAdapter(JsonHarnessAdapter):
    """Adapter for Roo Code (VS Code globalStorage + `.roo/mcp.json`)."""

    id = "roo-code"
    display_name = "Roo Code"
    json_key_path = ("mcpServers",)
    capabilities = AdapterCapabilities(
        supports_user_scope=True,
        supports_project_scope=True,
        supports_stdio=True,
        supports_http=True,
        supports_sse=True,
        supports_env_expansion=False,
        format="json",
        mixed_state_file=False,
        category="extension",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        settings_dir = (
            vscode_user_dir(home)
            / "globalStorage"
            / "rooveterinaryinc.roo-cline"
            / "settings"
        )
        primary = settings_dir / "mcp_settings.json"
        legacy = settings_dir / "cline_mcp_settings.json"
        if not safe_exists(primary) and safe_exists(legacy):
            return legacy
        return primary

    def default_project_path(self, project_dir: Path) -> Path:
        return project_dir / ".roo" / "mcp.json"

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
            env = resolver.resolve_mapping(spec.env, resolve=resolve_secrets) if spec.env else {}
            notes.extend(
                check_unexpanded_env_warning(
                    self.id, name, env, supports_env_expansion=False, resolve=resolve_secrets
                )
            )
            entry: dict[str, Any] = {
                "command": spec.command,
                "args": [resolver.resolve_str(a, resolve=resolve_secrets) for a in spec.args],
                "disabled": False,
            }
            if env:
                entry["env"] = env
            return entry, notes

        url = resolver.resolve_str(spec.url or "", resolve=resolve_secrets)
        headers = resolver.resolve_mapping(spec.headers, resolve=resolve_secrets) if spec.headers else {}
        notes.extend(
            check_unexpanded_env_warning(
                self.id, name, headers, supports_env_expansion=False, resolve=resolve_secrets
            )
        )
        entry = {
            "type": "sse" if spec.transport == "sse" else "streamable-http",
            "url": url,
            "disabled": False,
        }
        if headers:
            entry["headers"] = headers
        return entry, notes

    def parse_server(self, name: str, raw: dict[str, Any]) -> ServerSpec | None:
        if "command" in raw:
            return ServerSpec(
                transport="stdio",
                command=str(raw["command"]),
                args=[str(a) for a in raw.get("args", [])],
                env={str(k): str(v) for k, v in raw.get("env", {}).items()},
            )
        if raw.get("url"):
            return ServerSpec(
                transport="sse" if str(raw.get("type", "")).lower() == "sse" else "http",
                url=str(raw["url"]),
                headers={str(k): str(v) for k, v in raw.get("headers", {}).items()},
            )
        return None


class KiloCodeAdapter(JsonHarnessAdapter):
    """Adapter for Kilo Code (`~/.config/kilo/kilo.json` and project `kilo.json`, root `mcp`)."""

    id = "kilo-code"
    display_name = "Kilo Code"
    cli_binaries = ("kilo", "kilocode")
    json_key_path = ("mcp",)
    capabilities = AdapterCapabilities(
        supports_user_scope=True,
        supports_project_scope=True,
        supports_stdio=True,
        supports_http=True,
        supports_sse=True,
        supports_env_expansion=False,
        format="json",
        mixed_state_file=True,
        category="extension",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        base_home = home or Path.home()
        json_path = base_home / ".config" / "kilo" / "kilo.json"
        jsonc_path = base_home / ".config" / "kilo" / "kilo.jsonc"
        if not safe_exists(json_path) and safe_exists(jsonc_path):
            return jsonc_path
        return json_path

    def default_project_path(self, project_dir: Path) -> Path:
        return project_dir / "kilo.json"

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
            env = resolver.resolve_mapping(spec.env, resolve=resolve_secrets) if spec.env else {}
            notes.extend(
                check_unexpanded_env_warning(
                    self.id, name, env, supports_env_expansion=False, resolve=resolve_secrets
                )
            )
            cmd_list = [spec.command or ""] + [
                resolver.resolve_str(a, resolve=resolve_secrets) for a in spec.args
            ]
            entry: dict[str, Any] = {
                "type": "local",
                "command": cmd_list,
                "enabled": True,
            }
            if env:
                entry["environment"] = env
            return entry, notes

        url = resolver.resolve_str(spec.url or "", resolve=resolve_secrets)
        headers = resolver.resolve_mapping(spec.headers, resolve=resolve_secrets) if spec.headers else {}
        notes.extend(
            check_unexpanded_env_warning(
                self.id, name, headers, supports_env_expansion=False, resolve=resolve_secrets
            )
        )
        entry = {
            "type": "remote",
            "url": url,
            "enabled": True,
        }
        if headers:
            entry["headers"] = headers
        return entry, notes

    def parse_server(self, name: str, raw: dict[str, Any]) -> ServerSpec | None:
        raw_type = str(raw.get("type", "")).lower()
        cmd = raw.get("command")
        if raw_type == "local" or isinstance(cmd, list):
            if isinstance(cmd, list) and cmd:
                env_dict = raw.get("environment") or raw.get("env") or {}
                return ServerSpec(
                    transport="stdio",
                    command=str(cmd[0]),
                    args=[str(a) for a in cmd[1:]],
                    env={str(k): str(v) for k, v in env_dict.items()},
                )
            return None
        if raw.get("url"):
            return ServerSpec(
                transport="http",
                url=str(raw["url"]),
                headers={str(k): str(v) for k, v in raw.get("headers", {}).items()},
            )
        return None


class ContinueAdapter(YamlListHarnessAdapter):
    """Adapter for Continue (`~/.continue/config.yaml` and `.continue/mcpServers/mcpweave.yaml`)."""

    id = "continue"
    display_name = "Continue"
    yaml_key = "mcpServers"
    top_level_defaults = {"name": "mcpweave-synced", "version": "0.0.1", "schema": "v1"}
    capabilities = AdapterCapabilities(
        supports_user_scope=True,
        supports_project_scope=True,
        supports_stdio=True,
        supports_http=True,
        supports_sse=True,
        supports_env_expansion=False,
        format="yaml",
        mixed_state_file=True,
        category="extension",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        return (home or Path.home()) / ".continue" / "config.yaml"

    def default_project_path(self, project_dir: Path) -> Path:
        return project_dir / ".continue" / "mcpServers" / "mcpweave.yaml"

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
            env = resolver.resolve_mapping(spec.env, resolve=resolve_secrets) if spec.env else {}
            notes.extend(
                check_unexpanded_env_warning(
                    self.id, name, env, supports_env_expansion=False, resolve=resolve_secrets
                )
            )
            entry: dict[str, Any] = {
                "name": name,
                "type": "stdio",
                "command": spec.command,
                "args": [resolver.resolve_str(a, resolve=resolve_secrets) for a in spec.args],
            }
            if env:
                entry["env"] = env
            return entry, notes

        url = resolver.resolve_str(spec.url or "", resolve=resolve_secrets)
        headers = resolver.resolve_mapping(spec.headers, resolve=resolve_secrets) if spec.headers else {}
        notes.extend(
            check_unexpanded_env_warning(
                self.id, name, headers, supports_env_expansion=False, resolve=resolve_secrets
            )
        )
        entry = {
            "name": name,
            "type": "sse" if spec.transport == "sse" else "streamable-http",
            "url": url,
        }
        if headers:
            entry["requestOptions"] = {"headers": headers}
        return entry, notes

    def parse_server(self, name: str, raw: dict[str, Any]) -> ServerSpec | None:
        if raw.get("command"):
            return ServerSpec(
                transport="stdio",
                command=str(raw["command"]),
                args=[str(a) for a in raw.get("args", [])],
                env={str(k): str(v) for k, v in raw.get("env", {}).items()},
            )
        if raw.get("url"):
            req_opts = raw.get("requestOptions") or {}
            headers = req_opts.get("headers") if isinstance(req_opts, dict) else {}
            if not headers and isinstance(raw.get("headers"), dict):
                headers = raw["headers"]
            return ServerSpec(
                transport="sse" if str(raw.get("type", "")).lower() == "sse" else "http",
                url=str(raw["url"]),
                headers={str(k): str(v) for k, v in (headers or {}).items()},
            )
        return None
