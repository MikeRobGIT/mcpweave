"""OpenCode harness adapter (`~/.config/opencode/opencode.json` and `opencode.json`)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from mcpweave.adapters.base import AdapterCapabilities, safe_exists
from mcpweave.adapters.json_base import JsonHarnessAdapter
from mcpweave.core.models import CompatibilityNote, Scope, ServerSpec, TargetConfig
from mcpweave.core.secrets import ENV_REF_PATTERN, SecretResolver

_OPENCODE_ENV_PATTERN = re.compile(r"\{env:([A-Za-z_][A-Za-z0-9_]*)\}")


def _to_opencode_env(value: str) -> str:
    """Convert canonical `${VAR}` into OpenCode's native `{env:VAR}` syntax."""
    def _sub(match: re.Match[str]) -> str:
        var = match.group(1)
        default = match.group(2)
        if default is not None:
            return match.group(0)
        return f"{{env:{var}}}"
    return ENV_REF_PATTERN.sub(_sub, value)


def _from_opencode_env(value: str) -> str:
    """Convert OpenCode's `{env:VAR}` back into canonical `${VAR}`."""
    return _OPENCODE_ENV_PATTERN.sub(r"${\1}", value)


class OpenCodeAdapter(JsonHarnessAdapter):
    """Adapter for OpenCode (`~/.config/opencode/opencode.json`, project `opencode.json`)."""

    id = "opencode"
    display_name = "OpenCode"
    cli_binaries = ("opencode",)
    json_key_path = ("mcp",)
    top_level_defaults = {"$schema": "https://opencode.ai/config.json"}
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

    def resolve_key_path(self, doc: dict[str, Any]) -> tuple[str, ...]:
        """Support both OpenCode v1 (`mcp.<name>`) and v2 (`mcp.servers.<name>`)."""
        mcp = doc.get("mcp")
        if isinstance(mcp, dict) and isinstance(mcp.get("servers"), dict):
            return ("mcp", "servers")
        return ("mcp",)

    def default_user_path(self, home: Path | None = None) -> Path:
        base_home = home or Path.home()
        json_path = base_home / ".config" / "opencode" / "opencode.json"
        jsonc_path = base_home / ".config" / "opencode" / "opencode.jsonc"
        if not safe_exists(json_path) and safe_exists(jsonc_path):
            return jsonc_path
        return json_path

    def default_project_path(self, project_dir: Path) -> Path:
        return project_dir / "opencode.json"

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
            cmd_list = [spec.command or ""] + [
                resolver.resolve_str(a, resolve=True) if resolve_secrets else _to_opencode_env(a)
                for a in spec.args
            ]
            entry: dict[str, Any] = {
                "type": "local",
                "command": cmd_list,
                "enabled": True,
            }
            if spec.env:
                entry["environment"] = (
                    resolver.resolve_mapping(spec.env, resolve=True)
                    if resolve_secrets
                    else {k: _to_opencode_env(v) for k, v in spec.env.items()}
                )
            if spec.cwd:
                entry["cwd"] = spec.cwd
            if spec.timeout_ms is not None:
                entry["timeout"] = spec.timeout_ms
            return entry, []

        url = resolver.resolve_str(spec.url or "", resolve=True) if resolve_secrets else _to_opencode_env(spec.url or "")
        entry = {
            "type": "remote",
            "url": url,
            "enabled": True,
        }
        if spec.headers:
            entry["headers"] = (
                resolver.resolve_mapping(spec.headers, resolve=True)
                if resolve_secrets
                else {k: _to_opencode_env(v) for k, v in spec.headers.items()}
            )
        if spec.timeout_ms is not None:
            entry["timeout"] = spec.timeout_ms
        return entry, []

    def parse_server(self, name: str, raw: dict[str, Any]) -> ServerSpec | None:
        raw_type = str(raw.get("type", "")).lower()
        timeout_ms = int(raw["timeout"]) if isinstance(raw.get("timeout"), (int, float)) else None
        cmd = raw.get("command")
        if raw_type == "local" or isinstance(cmd, list):
            if not isinstance(cmd, list) or not cmd:
                return None
            env_obj = raw.get("environment") or raw.get("env") or {}
            return ServerSpec(
                transport="stdio",
                command=str(cmd[0]),
                args=[_from_opencode_env(str(a)) for a in cmd[1:]],
                cwd=str(raw["cwd"]) if raw.get("cwd") else None,
                env={str(k): _from_opencode_env(str(v)) for k, v in env_obj.items()},
                timeout_ms=timeout_ms,
            )
        url = raw.get("url")
        if url:
            return ServerSpec(
                transport="http",
                url=_from_opencode_env(str(url)),
                headers={str(k): _from_opencode_env(str(v)) for k, v in raw.get("headers", {}).items()},
                timeout_ms=timeout_ms,
            )
        return None
