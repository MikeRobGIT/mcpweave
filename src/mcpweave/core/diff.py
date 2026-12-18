"""Secret-redacted unified diff generation."""

from __future__ import annotations

import difflib

from mcpweave.core.secrets import SecretResolver


def build_redacted_diff(
    old_text: str,
    new_text: str,
    *,
    label: str,
    resolver: SecretResolver,
) -> str:
    """Return a unified diff between `old_text` and `new_text` with any resolved secrets masked."""
    if old_text == new_text:
        return ""
    lines = difflib.unified_diff(
        old_text.splitlines(keepends=True),
        new_text.splitlines(keepends=True),
        fromfile=f"a/{label}",
        tofile=f"b/{label}",
        n=3,
    )
    raw_diff = "".join(lines)
    return resolver.redact(raw_diff)
