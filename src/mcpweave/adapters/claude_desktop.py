"""Claude Desktop harness adapter (OS-aware `claude_desktop_config.json`)."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from mcpweave.adapters.base import (
    AdapterCapabilities,
    build_mcp_remote_bridge,
    check_unexpanded_env_warning,
)
from mcpweave.adapters.json_base import JsonHarnessAdapter
from mcpweave.core.models import CompatibilityNote, Scope, ServerSpec, TargetConfig
from mcpweave.core.secrets import SecretResolver


class ClaudeDesktopAdapter(JsonHarnessAdapter):
    """Adapter for Claude Desktop (`claude_desktop_config.json`)."""

    id = "claude-desktop"
    display_name = "Claude Desktop"
    json_key_path = ("mcpServers",)
    capabilities = AdapterCapabilities(
        supports_user_scope=True,
        supports_project_scope=False,
        supports_stdio=True,
        supports_http=False,
        supports_sse=False,
        supports_env_expansion=False,
        format="json",
        mixed_state_file=True,
        category="desktop",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        base_home = home or Path.home()
        if sys.platform == "darwin":
            return base_home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
        if sys.platform.startswith("win"):
            appdata = os.environ.get("APPDATA")
            root = Path(appdata) if (appdata and home is None) else (base_home / "AppData" / "Roaming")
            return root / "Claude" / "claude_desktop_config.json"
        return base_home / ".config" / "Claude" / "claude_desktop_config.json"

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
                    self.id,
                    name,
                    env,
                    supports_env_expansion=False,
                    resolve=resolve_secrets,
                )
            )
            entry: dict[str, Any] = {
                "command": spec.command,
                "args": [resolver.resolve_str(a, resolve=resolve_secrets) for a in spec.args],
            }
            if env:
                entry["env"] = env
            return entry, notes

        # Remote HTTP / SSE server -> bridge with mcp-remote when enabled
        if not target_cfg.bridge_unsupported_transports:
            notes.append(
                CompatibilityNote(
                    level="warning",
                    target=self.id,
                    server=name,
                    message=(
                        f"Skipped remote '{spec.transport}' server '{name}' for Claude Desktop "
                        "(set bridge_unsupported_transports: true to auto-bridge via mcp-remote)."
                    ),
                )
            )
            return None, notes

        url = resolver.resolve_str(spec.url or "", resolve=resolve_secrets)
        headers = resolver.resolve_mapping(spec.headers, resolve=resolve_secrets) if spec.headers else {}
        notes.extend(
            check_unexpanded_env_warning(
                self.id,
                name,
                headers,
                supports_env_expansion=False,
                resolve=resolve_secrets,
            )
        )
        notes.append(
            CompatibilityNote(
                level="info",
                target=self.id,
                server=name,
                message=(
                    f"Bridged remote '{spec.transport}' server '{name}' via `npx -y mcp-remote` "
                    "for Claude Desktop JSON compatibility."
                ),
            )
        )
        return build_mcp_remote_bridge(url, headers), notes

    def parse_server(self, name: str, raw: dict[str, Any]) -> ServerSpec | None:
        cmd = raw.get("command")
        if not cmd:
            return None
        return ServerSpec(
            transport="stdio",
            command=str(cmd),
            args=[str(a) for a in raw.get("args", [])],
            env={str(k): str(v) for k, v in raw.get("env", {}).items()},
        )
