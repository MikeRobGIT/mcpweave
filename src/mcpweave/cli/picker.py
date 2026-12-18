"""Interactive mouse + keyboard TUI picker powered by prompt_toolkit."""

from __future__ import annotations

import importlib.util
import os
import sys
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from prompt_toolkit.application import Application
    from prompt_toolkit.formatted_text import StyleAndTextTuples
    from prompt_toolkit.mouse_events import MouseEvent
    from prompt_toolkit.styles import Style


@dataclass
class PickerItem:
    """Single selectable row in the interactive TUI picker."""

    value: str
    label: str
    meta: str = ""
    badge: str = ""
    badge_style: str = "class:badge"
    detail: str = ""
    search_text: str = ""
    selected: bool = False

    def matches(self, query: str) -> bool:
        if not query:
            return True
        haystack = f"{self.value} {self.label} {self.meta} {self.badge} {self.search_text}".lower()
        return all(term in haystack for term in query.lower().split())


@dataclass
class PickerState:
    """Pure, testable state machine backing the interactive TUI picker."""

    title: str
    items: list[PickerItem]
    multi: bool = True
    accent: str = "cyan"
    confirm_label: str = "Confirm"
    cursor: int = 0
    scroll_offset: int = 0
    search_mode: bool = False
    query: str = ""
    selected_values: set[str] = field(default_factory=set)
    cancelled: bool = False

    def __post_init__(self) -> None:
        for item in self.items:
            if item.selected:
                self.selected_values.add(item.value)
        if not self.multi and self.items:
            # Position cursor on pre-selected item if present
            for idx, item in enumerate(self.items):
                if item.selected:
                    self.cursor = idx
                    break

    @property
    def visible_items(self) -> list[PickerItem]:
        if not self.query:
            return self.items
        return [it for it in self.items if it.matches(self.query)]

    def clamp_cursor(self) -> None:
        vis = self.visible_items
        if not vis:
            self.cursor = 0
            self.scroll_offset = 0
            return
        self.cursor = max(0, min(self.cursor, len(vis) - 1))

    def move(self, delta: int) -> None:
        vis = self.visible_items
        if not vis:
            return
        self.cursor = max(0, min(self.cursor + delta, len(vis) - 1))

    def jump_top(self) -> None:
        self.cursor = 0
        self.scroll_offset = 0

    def jump_bottom(self) -> None:
        vis = self.visible_items
        if vis:
            self.cursor = len(vis) - 1

    def current_item(self) -> PickerItem | None:
        vis = self.visible_items
        if not vis:
            return None
        self.clamp_cursor()
        return vis[self.cursor]

    def toggle_at(self, visible_idx: int) -> None:
        vis = self.visible_items
        if not (0 <= visible_idx < len(vis)):
            return
        self.cursor = visible_idx
        val = vis[visible_idx].value
        if self.multi:
            if val in self.selected_values:
                self.selected_values.remove(val)
            else:
                self.selected_values.add(val)
        else:
            self.selected_values = {val}

    def toggle_current(self) -> None:
        self.clamp_cursor()
        self.toggle_at(self.cursor)

    def toggle_all_visible(self) -> None:
        if not self.multi:
            return
        vis = self.visible_items
        if not vis:
            return
        vis_vals = [it.value for it in vis]
        if all(v in self.selected_values for v in vis_vals):
            for v in vis_vals:
                self.selected_values.discard(v)
        else:
            for v in vis_vals:
                self.selected_values.add(v)

    def select_none(self) -> None:
        if self.multi:
            self.selected_values.clear()

    def invert_visible(self) -> None:
        if not self.multi:
            return
        for it in self.visible_items:
            if it.value in self.selected_values:
                self.selected_values.remove(it.value)
            else:
                self.selected_values.add(it.value)

    def set_query(self, query: str) -> None:
        self.query = query
        self.cursor = 0
        self.scroll_offset = 0

    def ordered_selection(self) -> list[str]:
        if not self.multi:
            cur = self.current_item()
            return [cur.value] if cur is not None else []
        return [it.value for it in self.items if it.value in self.selected_values]


def is_interactive_tty() -> bool:
    """Return True when attached to a real terminal, prompt_toolkit is available, and TUI mode is enabled."""
    if os.environ.get("MCPWEAVE_NO_TUI") == "1":
        return False
    if importlib.util.find_spec("prompt_toolkit") is None:
        return False
    try:
        return bool(sys.stdin.isatty() and sys.stdout.isatty())
    except Exception:
        return False


def scroll_delta(is_scroll_up: bool, *, step: int = 3) -> int:
    """
    Compute list/viewport scroll delta for mouse/touchpad wheel events.

    On macOS touchpads with natural scrolling, terminal SGR scroll events arrive inverted
    relative to content movement; default to natural-scroll direction on macOS (override
    with `MCPWEAVE_INVERT_SCROLL=0` or `1`).
    """
    override = os.environ.get("MCPWEAVE_INVERT_SCROLL")
    if override is not None:
        invert = override.strip().lower() in ("1", "true", "yes")
    else:
        invert = sys.platform == "darwin"

    delta = -step if is_scroll_up else step
    return -delta if invert else delta


def _picker_style(accent: str) -> Style:
    from prompt_toolkit.styles import Style

    accent_color = "ansired" if accent == "red" else "ansicyan"
    return Style.from_dict(
        {
            "header": f"bold {accent_color}",
            "subtitle": "ansibrightblack",
            "search-active": "bold ansiyellow",
            "search-idle": "ansibrightblack",
            "row": "",
            "row-cursor": f"reverse bold",
            "check-on": "bold ansigreen" if accent != "red" else "bold ansired",
            "check-off": "ansibrightblack",
            "label": "bold ansicyan",
            "meta": "ansigreen",
            "badge": "ansicyan",
            "badge-warn": "bold ansiyellow",
            "badge-dup": "ansimagenta",
            "badge-ok": "ansigreen",
            "badge-dim": "ansibrightblack",
            "detail-title": "bold ansiwhite",
            "detail-body": "ansibrightblack",
            "divider": "ansibrightblack",
            "footer-key": f"bold {accent_color}",
            "footer-text": "ansibrightblack",
            "btn": f"bold {accent_color} underline",
            "btn-confirm": "bold ansigreen underline" if accent != "red" else "bold ansired underline",
        }
    )


def run_tui_picker(
    state: PickerState,
    *,
    app_factory: Callable[..., Any] | None = None,
) -> list[str] | None:
    """
    Run the fullscreen mouse + keyboard prompt_toolkit picker.

    Returns:
        List of selected item values (in display order), or `None` if cancelled.
    """
    if not state.items:
        return []

    from prompt_toolkit.application import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import HSplit, Layout, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.mouse_events import MouseEvent, MouseEventType

    app_cls = app_factory or Application
    app_holder: list[Any] = []

    def _viewport_height() -> int:
        if app_holder:
            rows = app_holder[0].output.get_size().rows
            # Reserve lines for header (3), dividers (2), detail preview (3), footer (2)
            return max(5, rows - 10)
        return 16

    def _ensure_cursor_visible(height: int) -> None:
        state.clamp_cursor()
        if state.cursor < state.scroll_offset:
            state.scroll_offset = state.cursor
        elif state.cursor >= state.scroll_offset + height:
            state.scroll_offset = state.cursor - height + 1
        max_offset = max(0, len(state.visible_items) - height)
        state.scroll_offset = max(0, min(state.scroll_offset, max_offset))

    def _make_row_handler(visible_idx: int) -> Callable[[MouseEvent], None]:
        def _handler(mouse_event: MouseEvent) -> None:
            if mouse_event.event_type == MouseEventType.MOUSE_UP:
                state.toggle_at(visible_idx)
                if not state.multi and app_holder:
                    app_holder[0].exit(result=state.ordered_selection())
            elif mouse_event.event_type == MouseEventType.SCROLL_UP:
                state.move(scroll_delta(True))
            elif mouse_event.event_type == MouseEventType.SCROLL_DOWN:
                state.move(scroll_delta(False))
        return _handler

    def _scroll_only_handler(mouse_event: MouseEvent) -> None:
        if mouse_event.event_type == MouseEventType.SCROLL_UP:
            state.move(scroll_delta(True))
        elif mouse_event.event_type == MouseEventType.SCROLL_DOWN:
            state.move(scroll_delta(False))

    def _noop_mouse_handler(mouse_event: MouseEvent) -> None:
        return None

    def _make_action_handler(action: Callable[[], None]) -> Callable[[MouseEvent], None]:
        def _handler(mouse_event: MouseEvent) -> None:
            if mouse_event.event_type == MouseEventType.MOUSE_UP:
                action()
        return _handler

    def _render_header() -> StyleAndTextTuples:
        vis = state.visible_items
        count_text = (
            f"{len(state.selected_values)}/{len(state.items)} selected"
            if state.multi
            else f"{len(vis)} option(s)"
        )
        frags: StyleAndTextTuples = [
            ("class:header", f" {state.title} "),
            ("class:subtitle", f"  ({count_text})\n"),
        ]
        if state.search_mode:
            frags.append(("class:search-active", f" Filter: /{state.query}▌ "))
            frags.append(("class:subtitle", " (Enter/Esc to finish filter)\n"))
        elif state.query:
            frags.append(("class:search-active", f" Filter: /{state.query} "))
            frags.append(("class:subtitle", f" ({len(vis)} match(es) — press / to edit, Esc to clear)\n"))
        else:
            frags.append(("class:search-idle", " Press / to filter  ·  Click or Space to select  ·  Scroll or ↑/↓ to navigate\n"))
        frags.append(("class:divider", "─" * 80))
        return frags

    def _render_list() -> StyleAndTextTuples:
        height = _viewport_height()
        _ensure_cursor_visible(height)
        vis = state.visible_items
        term_cols = app_holder[0].output.get_size().columns if app_holder else 80
        if not vis:
            empty_frags: StyleAndTextTuples = [("class:subtitle", "\n  No items match the current filter.\n", _scroll_only_handler)]
            for _ in range(max(0, height - 2)):
                empty_frags.append(("", " " * term_cols + "\n", _scroll_only_handler))
            return empty_frags

        label_width = min(26, max(16, term_cols // 3))
        badge_width = 12
        meta_width = max(12, term_cols - label_width - badge_width - 12)

        frags: StyleAndTextTuples = []
        end = min(len(vis), state.scroll_offset + height)
        rendered_rows = 0

        for idx in range(state.scroll_offset, end):
            item = vis[idx]
            is_cur = idx == state.cursor
            is_sel = item.value in state.selected_values
            handler = _make_row_handler(idx)

            pointer = "❯ " if is_cur else "  "
            if state.multi:
                checkbox = "[✓] " if is_sel else "[ ] "
            else:
                checkbox = "(●) " if is_cur else "( ) "

            lbl = item.label
            if len(lbl) > label_width:
                lbl = lbl[: label_width - 1] + "…"
            lbl_padded = f"{lbl:<{label_width}}"

            meta = item.meta
            if len(meta) > meta_width:
                meta = meta[: meta_width - 1] + "…"
            meta_padded = f"{meta:<{meta_width}}"

            badge = item.badge
            if len(badge) > badge_width:
                badge = badge[: badge_width - 1] + "…"

            if is_cur:
                line = f" {pointer}{checkbox}{lbl_padded}  {meta_padded}  {badge}"
                frags.append(("class:row-cursor", line, handler))
            else:
                check_cls = "class:check-on" if is_sel else "class:check-off"
                frags.append(("class:row", f" {pointer}", handler))
                frags.append((check_cls, checkbox, handler))
                frags.append(("class:label", lbl_padded, handler))
                frags.append(("class:row", "  ", handler))
                frags.append(("class:meta", meta_padded, handler))
                frags.append(("class:row", "  ", handler))
                frags.append((item.badge_style, badge, handler))
            frags.append(("", "\n", _scroll_only_handler))
            rendered_rows += 1

        if len(vis) > height:
            scroll_info = f"  Showing {state.scroll_offset + 1}–{end} of {len(vis)}"
            frags.append(("class:subtitle", scroll_info.ljust(term_cols), _scroll_only_handler))
            rendered_rows += 1

        # Pad remaining viewport rows with inert scroll-only filler so clicking empty space
        # below the list never clamps back to row 0 or the last item.
        filler_needed = max(1, height - rendered_rows + 1)
        for i in range(filler_needed):
            suffix = "\n" if i < filler_needed - 1 else ""
            frags.append(("", " " * term_cols + suffix, _scroll_only_handler))
        return frags

    def _render_detail() -> StyleAndTextTuples:
        cur = state.current_item()
        frags: StyleAndTextTuples = [("class:divider", "─" * 80 + "\n")]
        if cur is None:
            frags.append(("class:detail-body", "  (nothing highlighted)"))
            return frags
        frags.append(("class:detail-title", f"  {cur.label}"))
        if cur.badge:
            frags.append(("class:subtitle", f"  [{cur.badge}]"))
        frags.append(("", "\n"))
        detail_text = cur.detail or cur.meta or "—"
        frags.append(("class:detail-body", f"  {detail_text}"))
        return frags

    def _render_footer() -> StyleAndTextTuples:
        frags: StyleAndTextTuples = [("class:divider", "─" * 80 + "\n ")]
        if state.multi:
            frags.append(("class:btn", "[All/None (a)]", _make_action_handler(state.toggle_all_visible)))
            frags.append(("class:footer-text", "  "))
            frags.append(("class:btn", "[Invert (i)]", _make_action_handler(state.invert_visible)))
            frags.append(("class:footer-text", "  "))
        frags.append(
            (
                "class:btn-confirm",
                f"[{state.confirm_label} (Enter)]",
                _make_action_handler(lambda: app_holder[0].exit(result=state.ordered_selection())),
            )
        )
        frags.append(("class:footer-text", "  "))
        frags.append(
            (
                "class:btn",
                "[Cancel (Esc/q)]",
                _make_action_handler(lambda: app_holder[0].exit(result=None)),
            )
        )
        term_cols = app_holder[0].output.get_size().columns if app_holder else 80
        frags.append(("", " " * term_cols, _noop_mouse_handler))
        return frags

    kb = KeyBindings()

    @kb.add("c-c")
    def _ctrl_c(event) -> None:
        state.cancelled = True
        event.app.exit(result=None)

    @kb.add("escape")
    def _escape(event) -> None:
        if state.search_mode:
            state.search_mode = False
        elif state.query:
            state.set_query("")
        else:
            state.cancelled = True
            event.app.exit(result=None)

    @kb.add("up")
    def _up(event) -> None:
        state.move(-1)

    @kb.add("down")
    def _down(event) -> None:
        state.move(1)

    @kb.add("pageup")
    def _pgup(event) -> None:
        state.move(-max(5, _viewport_height() - 1))

    @kb.add("pagedown")
    def _pgdn(event) -> None:
        state.move(max(5, _viewport_height() - 1))

    @kb.add("home")
    def _home(event) -> None:
        state.jump_top()

    @kb.add("end")
    def _end(event) -> None:
        state.jump_bottom()

    @kb.add("enter")
    def _enter(event) -> None:
        if state.search_mode:
            state.search_mode = False
            return
        event.app.exit(result=state.ordered_selection())

    @kb.add("backspace")
    def _backspace(event) -> None:
        if state.search_mode and state.query:
            state.set_query(state.query[:-1])
        elif state.search_mode:
            state.search_mode = False

    @kb.add("<any>")
    def _any_char(event) -> None:
        ch = event.data
        if not ch or len(ch) != 1 or ord(ch) < 32:
            return
        if state.search_mode:
            state.set_query(state.query + ch)
            return

        if ch == "/":
            state.search_mode = True
        elif ch == " ":
            state.toggle_current()
        elif ch == "j":
            state.move(1)
        elif ch == "k":
            state.move(-1)
        elif ch == "a" and state.multi:
            state.toggle_all_visible()
        elif ch == "i" and state.multi:
            state.invert_visible()
        elif ch == "q":
            state.cancelled = True
            event.app.exit(result=None)

    root = HSplit(
        [
            Window(FormattedTextControl(_render_header), height=3, dont_extend_height=True, wrap_lines=False),
            Window(FormattedTextControl(_render_list), wrap_lines=False),
            Window(FormattedTextControl(_render_detail), height=3, dont_extend_height=True, wrap_lines=False),
            Window(FormattedTextControl(_render_footer), height=2, dont_extend_height=True, wrap_lines=False),
        ]
    )

    application = app_cls(
        layout=Layout(root),
        key_bindings=kb,
        style=_picker_style(state.accent),
        mouse_support=True,
        full_screen=True,
    )
    app_holder.append(application)
    return application.run()


def interactive_multi_select(
    title: str,
    items: list[PickerItem],
    *,
    accent: str = "cyan",
    confirm_label: str = "Confirm",
) -> list[str] | None:
    """Launch the interactive multi-select TUI picker (mouse + arrow keys + search)."""
    state = PickerState(
        title=title,
        items=items,
        multi=True,
        accent=accent,
        confirm_label=confirm_label,
    )
    return run_tui_picker(state)


def interactive_single_select(
    title: str,
    items: list[PickerItem],
    *,
    accent: str = "cyan",
    confirm_label: str = "Select",
) -> str | None:
    """Launch the interactive single-select TUI picker (mouse + arrow keys)."""
    state = PickerState(
        title=title,
        items=items,
        multi=False,
        accent=accent,
        confirm_label=confirm_label,
    )
    result = run_tui_picker(state)
    if not result:
        return None
    return result[0]
