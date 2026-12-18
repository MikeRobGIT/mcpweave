"""Atomic file writes and timestamped rolling backup / rollback manager."""

from __future__ import annotations

import json
import os
import shutil
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def atomic_write_text(
    path: Path,
    content: str,
    *,
    restrict_permissions: bool = False,
) -> None:
    """Atomically write UTF-8 text to `path`, preserving permissions (or restricting to 0600)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    existed = path.exists()
    existing_mode: int | None = None
    if existed:
        try:
            existing_mode = stat.S_IMODE(path.stat().st_mode)
        except OSError:
            existing_mode = None

    tmp_name = f".{path.name}.mcpweave.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
    tmp_path = path.parent / tmp_name
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())

        if os.name == "posix":
            if restrict_permissions and not existed:
                os.chmod(tmp_path, 0o600)
            elif existing_mode is not None:
                os.chmod(tmp_path, existing_mode)

        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


class BackupManager:
    """Manages timestamped rolling snapshots of target config files for safe rollback."""

    def __init__(self, state_dir: Path, keep: int = 20) -> None:
        self.backups_dir = state_dir / "backups"
        self.keep = max(1, keep)

    def create_snapshot(self, paths: list[Path]) -> str:
        """Snapshot all `paths` prior to mutation and return the new snapshot ID."""
        now = datetime.now(timezone.utc)
        snapshot_id = f"{now.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        snap_dir = self.backups_dir / snapshot_id
        files_dir = snap_dir / "files"
        files_dir.mkdir(parents=True, exist_ok=True)

        entries: list[dict[str, Any]] = []
        for idx, raw_path in enumerate(paths):
            target_path = raw_path.resolve()
            existed = target_path.exists()
            backup_rel: str | None = None
            if existed:
                backup_rel = f"files/{idx}_{target_path.name}.bak"
                shutil.copy2(target_path, snap_dir / backup_rel)
            entries.append(
                {
                    "path": str(target_path),
                    "existed": existed,
                    "backup_file": backup_rel,
                }
            )

        manifest = {
            "id": snapshot_id,
            "created_at": now.isoformat(),
            "entries": entries,
        }
        atomic_write_text(snap_dir / "manifest.json", json.dumps(manifest, indent=2) + "\n")
        self._prune()
        return snapshot_id

    def list_snapshots(self) -> list[dict[str, Any]]:
        """Return backup snapshot manifests ordered newest-first."""
        if not self.backups_dir.exists():
            return []
        manifests: list[dict[str, Any]] = []
        for child in sorted(self.backups_dir.iterdir(), reverse=True):
            manifest_path = child / "manifest.json"
            if child.is_dir() and manifest_path.exists():
                try:
                    manifests.append(json.loads(manifest_path.read_text(encoding="utf-8")))
                except (OSError, json.JSONDecodeError):
                    continue
        return manifests

    def restore_snapshot(self, snapshot_id: str | None = None) -> tuple[str, list[str]]:
        """Restore either the specified snapshot or the most recent snapshot."""
        snapshots = self.list_snapshots()
        if not snapshots:
            raise FileNotFoundError("No backup snapshots available to roll back.")

        chosen: dict[str, Any] | None = None
        if snapshot_id is None:
            chosen = snapshots[0]
        else:
            for snap in snapshots:
                if snap.get("id") == snapshot_id:
                    chosen = snap
                    break

        if chosen is None:
            raise FileNotFoundError(f"Backup snapshot '{snapshot_id}' not found.")

        chosen_id = str(chosen["id"])
        snap_dir = self.backups_dir / chosen_id
        restored_paths: list[str] = []

        for entry in chosen.get("entries", []):
            target_path = Path(entry["path"])
            existed = bool(entry.get("existed"))
            backup_file = entry.get("backup_file")
            if existed and backup_file:
                src = snap_dir / backup_file
                if src.exists():
                    atomic_write_text(target_path, src.read_text(encoding="utf-8"))
                    restored_paths.append(str(target_path))
            elif not existed and target_path.exists():
                target_path.unlink()
                restored_paths.append(str(target_path))

        return chosen_id, restored_paths

    def _prune(self) -> None:
        snapshots = self.list_snapshots()
        for stale in snapshots[self.keep :]:
            stale_id = stale.get("id")
            if stale_id:
                shutil.rmtree(self.backups_dir / str(stale_id), ignore_errors=True)
