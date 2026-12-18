"""Ownership and drift-tracking state manifest (`state.json`)."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class StateStore:
    """Tracks which servers in each target file are managed by mcpweave and their last written hashes."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.state_path = state_dir / "state.json"
        self._data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return {"version": 1, "files": {}}
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("files"), dict):
                return raw
        except (OSError, json.JSONDecodeError):
            pass
        return {"version": 1, "files": {}}

    def get_file_record(self, path: Path) -> dict[str, Any]:
        key = str(path.resolve())
        record = self._data["files"].get(key)
        if isinstance(record, dict):
            return record
        return {"targets": [], "servers": {}}

    def get_managed_hashes(self, path: Path) -> dict[str, str]:
        record = self.get_file_record(path)
        servers = record.get("servers", {})
        return {str(k): str(v) for k, v in servers.items()} if isinstance(servers, dict) else {}

    def update_file_record(
        self,
        path: Path,
        targets: list[str],
        server_hashes: dict[str, str],
    ) -> None:
        key = str(path.resolve())
        self._data["files"][key] = {
            "targets": list(targets),
            "servers": dict(server_hashes),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

    def save(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = self.state_path.with_suffix(".json.tmp")
        payload = json.dumps(self._data, indent=2, sort_keys=True) + "\n"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, self.state_path)
