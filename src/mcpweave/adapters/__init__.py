"""Built-in harness adapters (28 harnesses) and default registry factory."""

from __future__ import annotations

from mcpweave.adapters.antigravity import AntigravityAdapter
from mcpweave.adapters.base import AdapterRegistry, HarnessAdapter
from mcpweave.adapters.claude_code import ClaudeCodeAdapter
from mcpweave.adapters.claude_desktop import ClaudeDesktopAdapter
from mcpweave.adapters.cli_agents import (
    AmazonQAdapter,
    AmpAdapter,
    AugmentAdapter,
    CopilotCliAdapter,
    CrushAdapter,
    FactoryAdapter,
    GeminiCliAdapter,
    KimiAdapter,
    QwenCodeAdapter,
)
from mcpweave.adapters.codex import CodexAdapter
from mcpweave.adapters.extensions import (
    ClineAdapter,
    ContinueAdapter,
    KiloCodeAdapter,
    RooCodeAdapter,
)
from mcpweave.adapters.goose import GooseAdapter
from mcpweave.adapters.ide_editors import (
    CursorAdapter,
    KiroAdapter,
    TraeAdapter,
    VSCodeAdapter,
    WindsurfAdapter,
    ZedAdapter,
)
from mcpweave.adapters.minimax import MiniMaxAdapter
from mcpweave.adapters.mistral_vibe import MistralVibeAdapter
from mcpweave.adapters.opencode import OpenCodeAdapter
from mcpweave.adapters.zai import ZaiAdapter

__all__ = [
    "AdapterRegistry",
    "HarnessAdapter",
    "ClaudeCodeAdapter",
    "ClaudeDesktopAdapter",
    "CodexAdapter",
    "AntigravityAdapter",
    "MiniMaxAdapter",
    "ZaiAdapter",
    "CursorAdapter",
    "WindsurfAdapter",
    "VSCodeAdapter",
    "ZedAdapter",
    "TraeAdapter",
    "KiroAdapter",
    "ClineAdapter",
    "RooCodeAdapter",
    "KiloCodeAdapter",
    "ContinueAdapter",
    "OpenCodeAdapter",
    "GooseAdapter",
    "MistralVibeAdapter",
    "GeminiCliAdapter",
    "QwenCodeAdapter",
    "CopilotCliAdapter",
    "AmpAdapter",
    "FactoryAdapter",
    "AmazonQAdapter",
    "AugmentAdapter",
    "CrushAdapter",
    "KimiAdapter",
    "default_registry",
]


def default_registry(*, include_entry_points: bool = True) -> AdapterRegistry:
    """Create a registry populated with all 28 built-in harness adapters plus any installed plugins."""
    registry = AdapterRegistry()
    for adapter in (
        # Core AI coding harnesses
        ClaudeCodeAdapter(),
        ClaudeDesktopAdapter(),
        CodexAdapter(),
        AntigravityAdapter(),
        MiniMaxAdapter(),
        ZaiAdapter(),
        # IDEs & Editors
        CursorAdapter(),
        WindsurfAdapter(),
        VSCodeAdapter(),
        ZedAdapter(),
        KiroAdapter(),
        TraeAdapter(),
        # Editor Extensions
        ClineAdapter(),
        RooCodeAdapter(),
        KiloCodeAdapter(),
        ContinueAdapter(),
        # CLI & Terminal Agents
        GeminiCliAdapter(),
        CopilotCliAdapter(),
        OpenCodeAdapter(),
        GooseAdapter(),
        AmpAdapter(),
        FactoryAdapter(),
        QwenCodeAdapter(),
        AmazonQAdapter(),
        AugmentAdapter(),
        CrushAdapter(),
        KimiAdapter(),
        MistralVibeAdapter(),
    ):
        registry.register(adapter)
    if include_entry_points:
        registry.load_entry_points()
    return registry
