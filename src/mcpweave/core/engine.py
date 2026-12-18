"""Core library-first SyncEngine powering CLI, watch mode, and future GUI/service frontends."""

from __future__ import annotations

import os
import re
import shutil
import stat
from collections import OrderedDict
from pathlib import Path
from typing import Any

from mcpweave.adapters import AdapterRegistry, HarnessAdapter, default_registry
from mcpweave.adapters.base import hash_server_entry, safe_exists
from mcpweave.core.backups import BackupManager, atomic_write_text
from mcpweave.core.config import (
    resolve_config_path,
    resolve_env_file,
    resolve_state_dir,
    save_config,
)
from mcpweave.core.diff import build_redacted_diff
from mcpweave.core.models import (
    AdoptConflict,
    AdoptReport,
    CompatibilityNote,
    DeleteResult,
    DiscoveredServer,
    DiscoveryReport,
    DoctorCheck,
    DoctorReport,
    DuplicateGroup,
    FileDeletePlan,
    FileSyncPlan,
    Scope,
    ServerSpec,
    StatusReport,
    SyncResult,
    TargetConfig,
    TargetStatus,
    WeaveConfig,
)
from mcpweave.core.secrets import SecretResolver, extract_env_vars
from mcpweave.core.state import StateStore

# Deterministic preference order when resolving identical-name conflicts during `adopt`
ADOPT_PRIORITY: tuple[str, ...] = (
    "claude-code",
    "codex",
    "antigravity",
    "cursor",
    "vscode",
    "opencode",
    "minimax",
    "zai",
    "gemini-cli",
    "windsurf",
    "zed",
    "claude-desktop",
)


class SyncEngine:
    """Orchestrates planning, syncing, drift detection, adoption, status, and diagnostics."""

    def __init__(
        self,
        registry: AdapterRegistry | None = None,
        *,
        home: Path | None = None,
    ) -> None:
        self.registry = registry or default_registry()
        self.home = home

    def _active_targets(
        self,
        config: WeaveConfig,
        *,
        scope: Scope,
        only_targets: list[str] | None = None,
    ) -> list[tuple[HarnessAdapter, TargetConfig]]:
        if only_targets:
            selected_ids = list(only_targets)
        elif config.targets:
            # When targets are explicitly configured, only sync targets listed as enabled
            selected_ids = [tid for tid in self.registry.ids() if tid in config.targets]
            for tid in config.targets:
                if tid not in selected_ids:
                    selected_ids.append(tid)
        else:
            selected_ids = self.registry.ids()

        result: list[tuple[HarnessAdapter, TargetConfig]] = []
        for tid in selected_ids:
            adapter = self.registry.get(tid)
            tcfg = config.targets.get(tid, TargetConfig())
            if not tcfg.enabled and not only_targets:
                continue
            if scope == "project" and not adapter.capabilities.supports_project_scope:
                continue
            if scope == "user" and not adapter.capabilities.supports_user_scope:
                continue
            result.append((adapter, tcfg))
        return result

    def plan(
        self,
        config: WeaveConfig,
        *,
        scope: Scope = "user",
        config_path: Path | None = None,
        state_dir: Path | None = None,
        project_dir: Path | None = None,
        profile: str | None = None,
        targets: list[str] | None = None,
        resolve_secrets: bool | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> tuple[list[FileSyncPlan], SecretResolver]:
        """Compute non-destructive surgical sync plans for every active target file."""
        cfg_path = resolve_config_path(scope, config_path=config_path, project_dir=project_dir)
        st_dir = state_dir or resolve_state_dir(scope, config_path=cfg_path, project_dir=project_dir)
        env_file = resolve_env_file(config, cfg_path)
        resolver = SecretResolver(env_file=env_file, extra_env=extra_env)
        state = StateStore(st_dir)

        effective_profile = profile if profile is not None else config.settings.default_profile
        active = self._active_targets(config, scope=scope, only_targets=targets)

        # Group adapters sharing the exact same physical file (e.g. project `.mcp.json` for claude-code & minimax)
        grouped: OrderedDict[Path, list[tuple[HarnessAdapter, TargetConfig]]] = OrderedDict()
        for adapter, tcfg in active:
            target_path = adapter.resolve_path(
                scope,
                tcfg,
                home=self.home,
                project_dir=project_dir,
            )
            if target_path is None:
                continue
            resolved_path = target_path.resolve()
            grouped.setdefault(resolved_path, []).append((adapter, tcfg))

        plans: list[FileSyncPlan] = []
        for file_path, group in grouped.items():
            primary_adapter, primary_cfg = group[0]
            target_ids = [a.id for a, _ in group]

            exists = file_path.exists()
            existing_text = file_path.read_text(encoding="utf-8") if exists else ""
            existing_raw = primary_adapter.read_raw_servers(existing_text) if exists else {}

            prev_hashes = state.get_managed_hashes(file_path)
            previously_managed = set(prev_hashes.keys())

            # Detect out-of-band drift on previously managed servers
            drifted: list[str] = []
            for managed_name, expected_hash in sorted(prev_hashes.items()):
                if managed_name not in existing_raw:
                    if exists:
                        drifted.append(managed_name)
                else:
                    actual_hash = hash_server_entry(existing_raw[managed_name])
                    if actual_hash != expected_hash:
                        drifted.append(managed_name)

            # Compile servers for each adapter sharing this physical file
            compiled_servers: dict[str, dict[str, Any]] = {}
            notes: list[CompatibilityNote] = []
            secrets_before = len(resolver.resolved_secrets)

            for adapter, tcfg in group:
                should_resolve = (
                    resolve_secrets
                    if resolve_secrets is not None
                    else (
                        tcfg.resolve_secrets
                        if tcfg.resolve_secrets is not None
                        else config.settings.resolve_secrets
                    )
                )
                for server_name, spec in config.servers.items():
                    if not spec.applies_to(adapter.id, profile=effective_profile):
                        continue
                    resolved_spec = spec.resolved_for_target(adapter.id)
                    compiled, server_notes = adapter.compile_server(
                        server_name,
                        resolved_spec,
                        tcfg,
                        resolver,
                        resolve_secrets=should_resolve,
                        scope=scope,
                    )
                    notes.extend(server_notes)
                    if compiled is not None:
                        # First adapter wins on shared file unless not yet present
                        compiled_servers.setdefault(server_name, compiled)

            contains_resolved_secrets = len(resolver.resolved_secrets) > secrets_before

            new_text, unmanaged_preserved, server_hashes = primary_adapter.render_document(
                existing_text if exists else None,
                compiled_servers,
                previously_managed,
                primary_cfg,
            )

            # Categorize server changes
            added: list[str] = []
            updated: list[str] = []
            unchanged: list[str] = []
            for sname, shash in server_hashes.items():
                if sname not in existing_raw:
                    added.append(sname)
                elif hash_server_entry(existing_raw[sname]) != shash:
                    updated.append(sname)
                else:
                    unchanged.append(sname)

            removed = sorted(
                sname
                for sname in previously_managed
                if sname not in server_hashes and sname in existing_raw
            )

            changed = (not exists and bool(compiled_servers)) or (exists and existing_text != new_text)
            diff_text = (
                build_redacted_diff(
                    existing_text,
                    new_text,
                    label=str(file_path),
                    resolver=resolver,
                )
                if changed
                else ""
            )

            plans.append(
                FileSyncPlan(
                    path=str(file_path),
                    targets=target_ids,
                    exists=exists,
                    managed_servers=sorted(server_hashes.keys()),
                    added=sorted(added),
                    updated=sorted(updated),
                    removed=removed,
                    unchanged=sorted(unchanged),
                    unmanaged_preserved=unmanaged_preserved,
                    drifted_servers=sorted(drifted),
                    changed=changed,
                    diff_redacted=diff_text,
                    contains_resolved_secrets=contains_resolved_secrets,
                    notes=notes,
                    new_content=new_text,
                    server_hashes=server_hashes,
                )
            )

        return plans, resolver

    def sync(
        self,
        config: WeaveConfig,
        *,
        scope: Scope = "user",
        config_path: Path | None = None,
        state_dir: Path | None = None,
        project_dir: Path | None = None,
        profile: str | None = None,
        targets: list[str] | None = None,
        resolve_secrets: bool | None = None,
        dry_run: bool = False,
        force: bool = False,
        extra_env: dict[str, str] | None = None,
    ) -> SyncResult:
        """Plan and (unless `dry_run=True`) atomically apply MCP config changes with rolling backups."""
        cfg_path = resolve_config_path(scope, config_path=config_path, project_dir=project_dir)
        st_dir = state_dir or resolve_state_dir(scope, config_path=cfg_path, project_dir=project_dir)

        plans, _resolver = self.plan(
            config,
            scope=scope,
            config_path=cfg_path,
            state_dir=st_dir,
            project_dir=project_dir,
            profile=profile,
            targets=targets,
            resolve_secrets=resolve_secrets,
            extra_env=extra_env,
        )

        all_notes: list[CompatibilityNote] = [n for p in plans for n in p.notes]
        errors: list[str] = []

        if not dry_run and not force:
            for p in plans:
                if p.drifted_servers and p.changed:
                    errors.append(
                        f"Drift detected in {p.path} ({', '.join(p.targets)}) for servers: "
                        f"{', '.join(p.drifted_servers)}. Run with --force to overwrite or `mcpweave adopt` to import edits."
                    )

        if errors:
            return SyncResult(
                scope=scope,
                dry_run=False,
                applied=False,
                plans=plans,
                notes=all_notes,
                errors=errors,
            )

        if dry_run:
            return SyncResult(
                scope=scope,
                dry_run=True,
                applied=False,
                plans=plans,
                notes=all_notes,
                errors=[],
            )

        changed_plans = [p for p in plans if p.changed]
        backup_id: str | None = None
        if changed_plans:
            backups = BackupManager(st_dir, keep=config.settings.backup_keep)
            backup_id = backups.create_snapshot([Path(p.path) for p in changed_plans])

        state = StateStore(st_dir)
        for p in plans:
            target_path = Path(p.path)
            if p.changed:
                atomic_write_text(
                    target_path,
                    p.new_content,
                    restrict_permissions=p.contains_resolved_secrets,
                )
            if p.changed or p.exists:
                state.update_file_record(target_path, p.targets, p.server_hashes)
        state.save()

        return SyncResult(
            scope=scope,
            dry_run=False,
            applied=True,
            backup_id=backup_id,
            plans=plans,
            notes=all_notes,
            errors=[],
        )

    def status(
        self,
        config: WeaveConfig,
        *,
        scope: Scope = "user",
        config_path: Path | None = None,
        state_dir: Path | None = None,
        project_dir: Path | None = None,
        profile: str | None = None,
        targets: list[str] | None = None,
        resolve_secrets: bool | None = None,
    ) -> StatusReport:
        """Compute live sync/drift status across all registered harness targets."""
        cfg_path = resolve_config_path(scope, config_path=config_path, project_dir=project_dir)
        st_dir = state_dir or resolve_state_dir(scope, config_path=cfg_path, project_dir=project_dir)

        plans, _ = self.plan(
            config,
            scope=scope,
            config_path=cfg_path,
            state_dir=st_dir,
            project_dir=project_dir,
            profile=profile,
            targets=targets,
            resolve_secrets=resolve_secrets,
        )

        plan_by_target: dict[str, FileSyncPlan] = {}
        for p in plans:
            for tid in p.targets:
                plan_by_target[tid] = p

        target_statuses: list[TargetStatus] = []
        if targets:
            ids_to_show = list(targets)
        elif config.targets:
            ids_to_show = [tid for tid in self.registry.ids() if tid in config.targets]
        else:
            ids_to_show = self.registry.ids()

        for tid in ids_to_show:
            adapter = self.registry.get(tid)
            explicit_cfg = config.targets.get(tid)
            tcfg = explicit_cfg if explicit_cfg is not None else TargetConfig(enabled=not bool(config.targets))
            resolved_path = adapter.resolve_path(
                scope,
                tcfg,
                home=self.home,
                project_dir=project_dir,
            )
            if resolved_path is None:
                continue
            plan = plan_by_target.get(tid)
            installed = adapter.is_installed(home=self.home, target_cfg=tcfg)
            if plan is None:
                target_statuses.append(
                    TargetStatus(
                        target=tid,
                        display_name=adapter.display_name,
                        path=str(resolved_path),
                        enabled=tcfg.enabled,
                        installed=installed,
                        file_exists=resolved_path.exists(),
                        in_sync=True,
                    )
                )
            else:
                target_statuses.append(
                    TargetStatus(
                        target=tid,
                        display_name=adapter.display_name,
                        path=plan.path,
                        enabled=tcfg.enabled,
                        installed=installed,
                        file_exists=plan.exists,
                        managed_servers=plan.managed_servers,
                        unmanaged_servers=plan.unmanaged_preserved,
                        pending_added=plan.added,
                        pending_updated=plan.updated,
                        pending_removed=plan.removed,
                        drifted_servers=plan.drifted_servers,
                        in_sync=(not plan.changed and not plan.drifted_servers),
                    )
                )

        return StatusReport(
            scope=scope,
            config_path=str(cfg_path),
            targets=target_statuses,
        )

    def discover(
        self,
        config: WeaveConfig | None = None,
        *,
        scope: Scope = "user",
        config_path: Path | None = None,
        project_dir: Path | None = None,
        targets: list[str] | None = None,
        include_local_projects: bool = True,
    ) -> DiscoveryReport:
        """Scan all harnesses and return a unified inventory of every currently configured MCP server."""
        cfg = config or WeaveConfig()
        cfg_path = resolve_config_path(scope, config_path=config_path, project_dir=project_dir)

        ordered_ids = [tid for tid in ADOPT_PRIORITY if tid in self.registry.ids()]
        for tid in self.registry.ids():
            if tid not in ordered_ids:
                ordered_ids.append(tid)
        if targets:
            ordered_ids = [tid for tid in ordered_ids if tid in targets]

        discovered_entries: dict[str, dict[str, ServerSpec]] = {}
        source_origins: dict[str, dict[str, list[str]]] = {}
        scanned_targets: list[str] = []
        installed_targets: list[str] = []
        seen_paths: dict[Path, str] = {}

        def _record_origin(sname: str, tid: str, label: str) -> None:
            per_srv = source_origins.setdefault(sname, {})
            labels = per_srv.setdefault(tid, [])
            if label not in labels:
                labels.append(label)

        for tid in ordered_ids:
            adapter = self.registry.get(tid)
            tcfg = cfg.targets.get(tid, TargetConfig())
            target_path = adapter.resolve_path(
                scope,
                tcfg,
                home=self.home,
                project_dir=project_dir,
            )
            if target_path is None:
                continue

            if adapter.is_installed(home=self.home, target_cfg=tcfg):
                installed_targets.append(tid)

            resolved_path = target_path.resolve()
            if safe_exists(resolved_path):
                # If multiple adapters share one file (e.g., project `.mcp.json`), still record presence
                if resolved_path in seen_paths:
                    first_tid = seen_paths[resolved_path]
                    scanned_targets.append(tid)
                    for sname, src_map in discovered_entries.items():
                        if first_tid in src_map and "primary" in source_origins.get(sname, {}).get(first_tid, []):
                            src_map[tid] = src_map[first_tid]
                            _record_origin(sname, tid, "primary")
                else:
                    seen_paths[resolved_path] = tid
                    scanned_targets.append(tid)

                    try:
                        text = resolved_path.read_text(encoding="utf-8")
                        raw_servers = adapter.read_raw_servers(text)
                    except Exception:
                        raw_servers = {}

                    for sname, raw_entry in raw_servers.items():
                        parsed = adapter.parse_server(sname, raw_entry)
                        if parsed is not None:
                            discovered_entries.setdefault(sname, {})[tid] = parsed
                            _record_origin(sname, tid, "primary")

            # Also inspect secondary/nested locations (e.g., Claude Code's `projects.<dir>.mcpServers` & plugins)
            secondary = adapter.discover_secondary_servers(
                scope,
                tcfg,
                home=self.home,
                project_dir=project_dir,
                include_local_projects=include_local_projects,
            )
            if secondary and tid not in scanned_targets:
                scanned_targets.append(tid)
            for sname, parsed_spec, origin_label in secondary:
                # Primary definition (e.g. global top-level) takes precedence over secondary buckets
                discovered_entries.setdefault(sname, {}).setdefault(tid, parsed_spec)
                _record_origin(sname, tid, origin_label)

        # Reference pool for "missing_from" = enabled/installed harnesses
        baseline_targets = (
            [tid for tid, tcfg in cfg.targets.items() if tcfg.enabled]
            if cfg.targets
            else (installed_targets or scanned_targets)
        )

        servers: list[DiscoveredServer] = []
        for sname in sorted(discovered_entries.keys()):
            src_map = discovered_entries[sname]
            present_in = list(src_map.keys())
            recommended = present_in[0]
            first_sig = src_map[recommended].canonical_signature()
            has_conflict = any(spec.canonical_signature() != first_sig for spec in src_map.values())
            missing_from = [tid for tid in baseline_targets if tid not in src_map]
            servers.append(
                DiscoveredServer(
                    name=sname,
                    sources=src_map,
                    present_in=present_in,
                    missing_from=missing_from,
                    has_conflict=has_conflict,
                    recommended_source=recommended,
                    already_configured=sname in cfg.servers,
                    source_origins=source_origins.get(sname, {}),
                )
            )

        # Count servers per harness (including installed harnesses with 0 servers)
        harness_counts: dict[str, int] = {tid: 0 for tid in installed_targets}
        for tid in scanned_targets:
            harness_counts.setdefault(tid, 0)
        for item in servers:
            for tid in item.present_in:
                harness_counts[tid] = harness_counts.get(tid, 0) + 1

        # Detect possible duplicates by normalized name (case/hyphen/underscore) or identical endpoint
        possible_duplicates: list[DuplicateGroup] = []
        seen_dup_sets: set[tuple[str, ...]] = set()

        by_norm_name: dict[str, list[str]] = {}
        by_endpoint: dict[str, list[str]] = {}
        for item in servers:
            norm = re.sub(r"[^a-z0-9]+", "", item.name.lower())
            if norm:
                by_norm_name.setdefault(norm, []).append(item.name)
            spec = item.sources[item.recommended_source]
            if spec.transport == "stdio":
                if spec.command:
                    env_sig = tuple(sorted(spec.env.items()))
                    ep_key = f"stdio:{spec.command}:{tuple(spec.args)}:{spec.cwd or ''}:{env_sig}"
                    by_endpoint.setdefault(ep_key, []).append(item.name)
            else:
                norm_url = (spec.url or "").strip().rstrip("/").lower()
                if norm_url:
                    hdr_sig = tuple(sorted(spec.headers.items()))
                    ep_key = f"remote:{norm_url}:{hdr_sig}"
                    by_endpoint.setdefault(ep_key, []).append(item.name)

        for names in by_norm_name.values():
            if len(names) > 1:
                key = tuple(sorted(names))
                if key not in seen_dup_sets:
                    seen_dup_sets.add(key)
                    possible_duplicates.append(DuplicateGroup(reason="similar_name", server_names=list(key)))

        by_name_lookup = {item.name: item for item in servers}
        for names in by_endpoint.values():
            if len(names) > 1:
                # Only flag same-endpoint duplicates when the matching endpoint comes from
                # different harnesses (multiple names sharing one local proxy in one harness are intentional)
                source_harnesses = {by_name_lookup[n].recommended_source for n in names}
                if len(source_harnesses) < 2:
                    continue
                key = tuple(sorted(names))
                if key not in seen_dup_sets:
                    seen_dup_sets.add(key)
                    possible_duplicates.append(DuplicateGroup(reason="same_endpoint", server_names=list(key)))

        return DiscoveryReport(
            scope=scope,
            config_path=str(cfg_path),
            scanned_targets=scanned_targets,
            installed_targets=installed_targets,
            harness_server_counts=harness_counts,
            possible_duplicates=possible_duplicates,
            servers=servers,
        )

    def adopt(
        self,
        config: WeaveConfig,
        *,
        scope: Scope = "user",
        config_path: Path | None = None,
        project_dir: Path | None = None,
        targets: list[str] | None = None,
        include_servers: list[str] | None = None,
        source_choices: dict[str, str] | None = None,
        include_local_projects: bool = True,
        write: bool = True,
        overwrite_existing: bool = False,
    ) -> AdoptReport:
        """Scan installed harness configs and import all or selected MCP servers into canonical config."""
        cfg_path = resolve_config_path(scope, config_path=config_path, project_dir=project_dir)
        report = self.discover(
            config,
            scope=scope,
            config_path=cfg_path,
            project_dir=project_dir,
            targets=targets,
            include_local_projects=include_local_projects,
        )

        selected_set = set(include_servers) if include_servers is not None else None
        choices = source_choices or {}

        imported: dict[str, list[str]] = {}
        skipped_existing: list[str] = []
        conflicts: list[AdoptConflict] = []

        for item in report.servers:
            if selected_set is not None and item.name not in selected_set:
                continue

            chosen_source = choices.get(item.name, item.recommended_source)
            if chosen_source not in item.sources:
                chosen_source = item.recommended_source
            chosen_spec = item.sources[chosen_source]

            if item.has_conflict:
                conflicts.append(
                    AdoptConflict(
                        server_name=item.name,
                        sources={src: spec.canonical_signature() for src, spec in item.sources.items()},
                        chosen_source=chosen_source,
                    )
                )

            if item.name in config.servers and not overwrite_existing:
                skipped_existing.append(item.name)
                continue

            config.servers[item.name] = chosen_spec
            imported.setdefault(chosen_source, []).append(item.name)

        written = False
        if write and (imported or not cfg_path.exists()):
            save_config(config, cfg_path)
            written = True

        return AdoptReport(
            scope=scope,
            config_path=str(cfg_path),
            scanned_targets=report.scanned_targets,
            imported=imported,
            skipped_existing=sorted(skipped_existing),
            conflicts=conflicts,
            written=written,
        )

    def doctor(
        self,
        config: WeaveConfig,
        *,
        scope: Scope = "user",
        config_path: Path | None = None,
        state_dir: Path | None = None,
        project_dir: Path | None = None,
        profile: str | None = None,
        targets: list[str] | None = None,
    ) -> DoctorReport:
        """Run health, security, binary, env-var, compatibility, and drift checks."""
        cfg_path = resolve_config_path(scope, config_path=config_path, project_dir=project_dir)
        st_dir = state_dir or resolve_state_dir(scope, config_path=cfg_path, project_dir=project_dir)
        env_file = resolve_env_file(config, cfg_path)
        checks: list[DoctorCheck] = []

        # 1. Config check
        checks.append(
            DoctorCheck(
                check="config",
                status="ok",
                message=f"Loaded {len(config.servers)} canonical server(s) from {cfg_path}.",
            )
        )

        # 2. .env permissions check
        if env_file and env_file.exists() and os.name == "posix":
            mode = stat.S_IMODE(env_file.stat().st_mode)
            if mode & 0o077:
                checks.append(
                    DoctorCheck(
                        check="env-permissions",
                        status="warn",
                        message=(
                            f"Secret file {env_file} has permissive mode {oct(mode)}. "
                            f"Recommend `chmod 600 {env_file}`."
                        ),
                    )
                )
            else:
                checks.append(
                    DoctorCheck(
                        check="env-permissions",
                        status="ok",
                        message=f"Secret file {env_file} has safe permissions ({oct(mode)}).",
                    )
                )

        resolver = SecretResolver(env_file=env_file)

        # 3. Server binary and env var checks
        for sname, spec in config.servers.items():
            if not spec.enabled:
                continue
            if spec.transport == "stdio" and spec.command:
                cmd_path = Path(spec.command).expanduser()
                found = cmd_path.exists() if cmd_path.is_absolute() else (shutil.which(spec.command) is not None)
                if found:
                    checks.append(
                        DoctorCheck(
                            check="binary",
                            status="ok",
                            server=sname,
                            message=f"Executable '{spec.command}' is available.",
                        )
                    )
                else:
                    checks.append(
                        DoctorCheck(
                            check="binary",
                            status="fail",
                            server=sname,
                            message=f"Executable '{spec.command}' was not found in PATH.",
                        )
                    )

            referenced_vars: set[str] = set()
            for v in spec.env.values():
                referenced_vars.update(extract_env_vars(v))
            for v in spec.headers.values():
                referenced_vars.update(extract_env_vars(v))
            for a in spec.args:
                referenced_vars.update(extract_env_vars(a))
            if spec.url:
                referenced_vars.update(extract_env_vars(spec.url))

            missing = sorted(var for var in referenced_vars if resolver.lookup(var) is None)
            if missing:
                checks.append(
                    DoctorCheck(
                        check="env-vars",
                        status="warn",
                        server=sname,
                        message=f"Unset environment variable(s) referenced by '{sname}': {', '.join(missing)}.",
                    )
                )

        # 4. Target compatibility and drift checks
        plans, _ = self.plan(
            config,
            scope=scope,
            config_path=cfg_path,
            state_dir=st_dir,
            project_dir=project_dir,
            profile=profile,
            targets=targets,
        )
        for p in plans:
            target_label = ",".join(p.targets)
            if p.drifted_servers:
                checks.append(
                    DoctorCheck(
                        check="drift",
                        status="warn",
                        target=target_label,
                        message=(
                            f"Manual edits (drift) detected in {p.path} for: "
                            f"{', '.join(p.drifted_servers)}."
                        ),
                    )
                )
            for note in p.notes:
                checks.append(
                    DoctorCheck(
                        check="compatibility",
                        status="warn" if note.level == "warning" else ("fail" if note.level == "error" else "ok"),
                        target=note.target,
                        server=note.server,
                        message=note.message,
                    )
                )

        return DoctorReport(
            scope=scope,
            config_path=str(cfg_path),
            checks=checks,
        )

    def delete_servers(
        self,
        server_names: list[str],
        *,
        config: WeaveConfig | None = None,
        scope: Scope = "user",
        config_path: Path | None = None,
        state_dir: Path | None = None,
        project_dir: Path | None = None,
        targets: list[str] | None = None,
        remove_from_registry: bool = True,
        include_local_projects: bool = True,
        dry_run: bool = False,
    ) -> DeleteResult:
        """
        Surgically delete one or more MCP servers directly from harness configs (even if unmanaged),
        clean up ownership state, optionally remove from canonical `servers.yaml`, and take a
        rolling backup snapshot prior to writing.
        """
        cfg_path = resolve_config_path(scope, config_path=config_path, project_dir=project_dir)
        st_dir = state_dir or resolve_state_dir(scope, config_path=cfg_path, project_dir=project_dir)
        cfg = config if config is not None else WeaveConfig()
        requested = list(dict.fromkeys(server_names))
        requested_set = set(requested)
        resolver = SecretResolver()

        # Scan all registered targets for the requested scope (or explicit --target filter)
        candidate_ids = list(targets) if targets else self.registry.ids()
        grouped: OrderedDict[Path, list[tuple[HarnessAdapter, TargetConfig]]] = OrderedDict()

        for tid in candidate_ids:
            adapter = self.registry.get(tid)
            tcfg = cfg.targets.get(tid, TargetConfig())
            target_path = adapter.resolve_path(
                scope,
                tcfg,
                home=self.home,
                project_dir=project_dir,
            )
            if target_path is None:
                continue
            resolved = target_path.resolve()
            if safe_exists(resolved):
                grouped.setdefault(resolved, []).append((adapter, tcfg))

            # In project scope, Claude Code may also hold local entries in `~/.claude.json`
            if scope == "project" and tid == "claude-code" and include_local_projects:
                claude_user = adapter.default_user_path(home=self.home).resolve()
                if safe_exists(claude_user) and claude_user not in grouped:
                    grouped.setdefault(claude_user, []).append((adapter, tcfg))

        plans: list[FileDeletePlan] = []
        found_anywhere: set[str] = set()

        for file_path, group in grouped.items():
            primary_adapter, primary_cfg = group[0]
            target_ids = [a.id for a, _ in group]
            try:
                existing_text = file_path.read_text(encoding="utf-8")
            except OSError:
                continue

            new_text, removed_names, removed_locs = primary_adapter.remove_servers_from_document(
                existing_text,
                requested_set,
                primary_cfg,
                include_secondary=include_local_projects,
                scope=scope,
                project_dir=project_dir,
            )
            if not removed_names:
                continue

            found_anywhere.update(removed_names)
            diff_text = build_redacted_diff(
                existing_text,
                new_text,
                label=str(file_path),
                resolver=resolver,
            )
            plans.append(
                FileDeletePlan(
                    path=str(file_path),
                    targets=target_ids,
                    removed_servers=removed_names,
                    removed_locations=removed_locs,
                    changed=(existing_text != new_text),
                    diff_redacted=diff_text,
                    new_content=new_text,
                )
            )

        removed_from_registry: list[str] = []
        if remove_from_registry and config is not None:
            for sname in requested:
                if sname in config.servers:
                    removed_from_registry.append(sname)
                    found_anywhere.add(sname)

        not_found = [sname for sname in requested if sname not in found_anywhere]

        if dry_run:
            return DeleteResult(
                scope=scope,
                dry_run=True,
                applied=False,
                requested_servers=requested,
                removed_from_registry=removed_from_registry,
                plans=plans,
                not_found=not_found,
            )

        changed_plans = [p for p in plans if p.changed]
        backup_paths = [Path(p.path) for p in changed_plans]
        if removed_from_registry and safe_exists(cfg_path):
            backup_paths.append(cfg_path)

        backup_id: str | None = None
        if backup_paths:
            backups = BackupManager(st_dir, keep=cfg.settings.backup_keep)
            backup_id = backups.create_snapshot(backup_paths)

        state = StateStore(st_dir)
        for p in changed_plans:
            target_path = Path(p.path)
            atomic_write_text(target_path, p.new_content)
            # Prune removed servers from ownership state so drift is never falsely reported
            prev_hashes = state.get_managed_hashes(target_path)
            if prev_hashes:
                updated_hashes = {k: v for k, v in prev_hashes.items() if k not in set(p.removed_servers)}
                state.update_file_record(target_path, p.targets, updated_hashes)
        if changed_plans:
            state.save()

        if removed_from_registry and config is not None:
            for sname in removed_from_registry:
                config.servers.pop(sname, None)
            if safe_exists(cfg_path):
                save_config(config, cfg_path)

        return DeleteResult(
            scope=scope,
            dry_run=False,
            applied=bool(changed_plans or removed_from_registry),
            requested_servers=requested,
            removed_from_registry=removed_from_registry,
            backup_id=backup_id,
            plans=plans,
            not_found=not_found,
        )
