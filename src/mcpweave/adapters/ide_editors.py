"""IDE and editor-native MCP harness adapters (Cursor, Windsurf, VS Code, Zed, Trae, Kiro)."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any

from mcpweave.adapters.base import AdapterCapabilities, check_unexpanded_env_warning, safe_exists
from mcpweave.adapters.json_base import JsonHarnessAdapter, vscode_user_dir
from mcpweave.core.models import CompatibilityNote, Scope, ServerSpec, TargetConfig
from mcpweave.core.secrets import ENV_REF_PATTERN, SecretResolver

_CURSOR_ENV_PATTERN = re.compile(r"\$\{env:([A-Za-z_][A-Za-z0-9_]*)\}")


def _to_cursor_env(value: str) -> str:
    """Convert canonical `${VAR}` to Cursor's native `${env:VAR}` syntax."""
    def _sub(match: re.Match[str]) -> str:
        var = match.group(1)
        default = match.group(2)
        if default is not None:
            return match.group(0)
        return f"${{env:{var}}}"
    return ENV_REF_PATTERN.sub(_sub, value)


def _from_cursor_env(value: str) -> str:
    """Convert Cursor's `${env:VAR}` back into canonical `${VAR}`."""
    return _CURSOR_ENV_PATTERN.sub(r"${\1}", value)


class CursorAdapter(JsonHarnessAdapter):
    """Adapter for Cursor (`~/.cursor/mcp.json` and `.cursor/mcp.json`)."""

    id = "cursor"
    display_name = "Cursor"
    cli_binaries = ("cursor",)
    json_key_path = ("mcpServers",)
    capabilities = AdapterCapabilities(
        supports_user_scope=True,
        supports_project_scope=True,
        supports_stdio=True,
        supports_http=True,
        supports_sse=True,
        supports_env_expansion=True,
        format="json",
        mixed_state_file=False,
        category="ide",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        return (home or Path.home()) / ".cursor" / "mcp.json"

    def default_project_path(self, project_dir: Path) -> Path:
        return project_dir / ".cursor" / "mcp.json"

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
        if spec.transport == "stdio":
            args = [
                resolver.resolve_str(a, resolve=True) if resolve_secrets else _to_cursor_env(a)
                for a in spec.args
            ]
            entry: dict[str, Any] = {"command": spec.command, "args": args}
            if spec.env:
                entry["env"] = (
                    resolver.resolve_mapping(spec.env, resolve=True)
                    if resolve_secrets
                    else {k: _to_cursor_env(v) for k, v in spec.env.items()}
                )
            return entry, []

        url = resolver.resolve_str(spec.url or "", resolve=True) if resolve_secrets else _to_cursor_env(spec.url or "")
        entry = {"url": url}
        if spec.headers:
            entry["headers"] = (
                resolver.resolve_mapping(spec.headers, resolve=True)
                if resolve_secrets
                else {k: _to_cursor_env(v) for k, v in spec.headers.items()}
            )
        return entry, []

    def parse_server(self, name: str, raw: dict[str, Any]) -> ServerSpec | None:
        if "command" in raw:
            return ServerSpec(
                transport="stdio",
                command=str(raw["command"]),
                args=[_from_cursor_env(str(a)) for a in raw.get("args", [])],
                env={str(k): _from_cursor_env(str(v)) for k, v in raw.get("env", {}).items()},
            )
        url = raw.get("url")
        if url:
            raw_type = str(raw.get("type", "")).lower()
            transport = "sse" if raw_type == "sse" else "http"
            return ServerSpec(
                transport=transport,
                url=_from_cursor_env(str(url)),
                headers={str(k): _from_cursor_env(str(v)) for k, v in raw.get("headers", {}).items()},
            )
        return None


class WindsurfAdapter(JsonHarnessAdapter):
    """Adapter for Windsurf / Devin Desktop (`~/.codeium/windsurf/mcp_config.json`)."""

    id = "windsurf"
    display_name = "Windsurf"
    cli_binaries = ("windsurf",)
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
        category="ide",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        base_home = home or Path.home()
        if sys.platform.startswith("win"):
            appdata = os.environ.get("APPDATA")
            devin_root = Path(appdata) if (appdata and home is None) else (base_home / "AppData" / "Roaming")
            devin_path = devin_root / "devin" / "mcp_config.json"
        else:
            devin_path = base_home / ".config" / "devin" / "mcp_config.json"
        windsurf_path = base_home / ".codeium" / "windsurf" / "mcp_config.json"
        if not safe_exists(windsurf_path) and safe_exists(devin_path):
            return devin_path
        return windsurf_path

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
        entry = {"serverUrl": url}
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
        url = raw.get("serverUrl") or raw.get("url")
        if url:
            transport = "sse" if str(url).rstrip("/").endswith("/sse") else "http"
            return ServerSpec(
                transport=transport,
                url=str(url),
                headers={str(k): str(v) for k, v in raw.get("headers", {}).items()},
            )
        return None


class VSCodeAdapter(JsonHarnessAdapter):
    """Adapter for VS Code / GitHub Copilot (`User/mcp.json` and `.vscode/mcp.json`, root `servers`)."""

    id = "vscode"
    display_name = "VS Code (Copilot)"
    cli_binaries = ("code",)
    json_key_path = ("servers",)
    capabilities = AdapterCapabilities(
        supports_user_scope=True,
        supports_project_scope=True,
        supports_stdio=True,
        supports_http=True,
        supports_sse=True,
        supports_env_expansion=True,
        format="json",
        mixed_state_file=True,
        category="ide",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        return vscode_user_dir(home) / "mcp.json"

    def default_project_path(self, project_dir: Path) -> Path:
        return project_dir / ".vscode" / "mcp.json"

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
        if spec.transport == "stdio":
            entry: dict[str, Any] = {
                "type": "stdio",
                "command": spec.command,
                "args": [
                    resolver.resolve_str(a, resolve=True) if resolve_secrets else _to_cursor_env(a)
                    for a in spec.args
                ],
            }
            if spec.env:
                entry["env"] = (
                    resolver.resolve_mapping(spec.env, resolve=True)
                    if resolve_secrets
                    else {k: _to_cursor_env(v) for k, v in spec.env.items()}
                )
            return entry, []

        entry = {
            "type": spec.transport,
            "url": resolver.resolve_str(spec.url or "", resolve=True) if resolve_secrets else _to_cursor_env(spec.url or ""),
        }
        if spec.headers:
            entry["headers"] = (
                resolver.resolve_mapping(spec.headers, resolve=True)
                if resolve_secrets
                else {k: _to_cursor_env(v) for k, v in spec.headers.items()}
            )
        return entry, []

    def parse_server(self, name: str, raw: dict[str, Any]) -> ServerSpec | None:
        raw_type = str(raw.get("type", "")).lower()
        if "command" in raw or raw_type == "stdio":
            cmd = raw.get("command")
            if not cmd:
                return None
            return ServerSpec(
                transport="stdio",
                command=str(cmd),
                args=[_from_cursor_env(str(a)) for a in raw.get("args", [])],
                env={str(k): _from_cursor_env(str(v)) for k, v in raw.get("env", {}).items()},
            )
        url = raw.get("url")
        if url:
            transport = "sse" if raw_type == "sse" else "http"
            return ServerSpec(
                transport=transport,
                url=_from_cursor_env(str(url)),
                headers={str(k): _from_cursor_env(str(v)) for k, v in raw.get("headers", {}).items()},
            )
        return None


class ZedAdapter(JsonHarnessAdapter):
    """Adapter for Zed (`~/.config/zed/settings.json` and `.zed/settings.json`, key `context_servers`)."""

    id = "zed"
    display_name = "Zed"
    cli_binaries = ("zed",)
    json_key_path = ("context_servers",)
    capabilities = AdapterCapabilities(
        supports_user_scope=True,
        supports_project_scope=True,
        supports_stdio=True,
        supports_http=True,
        supports_sse=True,
        supports_env_expansion=False,
        format="json",
        mixed_state_file=True,
        category="ide",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        return (home or Path.home()) / ".config" / "zed" / "settings.json"

    def default_project_path(self, project_dir: Path) -> Path:
        return project_dir / ".zed" / "settings.json"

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
            cmd_obj: dict[str, Any] = {
                "path": spec.command,
                "args": [resolver.resolve_str(a, resolve=resolve_secrets) for a in spec.args],
            }
            if env:
                cmd_obj["env"] = env
            return {"command": cmd_obj}, notes

        url = resolver.resolve_str(spec.url or "", resolve=resolve_secrets)
        headers = resolver.resolve_mapping(spec.headers, resolve=resolve_secrets) if spec.headers else {}
        notes.extend(
            check_unexpanded_env_warning(
                self.id, name, headers, supports_env_expansion=False, resolve=resolve_secrets
            )
        )
        entry: dict[str, Any] = {"url": url}
        if headers:
            entry["headers"] = headers
        return entry, notes

    def parse_server(self, name: str, raw: dict[str, Any]) -> ServerSpec | None:
        cmd_field = raw.get("command")
        if isinstance(cmd_field, dict) and cmd_field.get("path"):
            return ServerSpec(
                transport="stdio",
                command=str(cmd_field["path"]),
                args=[str(a) for a in cmd_field.get("args", [])],
                env={str(k): str(v) for k, v in cmd_field.get("env", {}).items()},
            )
        if isinstance(cmd_field, str):
            return ServerSpec(
                transport="stdio",
                command=cmd_field,
                args=[str(a) for a in raw.get("args", [])],
                env={str(k): str(v) for k, v in raw.get("env", {}).items()},
            )
        url = raw.get("url")
        if url:
            return ServerSpec(
                transport="http",
                url=str(url),
                headers={str(k): str(v) for k, v in raw.get("headers", {}).items()},
            )
        return None


class TraeAdapter(JsonHarnessAdapter):
    """Adapter for ByteDance Trae IDE (`~/.trae/mcp.json` and `.trae/mcp.json`)."""

    id = "trae"
    display_name = "Trae IDE"
    cli_binaries = ("trae",)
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
        category="ide",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        return (home or Path.home()) / ".trae" / "mcp.json"

    def default_project_path(self, project_dir: Path) -> Path:
        return project_dir / ".trae" / "mcp.json"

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
        entry = {"url": url}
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


class KiroAdapter(JsonHarnessAdapter):
    """Adapter for AWS Kiro IDE & CLI (`~/.kiro/settings/mcp.json` and `.kiro/settings/mcp.json`)."""

    id = "kiro"
    display_name = "AWS Kiro"
    cli_binaries = ("kiro", "kiro-cli")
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
        category="ide",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        return (home or Path.home()) / ".kiro" / "settings" / "mcp.json"

    def default_project_path(self, project_dir: Path) -> Path:
        return project_dir / ".kiro" / "settings" / "mcp.json"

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
            "type": spec.transport,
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
