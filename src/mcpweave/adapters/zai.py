"""Z.ai ZCode harness adapter (`~/.zcode/cli/config.json` and `.zcode/config.json`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcpweave.adapters.base import AdapterCapabilities, check_unexpanded_env_warning, safe_exists
from mcpweave.adapters.json_base import JsonHarnessAdapter
from mcpweave.core.models import CompatibilityNote, Scope, ServerSpec, TargetConfig
from mcpweave.core.secrets import SecretResolver


class ZaiAdapter(JsonHarnessAdapter):
    """Adapter for Z.ai ZCode (`~/.zcode/cli/config.json`, project `.zcode/config.json`)."""

    id = "zai"
    display_name = "Z.ai ZCode"
    cli_binaries = ("zcode",)
    json_key_path = ("mcp", "servers")
    capabilities = AdapterCapabilities(
        supports_user_scope=True,
        supports_project_scope=True,
        supports_stdio=True,
        supports_http=True,
        supports_sse=True,
        supports_env_expansion=False,
        format="json",
        mixed_state_file=True,
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        base_home = home or Path.home()
        primary = base_home / ".zcode" / "cli" / "config.json"
        v2 = base_home / ".zcode" / "v2" / "config.json"
        if not safe_exists(primary) and safe_exists(v2):
            return v2
        return primary

    def default_project_path(self, project_dir: Path) -> Path:
        return project_dir / ".zcode" / "config.json"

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
                "type": "stdio",
                "command": spec.command,
                "args": [resolver.resolve_str(a, resolve=resolve_secrets) for a in spec.args],
            }
            if env:
                entry["env"] = env
        else:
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
            entry = {
                "type": spec.transport,
                "server_url": url,
            }
            if headers:
                entry["headers"] = headers

        if spec.timeout_ms is not None:
            entry["timeout"] = spec.timeout_ms

        return entry, notes

    def parse_server(self, name: str, raw: dict[str, Any]) -> ServerSpec | None:
        raw_type = str(raw.get("type", "")).lower()
        timeout_ms = int(raw["timeout"]) if isinstance(raw.get("timeout"), (int, float)) else None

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
            )

        url = raw.get("server_url") or raw.get("url")
        if url:
            transport = "sse" if raw_type == "sse" else "http"
            return ServerSpec(
                transport=transport,
                url=str(url),
                headers={str(k): str(v) for k, v in raw.get("headers", {}).items()},
                timeout_ms=timeout_ms,
            )
        return None
