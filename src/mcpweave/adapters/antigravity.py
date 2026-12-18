"""Google Antigravity harness adapter (`~/.gemini/config/mcp_config.json`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcpweave.adapters.base import (
    AdapterCapabilities,
    build_mcp_remote_bridge,
    check_unexpanded_env_warning,
    safe_exists,
)
from mcpweave.adapters.json_base import JsonHarnessAdapter
from mcpweave.core.models import CompatibilityNote, Scope, ServerSpec, TargetConfig
from mcpweave.core.secrets import SecretResolver


class AntigravityAdapter(JsonHarnessAdapter):
    """Adapter for Google Antigravity (`~/.gemini/config/mcp_config.json`)."""

    id = "antigravity"
    display_name = "Google Antigravity"
    cli_binaries = ("agy",)
    json_key_path = ("mcpServers",)
    capabilities = AdapterCapabilities(
        supports_user_scope=True,
        supports_project_scope=False,
        supports_stdio=True,
        supports_http=True,
        supports_sse=False,
        supports_env_expansion=False,
        format="json",
        mixed_state_file=False,
        category="ide",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        base_home = home or Path.home()
        primary = base_home / ".gemini" / "config" / "mcp_config.json"
        legacy = base_home / ".gemini" / "antigravity" / "mcp_config.json"
        if not safe_exists(primary) and safe_exists(legacy):
            return legacy
        return primary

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

        if spec.transport == "sse":
            if not target_cfg.bridge_unsupported_transports:
                notes.append(
                    CompatibilityNote(
                        level="warning",
                        target=self.id,
                        server=name,
                        message=(
                            f"Skipped legacy SSE server '{name}' for Antigravity (unsupported natively; "
                            "set bridge_unsupported_transports: true to bridge via mcp-remote)."
                        ),
                    )
                )
                return None, notes
            notes.append(
                CompatibilityNote(
                    level="info",
                    target=self.id,
                    server=name,
                    message=(
                        f"Bridged legacy SSE server '{name}' via `npx -y mcp-remote` because "
                        "Antigravity only supports Streamable HTTP natively."
                    ),
                )
            )
            return build_mcp_remote_bridge(url, headers), notes

        # Streamable HTTP
        url_key = "serverUrl" if target_cfg.options.get("use_legacy_server_url") else "url"
        entry = {url_key: url}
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
        url = raw.get("url") or raw.get("serverUrl")
        if url:
            return ServerSpec(
                transport="http",
                url=str(url),
                headers={str(k): str(v) for k, v in raw.get("headers", {}).items()},
            )
        return None
