"""Typer CLI entrypoint for mcpweave."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Annotated

import typer
from rich.table import Table
from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from mcpweave import __version__
from mcpweave.adapters import default_registry
from mcpweave.adapters.base import safe_exists
from mcpweave.cli.explorer import run_discover_explorer
from mcpweave.cli.picker import (
    PickerItem,
    interactive_multi_select,
    interactive_single_select,
    is_interactive_tty,
)
from mcpweave.cli.render import (
    console,
    emit_json,
    err_console,
    parse_selection,
    redact_display_endpoint,
    render_adopt_report,
    render_conflict_choices,
    render_delete_result,
    render_discovery_report,
    render_doctor_report,
    render_server_inspect,
    render_servers_list,
    render_status_report,
    render_sync_result,
    sort_discovered_servers,
)
from mcpweave.core.backups import BackupManager
from mcpweave.core.config import (
    load_config,
    resolve_config_path,
    resolve_env_file,
    resolve_state_dir,
    save_config,
)
from mcpweave.core.engine import SyncEngine
from mcpweave.core.inspector import (
    MaintenanceInfo,
    ProbeResult,
    fetch_maintenance_info,
    probe_mcp_server,
)
from mcpweave.core.models import Scope, ServerSpec, TargetConfig, WeaveConfig
from mcpweave.core.secrets import SecretResolver

app = typer.Typer(
    name="mcpweave",
    help=(
        "Define MCP servers once and weave them safely into 28 AI coding harnesses "
        "(Claude, Codex, Antigravity, MiniMax, Z.ai, Cursor, Windsurf, VS Code, Zed, OpenCode, Goose, and more)."
    ),
    no_args_is_help=True,
    rich_markup_mode="rich",
)


def _scope(project: bool, project_dir: Path | None = None) -> tuple[Scope, Path | None]:
    if project_dir is not None:
        return "project", project_dir.expanduser().resolve()
    if project:
        return "project", Path.cwd().resolve()
    return "user", None


def _parse_kv_pairs(items: list[str], *, flag_name: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise typer.BadParameter(f"{flag_name} must be in KEY=VALUE format (got '{item}').")
        key, val = item.split("=", 1)
        parsed[key.strip()] = val
    return parsed


def _load_or_fail(scope: Scope, config_file: Path | None, project_dir: Path | None) -> tuple[WeaveConfig, Path]:
    cfg_path = resolve_config_path(scope, config_path=config_file, project_dir=project_dir)
    if not cfg_path.exists():
        err_console.print(
            f"[bold red]Config not found:[/bold red] {cfg_path}\n"
            f"Run [cyan]mcpweave init{' --project' if scope == 'project' else ''}[/cyan] "
            "or [cyan]mcpweave adopt[/cyan] to create it."
        )
        raise typer.Exit(code=1)
    try:
        return load_config(cfg_path), cfg_path
    except Exception as exc:
        err_console.print(f"[bold red]Failed to load {cfg_path}:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc


@app.callback(invoke_without_command=True)
def _root_callback(
    version: Annotated[
        bool,
        typer.Option("--version", "-V", help="Show mcpweave version and exit.", is_eager=True),
    ] = False,
) -> None:
    if version:
        console.print(f"mcpweave {__version__}")
        raise typer.Exit(code=0)


@app.command()
def init(
    project: Annotated[bool, typer.Option("--project", "-P", help="Initialize a project-scoped .mcpweave.yaml.")] = False,
    project_dir: Annotated[Path | None, typer.Option("--dir", "-C", help="Target project directory (implies --project).")] = None,
    config_file: Annotated[Path | None, typer.Option("--config", "-c", help="Custom config file path.")] = None,
    adopt_existing: Annotated[
        bool,
        typer.Option("--adopt", help="Immediately scan installed harnesses and import existing MCP servers."),
    ] = False,
    all_targets: Annotated[
        bool,
        typer.Option("--all-targets", help="Enable all registered harness targets instead of only auto-detected ones."),
    ] = False,
    force: Annotated[bool, typer.Option("--force", "-f", help="Overwrite an existing config file.")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON output.")] = False,
) -> None:
    """Initialize a new canonical mcpweave registry (global or project-scoped)."""
    scope, resolved_dir = _scope(project, project_dir)
    cfg_path = resolve_config_path(scope, config_path=config_file, project_dir=resolved_dir)

    if cfg_path.exists() and not force:
        err_console.print(f"[yellow]Config already exists:[/yellow] {cfg_path} (pass --force to overwrite)")
        raise typer.Exit(code=1)

    registry = default_registry()
    targets: dict[str, TargetConfig] = {}
    for adapter in registry.all():
        if scope == "project" and not adapter.capabilities.supports_project_scope:
            continue
        installed = True if all_targets else adapter.is_installed()
        if installed:
            targets[adapter.id] = TargetConfig(enabled=True)

    # If no harnesses were detected on this machine, enable the core defaults so config is ready to use
    if not targets:
        fallback_ids = ("claude-code", "codex", "antigravity", "minimax", "zai", "cursor")
        for tid in fallback_ids:
            adapter = registry.get(tid)
            if scope == "project" and not adapter.capabilities.supports_project_scope:
                continue
            targets[tid] = TargetConfig(enabled=True)

    config = WeaveConfig(version=1, targets=targets, servers={})
    save_config(config, cfg_path)

    adopt_report = None
    if adopt_existing:
        engine = SyncEngine(registry=registry)
        adopt_report = engine.adopt(
            config,
            scope=scope,
            config_path=cfg_path,
            project_dir=resolved_dir,
            write=True,
        )

    if json_output:
        emit_json(
            {
                "config_path": str(cfg_path),
                "scope": scope,
                "enabled_targets": [k for k, v in targets.items() if v.enabled],
                "adopt": adopt_report.model_dump(mode="json") if adopt_report else None,
            }
        )
        return

    console.print(f"[green]Initialized mcpweave config:[/green] {cfg_path}")
    enabled = [k for k, v in targets.items() if v.enabled]
    console.print(f"[dim]Enabled targets:[/dim] {', '.join(enabled)}")
    if adopt_report is not None:
        render_adopt_report(adopt_report)
    else:
        console.print(
            "\nNext steps:\n"
            "  1. Import existing servers: [cyan]mcpweave adopt[/cyan]\n"
            "  2. Preview changes:         [cyan]mcpweave sync --dry-run[/cyan]\n"
            "  3. Apply to all harnesses:  [cyan]mcpweave sync[/cyan]"
        )


def _build_server_picker_items(
    displayed: list,
    report,
    *,
    preselect_all: bool = False,
) -> list[PickerItem]:
    """Convert discovered servers into rich `PickerItem` rows with live redacted preview details."""
    dup_names = {name for grp in report.possible_duplicates for name in grp.server_names}
    total_pool = len(report.installed_targets) or len(report.scanned_targets) or 1
    items: list[PickerItem] = []

    for srv in displayed:
        spec = srv.sources[srv.recommended_source]
        endpoint = redact_display_endpoint(
            f"{spec.command} {' '.join(spec.args)}".strip()
            if spec.transport == "stdio"
            else (spec.url or "")
        )
        origins_summary: list[str] = []
        for tid in srv.present_in:
            orig = srv.source_origins.get(tid, ["primary"])
            if "primary" in orig:
                origins_summary.append(tid)
            else:
                origins_summary.append(f"{tid}({', '.join(orig[:2])})")

        if srv.has_conflict:
            badge, badge_style = "⚠ differs", "class:badge-warn"
        elif srv.name in dup_names:
            badge, badge_style = "≈ dup?", "class:badge-dup"
        elif srv.already_configured:
            badge, badge_style = "✓ managed", "class:badge-ok"
        else:
            badge, badge_style = "● new", "class:badge"

        cov = f"{len(srv.present_in)}/{total_pool}"
        meta = f"{spec.transport or ''} · {cov} · {', '.join(srv.present_in)}"
        detail = f"{endpoint}  |  In: {', '.join(origins_summary)}"
        items.append(
            PickerItem(
                value=srv.name,
                label=srv.name,
                meta=meta,
                badge=badge,
                badge_style=badge_style,
                detail=detail,
                search_text=f"{spec.transport} {' '.join(srv.present_in)} {endpoint}",
                selected=preselect_all or srv.already_configured,
            )
        )
    return items


def _run_interactive_discovery_wizard(
    *,
    scope: Scope,
    cfg_path: Path,
    project_dir: Path | None = None,
    targets: list[str] | None = None,
    auto_sync: bool = False,
    overwrite: bool = True,
    include_local_projects: bool = True,
) -> None:
    """Interactive wizard: scan harnesses -> select servers (mouse/arrows) -> resolve conflicts -> sync."""
    registry = default_registry()
    engine = SyncEngine(registry=registry)
    config = load_config(cfg_path) if safe_exists(cfg_path) else WeaveConfig()

    report = engine.discover(
        config,
        scope=scope,
        config_path=cfg_path,
        project_dir=project_dir,
        targets=targets,
        include_local_projects=include_local_projects,
    )
    if not report.servers:
        render_discovery_report(report, numbered=False)
        return

    use_tui = is_interactive_tty()
    if use_tui:
        displayed = sort_discovered_servers(report.servers, sort_by="coverage")
        picker_items = _build_server_picker_items(displayed, report, preselect_all=False)
        selected_servers = interactive_multi_select(
            f"Select MCP servers to unify across harnesses ({scope} scope)",
            picker_items,
            accent="cyan",
            confirm_label="Next: Targets",
        )
        if selected_servers is None:
            console.print("[dim]Cancelled. Nothing changed.[/dim]")
            return
    else:
        displayed = render_discovery_report(report, numbered=True, sort_by="coverage")
        server_names = [s.name for s in displayed]
        while True:
            raw_choice = typer.prompt(
                "\nSelect servers to unify across harnesses (all, 1,3, 1-4, all,-2, names, or none)",
                default="all",
            )
            try:
                selected_servers = parse_selection(raw_choice, server_names)
                break
            except ValueError as exc:
                err_console.print(f"[yellow]{exc}[/yellow]")

    if not selected_servers:
        console.print("[dim]No servers selected. Nothing changed.[/dim]")
        return

    # Resolve any conflicts among selected servers interactively
    by_name = {s.name: s for s in report.servers}
    source_choices: dict[str, str] = {}
    for sname in selected_servers:
        item = by_name[sname]
        if not item.has_conflict:
            continue
        if use_tui:
            conflict_items: list[PickerItem] = []
            for src_id in item.present_in:
                spec = item.sources[src_id]
                endpoint = redact_display_endpoint(
                    f"{spec.command} {' '.join(spec.args)}".strip()
                    if spec.transport == "stdio"
                    else (spec.url or "")
                )
                extra = []
                if spec.env:
                    extra.append(f"env={','.join(sorted(spec.env.keys()))}")
                if spec.headers:
                    extra.append(f"headers={','.join(sorted(spec.headers.keys()))}")
                conflict_items.append(
                    PickerItem(
                        value=src_id,
                        label=src_id,
                        meta=endpoint,
                        badge="recommended" if src_id == item.recommended_source else spec.transport or "",
                        badge_style="class:badge-ok" if src_id == item.recommended_source else "class:badge",
                        detail=f"{endpoint}" + (f"  ({'; '.join(extra)})" if extra else ""),
                        selected=(src_id == item.recommended_source),
                    )
                )
            picked_src = interactive_single_select(
                f"Conflict on '{sname}' — pick canonical harness definition",
                conflict_items,
                accent="cyan",
                confirm_label="Use Selected",
            )
            if picked_src is None:
                console.print("[dim]Cancelled. Nothing changed.[/dim]")
                return
            source_choices[sname] = picked_src
        else:
            render_conflict_choices(item)
            while True:
                raw_src = typer.prompt(
                    f"Pick canonical source for '{sname}' (1..{len(item.present_in)} or harness ID)",
                    default=item.recommended_source,
                ).strip()
                if raw_src.isdigit():
                    idx = int(raw_src)
                    if 1 <= idx <= len(item.present_in):
                        source_choices[sname] = item.present_in[idx - 1]
                        break
                elif raw_src in item.present_in:
                    source_choices[sname] = raw_src
                    break
                err_console.print(
                    f"[yellow]Choose 1..{len(item.present_in)} or one of {', '.join(item.present_in)}.[/yellow]"
                )

    # Choose target harnesses to sync to
    all_scope_adapters = [
        a
        for a in registry.all()
        if (scope == "user" and a.capabilities.supports_user_scope)
        or (scope == "project" and a.capabilities.supports_project_scope)
    ]
    all_scope_targets = [a.id for a in all_scope_adapters]
    default_targets = (
        [tid for tid, tcfg in config.targets.items() if tcfg.enabled and tid in all_scope_targets]
        if config.targets
        else (
            [tid for tid in report.installed_targets if tid in all_scope_targets]
            or [tid for tid in report.scanned_targets if tid in all_scope_targets]
            or ["claude-code", "codex", "antigravity", "minimax", "zai"]
        )
    )
    default_targets = [t for t in default_targets if t in all_scope_targets]
    default_target_set = set(default_targets)

    if use_tui:
        installed_set = set(report.installed_targets)
        # Put installed/default targets first for fast selection
        ordered_adapters = sorted(
            all_scope_adapters,
            key=lambda a: (a.id not in default_target_set, a.id not in installed_set, a.id),
        )
        target_items = [
            PickerItem(
                value=a.id,
                label=a.id,
                meta=f"{a.display_name} ({a.capabilities.format})",
                badge="installed" if a.id in installed_set else a.capabilities.category,
                badge_style="class:badge-ok" if a.id in installed_set else "class:badge-dim",
                detail=str(a.resolve_path(scope, config.targets.get(a.id, TargetConfig()), project_dir=project_dir) or ""),
                search_text=f"{a.display_name} {a.capabilities.category} {a.capabilities.format}",
                selected=(a.id in default_target_set),
            )
            for a in ordered_adapters
        ]
        chosen_targets = interactive_multi_select(
            f"Select target harnesses to sync {len(selected_servers)} server(s) into ({scope} scope)",
            target_items,
            accent="cyan",
            confirm_label="Preview Sync",
        )
        if not chosen_targets:
            console.print("[dim]No target harnesses selected. Nothing changed.[/dim]")
            return
    else:
        console.print(f"\n[bold]Target harnesses to sync to:[/bold] {', '.join(default_targets)}")
        console.print(f"[dim]Available targets:[/dim] {', '.join(all_scope_targets)}")
        while True:
            raw_targets = typer.prompt(
                "Keep these targets (Enter) or enter comma-separated target IDs / 'all'",
                default=",".join(default_targets),
            ).strip()
            try:
                chosen_targets = parse_selection(raw_targets, all_scope_targets)
                if not chosen_targets:
                    err_console.print("[yellow]Select at least one target harness.[/yellow]")
                    continue
                break
            except ValueError as exc:
                err_console.print(f"[yellow]{exc}[/yellow]")

    # Update target configuration in canonical config
    for tid in chosen_targets:
        if tid in config.targets:
            config.targets[tid].enabled = True
        else:
            config.targets[tid] = TargetConfig(enabled=True)
    for tid, tcfg in config.targets.items():
        if tid not in chosen_targets:
            tcfg.enabled = False

    adopt_report = engine.adopt(
        config,
        scope=scope,
        config_path=cfg_path,
        project_dir=project_dir,
        targets=targets,
        include_servers=selected_servers,
        source_choices=source_choices,
        include_local_projects=include_local_projects,
        write=True,
        overwrite_existing=overwrite,
    )
    render_adopt_report(adopt_report)

    # Preview sync
    preview = engine.sync(
        config,
        scope=scope,
        config_path=cfg_path,
        project_dir=project_dir,
        targets=chosen_targets,
        dry_run=True,
    )
    render_sync_result(preview, show_diff=False)

    should_sync = auto_sync or typer.confirm(
        f"Sync {len(selected_servers)} selected server(s) across {len(chosen_targets)} harness(es) now?",
        default=True,
    )
    if should_sync:
        result = engine.sync(
            config,
            scope=scope,
            config_path=cfg_path,
            project_dir=project_dir,
            targets=chosen_targets,
            force=False,
        )
        render_sync_result(result, show_diff=False)
        if result.errors:
            raise typer.Exit(code=1)


@app.command()
def discover(
    project: Annotated[bool, typer.Option("--project", "-P", help="Scan project-scoped harness configs.")] = False,
    project_dir: Annotated[Path | None, typer.Option("--dir", "-C", help="Target project directory (implies --project).")] = None,
    config_file: Annotated[Path | None, typer.Option("--config", "-c", help="Custom config file path.")] = None,
    target: Annotated[list[str] | None, typer.Option("--target", "-t", help="Limit scan to specific harness IDs.")] = None,
    sort: Annotated[
        str,
        typer.Option("--sort", help="Sort order: coverage (default), conflicts, or name."),
    ] = "coverage",
    details: Annotated[
        bool,
        typer.Option("--details", "-v", help="Show full commands/URLs and side-by-side conflict diffs."),
    ] = False,
    conflicts_only: Annotated[
        bool,
        typer.Option("--conflicts-only", help="Show only servers with conflicting definitions across harnesses."),
    ] = False,
    global_only: Annotated[
        bool,
        typer.Option("--global-only", help="Exclude per-project local MCP buckets stored inside ~/.claude.json."),
    ] = False,
    table_only: Annotated[
        bool,
        typer.Option("--table", help="Print a static Rich table instead of opening the interactive Explorer TUI."),
    ] = False,
    select: Annotated[
        bool,
        typer.Option("--select", "-s", help="Interactively choose which discovered servers to sync across harnesses."),
    ] = False,
    apply_sync: Annotated[bool, typer.Option("--sync", help="Automatically sync after interactive selection.")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON output.")] = False,
) -> None:
    """Explore all MCP servers across harnesses (click/Enter any server for tools, maintenance, sync & delete)."""
    if sort not in ("coverage", "conflicts", "name"):
        err_console.print(f"[bold red]Invalid --sort value '{sort}'.[/bold red] Choose: coverage, conflicts, or name.")
        raise typer.Exit(code=2)

    scope, resolved_dir = _scope(project, project_dir)
    cfg_path = resolve_config_path(scope, config_path=config_file, project_dir=resolved_dir)

    if select:
        _run_interactive_discovery_wizard(
            scope=scope,
            cfg_path=cfg_path,
            project_dir=resolved_dir,
            targets=target,
            auto_sync=apply_sync,
            include_local_projects=not global_only,
        )
        return

    engine = SyncEngine()

    # Interactive Explorer TUI by default in a real TTY unless static flags are passed
    if (
        is_interactive_tty()
        and not table_only
        and not json_output
        and not details
        and not conflicts_only
    ):
        maint_cache: dict[str, MaintenanceInfo] = {}
        probe_cache: dict[str, ProbeResult] = {}
        focus_server: str | None = None

        while True:
            config = load_config(cfg_path) if safe_exists(cfg_path) else WeaveConfig()
            report = engine.discover(
                config,
                scope=scope,
                config_path=cfg_path,
                project_dir=resolved_dir,
                targets=target,
                include_local_projects=not global_only,
            )
            if not report.servers:
                render_discovery_report(report, numbered=False)
                return

            env_file = resolve_env_file(config, cfg_path)
            resolver = SecretResolver(env_file=env_file)
            action = run_discover_explorer(
                report,
                sort_by=sort,
                resolver=resolver,
                initial_server=focus_server,
                maintenance_cache=maint_cache,
                probe_cache=probe_cache,
            )
            if action.kind == "quit" or not action.server_name:
                return

            focus_server = action.server_name
            if action.kind == "delete":
                # Let the user pick specific harnesses if present in multiple, then confirm & delete safely
                srv = next((s for s in report.servers if s.name == action.server_name), None)
                del_targets: list[str] | None = list(target) if target else None
                if srv and len(srv.present_in) > 1 and del_targets is None:
                    h_items = [
                        PickerItem(
                            value=h,
                            label=h,
                            meta=f"Remove '{srv.name}' from {h}",
                            badge="selected",
                            badge_style="class:badge-warn",
                            selected=True,
                        )
                        for h in srv.present_in
                    ]
                    picked_h = interactive_multi_select(
                        f"Delete '{srv.name}' from which harnesses?",
                        h_items,
                        accent="red",
                        confirm_label="Review Deletion",
                    )
                    if not picked_h:
                        continue
                    if len(picked_h) < len(srv.present_in):
                        del_targets = picked_h

                try:
                    _delete_impl(
                        [action.server_name],
                        project=project,
                        project_dir=project_dir,
                        config_file=config_file,
                        target=del_targets,
                        interactive=False,
                        keep_in_registry=False,
                        global_only=global_only,
                        dry_run=False,
                        yes=False,
                        diff=False,
                        json_output=False,
                    )
                except typer.Exit:
                    pass
                typer.prompt("\nPress Enter to return to Discover Explorer", default="", show_default=False)
                focus_server = None

            elif action.kind == "sync":
                srv = next((s for s in report.servers if s.name == action.server_name), None)
                if srv is None:
                    continue
                source_choices: dict[str, str] = {}
                if srv.has_conflict:
                    c_items = [
                        PickerItem(
                            value=src_id,
                            label=src_id,
                            meta=redact_display_endpoint(
                                f"{srv.sources[src_id].command} {' '.join(srv.sources[src_id].args)}".strip()
                                if srv.sources[src_id].transport == "stdio"
                                else (srv.sources[src_id].url or "")
                            ),
                            badge="recommended" if src_id == srv.recommended_source else "",
                            badge_style="class:badge-ok",
                            selected=(src_id == srv.recommended_source),
                        )
                        for src_id in srv.present_in
                    ]
                    chosen_src = interactive_single_select(
                        f"Conflict on '{srv.name}' — pick canonical definition",
                        c_items,
                        accent="cyan",
                        confirm_label="Use Selected",
                    )
                    if chosen_src is None:
                        continue
                    source_choices[srv.name] = chosen_src

                registry = default_registry()
                scope_adapters = [
                    a
                    for a in registry.all()
                    if (scope == "user" and a.capabilities.supports_user_scope)
                    or (scope == "project" and a.capabilities.supports_project_scope)
                ]
                installed_set = set(report.installed_targets)
                default_t = (
                    [tid for tid, tc in config.targets.items() if tc.enabled]
                    if config.targets
                    else list(report.installed_targets)
                )
                default_t_set = set(default_t)
                ordered_adapters = sorted(
                    scope_adapters,
                    key=lambda a: (a.id not in default_t_set, a.id not in installed_set, a.id),
                )
                t_items = [
                    PickerItem(
                        value=a.id,
                        label=a.id,
                        meta=f"{a.display_name} ({a.capabilities.format})",
                        badge="installed" if a.id in installed_set else a.capabilities.category,
                        badge_style="class:badge-ok" if a.id in installed_set else "class:badge-dim",
                        selected=(a.id in default_t_set),
                    )
                    for a in ordered_adapters
                ]
                chosen_targets = interactive_multi_select(
                    f"Sync '{srv.name}' into which harnesses?",
                    t_items,
                    accent="cyan",
                    confirm_label="Sync Now",
                )
                if not chosen_targets:
                    continue

                for tid in chosen_targets:
                    config.targets[tid] = TargetConfig(enabled=True)
                engine.adopt(
                    config,
                    scope=scope,
                    config_path=cfg_path,
                    project_dir=resolved_dir,
                    targets=target,
                    include_servers=[srv.name],
                    source_choices=source_choices,
                    include_local_projects=not global_only,
                    write=True,
                    overwrite_existing=True,
                )
                sync_res = engine.sync(
                    config,
                    scope=scope,
                    config_path=cfg_path,
                    project_dir=resolved_dir,
                    targets=chosen_targets,
                )
                render_sync_result(sync_res, show_diff=False)
                typer.prompt("\nPress Enter to return to Discover Explorer", default="", show_default=False)
        return

    config = load_config(cfg_path) if safe_exists(cfg_path) else WeaveConfig()
    report = engine.discover(
        config,
        scope=scope,
        config_path=cfg_path,
        project_dir=resolved_dir,
        targets=target,
        include_local_projects=not global_only,
    )
    if json_output:
        emit_json(report)
    else:
        render_discovery_report(
            report,
            numbered=False,
            sort_by=sort,
            details=details,
            conflicts_only=conflicts_only,
        )
        if report.servers:
            console.print(
                "[dim]Next:[/dim] [cyan]mcpweave onboard[/cyan] to select & sync  [dim]·[/dim]  "
                "[cyan]mcpweave discover --details[/cyan] to inspect endpoints & conflicts"
            )


@app.command()
def onboard(
    project: Annotated[bool, typer.Option("--project", "-P", help="Run interactive onboarding for project scope.")] = False,
    project_dir: Annotated[Path | None, typer.Option("--dir", "-C", help="Target project directory (implies --project).")] = None,
    config_file: Annotated[Path | None, typer.Option("--config", "-c", help="Custom config file path.")] = None,
    target: Annotated[list[str] | None, typer.Option("--target", "-t", help="Limit scan to specific harness IDs.")] = None,
    global_only: Annotated[
        bool,
        typer.Option("--global-only", help="Exclude per-project local MCP buckets stored inside ~/.claude.json."),
    ] = False,
) -> None:
    """Interactive wizard: scan all harnesses, select MCP servers to unify, resolve conflicts, and sync."""
    scope, resolved_dir = _scope(project, project_dir)
    cfg_path = resolve_config_path(scope, config_path=config_file, project_dir=resolved_dir)
    _run_interactive_discovery_wizard(
        scope=scope,
        cfg_path=cfg_path,
        project_dir=resolved_dir,
        targets=target,
        include_local_projects=not global_only,
    )


@app.command()
def adopt(
    project: Annotated[bool, typer.Option("--project", "-P", help="Adopt from project-scoped harness configs.")] = False,
    project_dir: Annotated[Path | None, typer.Option("--dir", "-C", help="Target project directory (implies --project).")] = None,
    config_file: Annotated[Path | None, typer.Option("--config", "-c", help="Custom config file path.")] = None,
    target: Annotated[list[str] | None, typer.Option("--target", "-t", help="Limit adoption to specific harness IDs.")] = None,
    interactive: Annotated[
        bool,
        typer.Option("--interactive", "-i", help="Interactively choose which servers to import and sync."),
    ] = False,
    select: Annotated[
        list[str] | None,
        typer.Option("--select", "-s", help="Import only specific server name(s) (repeatable)."),
    ] = None,
    overwrite: Annotated[bool, typer.Option("--overwrite", help="Overwrite existing server definitions on conflict.")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Show what would be adopted without saving.")] = False,
    apply_sync: Annotated[bool, typer.Option("--sync", help="Immediately sync adopted servers across enabled harnesses.")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON output.")] = False,
) -> None:
    """Scan installed harness configs and import existing MCP servers into your single source of truth."""
    scope, resolved_dir = _scope(project, project_dir)
    cfg_path = resolve_config_path(scope, config_path=config_file, project_dir=resolved_dir)

    if interactive:
        _run_interactive_discovery_wizard(
            scope=scope,
            cfg_path=cfg_path,
            project_dir=resolved_dir,
            targets=target,
            auto_sync=apply_sync,
            overwrite=overwrite,
        )
        return

    config = load_config(cfg_path) if safe_exists(cfg_path) else WeaveConfig()

    engine = SyncEngine()
    report = engine.adopt(
        config,
        scope=scope,
        config_path=cfg_path,
        project_dir=resolved_dir,
        targets=target,
        include_servers=select,
        write=not dry_run,
        overwrite_existing=overwrite,
    )
    if json_output:
        emit_json(report)
    else:
        render_adopt_report(report)

    if apply_sync and not dry_run:
        result = engine.sync(config, scope=scope, config_path=cfg_path, project_dir=resolved_dir)
        if not json_output:
            render_sync_result(result, show_diff=False)
        if result.errors:
            raise typer.Exit(code=1)


@app.command()
def sync(
    project: Annotated[bool, typer.Option("--project", "-P", help="Sync project-scoped .mcpweave.yaml.")] = False,
    project_dir: Annotated[Path | None, typer.Option("--dir", "-C", help="Target project directory (implies --project).")] = None,
    config_file: Annotated[Path | None, typer.Option("--config", "-c", help="Custom config file path.")] = None,
    target: Annotated[list[str] | None, typer.Option("--target", "-t", help="Sync only specific harness target(s).")] = None,
    profile: Annotated[str | None, typer.Option("--profile", "-p", help="Activate a named server profile.")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", "-n", help="Preview diffs without writing files.")] = False,
    force: Annotated[bool, typer.Option("--force", "-f", help="Overwrite manually drifted server entries.")] = False,
    resolve_secrets: Annotated[
        bool | None,
        typer.Option(
            "--resolve-secrets/--keep-env-refs",
            help="Materialize ${VAR} placeholders from env/.env into target configs.",
        ),
    ] = None,
    diff: Annotated[bool, typer.Option("--diff/--no-diff", help="Show secret-redacted unified diffs.")] = True,
    json_output: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON output.")] = False,
) -> None:
    """Compile canonical MCP definitions and surgically sync them into all enabled harnesses."""
    scope, resolved_dir = _scope(project, project_dir)
    config, cfg_path = _load_or_fail(scope, config_file, resolved_dir)

    engine = SyncEngine()
    try:
        result = engine.sync(
            config,
            scope=scope,
            config_path=cfg_path,
            project_dir=resolved_dir,
            profile=profile,
            targets=target,
            resolve_secrets=resolve_secrets,
            dry_run=dry_run,
            force=force,
        )
    except KeyError as exc:
        err_console.print(f"[bold red]{exc}[/bold red]")
        raise typer.Exit(code=2) from exc

    if json_output:
        emit_json(result)
    else:
        render_sync_result(result, show_diff=diff)

    if result.errors:
        raise typer.Exit(code=1)


@app.command()
def status(
    project: Annotated[bool, typer.Option("--project", "-P", help="Inspect project-scoped sync status.")] = False,
    project_dir: Annotated[Path | None, typer.Option("--dir", "-C", help="Target project directory (implies --project).")] = None,
    config_file: Annotated[Path | None, typer.Option("--config", "-c", help="Custom config file path.")] = None,
    target: Annotated[list[str] | None, typer.Option("--target", "-t", help="Filter to specific target(s).")] = None,
    profile: Annotated[str | None, typer.Option("--profile", "-p", help="Check status under a specific profile.")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON output.")] = False,
) -> None:
    """Show sync and drift status across all registered AI coding harnesses."""
    scope, resolved_dir = _scope(project, project_dir)
    config, cfg_path = _load_or_fail(scope, config_file, resolved_dir)
    engine = SyncEngine()
    report = engine.status(
        config,
        scope=scope,
        config_path=cfg_path,
        project_dir=resolved_dir,
        profile=profile,
        targets=target,
    )
    if json_output:
        emit_json(report)
    else:
        render_status_report(report)


@app.command()
def doctor(
    project: Annotated[bool, typer.Option("--project", "-P", help="Run diagnostics on project-scoped config.")] = False,
    project_dir: Annotated[Path | None, typer.Option("--dir", "-C", help="Target project directory (implies --project).")] = None,
    config_file: Annotated[Path | None, typer.Option("--config", "-c", help="Custom config file path.")] = None,
    target: Annotated[list[str] | None, typer.Option("--target", "-t", help="Filter to specific target(s).")] = None,
    profile: Annotated[str | None, typer.Option("--profile", "-p", help="Evaluate under a specific profile.")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON output.")] = False,
) -> None:
    """Validate config, binaries, env vars, secret permissions, compatibility, and drift."""
    scope, resolved_dir = _scope(project, project_dir)
    config, cfg_path = _load_or_fail(scope, config_file, resolved_dir)
    engine = SyncEngine()
    report = engine.doctor(
        config,
        scope=scope,
        config_path=cfg_path,
        project_dir=resolved_dir,
        profile=profile,
        targets=target,
    )
    if json_output:
        emit_json(report)
    else:
        render_doctor_report(report)
    if not report.ok:
        raise typer.Exit(code=1)


@app.command()
def add(
    name: Annotated[str, typer.Argument(help="Unique server name (e.g. github, postgres, linear).")],
    command: Annotated[str | None, typer.Option("--command", help="Executable for stdio servers (e.g. npx, uvx).")] = None,
    arg: Annotated[list[str] | None, typer.Option("--arg", "-a", help="Command argument (repeatable).")] = None,
    cwd: Annotated[str | None, typer.Option("--cwd", help="Working directory for stdio server.")] = None,
    env: Annotated[list[str] | None, typer.Option("--env", "-e", help="Environment variable KEY=VALUE (repeatable).")] = None,
    url: Annotated[str | None, typer.Option("--url", help="Remote URL for http/sse servers.")] = None,
    transport: Annotated[str | None, typer.Option("--transport", help="Transport: stdio, http, or sse.")] = None,
    header: Annotated[list[str] | None, typer.Option("--header", "-H", help="HTTP header KEY=VALUE (repeatable).")] = None,
    timeout_ms: Annotated[int | None, typer.Option("--timeout-ms", help="Optional timeout in milliseconds.")] = None,
    description: Annotated[str | None, typer.Option("--description", "-d", help="Human-readable description.")] = None,
    only: Annotated[list[str] | None, typer.Option("--only", help="Sync only to these target IDs (repeatable).")] = None,
    exclude: Annotated[list[str] | None, typer.Option("--exclude", help="Exclude these target IDs (repeatable).")] = None,
    profile: Annotated[list[str] | None, typer.Option("--profile", "-p", help="Assign server to profile(s) (repeatable).")] = None,
    project: Annotated[bool, typer.Option("--project", "-P", help="Add to project-scoped .mcpweave.yaml.")] = False,
    project_dir: Annotated[Path | None, typer.Option("--dir", "-C", help="Target project directory (implies --project).")] = None,
    config_file: Annotated[Path | None, typer.Option("--config", "-c", help="Custom config file path.")] = None,
    apply_sync: Annotated[bool, typer.Option("--sync", help="Immediately sync after adding.")] = False,
) -> None:
    """Add or update an MCP server in your canonical registry."""
    scope, resolved_dir = _scope(project, project_dir)
    cfg_path = resolve_config_path(scope, config_path=config_file, project_dir=resolved_dir)
    config = load_config(cfg_path) if safe_exists(cfg_path) else WeaveConfig()

    env_map = _parse_kv_pairs(env or [], flag_name="--env")
    header_map = _parse_kv_pairs(header or [], flag_name="--header")

    try:
        spec = ServerSpec(
            transport=transport,  # type: ignore[arg-type]
            command=command,
            args=arg or [],
            cwd=cwd,
            env=env_map,
            url=url,
            headers=header_map,
            timeout_ms=timeout_ms,
            description=description,
            only=only or [],
            exclude=exclude or [],
            profiles=profile or [],
        )
    except Exception as exc:
        err_console.print(f"[bold red]Invalid server specification:[/bold red] {exc}")
        raise typer.Exit(code=2) from exc

    config.servers[name] = spec
    save_config(config, cfg_path)
    console.print(f"[green]Saved server '{name}'[/green] ({spec.transport}) in {cfg_path}")

    if apply_sync:
        engine = SyncEngine()
        result = engine.sync(config, scope=scope, config_path=cfg_path, project_dir=resolved_dir)
        render_sync_result(result, show_diff=False)
        if result.errors:
            raise typer.Exit(code=1)


@app.command()
def remove(
    name: Annotated[str, typer.Argument(help="Server name to remove from canonical registry.")],
    project: Annotated[bool, typer.Option("--project", "-P", help="Remove from project-scoped .mcpweave.yaml.")] = False,
    project_dir: Annotated[Path | None, typer.Option("--dir", "-C", help="Target project directory (implies --project).")] = None,
    config_file: Annotated[Path | None, typer.Option("--config", "-c", help="Custom config file path.")] = None,
    apply_sync: Annotated[bool, typer.Option("--sync", help="Immediately sync removal to all harnesses.")] = False,
) -> None:
    """Remove an MCP server from your canonical registry (and optionally prune from harnesses)."""
    scope, resolved_dir = _scope(project, project_dir)
    config, cfg_path = _load_or_fail(scope, config_file, resolved_dir)

    if name not in config.servers:
        err_console.print(f"[yellow]Server '{name}' is not defined in {cfg_path}.[/yellow]")
        raise typer.Exit(code=1)

    del config.servers[name]
    save_config(config, cfg_path)
    console.print(f"[green]Removed server '{name}'[/green] from {cfg_path}")

    if apply_sync:
        engine = SyncEngine()
        result = engine.sync(config, scope=scope, config_path=cfg_path, project_dir=resolved_dir)
        render_sync_result(result, show_diff=False)
        if result.errors:
            raise typer.Exit(code=1)


def _delete_impl(
    names: list[str] | None,
    *,
    project: bool,
    project_dir: Path | None,
    config_file: Path | None,
    target: list[str] | None,
    interactive: bool,
    keep_in_registry: bool,
    global_only: bool,
    dry_run: bool,
    yes: bool,
    diff: bool,
    json_output: bool,
) -> None:
    scope, resolved_dir = _scope(project, project_dir)
    cfg_path = resolve_config_path(scope, config_path=config_file, project_dir=resolved_dir)
    config = load_config(cfg_path) if safe_exists(cfg_path) else None
    engine = SyncEngine()

    selected_names = list(names or [])
    chosen_targets = list(target) if target else None

    # Interactive picker when no server names are given or --interactive is set
    if interactive or not selected_names:
        if json_output:
            err_console.print("[bold red]Provide server name(s) when using --json.[/bold red]")
            raise typer.Exit(code=2)
        report = engine.discover(
            config or WeaveConfig(),
            scope=scope,
            config_path=cfg_path,
            project_dir=resolved_dir,
            targets=chosen_targets,
            include_local_projects=not global_only,
        )
        if not report.servers:
            render_discovery_report(report, numbered=False)
            return

        use_tui = is_interactive_tty()
        if use_tui:
            displayed = sort_discovered_servers(report.servers, sort_by="coverage")
            picker_items = _build_server_picker_items(displayed, report, preselect_all=False)
            # Ensure nothing is pre-checked in destructive delete mode!
            for pi in picker_items:
                pi.selected = False
            picked = interactive_multi_select(
                f"Select MCP server(s) to DELETE ({scope} scope)",
                picker_items,
                accent="red",
                confirm_label="Next: Review Delete",
            )
            if not picked:
                console.print("[dim]No servers selected. Nothing deleted.[/dim]")
                return
            selected_names = picked
        else:
            displayed = render_discovery_report(report, numbered=True, sort_by="coverage")
            server_names = [s.name for s in displayed]
            while True:
                raw = typer.prompt(
                    "\nSelect server(s) to DELETE from harnesses (e.g. 1,3, 2-5, names, or none)",
                    default="none",
                )
                try:
                    selected_names = parse_selection(raw, server_names)
                    break
                except ValueError as exc:
                    err_console.print(f"[yellow]{exc}[/yellow]")
            if not selected_names:
                console.print("[dim]No servers selected. Nothing deleted.[/dim]")
                return

        if chosen_targets is None:
            by_name = {s.name: s for s in displayed}
            affected_harnesses: list[str] = []
            for sname in selected_names:
                for h in by_name[sname].present_in:
                    if h not in affected_harnesses:
                        affected_harnesses.append(h)
            if len(affected_harnesses) > 1:
                if use_tui:
                    harness_items = [
                        PickerItem(
                            value=h,
                            label=h,
                            meta=f"Remove {', '.join(s for s in selected_names if h in by_name[s].present_in)}",
                            badge="selected",
                            badge_style="class:badge-warn",
                            selected=True,
                        )
                        for h in affected_harnesses
                    ]
                    picked_t = interactive_multi_select(
                        "Delete selected server(s) from which harnesses?",
                        harness_items,
                        accent="red",
                        confirm_label="Review Deletion",
                    )
                    if not picked_t:
                        console.print("[dim]No harnesses selected. Nothing deleted.[/dim]")
                        return
                    if len(picked_t) < len(affected_harnesses):
                        chosen_targets = picked_t
                else:
                    console.print(f"[dim]Present in harnesses:[/dim] {', '.join(affected_harnesses)}")
                    while True:
                        raw_t = typer.prompt(
                            "Delete from which harnesses? (all, or comma-separated harness IDs)",
                            default="all",
                        )
                        try:
                            picked_t = parse_selection(raw_t, affected_harnesses)
                            if not picked_t:
                                console.print("[dim]No harnesses selected. Nothing deleted.[/dim]")
                                return
                            if len(picked_t) < len(affected_harnesses):
                                chosen_targets = picked_t
                            break
                        except ValueError as exc:
                            err_console.print(f"[yellow]{exc}[/yellow]")

    # Always preview first so confirmation shows exact files & servers to remove
    preview = engine.delete_servers(
        selected_names,
        config=config,
        scope=scope,
        config_path=cfg_path,
        project_dir=resolved_dir,
        targets=chosen_targets,
        remove_from_registry=not keep_in_registry,
        include_local_projects=not global_only,
        dry_run=True,
    )

    if dry_run:
        if json_output:
            emit_json(preview)
        else:
            render_delete_result(preview, show_diff=diff)
        return

    if not preview.plans and not preview.removed_from_registry:
        if json_output:
            emit_json(preview)
        else:
            render_delete_result(preview, show_diff=False)
        raise typer.Exit(code=1)

    if not yes and not json_output:
        render_delete_result(preview, show_diff=diff)
        confirmed = typer.confirm(
            f"Delete {', '.join(selected_names)} from {len(preview.plans)} file(s)? (backup will be created)",
            default=False,
        )
        if not confirmed:
            console.print("[dim]Aborted. Nothing deleted.[/dim]")
            return

    result = engine.delete_servers(
        selected_names,
        config=config,
        scope=scope,
        config_path=cfg_path,
        project_dir=resolved_dir,
        targets=chosen_targets,
        remove_from_registry=not keep_in_registry,
        include_local_projects=not global_only,
        dry_run=False,
    )
    if json_output:
        emit_json(result)
    else:
        render_delete_result(result, show_diff=False)


@app.command("delete")
def delete_servers(
    names: Annotated[
        list[str] | None,
        typer.Argument(help="Server name(s) to delete across harnesses (omit for interactive picker)."),
    ] = None,
    project: Annotated[bool, typer.Option("--project", "-P", help="Delete from project-scoped configs.")] = False,
    project_dir: Annotated[Path | None, typer.Option("--dir", "-C", help="Target project directory (implies --project).")] = None,
    config_file: Annotated[Path | None, typer.Option("--config", "-c", help="Custom config file path.")] = None,
    target: Annotated[list[str] | None, typer.Option("--target", "-t", help="Delete only from specific harness ID(s).")] = None,
    interactive: Annotated[bool, typer.Option("--interactive", "-i", help="Launch interactive deletion picker.")] = False,
    keep_in_registry: Annotated[
        bool,
        typer.Option("--keep-in-registry", help="Keep server in servers.yaml while deleting from target harness(es)."),
    ] = False,
    global_only: Annotated[
        bool,
        typer.Option("--global-only", help="Do not delete from Claude Code per-project local buckets in ~/.claude.json."),
    ] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", "-n", help="Preview deletions without writing files.")] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation prompt.")] = False,
    diff: Annotated[bool, typer.Option("--diff/--no-diff", help="Show diffs in preview.")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON output.")] = False,
) -> None:
    """Surgically delete MCP server(s) directly from any harness config (managed or unmanaged) with backup."""
    _delete_impl(
        names,
        project=project,
        project_dir=project_dir,
        config_file=config_file,
        target=target,
        interactive=interactive,
        keep_in_registry=keep_in_registry,
        global_only=global_only,
        dry_run=dry_run,
        yes=yes,
        diff=diff,
        json_output=json_output,
    )


@app.command("rm", hidden=False)
def rm_servers(
    names: Annotated[
        list[str] | None,
        typer.Argument(help="Alias for `delete`: server name(s) to delete across harnesses."),
    ] = None,
    project: Annotated[bool, typer.Option("--project", "-P", help="Delete from project-scoped configs.")] = False,
    project_dir: Annotated[Path | None, typer.Option("--dir", "-C", help="Target project directory (implies --project).")] = None,
    config_file: Annotated[Path | None, typer.Option("--config", "-c", help="Custom config file path.")] = None,
    target: Annotated[list[str] | None, typer.Option("--target", "-t", help="Delete only from specific harness ID(s).")] = None,
    interactive: Annotated[bool, typer.Option("--interactive", "-i", help="Launch interactive deletion picker.")] = False,
    keep_in_registry: Annotated[
        bool,
        typer.Option("--keep-in-registry", help="Keep server in servers.yaml while deleting from target harness(es)."),
    ] = False,
    global_only: Annotated[
        bool,
        typer.Option("--global-only", help="Do not delete from Claude Code per-project local buckets in ~/.claude.json."),
    ] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", "-n", help="Preview deletions without writing files.")] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation prompt.")] = False,
    diff: Annotated[bool, typer.Option("--diff/--no-diff", help="Show diffs in preview.")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON output.")] = False,
) -> None:
    """Alias for `mcpweave delete`: delete MCP server(s) directly from harness configs with backup."""
    _delete_impl(
        names,
        project=project,
        project_dir=project_dir,
        config_file=config_file,
        target=target,
        interactive=interactive,
        keep_in_registry=keep_in_registry,
        global_only=global_only,
        dry_run=dry_run,
        yes=yes,
        diff=diff,
        json_output=json_output,
    )


@app.command()
def inspect(
    name: Annotated[str, typer.Argument(help="MCP server name to inspect across all harnesses.")],
    project: Annotated[bool, typer.Option("--project", "-P", help="Inspect in project scope.")] = False,
    project_dir: Annotated[Path | None, typer.Option("--dir", "-C", help="Target project directory (implies --project).")] = None,
    config_file: Annotated[Path | None, typer.Option("--config", "-c", help="Custom config file path.")] = None,
    health: Annotated[
        bool,
        typer.Option("--health", help="Check npm / PyPI / GitHub maintenance status (24h cached)."),
    ] = False,
    probe: Annotated[
        bool,
        typer.Option("--probe", help="Connect to the live MCP server (initialize -> tools/list) to list tools & token cost."),
    ] = False,
    refresh: Annotated[bool, typer.Option("--refresh", help="Bypass 24h maintenance cache.")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON output.")] = False,
) -> None:
    """Inspect a single MCP server across every harness, optionally checking maintenance health and live MCP tools."""
    scope, resolved_dir = _scope(project, project_dir)
    cfg_path = resolve_config_path(scope, config_path=config_file, project_dir=resolved_dir)
    config = load_config(cfg_path) if safe_exists(cfg_path) else WeaveConfig()
    engine = SyncEngine()
    report = engine.discover(config, scope=scope, config_path=cfg_path, project_dir=resolved_dir)

    match = next((s for s in report.servers if s.name == name), None)
    if match is None:
        err_console.print(f"[yellow]Server '{name}' was not found in any harness ({scope} scope).[/yellow]")
        raise typer.Exit(code=1)

    canonical = config.servers.get(name)
    spec = match.sources[match.recommended_source]
    maint_info = fetch_maintenance_info(spec, force_refresh=refresh) if health else None
    probe_res = None
    if probe:
        env_file = resolve_env_file(config, cfg_path)
        probe_res = probe_mcp_server(spec, resolver=SecretResolver(env_file=env_file))

    if json_output:
        emit_json(
            {
                "server": match.model_dump(mode="json"),
                "in_registry": canonical is not None,
                "maintenance": maint_info.model_dump(mode="json") if maint_info else None,
                "probe": probe_res.model_dump(mode="json") if probe_res else None,
            }
        )
    else:
        render_server_inspect(match, canonical_spec=canonical, maintenance=maint_info, probe=probe_res)


@app.command()
def enable(
    name: Annotated[str, typer.Argument(help="Canonical server name to enable.")],
    project: Annotated[bool, typer.Option("--project", "-P", help="Modify project-scoped .mcpweave.yaml.")] = False,
    project_dir: Annotated[Path | None, typer.Option("--dir", "-C", help="Target project directory (implies --project).")] = None,
    config_file: Annotated[Path | None, typer.Option("--config", "-c", help="Custom config file path.")] = None,
    apply_sync: Annotated[bool, typer.Option("--sync", help="Immediately sync enabled server to all harnesses.")] = False,
) -> None:
    """Enable a previously disabled MCP server in your canonical registry."""
    scope, resolved_dir = _scope(project, project_dir)
    config, cfg_path = _load_or_fail(scope, config_file, resolved_dir)
    if name not in config.servers:
        err_console.print(f"[yellow]Server '{name}' is not defined in {cfg_path}.[/yellow]")
        raise typer.Exit(code=1)
    config.servers[name].enabled = True
    save_config(config, cfg_path)
    console.print(f"[green]Enabled '{name}'[/green] in {cfg_path}")
    if apply_sync:
        engine = SyncEngine()
        result = engine.sync(config, scope=scope, config_path=cfg_path, project_dir=resolved_dir)
        render_sync_result(result, show_diff=False)
        if result.errors:
            raise typer.Exit(code=1)


@app.command()
def disable(
    name: Annotated[str, typer.Argument(help="Canonical server name to disable without deleting.")],
    project: Annotated[bool, typer.Option("--project", "-P", help="Modify project-scoped .mcpweave.yaml.")] = False,
    project_dir: Annotated[Path | None, typer.Option("--dir", "-C", help="Target project directory (implies --project).")] = None,
    config_file: Annotated[Path | None, typer.Option("--config", "-c", help="Custom config file path.")] = None,
    apply_sync: Annotated[bool, typer.Option("--sync", help="Immediately prune disabled server from harnesses.")] = False,
) -> None:
    """Disable an MCP server in your canonical registry without losing its configuration."""
    scope, resolved_dir = _scope(project, project_dir)
    config, cfg_path = _load_or_fail(scope, config_file, resolved_dir)
    if name not in config.servers:
        err_console.print(f"[yellow]Server '{name}' is not defined in {cfg_path}.[/yellow]")
        raise typer.Exit(code=1)
    config.servers[name].enabled = False
    save_config(config, cfg_path)
    console.print(f"[yellow]Disabled '{name}'[/yellow] in {cfg_path}")
    if apply_sync:
        engine = SyncEngine()
        result = engine.sync(config, scope=scope, config_path=cfg_path, project_dir=resolved_dir)
        render_sync_result(result, show_diff=False)
        if result.errors:
            raise typer.Exit(code=1)


@app.command()
def rename(
    old_name: Annotated[str, typer.Argument(help="Existing canonical server name.")],
    new_name: Annotated[str, typer.Argument(help="New canonical server name.")],
    project: Annotated[bool, typer.Option("--project", "-P", help="Modify project-scoped .mcpweave.yaml.")] = False,
    project_dir: Annotated[Path | None, typer.Option("--dir", "-C", help="Target project directory (implies --project).")] = None,
    config_file: Annotated[Path | None, typer.Option("--config", "-c", help="Custom config file path.")] = None,
    apply_sync: Annotated[bool, typer.Option("--sync", help="Immediately sync rename across harnesses.")] = False,
) -> None:
    """Rename a server in your canonical registry (useful for consolidating duplicates)."""
    scope, resolved_dir = _scope(project, project_dir)
    config, cfg_path = _load_or_fail(scope, config_file, resolved_dir)
    if old_name not in config.servers:
        err_console.print(f"[yellow]Server '{old_name}' is not defined in {cfg_path}.[/yellow]")
        raise typer.Exit(code=1)
    if new_name in config.servers:
        err_console.print(f"[bold red]Server '{new_name}' already exists in {cfg_path}.[/bold red]")
        raise typer.Exit(code=1)
    config.servers[new_name] = config.servers.pop(old_name)
    save_config(config, cfg_path)
    console.print(f"[green]Renamed '{old_name}' → '{new_name}'[/green] in {cfg_path}")
    if apply_sync:
        engine = SyncEngine()
        result = engine.sync(config, scope=scope, config_path=cfg_path, project_dir=resolved_dir)
        render_sync_result(result, show_diff=False)
        if result.errors:
            raise typer.Exit(code=1)


@app.command("list")
def list_servers(
    project: Annotated[bool, typer.Option("--project", "-P", help="List project-scoped servers.")] = False,
    project_dir: Annotated[Path | None, typer.Option("--dir", "-C", help="Target project directory (implies --project).")] = None,
    config_file: Annotated[Path | None, typer.Option("--config", "-c", help="Custom config file path.")] = None,
    profile: Annotated[str | None, typer.Option("--profile", "-p", help="Filter by profile.")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON output.")] = False,
) -> None:
    """List all MCP servers defined in your canonical registry."""
    scope, resolved_dir = _scope(project, project_dir)
    config, _ = _load_or_fail(scope, config_file, resolved_dir)
    if json_output:
        servers = {
            k: v.model_dump(mode="json")
            for k, v in config.servers.items()
            if not profile or not v.profiles or profile in v.profiles
        }
        emit_json({"servers": servers})
    else:
        render_servers_list(config, profile=profile)


@app.command()
def targets(
    project: Annotated[bool, typer.Option("--project", "-P", help="Show project-scope target paths.")] = False,
    project_dir: Annotated[Path | None, typer.Option("--dir", "-C", help="Target project directory (implies --project).")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON output.")] = False,
) -> None:
    """List all registered AI coding harness adapters, capabilities, and resolved paths."""
    scope, resolved_dir = _scope(project, project_dir)
    registry = default_registry()
    rows: list[dict[str, object]] = []
    for adapter in registry.all():
        caps = adapter.capabilities
        resolved = adapter.resolve_path(scope, TargetConfig(), project_dir=resolved_dir)
        rows.append(
            {
                "id": adapter.id,
                "display_name": adapter.display_name,
                "category": caps.category,
                "format": caps.format,
                "installed": adapter.is_installed(),
                "path": str(resolved) if resolved else None,
                "supports_project": caps.supports_project_scope,
                "supports_http": caps.supports_http,
                "supports_sse": caps.supports_sse,
                "supports_env_expansion": caps.supports_env_expansion,
            }
        )

    if json_output:
        emit_json({"scope": scope, "targets": rows})
        return

    table = Table(title=f"Registered Harness Adapters ({len(rows)} total — {scope} scope)")
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Harness")
    table.add_column("Type", style="magenta", no_wrap=True)
    table.add_column("Format", no_wrap=True)
    table.add_column("Installed", no_wrap=True)
    table.add_column("Transports", style="dim")
    table.add_column("Resolved Path", style="dim")

    for r in rows:
        transports = ["stdio"]
        if r["supports_http"]:
            transports.append("http")
        if r["supports_sse"]:
            transports.append("sse")
        table.add_row(
            str(r["id"]),
            str(r["display_name"]),
            str(r["category"]),
            str(r["format"]),
            "[green]yes[/green]" if r["installed"] else "[dim]no[/dim]",
            ", ".join(transports),
            str(r["path"] or "— (user scope only)"),
        )
    console.print(table)


@app.command()
def rollback(
    snapshot_id: Annotated[str | None, typer.Argument(help="Snapshot ID to restore (defaults to latest).")] = None,
    list_only: Annotated[bool, typer.Option("--list", "-l", help="List available backup snapshots.")] = False,
    project: Annotated[bool, typer.Option("--project", "-P", help="Use project-scoped backup snapshots.")] = False,
    project_dir: Annotated[Path | None, typer.Option("--dir", "-C", help="Target project directory (implies --project).")] = None,
    config_file: Annotated[Path | None, typer.Option("--config", "-c", help="Custom config file path.")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON output.")] = False,
) -> None:
    """List or restore automatic pre-sync backup snapshots."""
    scope, resolved_dir = _scope(project, project_dir)
    cfg_path = resolve_config_path(scope, config_path=config_file, project_dir=resolved_dir)
    state_dir = resolve_state_dir(scope, config_path=cfg_path, project_dir=resolved_dir)
    backups = BackupManager(state_dir)

    if list_only:
        snaps = backups.list_snapshots()
        if json_output:
            emit_json({"snapshots": snaps})
            return
        if not snaps:
            console.print("[dim]No backup snapshots found.[/dim]")
            return
        table = Table(title="Backup Snapshots (newest first)")
        table.add_column("Snapshot ID", style="cyan")
        table.add_column("Created At", style="dim")
        table.add_column("Files", justify="right")
        for s in snaps:
            table.add_row(str(s["id"]), str(s["created_at"]), str(len(s.get("entries", []))))
        console.print(table)
        return

    try:
        restored_id, restored_paths = backups.restore_snapshot(snapshot_id)
    except FileNotFoundError as exc:
        err_console.print(f"[bold red]{exc}[/bold red]")
        raise typer.Exit(code=1) from exc

    if json_output:
        emit_json({"restored_snapshot": restored_id, "restored_paths": restored_paths})
        return

    console.print(f"[green]Restored snapshot {restored_id}:[/green]")
    for p in restored_paths:
        console.print(f"  • {p}")


@app.command()
def watch(
    project: Annotated[bool, typer.Option("--project", "-P", help="Watch project-scoped .mcpweave.yaml.")] = False,
    project_dir: Annotated[Path | None, typer.Option("--dir", "-C", help="Target project directory (implies --project).")] = None,
    config_file: Annotated[Path | None, typer.Option("--config", "-c", help="Custom config file path.")] = None,
    target: Annotated[list[str] | None, typer.Option("--target", "-t", help="Sync only specific target(s).")] = None,
    profile: Annotated[str | None, typer.Option("--profile", "-p", help="Profile to sync.")] = None,
    resolve_secrets: Annotated[
        bool | None,
        typer.Option("--resolve-secrets/--keep-env-refs", help="Materialize ${VAR} placeholders."),
    ] = None,
    debounce: Annotated[float, typer.Option("--debounce", help="Debounce interval in seconds.")] = 0.4,
) -> None:
    """Watch your canonical config (and .env) and auto-sync all harnesses on save."""
    scope, resolved_dir = _scope(project, project_dir)
    config, cfg_path = _load_or_fail(scope, config_file, resolved_dir)
    env_file = resolve_env_file(config, cfg_path)
    watched_files = {cfg_path.resolve()}
    if env_file is not None:
        watched_files.add(env_file.resolve())

    engine = SyncEngine()
    timer_lock = threading.Lock()
    pending_timer: list[threading.Timer | None] = [None]

    def _run_sync() -> None:
        try:
            fresh = load_config(cfg_path)
            result = engine.sync(
                fresh,
                scope=scope,
                config_path=cfg_path,
                project_dir=resolved_dir,
                profile=profile,
                targets=target,
                resolve_secrets=resolve_secrets,
            )
            render_sync_result(result, show_diff=False)
        except Exception as exc:
            err_console.print(f"[bold red]Watch sync failed:[/bold red] {exc}")

    class _Handler(FileSystemEventHandler):
        def on_any_event(self, event: FileSystemEvent) -> None:
            if event.is_directory:
                return
            candidates = [Path(str(event.src_path)).resolve()]
            dest = getattr(event, "dest_path", None)
            if dest:
                candidates.append(Path(str(dest)).resolve())
            if not any(p in watched_files for p in candidates):
                return
            with timer_lock:
                if pending_timer[0] is not None:
                    pending_timer[0].cancel()
                t = threading.Timer(debounce, _run_sync)
                t.daemon = True
                pending_timer[0] = t
                t.start()

    observer = Observer()
    watch_dirs = {p.parent for p in watched_files}
    handler = _Handler()
    for d in watch_dirs:
        observer.schedule(handler, str(d), recursive=False)

    console.print(f"[cyan]Watching[/cyan] {', '.join(str(p) for p in sorted(watched_files))} (Ctrl+C to stop)...")
    observer.start()
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        console.print("\n[dim]Stopped watching.[/dim]")
    finally:
        observer.stop()
        observer.join()


def main() -> None:
    app()
