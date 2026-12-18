"""Block Goose harness adapter (`~/.config/goose/config.yaml`, `extensions:` map)."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from mcpweave.adapters.base import AdapterCapabilities, check_unexpanded_env_warning
from mcpweave.adapters.yaml_base import YamlDictHarnessAdapter
from mcpweave.core.models import CompatibilityNote, Scope, ServerSpec, TargetConfig
from mcpweave.core.secrets import SecretResolver


class GooseAdapter(YamlDictHarnessAdapter):
    """Adapter for Block Goose (`~/.config/goose/config.yaml`, YAML `extensions:`)."""

    id = "goose"
    display_name = "Goose (Block)"
    cli_binaries = ("goose",)
    yaml_key = "extensions"
    capabilities = AdapterCapabilities(
        supports_user_scope=True,
        supports_project_scope=False,
        supports_stdio=True,
        supports_http=True,
        supports_sse=True,
        supports_env_expansion=False,
        format="yaml",
        mixed_state_file=True,
        category="cli",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        base_home = home or Path.home()
        if sys.platform.startswith("win"):
            appdata = os.environ.get("APPDATA")
            root = Path(appdata) if (appdata and home is None) else (base_home / "AppData" / "Roaming")
            return root / "Block" / "goose" / "config" / "config.yaml"
        return base_home / ".config" / "goose" / "config.yaml"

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
        timeout_sec = max(1, round(spec.timeout_ms / 1000)) if spec.timeout_ms is not None else 300

        if spec.transport == "stdio":
            envs = resolver.resolve_mapping(spec.env, resolve=resolve_secrets) if spec.env else {}
            notes.extend(
                check_unexpanded_env_warning(
                    self.id, name, envs, supports_env_expansion=False, resolve=resolve_secrets
                )
            )
            entry: dict[str, Any] = {
                "name": name,
                "type": "stdio",
                "enabled": True,
                "cmd": spec.command,
                "args": [resolver.resolve_str(a, resolve=resolve_secrets) for a in spec.args],
                "envs": envs,
                "timeout": timeout_sec,
            }
            if spec.description:
                entry["description"] = spec.description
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
            "type": "sse" if spec.transport == "sse" else "streamable_http",
            "enabled": True,
            "uri": url,
            "timeout": timeout_sec,
        }
        if headers:
            entry["headers"] = headers
        if spec.description:
            entry["description"] = spec.description
        return entry, notes

    def parse_server(self, name: str, raw: dict[str, Any]) -> ServerSpec | None:
        raw_type = str(raw.get("type", "")).lower()
        # Skip Goose's built-in non-MCP extensions (e.g. `type: builtin`)
        if raw_type == "builtin":
            return None
        timeout_ms = int(raw["timeout"] * 1000) if isinstance(raw.get("timeout"), (int, float)) else None
        description = str(raw["description"]) if raw.get("description") else None

        if raw_type == "stdio" or raw.get("cmd"):
            cmd = raw.get("cmd")
            if not cmd:
                return None
            return ServerSpec(
                transport="stdio",
                command=str(cmd),
                args=[str(a) for a in raw.get("args", [])],
                env={str(k): str(v) for k, v in (raw.get("envs") or {}).items()},
                timeout_ms=timeout_ms,
                description=description,
            )

        uri = raw.get("uri") or raw.get("url")
        if uri:
            return ServerSpec(
                transport="sse" if raw_type == "sse" else "http",
                url=str(uri),
                headers={str(k): str(v) for k, v in (raw.get("headers") or {}).items()},
                timeout_ms=timeout_ms,
                description=description,
            )
        return None
