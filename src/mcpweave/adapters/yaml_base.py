"""Shared surgical YAML merge/read helpers for YAML-based harnesses (Goose, Continue)."""

from __future__ import annotations

from typing import Any

import yaml

from mcpweave.adapters.base import HarnessAdapter, hash_server_entry
from mcpweave.core.models import TargetConfig


class YamlDictHarnessAdapter(HarnessAdapter):
    """Base adapter for YAML config files storing MCP servers as a dict under `yaml_key`."""

    yaml_key: str = "extensions"

    def read_raw_servers(self, text: str) -> dict[str, dict[str, Any]]:
        if not text.strip():
            return {}
        doc = yaml.safe_load(text)
        if not isinstance(doc, dict):
            return {}
        section = doc.get(self.yaml_key)
        if not isinstance(section, dict):
            return {}
        return {str(k): dict(v) for k, v in section.items() if isinstance(v, dict)}

    def render_document(
        self,
        existing_text: str | None,
        compiled_servers: dict[str, dict[str, Any]],
        previously_managed: set[str],
        target_cfg: TargetConfig,
    ) -> tuple[str, list[str], dict[str, str]]:
        if existing_text and existing_text.strip():
            doc = yaml.safe_load(existing_text)
            if doc is None:
                doc = {}
            if not isinstance(doc, dict):
                raise ValueError(f"Expected YAML mapping in config for target '{self.id}'")
        else:
            doc = {}

        section = doc.get(self.yaml_key)
        if not isinstance(section, dict):
            section = {}
            doc[self.yaml_key] = section

        for old_name in list(section.keys()):
            if old_name in previously_managed and old_name not in compiled_servers:
                del section[old_name]

        preserved_unmanaged = sorted(
            str(name)
            for name in section.keys()
            if str(name) not in compiled_servers and str(name) not in previously_managed
        )

        server_hashes: dict[str, str] = {}
        for name, entry in compiled_servers.items():
            section[name] = entry
            server_hashes[name] = hash_server_entry(entry)

        rendered = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, default_flow_style=False)
        return rendered, preserved_unmanaged, server_hashes


class YamlListHarnessAdapter(HarnessAdapter):
    """Base adapter for YAML config files storing MCP servers as a list of objects keyed by `name`."""

    yaml_key: str = "mcpServers"
    top_level_defaults: dict[str, Any] = {}

    def read_raw_servers(self, text: str) -> dict[str, dict[str, Any]]:
        if not text.strip():
            return {}
        doc = yaml.safe_load(text)
        if not isinstance(doc, dict):
            return {}
        items = doc.get(self.yaml_key)
        if not isinstance(items, list):
            return {}
        result: dict[str, dict[str, Any]] = {}
        for item in items:
            if isinstance(item, dict) and item.get("name"):
                result[str(item["name"])] = dict(item)
        return result

    def render_document(
        self,
        existing_text: str | None,
        compiled_servers: dict[str, dict[str, Any]],
        previously_managed: set[str],
        target_cfg: TargetConfig,
    ) -> tuple[str, list[str], dict[str, str]]:
        if existing_text and existing_text.strip():
            doc = yaml.safe_load(existing_text)
            if doc is None:
                doc = dict(self.top_level_defaults)
            if not isinstance(doc, dict):
                raise ValueError(f"Expected YAML mapping in config for target '{self.id}'")
        else:
            doc = dict(self.top_level_defaults)

        for k, v in self.top_level_defaults.items():
            doc.setdefault(k, v)

        existing_items = doc.get(self.yaml_key)
        if not isinstance(existing_items, list):
            existing_items = []

        # Keep unmanaged list items in original order; drop pruned managed items
        kept_items: list[dict[str, Any]] = []
        preserved_unmanaged: list[str] = []
        for item in existing_items:
            if not isinstance(item, dict):
                continue
            item_name = str(item.get("name", ""))
            if item_name in compiled_servers:
                continue  # Will be replaced with updated entry below
            if item_name in previously_managed:
                continue  # Pruned managed entry
            kept_items.append(item)
            if item_name:
                preserved_unmanaged.append(item_name)

        server_hashes: dict[str, str] = {}
        for name, entry in compiled_servers.items():
            kept_items.append(entry)
            server_hashes[name] = hash_server_entry(entry)

        doc[self.yaml_key] = kept_items
        rendered = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, default_flow_style=False)
        return rendered, sorted(preserved_unmanaged), server_hashes
