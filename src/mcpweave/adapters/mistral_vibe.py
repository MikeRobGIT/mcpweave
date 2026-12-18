"""Mistral Vibe CLI harness adapter (`~/.vibe/config.toml` and `.vibe/config.toml`, `[[mcp_servers]]`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import tomlkit

from mcpweave.adapters.base import (
    AdapterCapabilities,
    HarnessAdapter,
    check_unexpanded_env_warning,
    hash_server_entry,
)
from mcpweave.core.models import CompatibilityNote, Scope, ServerSpec, TargetConfig
from mcpweave.core.secrets import SecretResolver, extract_bearer_env_var


def _to_plain(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _to_plain(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_to_plain(v) for v in obj]
    return obj


class MistralVibeAdapter(HarnessAdapter):
    """Lossless, comment-preserving TOML array-of-tables adapter for Mistral Vibe CLI."""

    id = "mistral-vibe"
    display_name = "Mistral Vibe CLI"
    cli_binaries = ("vibe",)
    capabilities = AdapterCapabilities(
        supports_user_scope=True,
        supports_project_scope=True,
        supports_stdio=True,
        supports_http=True,
        supports_sse=False,
        supports_env_expansion=False,
        format="toml",
        mixed_state_file=True,
        category="cli",
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        return (home or Path.home()) / ".vibe" / "config.toml"

    def default_project_path(self, project_dir: Path) -> Path:
        return project_dir / ".vibe" / "config.toml"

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
                "transport": "stdio",
                "command": spec.command,
                "args": [resolver.resolve_str(a, resolve=resolve_secrets) for a in spec.args],
            }
            if env:
                entry["env"] = env
            return entry, notes

        url = resolver.resolve_str(spec.url or "", resolve=resolve_secrets)
        entry = {
            "name": name,
            "transport": "streamable-http",
            "url": url,
        }
        headers: dict[str, str] = {}
        for hkey, hval in spec.headers.items():
            if not resolve_secrets and hkey.lower() == "authorization":
                bearer_var = extract_bearer_env_var(hval)
                if bearer_var:
                    entry["auth"] = {"type": "static", "api_key_env": bearer_var}
                    continue
            headers[hkey] = resolver.resolve_str(hval, resolve=resolve_secrets)

        if headers:
            notes.extend(
                check_unexpanded_env_warning(
                    self.id, name, headers, supports_env_expansion=False, resolve=resolve_secrets
                )
            )
            entry["headers"] = headers
        return entry, notes

    def read_raw_servers(self, text: str) -> dict[str, dict[str, Any]]:
        if not text.strip():
            return {}
        doc = tomlkit.parse(text)
        aot = doc.get("mcp_servers")
        if not isinstance(aot, list):
            return {}
        result: dict[str, dict[str, Any]] = {}
        for item in aot:
            if isinstance(item, dict) and item.get("name"):
                result[str(item["name"])] = _to_plain(item)
        return result

    def render_document(
        self,
        existing_text: str | None,
        compiled_servers: dict[str, dict[str, Any]],
        previously_managed: set[str],
        target_cfg: TargetConfig,
    ) -> tuple[str, list[str], dict[str, str]]:
        doc = tomlkit.parse(existing_text) if (existing_text and existing_text.strip()) else tomlkit.document()

        existing_aot = doc.get("mcp_servers")
        new_aot = tomlkit.aot()
        preserved_unmanaged: list[str] = []

        if isinstance(existing_aot, list):
            for item in existing_aot:
                if not isinstance(item, dict):
                    continue
                sname = str(item.get("name", ""))
                if sname in compiled_servers or sname in previously_managed:
                    continue
                new_aot.append(item)
                if sname:
                    preserved_unmanaged.append(sname)

        server_hashes: dict[str, str] = {}
        for name, entry in compiled_servers.items():
            tbl = tomlkit.table()
            for key, val in entry.items():
                if isinstance(val, dict):
                    inline = tomlkit.inline_table()
                    for ik, iv in val.items():
                        inline[ik] = iv
                    tbl[key] = inline
                else:
                    tbl[key] = val
            new_aot.append(tbl)
            server_hashes[name] = hash_server_entry(entry)

        if len(new_aot) > 0:
            doc["mcp_servers"] = new_aot
        elif "mcp_servers" in doc:
            del doc["mcp_servers"]

        rendered = tomlkit.dumps(doc)
        if rendered and not rendered.endswith("\n"):
            rendered += "\n"
        return rendered, sorted(preserved_unmanaged), server_hashes

    def parse_server(self, name: str, raw: dict[str, Any]) -> ServerSpec | None:
        transport = str(raw.get("transport", "")).lower()
        if transport == "stdio" or raw.get("command"):
            cmd = raw.get("command")
            if not cmd:
                return None
            return ServerSpec(
                transport="stdio",
                command=str(cmd),
                args=[str(a) for a in raw.get("args", [])],
                env={str(k): str(v) for k, v in (raw.get("env") or {}).items()},
            )
        if raw.get("url"):
            headers = {str(k): str(v) for k, v in (raw.get("headers") or {}).items()}
            auth = raw.get("auth")
            if isinstance(auth, dict) and auth.get("api_key_env"):
                headers["Authorization"] = f"Bearer ${{{auth['api_key_env']}}}"
            return ServerSpec(
                transport="http",
                url=str(raw["url"]),
                headers=headers,
            )
        return None
