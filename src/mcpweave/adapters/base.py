"""Harness adapter base classes, capabilities, helpers, and plugin registry."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import shutil
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from mcpweave.core.models import CompatibilityNote, Scope, ServerSpec, TargetConfig
from mcpweave.core.secrets import SecretResolver, has_env_refs


@dataclass(frozen=True)
class AdapterCapabilities:
    """Declares what a harness natively supports."""

    supports_user_scope: bool = True
    supports_project_scope: bool = True
    supports_stdio: bool = True
    supports_http: bool = True
    supports_sse: bool = False
    supports_env_expansion: bool = False
    format: Literal["json", "toml", "yaml"] = "json"
    mixed_state_file: bool = False
    category: Literal["cli", "ide", "desktop", "extension"] = "cli"


def safe_exists(path: Path) -> bool:
    """Return True if `path` exists, returning False instead of raising on PermissionError/OSError."""
    try:
        return path.exists()
    except OSError:
        return False


def hash_server_entry(entry: dict[str, Any]) -> str:
    """Deterministic SHA-256 hash of a compiled native server entry for drift detection."""
    canonical = json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def build_mcp_remote_bridge(
    url: str,
    headers: dict[str, str],
) -> dict[str, Any]:
    """Build a stdio `npx -y mcp-remote` bridge entry for remote endpoints."""
    args: list[str] = ["-y", "mcp-remote", url]
    for key, val in headers.items():
        args.extend(["--header", f"{key}: {val}"])
    return {
        "command": "npx",
        "args": args,
    }


def check_unexpanded_env_warning(
    target_id: str,
    server_name: str,
    values: dict[str, str],
    *,
    supports_env_expansion: bool,
    resolve: bool,
) -> list[CompatibilityNote]:
    """Emit a clear warning if `${VAR}` remains unexpanded on a harness that lacks native expansion."""
    if supports_env_expansion or resolve:
        return []
    flagged = [k for k, v in values.items() if has_env_refs(v)]
    if not flagged:
        return []
    return [
        CompatibilityNote(
            level="warning",
            target=target_id,
            server=server_name,
            message=(
                f"Fields {flagged} contain ${{VAR}} placeholders, but '{target_id}' does not natively "
                f"expand env vars in config files. Pass --resolve-secrets or set resolve_secrets: true."
            ),
        )
    ]


class HarnessAdapter(ABC):
    """Abstract base class implemented by every AI coding harness adapter."""

    id: str
    display_name: str
    capabilities: AdapterCapabilities
    cli_binaries: tuple[str, ...] = ()

    @abstractmethod
    def default_user_path(self, home: Path | None = None) -> Path:
        """Return default user-scope config file path."""

    def default_project_path(self, project_dir: Path) -> Path | None:
        """Return default project-scope config file path, or None if unsupported."""
        return None

    def resolve_path(
        self,
        scope: Scope,
        target_cfg: TargetConfig,
        *,
        home: Path | None = None,
        project_dir: Path | None = None,
    ) -> Path | None:
        """Resolve the physical target config path for this adapter and scope."""
        if scope == "project" and not self.capabilities.supports_project_scope:
            return None
        if scope == "user" and not self.capabilities.supports_user_scope:
            return None

        if target_cfg.path:
            raw = Path(target_cfg.path).expanduser()
            if not raw.is_absolute() and scope == "project":
                root = (project_dir or Path.cwd()).expanduser().resolve()
                return (root / raw).resolve()
            return raw.resolve() if raw.is_absolute() else raw

        if scope == "project":
            root = (project_dir or Path.cwd()).expanduser().resolve()
            return self.default_project_path(root)
        return self.default_user_path(home=home)

    def is_installed(
        self,
        *,
        home: Path | None = None,
        target_cfg: TargetConfig | None = None,
    ) -> bool:
        """Best-effort detection of whether this harness is installed on the host."""
        cfg = target_cfg or TargetConfig()
        user_path = self.resolve_path("user", cfg, home=home)
        if user_path is not None:
            if safe_exists(user_path):
                return True
            parent = user_path.parent
            # Avoid treating $HOME itself as "installed" (e.g. ~/.claude.json)
            home_dir = (home or Path.home()).resolve()
            if parent.resolve() != home_dir and safe_exists(parent):
                return True
        return any(shutil.which(binary) is not None for binary in self.cli_binaries)

    @abstractmethod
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
        """Compile a canonical `ServerSpec` into this harness's native server entry."""

    @abstractmethod
    def read_raw_servers(self, text: str) -> dict[str, dict[str, Any]]:
        """Extract raw native server entries from existing config file text."""

    @abstractmethod
    def render_document(
        self,
        existing_text: str | None,
        compiled_servers: dict[str, dict[str, Any]],
        previously_managed: set[str],
        target_cfg: TargetConfig,
    ) -> tuple[str, list[str], dict[str, str]]:
        """
        Surgically merge `compiled_servers` into `existing_text`.

        Returns:
            (new_text, preserved_unmanaged_names, server_hashes)
        """

    @abstractmethod
    def parse_server(self, name: str, raw: dict[str, Any]) -> ServerSpec | None:
        """Parse a native server entry back into a canonical `ServerSpec` (for `adopt`)."""

    def discover_secondary_servers(
        self,
        scope: Scope,
        target_cfg: TargetConfig,
        *,
        home: Path | None = None,
        project_dir: Path | None = None,
        include_local_projects: bool = True,
    ) -> list[tuple[str, ServerSpec, str]]:
        """
        Optional hook returning extra `(server_name, ServerSpec, origin_label)` entries
        stored outside the primary top-level MCP map (for example, Claude Code's
        `~/.claude.json -> projects.<dir>.mcpServers` or enabled plugin `.mcp.json` files).
        """
        return []

    def remove_servers_from_document(
        self,
        existing_text: str,
        server_names: set[str],
        target_cfg: TargetConfig,
        *,
        include_secondary: bool = True,
        scope: Scope = "user",
        project_dir: Path | None = None,
    ) -> tuple[str, list[str], list[str]]:
        """
        Surgically delete `server_names` from `existing_text` (even if unmanaged by mcpweave).

        Returns:
            (new_text, removed_server_names, removed_location_labels)
        """
        raw = self.read_raw_servers(existing_text)
        to_remove = sorted(name for name in server_names if name in raw)
        if not to_remove:
            return existing_text, [], []
        # Default implementation uses render_document by marking only `to_remove` as previously_managed
        new_text, _, _ = self.render_document(
            existing_text,
            compiled_servers={},
            previously_managed=set(to_remove),
            target_cfg=target_cfg,
        )
        return new_text, to_remove, [f"{self.id}:{name}" for name in to_remove]


class AdapterRegistry:
    """Registry supporting built-in adapters and Python entry-point plugins (`mcpweave.adapters`)."""

    def __init__(self) -> None:
        self._adapters: dict[str, HarnessAdapter] = {}

    def register(self, adapter: HarnessAdapter) -> None:
        self._adapters[adapter.id] = adapter

    def get(self, target_id: str) -> HarnessAdapter:
        if target_id not in self._adapters:
            known = ", ".join(sorted(self._adapters))
            raise KeyError(f"Unknown harness target '{target_id}'. Registered targets: {known}")
        return self._adapters[target_id]

    def all(self) -> list[HarnessAdapter]:
        return list(self._adapters.values())

    def ids(self) -> list[str]:
        return list(self._adapters.keys())

    def load_entry_points(self) -> None:
        """Discover third-party or extension adapters registered via `mcpweave.adapters` entry points."""
        eps = importlib.metadata.entry_points(group="mcpweave.adapters")
        for ep in eps:
            if ep.name in self._adapters:
                continue
            cls = ep.load()
            instance = cls() if isinstance(cls, type) else cls
            if isinstance(instance, HarnessAdapter):
                self.register(instance)
