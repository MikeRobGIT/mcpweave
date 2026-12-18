"""CLI & terminal AI coding agent MCP adapters (Gemini CLI, Qwen Code, Copilot CLI, Amp, Factory, Amazon Q, Augment, Crush, Kimi)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcpweave.adapters.base import AdapterCapabilities, check_unexpanded_env_warning
from mcpweave.adapters.json_base import JsonHarnessAdapter
from mcpweave.core.models import CompatibilityNote, Scope, ServerSpec, TargetConfig
from mcpweave.core.secrets import SecretResolver


class _HttpUrlSettingsAdapter(JsonHarnessAdapter):
    """Shared base for Gemini CLI & Qwen Code (`settings.json`, `mcpServers`, `httpUrl` for HTTP & `url` for SSE)."""

    json_key_path = ("mcpServers",)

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
            entry: dict[str, Any] = {
                "command": spec.command,
                "args": [resolver.resolve_str(a, resolve=resolve_secrets) for a in spec.args],
            }
            if spec.cwd:
                entry["cwd"] = spec.cwd
            if env:
                entry["env"] = env
            if spec.timeout_ms is not None:
                entry["timeout"] = spec.timeout_ms
            return entry, notes

        url = resolver.resolve_str(spec.url or "", resolve=resolve_secrets)
        headers = resolver.resolve_mapping(spec.headers, resolve=resolve_secrets) if spec.headers else {}
        url_key = "url" if spec.transport == "sse" else "httpUrl"
        entry = {url_key: url}
        if headers:
            entry["headers"] = headers
        if spec.timeout_ms is not None:
            entry["timeout"] = spec.timeout_ms
        return entry, notes

    def parse_server(self, name: str, raw: dict[str, Any]) -> ServerSpec | None:
        timeout_ms = int(raw["timeout"]) if isinstance(raw.get("timeout"), (int, float)) else None
        if raw.get("httpUrl"):
            return ServerSpec(
                transport="http",
                url=str(raw["httpUrl"]),
                headers={str(k): str(v) for k, v in raw.get("headers", {}).items()},
                timeout_ms=timeout_ms,
            )
        if raw.get("url"):
            return ServerSpec(
                transport="sse",
                url=str(raw["url"]),
                headers={str(k): str(v) for k, v in raw.get("headers", {}).items()},
                timeout_ms=timeout_ms,
            )
        if raw.get("command"):
            return ServerSpec(
                transport="stdio",
                command=str(raw["command"]),
                args=[str(a) for a in raw.get("args", [])],
                cwd=str(raw["cwd"]) if raw.get("cwd") else None,
                env={str(k): str(v) for k, v in raw.get("env", {}).items()},
                timeout_ms=timeout_ms,
            )
        return None


class GeminiCliAdapter(_HttpUrlSettingsAdapter):
    """Adapter for Google Gemini CLI (`~/.gemini/settings.json` and `.gemini/settings.json`)."""

    id = "gemini-cli"
    display_name = "Gemini CLI"
    cli_binaries = ("gemini",)
    capabilities = AdapterCapabilities(
        supports_user_scope=True,
        supports_project_scope=True,
        supports_stdio=True,
        supports_http=True,
        supports_sse=True,
        supports_env_expansion=True,
        format="json",
        mixed_state_file=True,
        category="cli",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        return (home or Path.home()) / ".gemini" / "settings.json"

    def default_project_path(self, project_dir: Path) -> Path:
        return project_dir / ".gemini" / "settings.json"


class QwenCodeAdapter(_HttpUrlSettingsAdapter):
    """Adapter for Qwen Code CLI (`~/.qwen/settings.json` and `.qwen/settings.json`)."""

    id = "qwen-code"
    display_name = "Qwen Code"
    cli_binaries = ("qwen",)
    capabilities = AdapterCapabilities(
        supports_user_scope=True,
        supports_project_scope=True,
        supports_stdio=True,
        supports_http=True,
        supports_sse=True,
        supports_env_expansion=True,
        format="json",
        mixed_state_file=True,
        category="cli",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        return (home or Path.home()) / ".qwen" / "settings.json"

    def default_project_path(self, project_dir: Path) -> Path:
        return project_dir / ".qwen" / "settings.json"


class CopilotCliAdapter(JsonHarnessAdapter):
    """Adapter for GitHub Copilot CLI (`~/.copilot/mcp-config.json` and `.mcp.json`)."""

    id = "copilot-cli"
    display_name = "GitHub Copilot CLI"
    cli_binaries = ("copilot",)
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
        category="cli",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        return (home or Path.home()) / ".copilot" / "mcp-config.json"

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
        if spec.transport == "stdio":
            entry: dict[str, Any] = {
                "type": "stdio",
                "command": spec.command,
                "args": [resolver.resolve_str(a, resolve=resolve_secrets) for a in spec.args],
            }
            if spec.env:
                entry["env"] = resolver.resolve_mapping(spec.env, resolve=resolve_secrets)
            return entry, []

        entry = {
            "type": spec.transport,
            "url": resolver.resolve_str(spec.url or "", resolve=resolve_secrets),
        }
        if spec.headers:
            entry["headers"] = resolver.resolve_mapping(spec.headers, resolve=resolve_secrets)
        return entry, []

    def parse_server(self, name: str, raw: dict[str, Any]) -> ServerSpec | None:
        if raw.get("command"):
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


class AmpAdapter(JsonHarnessAdapter):
    """Adapter for Sourcegraph Amp (`~/.config/amp/settings.json` and `.amp/settings.json`, key `amp.mcpServers`)."""

    id = "amp"
    display_name = "Sourcegraph Amp"
    cli_binaries = ("amp",)
    json_key_path = ("amp.mcpServers",)
    capabilities = AdapterCapabilities(
        supports_user_scope=True,
        supports_project_scope=True,
        supports_stdio=True,
        supports_http=True,
        supports_sse=True,
        supports_env_expansion=False,
        format="json",
        mixed_state_file=True,
        category="cli",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        return (home or Path.home()) / ".config" / "amp" / "settings.json"

    def default_project_path(self, project_dir: Path) -> Path:
        return project_dir / ".amp" / "settings.json"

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
        if raw.get("command"):
            return ServerSpec(
                transport="stdio",
                command=str(raw["command"]),
                args=[str(a) for a in raw.get("args", [])],
                env={str(k): str(v) for k, v in raw.get("env", {}).items()},
            )
        if raw.get("url"):
            return ServerSpec(
                transport="http",
                url=str(raw["url"]),
                headers={str(k): str(v) for k, v in raw.get("headers", {}).items()},
            )
        return None


class FactoryAdapter(JsonHarnessAdapter):
    """Adapter for Factory Droid (`~/.factory/mcp.json` and `.factory/mcp.json`)."""

    id = "factory"
    display_name = "Factory Droid"
    cli_binaries = ("droid",)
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
        category="cli",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        return (home or Path.home()) / ".factory" / "mcp.json"

    def default_project_path(self, project_dir: Path) -> Path:
        return project_dir / ".factory" / "mcp.json"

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
                "args": [resolver.resolve_str(a, resolve=resolve_secrets) for a in spec.args],
                "disabled": False,
            }
            if spec.env:
                entry["env"] = resolver.resolve_mapping(spec.env, resolve=resolve_secrets)
            return entry, []

        entry = {
            "type": spec.transport,
            "url": resolver.resolve_str(spec.url or "", resolve=resolve_secrets),
            "disabled": False,
        }
        if spec.headers:
            entry["headers"] = resolver.resolve_mapping(spec.headers, resolve=resolve_secrets)
        return entry, []

    def parse_server(self, name: str, raw: dict[str, Any]) -> ServerSpec | None:
        if raw.get("command"):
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


class AmazonQAdapter(JsonHarnessAdapter):
    """Adapter for Amazon Q Developer CLI (`~/.aws/amazonq/mcp.json` and `.amazonq/mcp.json`)."""

    id = "amazon-q"
    display_name = "Amazon Q Developer"
    cli_binaries = ("q",)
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
        category="cli",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        return (home or Path.home()) / ".aws" / "amazonq" / "mcp.json"

    def default_project_path(self, project_dir: Path) -> Path:
        return project_dir / ".amazonq" / "mcp.json"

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
        entry = {"type": spec.transport, "url": url}
        if headers:
            entry["headers"] = headers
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
            return ServerSpec(
                transport="sse" if str(raw.get("type", "")).lower() == "sse" else "http",
                url=str(raw["url"]),
                headers={str(k): str(v) for k, v in raw.get("headers", {}).items()},
            )
        return None


class AugmentAdapter(JsonHarnessAdapter):
    """Adapter for Augment Code / Auggie CLI (`~/.augment/settings.json`)."""

    id = "augment"
    display_name = "Augment / Auggie"
    cli_binaries = ("auggie",)
    json_key_path = ("mcpServers",)
    capabilities = AdapterCapabilities(
        supports_user_scope=True,
        supports_project_scope=False,
        supports_stdio=True,
        supports_http=True,
        supports_sse=True,
        supports_env_expansion=False,
        format="json",
        mixed_state_file=True,
        category="cli",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        return (home or Path.home()) / ".augment" / "settings.json"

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
        entry = {"type": spec.transport, "url": url}
        if headers:
            entry["headers"] = headers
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
            return ServerSpec(
                transport="sse" if str(raw.get("type", "")).lower() == "sse" else "http",
                url=str(raw["url"]),
                headers={str(k): str(v) for k, v in raw.get("headers", {}).items()},
            )
        return None


class CrushAdapter(JsonHarnessAdapter):
    """Adapter for Charmbracelet Crush (`~/.config/crush/crush.json` and `.crush.json`, key `mcp`)."""

    id = "crush"
    display_name = "Charm Crush"
    cli_binaries = ("crush",)
    json_key_path = ("mcp",)
    top_level_defaults = {"$schema": "https://charm.land/crush.json"}
    capabilities = AdapterCapabilities(
        supports_user_scope=True,
        supports_project_scope=True,
        supports_stdio=True,
        supports_http=True,
        supports_sse=True,
        supports_env_expansion=True,
        format="json",
        mixed_state_file=True,
        category="cli",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        return (home or Path.home()) / ".config" / "crush" / "crush.json"

    def default_project_path(self, project_dir: Path) -> Path:
        return project_dir / ".crush.json"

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
                "args": [resolver.resolve_str(a, resolve=resolve_secrets) for a in spec.args],
            }
            if spec.env:
                entry["env"] = resolver.resolve_mapping(spec.env, resolve=resolve_secrets)
            return entry, []

        entry = {
            "type": spec.transport,
            "url": resolver.resolve_str(spec.url or "", resolve=resolve_secrets),
        }
        if spec.headers:
            entry["headers"] = resolver.resolve_mapping(spec.headers, resolve=resolve_secrets)
        return entry, []

    def parse_server(self, name: str, raw: dict[str, Any]) -> ServerSpec | None:
        if raw.get("command"):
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


class KimiAdapter(JsonHarnessAdapter):
    """Adapter for Kimi Code CLI (`~/.kimi-code/mcp.json` and `.kimi-code/mcp.json`)."""

    id = "kimi"
    display_name = "Kimi Code CLI"
    cli_binaries = ("kimi",)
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
        category="cli",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        return (home or Path.home()) / ".kimi-code" / "mcp.json"

    def default_project_path(self, project_dir: Path) -> Path:
        return project_dir / ".kimi-code" / "mcp.json"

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
        entry = {
            "transport": spec.transport,
            "url": url,
        }
        if headers:
            entry["headers"] = headers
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
            t = str(raw.get("transport") or raw.get("type") or "http").lower()
            return ServerSpec(
                transport="sse" if t == "sse" else "http",
                url=str(raw["url"]),
                headers={str(k): str(v) for k, v in raw.get("headers", {}).items()},
            )
        return None
