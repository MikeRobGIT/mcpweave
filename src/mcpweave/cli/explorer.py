"""Interactive mouse + keyboard Discover Explorer TUI with Server Detail Inspector."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal

from mcpweave.cli.picker import scroll_delta
from mcpweave.cli.render import redact_display_endpoint, sort_discovered_servers
from mcpweave.core.inspector import (
    MaintenanceInfo,
    ProbeResult,
    extract_package_ref,
    fetch_maintenance_info,
    probe_mcp_server,
)
from mcpweave.core.models import DiscoveredServer, DiscoveryReport
from mcpweave.core.secrets import SecretResolver

SORT_CYCLE: tuple[str, ...] = ("coverage", "conflicts", "name")


@dataclass
class ExplorerAction:
    """Action requested by the user from inside the interactive Discover Explorer."""

    kind: Literal["quit", "delete", "sync"]
    server_name: str | None = None


@dataclass
class ExplorerState:
    """Pure, testable state machine for the two-screen Discover Explorer TUI."""

    report: DiscoveryReport
    sort_by: str = "coverage"
    mode: Literal["list", "detail"] = "list"
    cursor: int = 0
    list_scroll: int = 0
    detail_scroll: int = 0
    search_mode: bool = False
    query: str = ""
    active_server_name: str | None = None
    maintenance_cache: dict[str, MaintenanceInfo] = field(default_factory=dict)
    maintenance_loading: set[str] = field(default_factory=set)
    probe_cache: dict[str, ProbeResult] = field(default_factory=dict)
    probe_loading: set[str] = field(default_factory=set)
    status_flash: str = ""

    @property
    def duplicate_names(self) -> set[str]:
        return {name for grp in self.report.possible_duplicates for name in grp.server_names}

    @property
    def visible_servers(self) -> list[DiscoveredServer]:
        ordered = sort_discovered_servers(self.report.servers, sort_by=self.sort_by)
        if not self.query:
            return ordered
        terms = self.query.lower().split()
        out: list[DiscoveredServer] = []
        for srv in ordered:
            spec = srv.sources[srv.recommended_source]
            haystack = (
                f"{srv.name} {spec.transport or ''} {' '.join(srv.present_in)} "
                f"{spec.command or ''} {' '.join(spec.args)} {spec.url or ''}"
            ).lower()
            if all(t in haystack for t in terms):
                out.append(srv)
        return out

    def clamp_list_cursor(self) -> None:
        vis = self.visible_servers
        if not vis:
            self.cursor = 0
            self.list_scroll = 0
            return
        self.cursor = max(0, min(self.cursor, len(vis) - 1))

    def move_list(self, delta: int) -> None:
        vis = self.visible_servers
        if not vis:
            return
        self.cursor = max(0, min(self.cursor + delta, len(vis) - 1))

    def move_detail(self, delta: int) -> None:
        self.detail_scroll = max(0, self.detail_scroll + delta)

    def current_server(self) -> DiscoveredServer | None:
        if self.mode == "detail" and self.active_server_name:
            for srv in self.report.servers:
                if srv.name == self.active_server_name:
                    return srv
        vis = self.visible_servers
        if not vis:
            return None
        self.clamp_list_cursor()
        return vis[self.cursor]

    def open_detail(self, server_name: str | None = None) -> DiscoveredServer | None:
        if server_name is None:
            srv = self.current_server()
            if srv is None:
                return None
            server_name = srv.name
        self.active_server_name = server_name
        self.mode = "detail"
        self.detail_scroll = 0
        self.search_mode = False
        return self.current_server()

    def back_to_list(self) -> None:
        self.mode = "list"
        self.detail_scroll = 0
        self.status_flash = ""

    def cycle_sort(self) -> str:
        idx = SORT_CYCLE.index(self.sort_by) if self.sort_by in SORT_CYCLE else 0
        self.sort_by = SORT_CYCLE[(idx + 1) % len(SORT_CYCLE)]
        self.cursor = 0
        self.list_scroll = 0
        return self.sort_by

    def set_query(self, query: str) -> None:
        self.query = query
        self.cursor = 0
        self.list_scroll = 0


def _verdict_badge(verdict: str) -> tuple[str, str]:
    mapping: dict[str, tuple[str, str]] = {
        "active": ("● Active", "class:ok"),
        "aging": ("◐ Aging", "class:warn"),
        "stale": ("○ Stale", "class:danger"),
        "deprecated": ("✖ Deprecated", "class:danger"),
        "archived": ("✖ Archived", "class:danger"),
        "remote": ("◆ Hosted Remote", "class:accent"),
        "local": ("◈ Local / Custom", "class:dim"),
        "unknown": ("? Unknown", "class:dim"),
    }
    return mapping.get(verdict, ("? Unknown", "class:dim"))


def _explorer_style():
    from prompt_toolkit.styles import Style

    return Style.from_dict(
        {
            "title": "bold ansicyan",
            "accent": "ansicyan",
            "ok": "bold ansigreen",
            "warn": "bold ansiyellow",
            "danger": "bold ansired",
            "dup": "ansimagenta",
            "dim": "ansibrightblack",
            "divider": "ansibrightblack",
            "row": "",
            "row-cursor": "reverse bold",
            "server": "bold ansicyan",
            "stdio": "ansiblue",
            "http": "ansimagenta",
            "sse": "ansiyellow",
            "harnesses": "ansigreen",
            "section": "bold ansiwhite underline",
            "key": "bold ansicyan",
            "tool-name": "bold ansigreen",
            "btn": "bold ansicyan underline",
            "btn-danger": "bold ansired underline",
            "btn-ok": "bold ansigreen underline",
            "search-active": "bold ansiyellow",
        }
    )


def run_discover_explorer(
    report: DiscoveryReport,
    *,
    sort_by: str = "coverage",
    resolver: SecretResolver | None = None,
    cache_dir: Path | None = None,
    initial_server: str | None = None,
    maintenance_cache: dict[str, MaintenanceInfo] | None = None,
    probe_cache: dict[str, ProbeResult] | None = None,
    app_factory: Callable[..., Any] | None = None,
) -> ExplorerAction:
    """Launch the interactive fullscreen mouse + keyboard Discover Explorer TUI."""
    from prompt_toolkit.application import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import HSplit, Layout, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.mouse_events import MouseEvent, MouseEventType

    state = ExplorerState(
        report=report,
        sort_by=sort_by,
        maintenance_cache=maintenance_cache if maintenance_cache is not None else {},
        probe_cache=probe_cache if probe_cache is not None else {},
    )
    if initial_server and any(s.name == initial_server for s in report.servers):
        for i, s in enumerate(state.visible_servers):
            if s.name == initial_server:
                state.cursor = i
                break

    app_holder: list[Any] = []
    secret_resolver = resolver or SecretResolver()

    def _invalidate() -> None:
        if app_holder:
            try:
                app_holder[0].invalidate()
            except Exception:
                pass

    def _trigger_maintenance(srv: DiscoveredServer, *, force: bool = False) -> None:
        name = srv.name
        if name in state.maintenance_loading:
            return
        if not force and name in state.maintenance_cache:
            return
        state.maintenance_loading.add(name)
        spec = srv.sources[srv.recommended_source]

        def _worker() -> None:
            try:
                info = fetch_maintenance_info(spec, cache_dir=cache_dir, force_refresh=force)
                state.maintenance_cache[name] = info
            except Exception as exc:
                state.maintenance_cache[name] = MaintenanceInfo(
                    ecosystem="local",
                    verdict="unknown",
                    verdict_reason=str(exc),
                    error=str(exc),
                )
            finally:
                state.maintenance_loading.discard(name)
                _invalidate()

        t = threading.Thread(target=_worker, daemon=True)
        t.start()

    def _trigger_probe(srv: DiscoveredServer) -> None:
        name = srv.name
        if name in state.probe_loading:
            return
        state.probe_loading.add(name)
        spec = srv.sources[srv.recommended_source]
        _invalidate()

        def _worker() -> None:
            try:
                res = probe_mcp_server(spec, resolver=secret_resolver, timeout=10.0)
                state.probe_cache[name] = res
            except Exception as exc:
                state.probe_cache[name] = ProbeResult(
                    status="error",
                    transport_used=spec.transport or "stdio",
                    error=str(exc),
                )
            finally:
                state.probe_loading.discard(name)
                _invalidate()

        t = threading.Thread(target=_worker, daemon=True)
        t.start()

    def _open_server_detail(srv: DiscoveredServer | None = None) -> None:
        opened = state.open_detail(srv.name if srv else None)
        if opened is not None:
            _trigger_maintenance(opened, force=False)

    def _viewport_height() -> int:
        if app_holder:
            rows = app_holder[0].output.get_size().rows
            return max(6, rows - 9)
        return 18

    def _term_cols() -> int:
        if app_holder:
            return max(60, app_holder[0].output.get_size().columns)
        return 100

    def _make_list_row_handler(visible_idx: int) -> Callable[[MouseEvent], None]:
        def _handler(mouse_event: MouseEvent) -> None:
            if mouse_event.event_type == MouseEventType.MOUSE_UP:
                vis = state.visible_servers
                if 0 <= visible_idx < len(vis):
                    state.cursor = visible_idx
                    _open_server_detail(vis[visible_idx])
            elif mouse_event.event_type == MouseEventType.SCROLL_UP:
                state.move_list(scroll_delta(True))
            elif mouse_event.event_type == MouseEventType.SCROLL_DOWN:
                state.move_list(scroll_delta(False))
        return _handler

    def _make_detail_scroll_handler() -> Callable[[MouseEvent], None]:
        def _handler(mouse_event: MouseEvent) -> None:
            if mouse_event.event_type == MouseEventType.SCROLL_UP:
                state.move_detail(scroll_delta(True))
            elif mouse_event.event_type == MouseEventType.SCROLL_DOWN:
                state.move_detail(scroll_delta(False))
        return _handler

    def _make_list_scroll_only_handler() -> Callable[[MouseEvent], None]:
        def _handler(mouse_event: MouseEvent) -> None:
            if mouse_event.event_type == MouseEventType.SCROLL_UP:
                state.move_list(scroll_delta(True))
            elif mouse_event.event_type == MouseEventType.SCROLL_DOWN:
                state.move_list(scroll_delta(False))
        return _handler

    def _noop_mouse_handler(mouse_event: MouseEvent) -> None:
        return None

    def _make_btn(action: Callable[[], None]) -> Callable[[MouseEvent], None]:
        def _handler(mouse_event: MouseEvent) -> None:
            if mouse_event.event_type == MouseEventType.MOUSE_UP:
                action()
        return _handler

    def _render_header():
        cols = _term_cols()
        frags = []
        if state.mode == "list":
            all_srvs = report.servers
            stdio_c = sum(1 for s in all_srvs if s.sources[s.recommended_source].transport == "stdio")
            http_c = sum(1 for s in all_srvs if s.sources[s.recommended_source].transport == "http")
            conflicts_c = sum(1 for s in all_srvs if s.has_conflict)
            dups_c = len(report.possible_duplicates)

            frags.append(("class:title", f" mcpweave discover ({report.scope}) "))
            frags.append(("class:dim", f" · {len(all_srvs)} unique ({stdio_c} stdio, {http_c} http)"))
            if conflicts_c:
                frags.append(("class:warn", f" · ⚠ {conflicts_c} conflicts"))
            if dups_c:
                frags.append(("class:dup", f" · ≈ {dups_c} dup groups"))
            frags.append(("class:dim", f" · sort:{state.sort_by}\n"))

            if state.search_mode:
                frags.append(("class:search-active", f" Filter: /{state.query}▌ "))
                frags.append(("class:dim", "(Enter/Esc to finish)\n"))
            elif state.query:
                frags.append(("class:search-active", f" Filter: /{state.query} "))
                frags.append(("class:dim", f"({len(state.visible_servers)} matches · Esc to clear)\n"))
            else:
                counts = report.harness_server_counts
                top_h = sorted([(h, c) for h, c in counts.items() if c > 0], key=lambda kv: (-kv[1], kv[0]))
                pills = "  ".join(f"{h}:{c}" for h, c in top_h[:8])
                frags.append(("class:dim", f" Harnesses: {pills}\n"))
        else:
            srv = state.current_server()
            sname = srv.name if srv else ""
            frags.append(("class:title", f" Server Inspector: {sname} "))
            if srv:
                frags.append(("class:dim", f" · in {len(srv.present_in)} harness(es)"))
                if srv.already_configured:
                    frags.append(("class:ok", " · ✓ managed"))
                else:
                    frags.append(("class:accent", " · ● unmanaged"))
                if srv.has_conflict:
                    frags.append(("class:warn", " · ⚠ differs across harnesses"))
            frags.append(("", "\n"))
            frags.append(("class:dim", " Scroll or ↑/↓ to read · Press [p] to probe live MCP tools · [s] Sync · [d] Delete · [Esc] Back\n"))

        frags.append(("class:divider", "─" * cols))
        return frags

    def _render_list_body():
        height = _viewport_height()
        cols = _term_cols()
        vis = state.visible_servers
        state.clamp_list_cursor()

        if state.cursor < state.list_scroll:
            state.list_scroll = state.cursor
        elif state.cursor >= state.list_scroll + height:
            state.list_scroll = state.cursor - height + 1
        max_scroll = max(0, len(vis) - height)
        state.list_scroll = max(0, min(state.list_scroll, max_scroll))

        scroll_only = _make_list_scroll_only_handler()
        if not vis:
            empty_frags = [("class:dim", "\n  No MCP servers match the current filter.\n", scroll_only)]
            for _ in range(max(0, height - 2)):
                empty_frags.append(("", " " * cols + "\n", scroll_only))
            return empty_frags

        total_pool = len(report.installed_targets) or len(report.scanned_targets) or 1
        dup_names = state.duplicate_names
        name_w = min(26, max(16, cols // 4))
        type_w = 6
        cov_w = 6
        status_w = 11
        harnesses_w = max(14, cols - name_w - type_w - cov_w - status_w - 13)

        frags = []
        end = min(len(vis), state.list_scroll + height)
        rendered_rows = 0
        for idx in range(state.list_scroll, end):
            srv = vis[idx]
            spec = srv.sources[srv.recommended_source]
            is_cur = idx == state.cursor
            handler = _make_list_row_handler(idx)

            pointer = "❯ " if is_cur else "  "
            name_txt = srv.name if len(srv.name) <= name_w else srv.name[: name_w - 1] + "…"
            t_raw = spec.transport or ""
            t_cls = f"class:{t_raw}" if t_raw in ("stdio", "http", "sse") else "class:dim"
            h_txt = ", ".join(srv.present_in)
            if len(h_txt) > harnesses_w:
                h_txt = h_txt[: harnesses_w - 1] + "…"
            cov_txt = f"{len(srv.present_in)}/{total_pool}"

            if srv.has_conflict:
                st_txt, st_cls = "⚠ differs", "class:warn"
            elif srv.name in dup_names:
                st_txt, st_cls = "≈ dup?", "class:dup"
            elif srv.already_configured:
                st_txt, st_cls = "✓ managed", "class:ok"
            else:
                st_txt, st_cls = "● new", "class:accent"

            if is_cur:
                line = f" {pointer}{name_txt:<{name_w}}  {t_raw:<{type_w}}  {h_txt:<{harnesses_w}}  {cov_txt:>{cov_w}}  {st_txt}"
                frags.append(("class:row-cursor", line, handler))
            else:
                frags.append(("class:row", f" {pointer}", handler))
                frags.append(("class:server", f"{name_txt:<{name_w}}", handler))
                frags.append(("class:row", "  ", handler))
                frags.append((t_cls, f"{t_raw:<{type_w}}", handler))
                frags.append(("class:row", "  ", handler))
                frags.append(("class:harnesses", f"{h_txt:<{harnesses_w}}", handler))
                frags.append(("class:row", "  ", handler))
                frags.append(("class:ok" if len(srv.present_in) > 1 else "class:dim", f"{cov_txt:>{cov_w}}", handler))
                frags.append(("class:row", "  ", handler))
                frags.append((st_cls, st_txt, handler))
            frags.append(("", "\n", scroll_only))
            rendered_rows += 1

        if len(vis) > height:
            info_line = f"  Showing {state.list_scroll + 1}–{end} of {len(vis)}  (scroll or ↑/↓ · click/Enter to inspect)"
            frags.append(("class:dim", info_line.ljust(cols), scroll_only))
            rendered_rows += 1

        # Pad remaining viewport rows with inert scroll-only filler so clicking empty space
        # below the list never clamps back to row 0 or the last server row.
        filler_needed = max(1, height - rendered_rows + 1)
        for i in range(filler_needed):
            suffix = "\n" if i < filler_needed - 1 else ""
            frags.append(("", " " * cols + suffix, scroll_only))
        return frags

    def _render_detail_body():
        srv = state.current_server()
        if srv is None:
            return [("class:dim", "\n  No server selected.\n")]

        scroll_h = _make_detail_scroll_handler()
        spec = srv.sources[srv.recommended_source]
        ref = extract_package_ref(spec)
        lines: list[list[tuple[str, str]]] = []

        # Section 1: Overview & Maintenance Health
        lines.append([("class:section", " 1. Overview & Maintenance Health ")])
        maint = state.maintenance_cache.get(srv.name)
        if srv.name in state.maintenance_loading and maint is None:
            lines.append([("class:warn", "   Checking npm / PyPI / GitHub registry…")])
        elif maint is not None:
            v_text, v_cls = _verdict_badge(maint.verdict)
            verdict_row = [("class:key", "   Status:      "), (v_cls, v_text)]
            if maint.verdict_reason:
                verdict_row.append(("class:dim", f"  — {maint.verdict_reason}"))
            if maint.cached:
                verdict_row.append(("class:dim", " (cached)"))
            lines.append(verdict_row)

            if maint.description:
                lines.append([("class:key", "   Purpose:     "), ("", maint.description)])
            if maint.package_name:
                pkg_str = f"{maint.package_name} ({maint.ecosystem})"
                if maint.latest_version:
                    pkg_str += f"  latest: v{maint.latest_version}"
                if maint.pinned_version:
                    pkg_str += f"  configured: {maint.pinned_version}"
                lines.append([("class:key", "   Package:     "), ("class:accent", pkg_str)])
            if maint.github_repo:
                gh_str = f"https://github.com/{maint.github_repo}"
                if maint.github_stars is not None:
                    gh_str += f"  (★ {maint.github_stars:,})"
                lines.append([("class:key", "   Repository:  "), ("", gh_str)])
            elif maint.homepage:
                lines.append([("class:key", "   Homepage:    "), ("", maint.homepage)])
            if maint.deprecated:
                lines.append([("class:danger", f"   Deprecated:  {maint.deprecated}")])
            if maint.error:
                lines.append([("class:dim", f"   Registry note: {maint.error[:120]}")])
        else:
            lines.append([("class:key", "   Package:     "), ("class:dim", f"{ref.package_name or ref.endpoint_host or '—'} ({ref.ecosystem})")])

        lines.append([("", "")])

        # Section 2: Harnesses & Configuration
        lines.append([("class:section", f" 2. Configured Harnesses ({len(srv.present_in)}) ")])
        for tid in srv.present_in:
            hspec = srv.sources[tid]
            origins = ", ".join(srv.source_origins.get(tid, ["primary"]))
            ep = redact_display_endpoint(
                f"{hspec.command} {' '.join(hspec.args)}".strip()
                if hspec.transport == "stdio"
                else (hspec.url or "")
            )
            row = [
                ("class:harnesses", f"   • {tid}"),
                ("class:dim", f" [{origins}] ({hspec.transport}): "),
                ("", ep),
            ]
            lines.append(row)
            extra_keys = []
            if hspec.env:
                extra_keys.append(f"env={', '.join(sorted(hspec.env.keys()))}")
            if hspec.headers:
                extra_keys.append(f"headers={', '.join(sorted(hspec.headers.keys()))}")
            if extra_keys:
                lines.append([("class:dim", f"       {'; '.join(extra_keys)}")])

        if srv.missing_from:
            lines.append([("class:dim", f"   Not configured in: {', '.join(srv.missing_from)}")])

        lines.append([("", "")])

        # Section 3: Live MCP Tools
        lines.append([("class:section", " 3. Live MCP Tools (initialize → tools/list) ")])
        probe = state.probe_cache.get(srv.name)
        if srv.name in state.probe_loading:
            lines.append([("class:warn", "   Probing live MCP server (up to 10s timeout)…")])
        elif probe is None:
            lines.append([("class:dim", "   Not probed yet. Press [p] or click [Probe Tools] below to inspect live tools & token cost.")])
        else:
            if probe.status == "ok":
                hdr = f"   Connected ({probe.transport_used} · {probe.latency_ms}ms)"
                if probe.server_name:
                    hdr += f" · {probe.server_name}"
                    if probe.server_version:
                        hdr += f" v{probe.server_version}"
                lines.append([("class:ok", hdr)])

                tok_k = probe.total_estimated_tokens / 1000.0
                bloat_cls = "class:warn" if (len(probe.tools) > 25 or probe.total_estimated_tokens > 6000) else "class:accent"
                bloat_note = "  (⚠ heavy context footprint)" if bloat_cls == "class:warn" else ""
                lines.append(
                    [
                        ("class:key", "   Tools:       "),
                        (bloat_cls, f"{len(probe.tools)} tool(s) · ~{tok_k:.1f}k context tokens{bloat_note}"),
                    ]
                )
                for tool in probe.tools:
                    tline = [("class:tool-name", f"   • {tool.name}")]
                    if tool.param_count:
                        tline.append(("class:dim", f" ({tool.param_count} params)"))
                    if tool.description:
                        first_line = tool.description.splitlines()[0].strip()
                        if len(first_line) > 85:
                            first_line = first_line[:82] + "…"
                        tline.append(("", f" — {first_line}"))
                    lines.append(tline)
            elif probe.status == "auth_required":
                lines.append([("class:warn", f"   Auth required ({probe.latency_ms}ms): {probe.error}")])
            else:
                lines.append([("class:danger", f"   Probe {probe.status} ({probe.latency_ms}ms): {probe.error}")])

        # Slice scrollable window
        height = _viewport_height() + 2
        max_scroll = max(0, len(lines) - height)
        state.detail_scroll = max(0, min(state.detail_scroll, max_scroll))
        visible_slice = lines[state.detail_scroll : state.detail_scroll + height]

        frags = []
        for line_parts in visible_slice:
            for style_cls, text in line_parts:
                frags.append((style_cls, text, scroll_h))
            frags.append(("", "\n", scroll_h))

        if max_scroll > 0:
            frags.append(
                (
                    "class:dim",
                    f"  Lines {state.detail_scroll + 1}–{min(len(lines), state.detail_scroll + height)} of {len(lines)} (scroll or ↑/↓)",
                    scroll_h,
                )
            )
        return frags

    def _render_body():
        return _render_list_body() if state.mode == "list" else _render_detail_body()

    def _render_preview_bar():
        cols = _term_cols()
        if state.mode == "detail":
            return []
        srv = state.current_server()
        frags = [("class:divider", "─" * cols + "\n")]
        if srv is None:
            frags.append(("class:dim", "  —"))
            return frags
        spec = srv.sources[srv.recommended_source]
        ep = redact_display_endpoint(
            f"{spec.command} {' '.join(spec.args)}".strip()
            if spec.transport == "stdio"
            else (spec.url or "")
        )
        if len(ep) > cols - 6:
            ep = ep[: cols - 9] + "…"
        frags.append(("class:key", f"  {srv.name} "))
        frags.append(("class:dim", f"→ {ep}"))
        return frags

    def _render_footer():
        cols = _term_cols()
        frags = [("class:divider", "─" * cols + "\n ")]
        if state.mode == "list":
            frags.append(("class:btn", "[Enter/Click Inspect]", _make_btn(lambda: _open_server_detail())))
            frags.append(("class:dim", "  "))
            frags.append(("class:btn", "[/ Filter]", _make_btn(lambda: setattr(state, "search_mode", True))))
            frags.append(("class:dim", "  "))
            frags.append(("class:btn", "[o Sort]", _make_btn(lambda: state.cycle_sort())))
            frags.append(("class:dim", "  "))
            frags.append(
                (
                    "class:btn-ok",
                    "[s Sync]",
                    _make_btn(
                        lambda: app_holder[0].exit(
                            result=ExplorerAction("sync", state.current_server().name if state.current_server() else None)
                        )
                    ),
                )
            )
            frags.append(("class:dim", "  "))
            frags.append(
                (
                    "class:btn-danger",
                    "[d Delete]",
                    _make_btn(
                        lambda: app_holder[0].exit(
                            result=ExplorerAction("delete", state.current_server().name if state.current_server() else None)
                        )
                    ),
                )
            )
            frags.append(("class:dim", "  "))
            frags.append(("class:btn", "[q Quit]", _make_btn(lambda: app_holder[0].exit(result=ExplorerAction("quit")))))
        else:
            srv = state.current_server()
            frags.append(("class:btn", "[←/Esc Back]", _make_btn(state.back_to_list)))
            frags.append(("class:dim", "  "))
            if srv is not None:
                frags.append(("class:btn", "[p Probe Tools]", _make_btn(lambda: _trigger_probe(srv))))
                frags.append(("class:dim", "  "))
                frags.append(("class:btn", "[m Refresh Health]", _make_btn(lambda: _trigger_maintenance(srv, force=True))))
                frags.append(("class:dim", "  "))
                frags.append(
                    ("class:btn-ok", "[s Sync]", _make_btn(lambda: app_holder[0].exit(result=ExplorerAction("sync", srv.name))))
                )
                frags.append(("class:dim", "  "))
                frags.append(
                    ("class:btn-danger", "[d Delete]", _make_btn(lambda: app_holder[0].exit(result=ExplorerAction("delete", srv.name))))
                )
                frags.append(("class:dim", "  "))
            frags.append(("class:btn", "[q Quit]", _make_btn(lambda: app_holder[0].exit(result=ExplorerAction("quit")))))
        # Pad trailing empty footer space with a no-op handler so clicking right of [q Quit] never triggers it
        frags.append(("", " " * cols, _noop_mouse_handler))
        return frags

    kb = KeyBindings()

    @kb.add("c-c")
    def _ctrl_c(event) -> None:
        event.app.exit(result=ExplorerAction("quit"))

    @kb.add("escape")
    def _escape(event) -> None:
        if state.mode == "detail":
            state.back_to_list()
        elif state.search_mode:
            state.search_mode = False
        elif state.query:
            state.set_query("")
        else:
            event.app.exit(result=ExplorerAction("quit"))

    @kb.add("left")
    def _left(event) -> None:
        if state.mode == "detail":
            state.back_to_list()

    @kb.add("right")
    def _right(event) -> None:
        if state.mode == "list" and not state.search_mode:
            _open_server_detail()

    @kb.add("up")
    def _up(event) -> None:
        if state.mode == "list":
            state.move_list(-1)
        else:
            state.move_detail(-1)

    @kb.add("down")
    def _down(event) -> None:
        if state.mode == "list":
            state.move_list(1)
        else:
            state.move_detail(1)

    @kb.add("pageup")
    def _pgup(event) -> None:
        step = max(5, _viewport_height() - 1)
        if state.mode == "list":
            state.move_list(-step)
        else:
            state.move_detail(-step)

    @kb.add("pagedown")
    def _pgdn(event) -> None:
        step = max(5, _viewport_height() - 1)
        if state.mode == "list":
            state.move_list(step)
        else:
            state.move_detail(step)

    @kb.add("enter")
    def _enter(event) -> None:
        if state.search_mode:
            state.search_mode = False
            return
        if state.mode == "list":
            _open_server_detail()

    @kb.add("backspace")
    def _backspace(event) -> None:
        if state.mode == "list" and state.search_mode:
            if state.query:
                state.set_query(state.query[:-1])
            else:
                state.search_mode = False
        elif state.mode == "detail":
            state.back_to_list()

    @kb.add("<any>")
    def _any_char(event) -> None:
        ch = event.data
        if not ch or len(ch) != 1 or ord(ch) < 32:
            return
        if state.mode == "list" and state.search_mode:
            state.set_query(state.query + ch)
            return

        if ch == "q":
            event.app.exit(result=ExplorerAction("quit"))
        elif ch == "j":
            state.move_list(1) if state.mode == "list" else state.move_detail(1)
        elif ch == "k":
            state.move_list(-1) if state.mode == "list" else state.move_detail(-1)
        elif ch == "/" and state.mode == "list":
            state.search_mode = True
        elif ch == "o" and state.mode == "list":
            state.cycle_sort()
        elif ch == "l" and state.mode == "list":
            _open_server_detail()
        elif ch == "h" and state.mode == "detail":
            state.back_to_list()
        elif ch == "p" and state.mode == "detail":
            srv = state.current_server()
            if srv is not None:
                _trigger_probe(srv)
        elif ch == "m" and state.mode == "detail":
            srv = state.current_server()
            if srv is not None:
                _trigger_maintenance(srv, force=True)
        elif ch == "d":
            srv = state.current_server()
            if srv is not None:
                event.app.exit(result=ExplorerAction("delete", srv.name))
        elif ch == "s":
            srv = state.current_server()
            if srv is not None:
                event.app.exit(result=ExplorerAction("sync", srv.name))

    root = HSplit(
        [
            Window(FormattedTextControl(_render_header), height=3, dont_extend_height=True, wrap_lines=False),
            Window(FormattedTextControl(_render_body), wrap_lines=False),
            Window(FormattedTextControl(_render_preview_bar), height=2, dont_extend_height=True, wrap_lines=False),
            Window(FormattedTextControl(_render_footer), height=2, dont_extend_height=True, wrap_lines=False),
        ]
    )

    app_cls = app_factory or Application
    application = app_cls(
        layout=Layout(root),
        key_bindings=kb,
        style=_explorer_style(),
        mouse_support=True,
        full_screen=True,
    )
    app_holder.append(application)
    result = application.run()
    return result or ExplorerAction("quit")
