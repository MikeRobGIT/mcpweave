"""Canonical Pydantic v2 models for mcpweave."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

TransportType = Literal["stdio", "http", "sse"]
Scope = Literal["user", "project"]
NoteLevel = Literal["info", "warning", "error"]


class ServerOverride(BaseModel):
    """Per-harness field overrides for a canonical server definition."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    transport: TransportType | None = None
    command: str | None = None
    args: list[str] | None = None
    cwd: str | None = None
    env: dict[str, str] | None = None
    url: str | None = None
    headers: dict[str, str] | None = None
    timeout_ms: int | None = None


class ServerSpec(BaseModel):
    """Canonical MCP server definition (single source of truth)."""

    model_config = ConfigDict(extra="forbid")

    transport: TransportType | None = None
    enabled: bool = True
    description: str | None = None

    # Stdio transport fields
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    cwd: str | None = None
    env: dict[str, str] = Field(default_factory=dict)

    # Remote HTTP / SSE transport fields
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)

    # Common optional metadata
    timeout_ms: int | None = None

    # Scoping & per-harness controls
    profiles: list[str] = Field(default_factory=list)
    only: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    overrides: dict[str, ServerOverride] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_transport(self) -> ServerSpec:
        if self.transport is None:
            if self.command is not None:
                self.transport = "stdio"
            elif self.url is not None:
                self.transport = "http"
            else:
                raise ValueError("ServerSpec must define either 'command' (stdio) or 'url' (http/sse).")

        if self.transport == "stdio":
            if not self.command:
                raise ValueError("Stdio server requires a non-empty 'command'.")
            if self.url:
                raise ValueError("Stdio server cannot specify 'url'.")
        else:
            if not self.url:
                raise ValueError(f"Remote '{self.transport}' server requires a non-empty 'url'.")
            if self.command:
                raise ValueError(f"Remote '{self.transport}' server cannot specify 'command'.")

        if self.only and self.exclude:
            overlap = set(self.only) & set(self.exclude)
            if overlap:
                raise ValueError(f"Targets cannot appear in both 'only' and 'exclude': {sorted(overlap)}")

        return self

    def applies_to(self, target_id: str, profile: str | None = None) -> bool:
        """Return True if this server should be compiled for `target_id` and `profile`."""
        override = self.overrides.get(target_id)
        effective_enabled = override.enabled if (override and override.enabled is not None) else self.enabled
        if not effective_enabled:
            return False

        if profile and self.profiles and profile not in self.profiles:
            return False

        if self.only and target_id not in self.only:
            return False
        if target_id in self.exclude:
            return False
        return True

    def resolved_for_target(self, target_id: str) -> ServerSpec:
        """Return a copy of this spec with per-target overrides merged."""
        override = self.overrides.get(target_id)
        if override is None:
            return self.model_copy(deep=True)

        data = self.model_dump()
        if override.enabled is not None:
            data["enabled"] = override.enabled
        if override.transport is not None:
            data["transport"] = override.transport
        if override.command is not None:
            data["command"] = override.command
        if override.args is not None:
            data["args"] = list(override.args)
        if override.cwd is not None:
            data["cwd"] = override.cwd
        if override.env is not None:
            merged_env = dict(data["env"])
            merged_env.update(override.env)
            data["env"] = merged_env
        if override.url is not None:
            data["url"] = override.url
        if override.headers is not None:
            merged_headers = dict(data["headers"])
            merged_headers.update(override.headers)
            data["headers"] = merged_headers
        if override.timeout_ms is not None:
            data["timeout_ms"] = override.timeout_ms

        return ServerSpec.model_validate(data)

    def canonical_signature(self) -> dict[str, Any]:
        """Normalized signature for comparing server definitions across harnesses."""
        base: dict[str, Any] = {"transport": self.transport}
        if self.transport == "stdio":
            base["command"] = self.command
            base["args"] = list(self.args)
            if self.cwd:
                base["cwd"] = self.cwd
            if self.env:
                base["env"] = dict(sorted(self.env.items()))
        else:
            base["url"] = self.url
            if self.headers:
                base["headers"] = dict(sorted(self.headers.items()))
        if self.timeout_ms is not None:
            base["timeout_ms"] = self.timeout_ms
        return base


class TargetConfig(BaseModel):
    """Per-harness target configuration in mcpweave.yaml."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    path: str | None = None
    resolve_secrets: bool | None = None
    bridge_unsupported_transports: bool = True
    options: dict[str, Any] = Field(default_factory=dict)


class WeaveSettings(BaseModel):
    """Global settings for mcpweave."""

    model_config = ConfigDict(extra="forbid")

    default_profile: str | None = None
    env_file: str | None = None
    resolve_secrets: bool = False
    backup_keep: int = 20


class WeaveConfig(BaseModel):
    """Root canonical configuration model (servers.yaml / .mcpweave.yaml)."""

    model_config = ConfigDict(extra="forbid")

    version: int = 1
    settings: WeaveSettings = Field(default_factory=WeaveSettings)
    targets: dict[str, TargetConfig] = Field(default_factory=dict)
    servers: dict[str, ServerSpec] = Field(default_factory=dict)


class CompatibilityNote(BaseModel):
    """Compatibility note, warning, or error produced during compilation or sync."""

    level: NoteLevel
    target: str
    server: str | None = None
    message: str


class FileSyncPlan(BaseModel):
    """Planned surgical update for a single physical target configuration file."""

    path: str
    targets: list[str]
    exists: bool
    managed_servers: list[str] = Field(default_factory=list)
    added: list[str] = Field(default_factory=list)
    updated: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    unchanged: list[str] = Field(default_factory=list)
    unmanaged_preserved: list[str] = Field(default_factory=list)
    drifted_servers: list[str] = Field(default_factory=list)
    changed: bool = False
    diff_redacted: str = ""
    contains_resolved_secrets: bool = False
    notes: list[CompatibilityNote] = Field(default_factory=list)

    # Excluded from JSON output by default so secrets are never leaked via --json
    new_content: str = Field(default="", exclude=True)
    server_hashes: dict[str, str] = Field(default_factory=dict, exclude=True)


class SyncResult(BaseModel):
    """Structured result returned by SyncEngine.sync()."""

    scope: Scope
    dry_run: bool
    applied: bool
    backup_id: str | None = None
    plans: list[FileSyncPlan] = Field(default_factory=list)
    notes: list[CompatibilityNote] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class TargetStatus(BaseModel):
    """Status snapshot for a single harness target."""

    target: str
    display_name: str
    path: str
    enabled: bool
    installed: bool
    file_exists: bool
    managed_servers: list[str] = Field(default_factory=list)
    unmanaged_servers: list[str] = Field(default_factory=list)
    pending_added: list[str] = Field(default_factory=list)
    pending_updated: list[str] = Field(default_factory=list)
    pending_removed: list[str] = Field(default_factory=list)
    drifted_servers: list[str] = Field(default_factory=list)
    in_sync: bool = True


class StatusReport(BaseModel):
    """Overall sync status across all enabled harnesses."""

    scope: Scope
    config_path: str
    targets: list[TargetStatus] = Field(default_factory=list)


class AdoptConflict(BaseModel):
    """Conflict detected when the same server name differs across harnesses."""

    server_name: str
    sources: dict[str, dict[str, Any]]
    chosen_source: str


class DiscoveredServer(BaseModel):
    """Cross-harness inventory entry for a single MCP server name."""

    name: str
    sources: dict[str, ServerSpec]
    present_in: list[str]
    missing_from: list[str] = Field(default_factory=list)
    has_conflict: bool = False
    recommended_source: str
    already_configured: bool = False
    source_origins: dict[str, list[str]] = Field(default_factory=dict)


class DuplicateGroup(BaseModel):
    """Group of discovered servers that look like duplicates (same normalized name or endpoint)."""

    reason: Literal["similar_name", "same_endpoint"]
    server_names: list[str]


class DiscoveryReport(BaseModel):
    """Read-only inventory of all MCP servers currently defined across harnesses."""

    scope: Scope
    config_path: str
    scanned_targets: list[str] = Field(default_factory=list)
    installed_targets: list[str] = Field(default_factory=list)
    harness_server_counts: dict[str, int] = Field(default_factory=dict)
    possible_duplicates: list[DuplicateGroup] = Field(default_factory=list)
    servers: list[DiscoveredServer] = Field(default_factory=list)


class AdoptReport(BaseModel):
    """Result of adopting existing servers from local harness configs."""

    scope: Scope
    config_path: str
    scanned_targets: list[str] = Field(default_factory=list)
    imported: dict[str, list[str]] = Field(default_factory=dict)
    skipped_existing: list[str] = Field(default_factory=list)
    conflicts: list[AdoptConflict] = Field(default_factory=list)
    written: bool = False


class DoctorCheck(BaseModel):
    """Individual diagnostic check result from `mcpweave doctor`."""

    check: str
    status: Literal["ok", "warn", "fail"]
    message: str
    target: str | None = None
    server: str | None = None


class DoctorReport(BaseModel):
    """Full diagnostic report from `mcpweave doctor`."""

    scope: Scope
    config_path: str
    checks: list[DoctorCheck] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(c.status != "fail" for c in self.checks)


class FileDeletePlan(BaseModel):
    """Planned surgical removal of server entries from a single physical config file."""

    path: str
    targets: list[str]
    removed_servers: list[str] = Field(default_factory=list)
    removed_locations: list[str] = Field(default_factory=list)
    changed: bool = False
    diff_redacted: str = ""

    new_content: str = Field(default="", exclude=True)


class DeleteResult(BaseModel):
    """Structured result returned by SyncEngine.delete_servers()."""

    scope: Scope
    dry_run: bool
    applied: bool
    requested_servers: list[str] = Field(default_factory=list)
    removed_from_registry: list[str] = Field(default_factory=list)
    backup_id: str | None = None
    plans: list[FileDeletePlan] = Field(default_factory=list)
    not_found: list[str] = Field(default_factory=list)
