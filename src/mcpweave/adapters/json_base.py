"""Shared surgical JSON/JSONC merge/read helpers and OS IDE path utilities."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from mcpweave.adapters.base import HarnessAdapter, hash_server_entry
from mcpweave.core.models import TargetConfig


def vscode_user_dir(home: Path | None = None) -> Path:
    """Return the platform-specific VS Code `User` configuration directory."""
    base_home = home or Path.home()
    if sys.platform == "darwin":
        return base_home / "Library" / "Application Support" / "Code" / "User"
    if sys.platform.startswith("win"):
        appdata = os.environ.get("APPDATA")
        root = Path(appdata) if (appdata and home is None) else (base_home / "AppData" / "Roaming")
        return root / "Code" / "User"
    return base_home / ".config" / "Code" / "User"


def strip_jsonc(text: str) -> str:
    """Strip `//` line comments, `/* ... */` block comments, and trailing commas outside strings."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_string = False
    escape = False

    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in ("\n", "\r"):
                i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
        else:
            out.append(ch)
            i += 1

    no_comments = "".join(out)
    # Remove trailing commas before closing `}` or `]`
    return re.sub(r",(\s*[}\]])", r"\1", no_comments)


def parse_jsonc(text: str) -> Any:
    """Parse standard JSON or JSONC (comments + trailing commas)."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return json.loads(strip_jsonc(text))


def _get_nested_dict(doc: dict[str, Any], key_path: tuple[str, ...]) -> dict[str, Any]:
    cursor: Any = doc
    for key in key_path:
        if not isinstance(cursor, dict) or key not in cursor:
            return {}
        cursor = cursor[key]
    return cursor if isinstance(cursor, dict) else {}


def _ensure_nested_dict(doc: dict[str, Any], key_path: tuple[str, ...]) -> dict[str, Any]:
    cursor: dict[str, Any] = doc
    for key in key_path:
        nxt = cursor.get(key)
        if not isinstance(nxt, dict):
            nxt = {}
            cursor[key] = nxt
        cursor = nxt
    return cursor


class JsonHarnessAdapter(HarnessAdapter):
    """Base adapter for JSON/JSONC config files with surgical merge at an arbitrary nested key path."""

    json_key_path: tuple[str, ...] = ("mcpServers",)
    top_level_defaults: dict[str, Any] = {}

    def resolve_key_path(self, doc: dict[str, Any]) -> tuple[str, ...]:
        """Allow subclasses (e.g. OpenCode v1 vs v2) to dynamically pick the merge key path."""
        return self.json_key_path

    def read_raw_servers(self, text: str) -> dict[str, dict[str, Any]]:
        if not text.strip():
            return {}
        doc = parse_jsonc(text)
        if not isinstance(doc, dict):
            return {}
        key_path = self.resolve_key_path(doc)
        raw_map = _get_nested_dict(doc, key_path)
        return {
            str(k): dict(v)
            for k, v in raw_map.items()
            if isinstance(v, dict)
        }

    def render_document(
        self,
        existing_text: str | None,
        compiled_servers: dict[str, dict[str, Any]],
        previously_managed: set[str],
        target_cfg: TargetConfig,
    ) -> tuple[str, list[str], dict[str, str]]:
        if existing_text and existing_text.strip():
            doc = parse_jsonc(existing_text)
            if not isinstance(doc, dict):
                raise ValueError(f"Expected JSON object in config for target '{self.id}'")
        else:
            doc = dict(self.top_level_defaults)

        for k, v in self.top_level_defaults.items():
            doc.setdefault(k, v)

        key_path = self.resolve_key_path(doc)
        servers_obj = _ensure_nested_dict(doc, key_path)

        # Remove servers that were previously managed by mcpweave but are no longer active
        for old_name in list(servers_obj.keys()):
            if old_name in previously_managed and old_name not in compiled_servers:
                del servers_obj[old_name]

        # Track unmanaged servers that are preserved untouched
        preserved_unmanaged = sorted(
            name
            for name in servers_obj.keys()
            if name not in compiled_servers and name not in previously_managed
        )

        # Upsert compiled servers
        server_hashes: dict[str, str] = {}
        for name, entry in compiled_servers.items():
            servers_obj[name] = entry
            server_hashes[name] = hash_server_entry(entry)

        rendered = json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
        return rendered, preserved_unmanaged, server_hashes
