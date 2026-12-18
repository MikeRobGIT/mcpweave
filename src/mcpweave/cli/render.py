"""Rich terminal output renderers, selection parser, and structured JSON helpers for mcpweave CLI."""

from __future__ import annotations

import json
import re
from typing import Any

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from mcpweave.core.models import (
    AdoptReport,
    DeleteResult,
    DiscoveredServer,
    DiscoveryReport,
    DoctorReport,
    StatusReport,
    SyncResult,
    WeaveConfig,
)

console = Console()
err_console = Console(stderr=True)


def emit_json(payload: Any) -> None:
    """Print deterministic JSON to stdout for scripting, GUI wrappers, or SaaS integrations."""
    if hasattr(payload, "model_dump"):
        data = payload.model_dump(mode="json")
    else:
        data = payload
    print(json.dumps(data, indent=2, ensure_ascii=False))


def render_sync_result(result: SyncResult, *, show_diff: bool = True) -> None:
    if result.errors:
        for err in result.errors:
            err_console.print(f"[bold red]ERROR:[/bold red] {err}")
        return

    mode_label = "[yellow]DRY RUN[/yellow]" if result.dry_run else "[green]APPLIED[/green]"
    table = Table(title=f"mcpweave sync ({result.scope}) — {mode_label}", show_lines=False)
    table.add_column("Target(s)", style="cyan", no_wrap=True)
    table.add_column("Config Path", style="dim")
    table.add_column("Changes", style="white")
    table.add_column("Preserved", style="dim")
    table.add_column("State", no_wrap=True)

    for plan in result.plans:
        changes: list[str] = []
        if plan.added:
            changes.append(f"[green]+{len(plan.added)} ({', '.join(plan.added)})[/green]")
        if plan.updated:
            changes.append(f"[yellow]~{len(plan.updated)} ({', '.join(plan.updated)})[/yellow]")
        if plan.removed:
            changes.append(f"[red]-{len(plan.removed)} ({', '.join(plan.removed)})[/red]")
        if not changes:
            changes.append("[dim]no changes[/dim]")

        preserved = ", ".join(plan.unmanaged_preserved) if plan.unmanaged_preserved else "—"
        if plan.drifted_servers:
            state_badge = f"[bold red]drifted ({len(plan.drifted_servers)})[/bold red]"
        elif plan.changed:
            state_badge = "[yellow]would update[/yellow]" if result.dry_run else "[green]synced[/green]"
        else:
            state_badge = "[green]in sync[/green]"

        table.add_row(
            ", ".join(plan.targets),
            plan.path,
            " ".join(changes),
            preserved,
            state_badge,
        )

    console.print(table)


    if result.backup_id:
        console.print(f"[dim]Backup snapshot created:[/dim] [cyan]{result.backup_id}[/cyan] (restore with `mcpweave rollback`)")

    if show_diff:
        for plan in result.plans:
            if plan.diff_redacted:
                console.print(
                    Panel(
                        Syntax(plan.diff_redacted, "diff", theme="monokai", word_wrap=False),
                        title=f"Diff: {', '.join(plan.targets)} ({plan.path})",
                        border_style="blue",
                    )
                )

    if result.notes:
        console.print("\n[bold]Compatibility Notes:[/bold]")
        for note in result.notes:
            color = {"info": "blue", "warning": "yellow", "error": "red"}[note.level]
            prefix = f"{note.target}" + (f"/{note.server}" if note.server else "")
            console.print(f"  [{color}]{note.level.upper()}[/{color}] [dim]\\[{prefix}][/dim] {note.message}")


def render_status_report(report: StatusReport) -> None:
    table = Table(title=f"mcpweave status ({report.scope}) — {report.config_path}")
    table.add_column("Target", style="cyan", no_wrap=True)
    table.add_column("Installed", no_wrap=True)
    table.add_column("Path", style="dim")
    table.add_column("Managed", justify="right")
    table.add_column("Unmanaged", justify="right")
    table.add_column("Sync State", no_wrap=True)

    for item in report.targets:
        installed = "[green]yes[/green]" if item.installed else "[dim]no[/dim]"
        if not item.enabled:
            sync_state = "[dim]disabled[/dim]"
        elif item.drifted_servers:
            sync_state = f"[bold red]drifted ({', '.join(item.drifted_servers)})[/bold red]"
        elif item.in_sync:
            sync_state = "[green]in sync[/green]"
        else:
            parts: list[str] = []
            if item.pending_added:
                parts.append(f"+{len(item.pending_added)}")
            if item.pending_updated:
                parts.append(f"~{len(item.pending_updated)}")
            if item.pending_removed:
                parts.append(f"-{len(item.pending_removed)}")
            sync_state = f"[yellow]pending ({' '.join(parts) or 'changes'})[/yellow]"

        table.add_row(
            f"{item.target}",
            installed,
            item.path,
            str(len(item.managed_servers)),
            str(len(item.unmanaged_servers)),
            sync_state,
        )

    console.print(table)



def render_adopt_report(report: AdoptReport) -> None:
    console.print(f"[bold]Scanned targets ({report.scope}):[/bold] {', '.join(report.scanned_targets) or 'none found'}")
    total_imported = sum(len(v) for v in report.imported.values())
    if total_imported:
        table = Table(title=f"Imported {total_imported} server(s) into {report.config_path}")
        table.add_column("Source Harness", style="cyan")
        table.add_column("Imported Servers", style="green")
        for src, names in report.imported.items():
            table.add_row(src, ", ".join(sorted(names)))
        console.print(table)

    else:
        console.print("[dim]No new servers imported.[/dim]")

    if report.skipped_existing:
        console.print(
            f"[dim]Skipped already-defined servers:[/dim] {', '.join(report.skipped_existing)} "
            "(use --overwrite to replace)"
        )

    if report.conflicts:
        console.print("\n[bold yellow]Conflicts detected across harnesses:[/bold yellow]")
        for conflict in report.conflicts:
            sources = ", ".join(sorted(conflict.sources.keys()))
            console.print(
                f"  • [cyan]{conflict.server_name}[/cyan] differed across [{sources}] "
                f"→ kept definition from [bold]{conflict.chosen_source}[/bold]"
            )


def render_doctor_report(report: DoctorReport) -> None:
    table = Table(title=f"mcpweave doctor ({report.scope}) — {report.config_path}")
    table.add_column("Status", no_wrap=True)
    table.add_column("Check", style="cyan", no_wrap=True)
    table.add_column("Scope", style="dim", no_wrap=True)
    table.add_column("Details")

    for chk in report.checks:
        badge = {
            "ok": "[green]OK[/green]",
            "warn": "[yellow]WARN[/yellow]",
            "fail": "[bold red]FAIL[/bold red]",
        }[chk.status]
        scope_parts = [p for p in (chk.target, chk.server) if p]
        table.add_row(badge, chk.check, "/".join(scope_parts) or "global", chk.message)

    console.print(table)



def render_servers_list(config: WeaveConfig, *, profile: str | None = None) -> None:
    table = Table(title="Canonical MCP Servers")
    table.add_column("Name", style="cyan", no_wrap=True)
    table.add_column("Transport", no_wrap=True)
    table.add_column("Endpoint / Command")
    table.add_column("Targets", style="dim")
    table.add_column("Profiles", style="dim")
    table.add_column("Enabled", no_wrap=True)

    for name, spec in sorted(config.servers.items()):
        if profile and spec.profiles and profile not in spec.profiles:
            continue
        endpoint = (
            f"{spec.command} {' '.join(spec.args)}".strip()
            if spec.transport == "stdio"
            else (spec.url or "")
        )
        if spec.only:
            targets_str = f"only: {', '.join(spec.only)}"
        elif spec.exclude:
            targets_str = f"except: {', '.join(spec.exclude)}"
        else:
            targets_str = "all"
        profiles_str = ", ".join(spec.profiles) if spec.profiles else "all"
        enabled_str = "[green]yes[/green]" if spec.enabled else "[red]no[/red]"
        table.add_row(name, spec.transport or "", endpoint, targets_str, profiles_str, enabled_str)

    console.print(table)



def parse_selection(raw: str, items: list[str]) -> list[str]:
    """
    Parse interactive selection strings like:
    'all', 'none', '1,3', '1-4', 'all,-2', 'github,linear'.
    """
    text = raw.strip()
    if not text or text.lower() in ("all", "*"):
        return list(items)
    if text.lower() in ("none", "0"):
        return []

    tokens = [tok.strip() for tok in text.replace(" ", ",").split(",") if tok.strip()]
    selected: list[str] = []
    excluded: set[str] = set()

    def _add(name: str) -> None:
        if name not in selected:
            selected.append(name)

    def _resolve_single(token: str) -> str:
        if token.isdigit():
            idx = int(token)
            if 1 <= idx <= len(items):
                return items[idx - 1]
            raise ValueError(f"Index {idx} is out of range (1..{len(items)}).")
        if token in items:
            return token
        raise ValueError(f"Unknown selection '{token}'. Use numbers 1..{len(items)}, 'all', 'none', or names.")

    # If the user only typed exclusions like "-2,-4", start from all items
    if all(tok.startswith("-") for tok in tokens):
        selected = list(items)

    for tok in tokens:
        low = tok.lower()
        if low in ("all", "*"):
            for it in items:
                _add(it)
            continue
        if low == "none":
            selected.clear()
            continue
        if tok.startswith("-"):
            excluded.add(_resolve_single(tok[1:]))
            continue
        if "-" in tok and tok.split("-", 1)[0].isdigit() and tok.split("-", 1)[1].isdigit():
            start_s, end_s = tok.split("-", 1)
            start, end = int(start_s), int(end_s)
            if start < 1 or end > len(items) or start > end:
                raise ValueError(f"Range '{tok}' is out of bounds (1..{len(items)}).")
            for i in range(start, end + 1):
                _add(items[i - 1])
            continue
        _add(_resolve_single(tok))

    return [it for it in selected if it not in excluded]


def sort_discovered_servers(
    servers: list[DiscoveredServer],
    *,
    sort_by: str = "coverage",
) -> list[DiscoveredServer]:
    """Order discovered servers deterministically by coverage, conflicts, or name."""
    if sort_by == "name":
        return sorted(servers, key=lambda s: s.name.lower())
    if sort_by == "conflicts":
        return sorted(
            servers,
            key=lambda s: (not s.has_conflict, -len(s.present_in), s.name.lower()),
        )
    # Default ("coverage"): most-shared harnesses first, conflicts prioritized on tie, then name
    return sorted(
        servers,
        key=lambda s: (-len(s.present_in), not s.has_conflict, s.name.lower()),
    )


_INLINE_SECRET_KV = re.compile(
    r"(?i)\b([A-Z0-9_]*(?:API_?KEY|TOKEN|SECRET|PASSWORD|AUTH|PAT))\s*=\s*(\"[^\"]*\"|'[^']*'|[^&\s]+)"
)
_QUERY_SECRET = re.compile(r"(?i)([?&](?:api_?key|token|secret|key|auth)=)([^&\s]+)")


def redact_display_endpoint(text: str) -> str:
    """Mask inline API keys/tokens in CLI args or URL query strings for safe display/screenshots."""
    masked = _INLINE_SECRET_KV.sub(r"\1=***", text)
    masked = _QUERY_SECRET.sub(r"\1***", masked)
    return masked


def _format_transport_badge(transport: str | None) -> str:
    t = (transport or "").lower()
    if t == "stdio":
        return "[blue]stdio[/blue]"
    if t == "http":
        return "[magenta]http[/magenta]"
    if t == "sse":
        return "[yellow]sse[/yellow]"
    return t


def _format_present_in(item: DiscoveredServer, *, details: bool = False) -> str:
    """Format harness tags, noting when an entry comes only from a local project or plugin bucket."""
    parts: list[str] = []
    for tid in item.present_in:
        origins = item.source_origins.get(tid, [])
        if not origins or "primary" in origins:
            parts.append(tid)
        elif details:
            short = ", ".join(origins[:2]) + (f" +{len(origins) - 2}" if len(origins) > 2 else "")
            parts.append(f"{tid} [dim]({short})[/dim]")
        else:
            if all(o.startswith("plugin:") for o in origins):
                parts.append(f"{tid}[dim](plugin)[/dim]")
            else:
                parts.append(f"{tid}[dim](local)[/dim]")
    return ", ".join(parts)


def render_discovery_report(
    report: DiscoveryReport,
    *,
    numbered: bool = False,
    sort_by: str = "coverage",
    details: bool = False,
    conflicts_only: bool = False,
) -> list[DiscoveredServer]:
    """Render a polished cross-harness MCP server inventory dashboard and return displayed server order."""
    all_servers = report.servers
    displayed = [s for s in all_servers if s.has_conflict] if conflicts_only else list(all_servers)
    displayed = sort_discovered_servers(displayed, sort_by=sort_by)

    # 1. Compact summary header panel
    total = len(all_servers)
    stdio_cnt = sum(1 for s in all_servers if s.sources[s.recommended_source].transport == "stdio")
    http_cnt = sum(1 for s in all_servers if s.sources[s.recommended_source].transport == "http")
    sse_cnt = sum(1 for s in all_servers if s.sources[s.recommended_source].transport == "sse")
    multi_cnt = sum(1 for s in all_servers if len(s.present_in) > 1)
    single_cnt = total - multi_cnt
    conflict_cnt = sum(1 for s in all_servers if s.has_conflict)
    dup_cnt = len(report.possible_duplicates)

    transport_parts = []
    if stdio_cnt:
        transport_parts.append(f"[blue]{stdio_cnt} stdio[/blue]")
    if http_cnt:
        transport_parts.append(f"[magenta]{http_cnt} http[/magenta]")
    if sse_cnt:
        transport_parts.append(f"[yellow]{sse_cnt} sse[/yellow]")

    summary_lines: list[str] = []
    headline = f"[bold white]{total}[/bold white] unique MCP server(s)"
    if transport_parts:
        headline += "  [dim]·[/dim]  " + "  [dim]·[/dim]  ".join(transport_parts)
    if total:
        headline += f"  [dim]·[/dim]  [green]{multi_cnt} shared[/green]  [dim]·[/dim]  [dim]{single_cnt} single-harness[/dim]"
    summary_lines.append(headline)

    alert_parts: list[str] = []
    if conflict_cnt:
        alert_parts.append(f"[bold yellow]⚠ {conflict_cnt} conflict(s)[/bold yellow] [dim](definitions differ across harnesses)[/dim]")
    if dup_cnt:
        alert_parts.append(f"[magenta]≈ {dup_cnt} likely duplicate group(s)[/magenta]")
    if alert_parts:
        summary_lines.append("  [dim]·[/dim]  ".join(alert_parts))

    # Harness inventory breakdown sorted by server count desc
    counts = report.harness_server_counts
    populated = sorted(
        [(h, c) for h, c in counts.items() if c > 0],
        key=lambda kv: (-kv[1], kv[0]),
    )
    empty_installed = sorted(h for h, c in counts.items() if c == 0)
    if populated:
        pills = "  ".join(f"[cyan]{h}[/cyan] [bold]{c}[/bold]" for h, c in populated)
        summary_lines.append(f"[dim]Harnesses:[/dim] {pills}")
    if empty_installed:
        summary_lines.append(f"[dim]Installed with 0 servers:[/dim] [dim]{', '.join(empty_installed)}[/dim]")

    console.print(
        Panel(
            "\n".join(summary_lines),
            title=f"[bold cyan]mcpweave discover[/bold cyan] [dim]({report.scope} scope)[/dim]",
            border_style="cyan",
            box=box.ROUNDED,
            padding=(0, 1),
        )
    )

    if not displayed:
        if conflicts_only:
            console.print("[green]No conflicting MCP server definitions found across harnesses.[/green]")
        else:
            console.print("[yellow]No MCP servers were found in any harness config.[/yellow]")
        return []

    # Build quick lookup for duplicate badges
    dup_server_names = {name for grp in report.possible_duplicates for name in grp.server_names}

    wide = details or console.width >= 115
    total_pool = len(report.installed_targets) or len(report.scanned_targets) or 1

    table = Table(
        box=box.ROUNDED,
        border_style="dim",
        header_style="bold white",
        expand=True,
        padding=(0, 1),
    )
    if numbered:
        table.add_column("#", style="bold cyan", justify="right", width=3, no_wrap=True)
    table.add_column(
        "Server",
        style="bold cyan",
        ratio=2,
        overflow="fold" if details else "ellipsis",
        no_wrap=not details,
    )
    table.add_column("Type", width=5, no_wrap=True)
    if wide:
        table.add_column("Command / Endpoint", style="dim", ratio=3, overflow="ellipsis", no_wrap=not details)
    table.add_column("Present In", style="green", ratio=3, overflow="fold")
    table.add_column("Cov", justify="right", width=5, no_wrap=True)
    table.add_column("Status", width=11, no_wrap=True)

    for idx, item in enumerate(displayed, start=1):
        spec = item.sources[item.recommended_source]
        endpoint = redact_display_endpoint(
            f"{spec.command} {' '.join(spec.args)}".strip()
            if spec.transport == "stdio"
            else (spec.url or "")
        )
        if not details and len(endpoint) > 64:
            endpoint = endpoint[:61] + "…"

        cov_count = len(item.present_in)
        cov_str = (
            f"[green]{cov_count}/{total_pool}[/green]"
            if cov_count > 1
            else f"[dim]{cov_count}/{total_pool}[/dim]"
        )

        if item.has_conflict:
            status_str = "[bold yellow]⚠ differs[/bold yellow]"
        elif item.name in dup_server_names:
            status_str = "[magenta]≈ dup?[/magenta]"
        elif item.already_configured:
            status_str = "[green]✓ managed[/green]"
        else:
            status_str = "[cyan]● new[/cyan]"

        row: list[str] = []
        if numbered:
            row.append(str(idx))
        row.extend([item.name, _format_transport_badge(spec.transport)])
        if wide:
            row.append(endpoint)
        row.extend([_format_present_in(item, details=details), cov_str, status_str])
        table.add_row(*row)

    console.print(table)


    # 2. Possible duplicates callout
    if report.possible_duplicates and not conflicts_only:
        by_name = {s.name: s for s in all_servers}
        dup_lines: list[str] = []
        for grp in report.possible_duplicates:
            reason_label = "similar name" if grp.reason == "similar_name" else "same endpoint"
            labeled = [
                f"[cyan]{n}[/cyan] [dim]({', '.join(by_name[n].present_in)})[/dim]"
                if n in by_name
                else f"[cyan]{n}[/cyan]"
                for n in grp.server_names
            ]
            dup_lines.append(f"  [magenta]≈[/magenta] {' [dim]↔[/dim] '.join(labeled)}  [dim]\\[{reason_label}][/dim]")
        console.print(
            Panel(
                "\n".join(dup_lines),
                title="[bold magenta]Possible Duplicates[/bold magenta]",
                border_style="magenta",
                box=box.ROUNDED,
                padding=(0, 1),
            )
        )

    # 3. Side-by-side conflict details when --details or --conflicts-only is enabled
    if details or conflicts_only:
        conflicting = [s for s in displayed if s.has_conflict]
        if conflicting:
            console.print()
            for item in conflicting:
                render_conflict_choices(item)

    return displayed


def render_conflict_choices(server: DiscoveredServer) -> None:
    """Display differing definitions of a server side-by-side so the user can choose a canonical source."""
    table = Table(title=f"Conflicting definitions for '{server.name}' — choose canonical source")
    table.add_column("#", style="bold cyan", justify="right", no_wrap=True)
    table.add_column("Harness", style="cyan", no_wrap=True)
    table.add_column("Transport", no_wrap=True)
    table.add_column("Definition")

    for idx, src_id in enumerate(server.present_in, start=1):
        spec = server.sources[src_id]
        if spec.transport == "stdio":
            details = redact_display_endpoint(f"{spec.command} {' '.join(spec.args)}".strip())
            if spec.env:
                details += f"  env={sorted(spec.env.keys())}"
        else:
            details = redact_display_endpoint(str(spec.url or ""))
            if spec.headers:
                details += f"  headers={sorted(spec.headers.keys())}"
        rec = " [green](recommended)[/green]" if src_id == server.recommended_source else ""
        table.add_row(str(idx), f"{src_id}{rec}", spec.transport or "", details)

    console.print(table)



def render_delete_result(result: DeleteResult, *, show_diff: bool = False) -> None:
    """Render dry-run or applied surgical deletion summary across harness configs."""
    mode = "[yellow]DRY RUN[/yellow]" if result.dry_run else "[green]DELETED[/green]"
    if not result.plans and not result.removed_from_registry:
        console.print(
            f"[yellow]Nothing to delete.[/yellow] Not found: {', '.join(result.not_found) or '—'}"
        )
        return

    table = Table(
        title=f"mcpweave delete ({result.scope}) — {mode}",
        box=box.ROUNDED,
        border_style="dim",
        expand=True,
    )
    table.add_column("Target(s)", style="cyan", no_wrap=True)
    table.add_column("Config Path", style="dim", ratio=2, overflow="ellipsis")
    table.add_column("Removed", style="red", ratio=2, overflow="fold")
    table.add_column("Action", width=13, no_wrap=True)

    for plan in result.plans:
        table.add_row(
            ", ".join(plan.targets),
            plan.path,
            ", ".join(plan.removed_servers),
            "[yellow]would remove[/yellow]" if result.dry_run else "[green]removed[/green]",
        )

    if result.removed_from_registry:
        table.add_row(
            "mcpweave",
            "canonical registry",
            ", ".join(result.removed_from_registry),
            "[yellow]would remove[/yellow]" if result.dry_run else "[green]removed[/green]",
        )

    console.print(table)

    if result.not_found:
        console.print(f"[dim]Not found anywhere:[/dim] {', '.join(result.not_found)}")

    if result.backup_id:
        console.print(
            f"[dim]Backup snapshot created:[/dim] [cyan]{result.backup_id}[/cyan] "
            "(restore anytime with `mcpweave rollback`)"
        )

    if show_diff:
        for plan in result.plans:
            if plan.diff_redacted:
                console.print(
                    Panel(
                        Syntax(plan.diff_redacted, "diff", theme="monokai", word_wrap=False),
                        title=f"Diff: {', '.join(plan.targets)} ({plan.path})",
                        border_style="red",
                    )
                )


def render_server_inspect(
    server: DiscoveredServer,
    *,
    canonical_spec: Any | None = None,
    maintenance: Any | None = None,
    probe: Any | None = None,
) -> None:
    """Display full cross-harness inspection for a single MCP server (with secrets redacted)."""
    header_lines = [
        f"[bold cyan]{server.name}[/bold cyan]  [dim]·[/dim]  "
        f"Present in [green]{len(server.present_in)}[/green] harness(es): {', '.join(server.present_in)}",
        f"[dim]In canonical registry:[/dim] {'[green]yes[/green]' if canonical_spec is not None else '[yellow]no (unmanaged)[/yellow]'}  "
        f"[dim]·[/dim]  [dim]Consistent across harnesses:[/dim] "
        f"{'[yellow]no (differs!)[/yellow]' if server.has_conflict else '[green]yes[/green]'}",
    ]
    if maintenance is not None:
        v_colors = {
            "active": "green",
            "aging": "yellow",
            "stale": "red",
            "deprecated": "bold red",
            "archived": "bold red",
            "remote": "cyan",
            "local": "dim",
            "unknown": "dim",
        }
        vc = v_colors.get(maintenance.verdict, "dim")
        header_lines.append(
            f"[dim]Maintenance:[/dim] [{vc}]{maintenance.verdict.upper()}[/{vc}]"
            + (f" — {maintenance.verdict_reason}" if maintenance.verdict_reason else "")
        )
        if maintenance.description:
            header_lines.append(f"[dim]Purpose:[/dim] {maintenance.description}")
        if maintenance.package_name:
            pkg_line = f"[dim]Package:[/dim] [cyan]{maintenance.package_name}[/cyan] ({maintenance.ecosystem})"
            if maintenance.latest_version:
                pkg_line += f"  latest v{maintenance.latest_version}"
            if maintenance.github_stars is not None:
                pkg_line += f"  ★ {maintenance.github_stars:,}"
            header_lines.append(pkg_line)
    console.print(Panel("\n".join(header_lines), border_style="cyan", box=box.ROUNDED, padding=(0, 1)))

    table = Table(box=box.ROUNDED, border_style="dim", expand=True)
    table.add_column("Harness", style="cyan", width=13, overflow="ellipsis", no_wrap=True)
    table.add_column("Type", width=5, no_wrap=True)
    table.add_column("Origin", style="dim", ratio=2, overflow="fold")
    table.add_column("Command / Endpoint", ratio=3, overflow="fold")
    table.add_column("Env / Headers", style="dim", ratio=2, overflow="fold")

    for tid in server.present_in:
        spec = server.sources[tid]
        origins = "\n".join(server.source_origins.get(tid, ["primary"]))
        endpoint = redact_display_endpoint(
            f"{spec.command} {' '.join(spec.args)}".strip()
            if spec.transport == "stdio"
            else (spec.url or "")
        )
        keys_parts: list[str] = []
        if spec.env:
            keys_parts.append(f"env: {', '.join(sorted(spec.env.keys()))}")
        if spec.headers:
            keys_parts.append(f"hdr: {', '.join(sorted(spec.headers.keys()))}")
        table.add_row(
            tid,
            _format_transport_badge(spec.transport),
            origins,
            endpoint,
            "\n".join(keys_parts) or "—",
        )

    console.print(table)

    if probe is not None:
        if probe.status == "ok":
            tok_k = probe.total_estimated_tokens / 1000.0
            t_table = Table(
                title=(
                    f"Live MCP Tools ({len(probe.tools)} tools · ~{tok_k:.1f}k tokens · "
                    f"{probe.latency_ms}ms)"
                ),
                box=box.ROUNDED,
                border_style="green",
                expand=True,
            )
            t_table.add_column("Tool", style="bold green", ratio=2, overflow="fold")
            t_table.add_column("Params", justify="right", width=6, no_wrap=True, style="dim")
            t_table.add_column("Description", ratio=4, overflow="fold")
            for tool in probe.tools:
                first_line = tool.description.splitlines()[0].strip() if tool.description else "—"
                t_table.add_row(tool.name, str(tool.param_count), first_line)
            console.print(t_table)
        else:
            color = "yellow" if probe.status == "auth_required" else "red"
            console.print(
                f"[{color}]Live MCP probe {probe.status} ({probe.latency_ms}ms):[/{color}] {probe.error}"
            )
