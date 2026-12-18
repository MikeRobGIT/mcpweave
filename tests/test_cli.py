"""End-to-end CLI tests using Typer's CliRunner."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mcpweave.cli.app import app

runner = CliRunner()


def test_cli_full_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    weave_home = fake_home / ".config" / "mcpweave"
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("MCPWEAVE_HOME", str(weave_home))
    monkeypatch.setattr("mcpweave.adapters.base.shutil.which", lambda _: None)

    # 1. init (with --all-targets so all 6 harnesses are enabled)
    r = runner.invoke(app, ["init", "--all-targets", "--json"])
    assert r.exit_code == 0, r.output
    init_data = json.loads(r.output)
    assert init_data["scope"] == "user"
    assert (weave_home / "servers.yaml").exists()

    # 2. targets --json
    r = runner.invoke(app, ["targets", "--json"])
    assert r.exit_code == 0, r.output
    target_ids = {t["id"] for t in json.loads(r.output)["targets"]}
    assert len(target_ids) == 28
    assert {"claude-code", "claude-desktop", "codex", "antigravity", "minimax", "zai", "cursor", "vscode", "zed", "opencode", "goose", "mistral-vibe"}.issubset(target_ids)

    # 3. add stdio + http servers
    r = runner.invoke(
        app,
        [
            "add",
            "github",
            "--command",
            "python3",
            "--arg",
            "-m",
            "--arg",
            "http.server",
            "--env",
            "GITHUB_TOKEN=${GITHUB_TOKEN}",
        ],
    )
    assert r.exit_code == 0, r.output

    r = runner.invoke(
        app,
        [
            "add",
            "linear",
            "--url",
            "https://mcp.linear.app/mcp",
            "--header",
            "Authorization=Bearer ${LINEAR_KEY}",
        ],
    )
    assert r.exit_code == 0, r.output

    # 4. list --json
    r = runner.invoke(app, ["list", "--json"])
    assert r.exit_code == 0, r.output
    listed = json.loads(r.output)["servers"]
    assert set(listed.keys()) == {"github", "linear"}

    # 5. sync --dry-run --json
    r = runner.invoke(app, ["sync", "--dry-run", "--json"])
    assert r.exit_code == 0, r.output
    dry = json.loads(r.output)
    assert dry["dry_run"] is True
    assert dry["applied"] is False
    assert len(dry["plans"]) == 28

    # 6. sync (real)
    r = runner.invoke(app, ["sync", "--json"])
    assert r.exit_code == 0, r.output
    applied = json.loads(r.output)
    assert applied["applied"] is True
    assert applied["backup_id"] is not None

    # 7. status --json -> all 6 targets in sync
    r = runner.invoke(app, ["status", "--json"])
    assert r.exit_code == 0, r.output
    st = json.loads(r.output)
    assert all(t["in_sync"] for t in st["targets"])

    # 8. rollback --list --json
    r = runner.invoke(app, ["rollback", "--list", "--json"])
    assert r.exit_code == 0, r.output
    assert len(json.loads(r.output)["snapshots"]) == 1

    # 9. remove --sync
    r = runner.invoke(app, ["remove", "linear", "--sync"])
    assert r.exit_code == 0, r.output
    agy_doc = json.loads((fake_home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
    assert "linear" not in agy_doc["mcpServers"]
    assert "github" in agy_doc["mcpServers"]
