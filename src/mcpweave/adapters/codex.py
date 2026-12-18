"""OpenAI Codex CLI harness adapter (`~/.codex/config.toml` and `.codex/config.toml`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import tomlkit

from mcpweave.adapters.base import AdapterCapabilities, HarnessAdapter, hash_server_entry
from mcpweave.core.models import CompatibilityNote, Scope, ServerSpec, TargetConfig
from mcpweave.core.secrets import (
    SecretResolver,
    extract_bearer_env_var,
    extract_exact_env_var,
    has_env_refs,
)


def _to_plain_dict(obj: Any) -> Any:
    """Recursively convert tomlkit container types to standard Python primitives."""
    if isinstance(obj, dict):
        return {str(k): _to_plain_dict(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_to_plain_dict(v) for v in obj]
    return obj


class CodexAdapter(HarnessAdapter):
    """Lossless, comment-preserving TOML adapter for OpenAI Codex CLI."""

    id = "codex"
    display_name = "OpenAI Codex"
    cli_binaries = ("codex",)
    capabilities = AdapterCapabilities(
        supports_user_scope=True,
        supports_project_scope=True,
        supports_stdio=True,
        supports_http=True,
        supports_sse=True,
        supports_env_expansion=True,
        format="toml",
        mixed_state_file=True,
    )

    def default_user_path(self, home: Path | None = None) -> Path:
        return (home or Path.home()) / ".codex" / "config.toml"

    def default_project_path(self, project_dir: Path) -> Path:
        return project_dir / ".codex" / "config.toml"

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
        entry: dict[str, Any] = {}

        if spec.transport == "stdio":
            entry["command"] = spec.command
            if spec.args:
                entry["args"] = [resolver.resolve_str(a, resolve=resolve_secrets) for a in spec.args]
            if spec.cwd:
                entry["cwd"] = spec.cwd

            static_env: dict[str, str] = {}
            forwarded_env_vars: list[str] = []
            for key, raw_val in spec.env.items():
                exact_var = extract_exact_env_var(raw_val)
                if exact_var and exact_var == key and not resolve_secrets:
                    # Best practice in Codex: forward from shell environment without storing secrets in TOML
                    forwarded_env_vars.append(exact_var)
                else:
                    val = resolver.resolve_str(raw_val, resolve=resolve_secrets)
                    if not resolve_secrets and has_env_refs(val):
                        notes.append(
                            CompatibilityNote(
                                level="warning",
                                target=self.id,
                                server=name,
                                message=(
                                    f"Env key '{key}' uses interpolated placeholder '{raw_val}'. "
                                    "Codex only forwards matching env var names via `env_vars`; "
                                    "pass --resolve-secrets if a concrete value is required."
                                ),
                            )
                        )
                    static_env[key] = val

            if static_env:
                entry["env"] = static_env
            if forwarded_env_vars:
                entry["env_vars"] = sorted(forwarded_env_vars)
        else:
            entry["url"] = resolver.resolve_str(spec.url or "", resolve=resolve_secrets)
            http_headers: dict[str, str] = {}
            env_http_headers: dict[str, str] = {}

            for header_name, raw_val in spec.headers.items():
                if not resolve_secrets and header_name.lower() == "authorization":
                    bearer_var = extract_bearer_env_var(raw_val)
                    if bearer_var:
                        entry["bearer_token_env_var"] = bearer_var
                        continue

                exact_var = extract_exact_env_var(raw_val)
                if not resolve_secrets and exact_var:
                    env_http_headers[header_name] = exact_var
                    continue

                resolved_val = resolver.resolve_str(raw_val, resolve=resolve_secrets)
                http_headers[header_name] = resolved_val

            if http_headers:
                entry["http_headers"] = http_headers
            if env_http_headers:
                entry["env_http_headers"] = env_http_headers

        if spec.timeout_ms is not None:
            entry["tool_timeout_sec"] = max(1, round(spec.timeout_ms / 1000))

        return entry, notes

    def read_raw_servers(self, text: str) -> dict[str, dict[str, Any]]:
        if not text.strip():
            return {}
        doc = tomlkit.parse(text)
        mcp_servers = doc.get("mcp_servers")
        if not isinstance(mcp_servers, dict):
            return {}
        result: dict[str, dict[str, Any]] = {}
        for k, v in mcp_servers.items():
            if isinstance(v, dict):
                result[str(k)] = _to_plain_dict(v)
        return result

    def render_document(
        self,
        existing_text: str | None,
        compiled_servers: dict[str, dict[str, Any]],
        previously_managed: set[str],
        target_cfg: TargetConfig,
    ) -> tuple[str, list[str], dict[str, str]]:
        doc = tomlkit.parse(existing_text) if (existing_text and existing_text.strip()) else tomlkit.document()

        if "mcp_servers" not in doc:
            mcp_table = tomlkit.table(is_super_table=True)
            doc["mcp_servers"] = mcp_table
        else:
            mcp_table = doc["mcp_servers"]

        # Remove servers previously managed by mcpweave that are no longer active
        for old_name in list(mcp_table.keys()):
            if old_name in previously_managed and old_name not in compiled_servers:
                del mcp_table[old_name]

        preserved_unmanaged = sorted(
            str(name)
            for name in mcp_table.keys()
            if str(name) not in compiled_servers and str(name) not in previously_managed
        )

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
            mcp_table[name] = tbl
            server_hashes[name] = hash_server_entry(entry)

        rendered = tomlkit.dumps(doc)
        if rendered and not rendered.endswith("\n"):
            rendered += "\n"
        return rendered, preserved_unmanaged, server_hashes

    def parse_server(self, name: str, raw: dict[str, Any]) -> ServerSpec | None:
        timeout_ms: int | None = None
        if "tool_timeout_sec" in raw and isinstance(raw["tool_timeout_sec"], (int, float)):
            timeout_ms = int(raw["tool_timeout_sec"] * 1000)

        if "command" in raw:
            env: dict[str, str] = {str(k): str(v) for k, v in raw.get("env", {}).items()}
            for var in raw.get("env_vars", []):
                var_name = str(var)
                env.setdefault(var_name, f"${{{var_name}}}")
            return ServerSpec(
                transport="stdio",
                command=str(raw["command"]),
                args=[str(a) for a in raw.get("args", [])],
                cwd=str(raw["cwd"]) if raw.get("cwd") else None,
                env=env,
                timeout_ms=timeout_ms,
            )

        if "url" in raw:
            headers: dict[str, str] = {}
            for k, v in raw.get("http_headers", {}).items():
                headers[str(k)] = str(v)
            for k, v in raw.get("headers", {}).items():
                headers[str(k)] = str(v)
            for k, v in raw.get("env_http_headers", {}).items():
                headers[str(k)] = f"${{{v}}}"
            if raw.get("bearer_token_env_var"):
                headers["Authorization"] = f"Bearer ${{{raw['bearer_token_env_var']}}}"
            return ServerSpec(
                transport="http",
                url=str(raw["url"]),
                headers=headers,
                timeout_ms=timeout_ms,
            )

        return None
