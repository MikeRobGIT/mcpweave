"""Tests for the interactive mouse + keyboard TUI picker (`mcpweave.cli.picker`)."""

from __future__ import annotations

import pytest
from prompt_toolkit.input.defaults import create_pipe_input
from prompt_toolkit.output import DummyOutput

from mcpweave.cli.picker import PickerItem, PickerState, is_interactive_tty, scroll_delta


def _sample_items() -> list[PickerItem]:
    return [
        PickerItem(value="github", label="github", meta="stdio · 4/13 · codex, cursor", badge="⚠ differs"),
        PickerItem(value="linear", label="linear", meta="http · 2/13 · claude-code", badge="● new"),
        PickerItem(value="postgres", label="postgres", meta="stdio · 1/13 · codex", badge="● new"),
        PickerItem(value="sentry", label="sentry", meta="http · 2/13 · codex, claude-code", badge="● new"),
    ]


def test_picker_state_navigation_toggling_and_filtering() -> None:
    state = PickerState(title="Select servers", items=_sample_items(), multi=True)

    # Move down, toggle linear, move down twice, toggle sentry
    state.move(1)
    state.toggle_current()
    state.move(2)
    state.toggle_current()
    assert state.ordered_selection() == ["linear", "sentry"]

    # Filter by "codex" -> github, postgres, sentry
    state.set_query("codex")
    assert [i.value for i in state.visible_items] == ["github", "postgres", "sentry"]

    # Toggle all visible selects github, postgres, sentry while preserving linear
    state.toggle_all_visible()
    assert state.ordered_selection() == ["github", "linear", "postgres", "sentry"]

    # Toggle all visible again unchecks only the 3 visible items (linear stays checked!)
    state.toggle_all_visible()
    assert state.ordered_selection() == ["linear"]

    # Clear filter and invert
    state.set_query("")
    state.invert_visible()
    assert state.ordered_selection() == ["github", "postgres", "sentry"]

    # Jump bounds
    state.jump_bottom()
    assert state.current_item() is not None and state.current_item().value == "sentry"
    state.jump_top()
    assert state.current_item() is not None and state.current_item().value == "github"


def test_picker_state_single_select() -> None:
    items = _sample_items()
    items[2].selected = True
    state = PickerState(title="Choose canonical", items=items, multi=False)
    assert state.cursor == 2
    assert state.ordered_selection() == ["postgres"]

    state.move(-1)
    assert state.ordered_selection() == ["linear"]


def test_picker_prompt_toolkit_keyboard_application_end_to_end() -> None:
    """Exercise the real prompt_toolkit Application with arrow keys, Space, search filter, and Enter."""
    from prompt_toolkit.application import Application

    import mcpweave.cli.picker as picker_mod

    state = PickerState(title="Pick servers", items=_sample_items(), multi=True)

    with create_pipe_input() as pipe_input:
        def _test_app(*args, **kwargs):
            kwargs["input"] = pipe_input
            kwargs["output"] = DummyOutput()
            return Application(*args, **kwargs)

        # Down -> Space (select 'linear') -> '/' + 'sen' + Enter (filter to sentry) -> Space (select 'sentry') -> Enter (confirm)
        pipe_input.send_text("\x1b[B /sen\r \r")
        result = picker_mod.run_tui_picker(state, app_factory=_test_app)

    assert result == ["linear", "sentry"]


def test_is_interactive_tty_respects_env_disable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCPWEAVE_NO_TUI", "1")
    assert is_interactive_tty() is False


def test_scroll_delta_direction_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCPWEAVE_INVERT_SCROLL", "1")
    assert scroll_delta(True, step=3) == 3
    assert scroll_delta(False, step=3) == -3

    monkeypatch.setenv("MCPWEAVE_INVERT_SCROLL", "0")
    assert scroll_delta(True, step=3) == -3
    assert scroll_delta(False, step=3) == 3


def test_picker_clicking_empty_space_does_not_toggle_or_cancel() -> None:
    """Clicking empty space below items or right of footer buttons must not toggle item 0 or cancel."""
    from prompt_toolkit.application import Application

    import mcpweave.cli.picker as picker_mod

    state = PickerState(title="Pick servers", items=_sample_items(), multi=True)
    with create_pipe_input() as pipe_input:
        def _test_app(*args, **kwargs):
            kwargs["input"] = pipe_input
            kwargs["output"] = DummyOutput()
            return Application(*args, **kwargs)

        # Click empty space below list (x=10, y=20) and empty right footer (x=78, y=40), then Enter -> empty selection (not None/cancelled, not ['github'])
        pipe_input.send_text("\x1b[<0;10;20M\x1b[<0;10;20m\x1b[<0;78;40M\x1b[<0;78;40m\r")
        result = picker_mod.run_tui_picker(state, app_factory=_test_app)

    assert result == []
