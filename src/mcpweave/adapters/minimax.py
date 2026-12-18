"""MiniMax Code (`mcode`) harness adapter (`~/.minimax/mcp.json` and `.mcp.json`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcpweave.adapters.base import AdapterCapabilities
from mcpweave.adapters.json_base import JsonHarnessAdapter
from mcpweave.core.models import CompatibilityNote, Scope, ServerSpec, TargetConfig
from mcpweave.core.secrets import SecretResolver


class MiniMaxAdapter(JsonHarnessAdapter):
    """Adapter for MiniMax Code / `mcode` (`~/.minimax/mcp.json`, project `.mcp.json`)."""

    id = "minimax"
    display_name = "MiniMax Code (mcode)"
    cli_binaries = ("mcode", "minimax-code")
    json_key_path = ("mcpServers",)
    top_level_defaults = {"schemaVersion": 1}
    capabilities = AdapterCapabilities(
        supports_user_scope=True,
        supports_project_scope=True,
        supports_stdio=True,
        supports_http=True,
        supports_sse=True,
        supports_env_expansion=True,
        format="json",
        mixed_state_file=False,
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        return (home or Path.home()) / ".minimax" / "mcp.json"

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
        else:
            # In project scope `.mcp.json` is shared with Claude Code, which requires "http" (not "streamable-http").
            # Both MiniMax Code and Claude Code accept "http".
            http_type = "http" if scope == "project" else "streamable-http"
            if target_cfg.options.get("http_type"):
                http_type = str(target_cfg.options["http_type"])
            entry = {
                "type": "sse" if spec.transport == "sse" else http_type,
                "url": resolver.resolve_str(spec.url or "", resolve=resolve_secrets),
            }
            if spec.headers:
                entry["headers"] = resolver.resolve_mapping(spec.headers, resolve=resolve_secrets)

        if spec.timeout_ms is not None and scope == "user":
            entry["timeout"] = spec.timeout_ms
        if spec.description and scope == "user":
            entry["description"] = spec.description

        return entry, notes

    def parse_server(self, name: str, raw: dict[str, Any]) -> ServerSpec | None:
        raw_type = str(raw.get("type", "")).lower()
        timeout_ms = int(raw["timeout"]) if isinstance(raw.get("timeout"), (int, float)) else None
        description = str(raw["description"]) if raw.get("description") else None

        if "command" in raw or raw_type == "stdio":
            cmd = raw.get("command")
            if not cmd:
                return None
            return ServerSpec(
                transport="stdio",
                command=str(cmd),
                args=[str(a) for a in raw.get("args", [])],
                env={str(k): str(v) for k, v in raw.get("env", {}).items()},
                timeout_ms=timeout_ms,
                description=description,
            )

        url = raw.get("url")
        if url:
            transport = "sse" if raw_type == "sse" else "http"
            return ServerSpec(
                transport=transport,
                url=str(url),
                headers={str(k): str(v) for k, v in raw.get("headers", {}).items()},
                timeout_ms=timeout_ms,
                description=description,
            )
        return None
