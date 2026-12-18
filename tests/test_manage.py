"""Tests for cross-harness MCP server management: delete/rm (interactive & direct), inspect, enable, disable, rename."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from mcpweave.cli.app import app
from mcpweave.core.backups import BackupManager
from mcpweave.core.config import load_config
from mcpweave.core.engine import SyncEngine
from mcpweave.core.models import ServerSpec, TargetConfig, WeaveConfig

runner = CliRunner()


def _seed_unmanaged_servers(home: Path) -> None:
    # Claude Code: top-level + local project bucket
    (home / ".claude.json").write_text(
        json.dumps(
            {
                "theme": "dark",
                "mcpServers": {
                    "keep-me": {"type": "http", "url": "https://keep.example.com/mcp"},
                    "stale-srv": {"type": "stdio", "command": "echo", "args": ["old"]},
                },
                "projects": {
                    str(home / "repo-a"): {
                        "mcpServers": {
                            "stale-srv": {"type": "stdio", "command": "echo", "args": ["local"]},
                            "local-only": {"type": "http", "url": "https://local.example.com/mcp"},
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    # Codex TOML with comments preserved
    codex_path = home / ".codex" / "config.toml"
    codex_path.parent.mkdir(parents=True)
    codex_path.write_text(
        "# Important Codex comment\n"
        'model = "gpt-5-codex"\n\n'
        "[mcp_servers.stale-srv]\n"
        'command = "echo"\n\n'
        "[mcp_servers.keep-me]\n"
        'url = "https://keep.example.com/mcp"\n',
        encoding="utf-8",
    )

    # Goose YAML
    goose_path = home / ".config" / "goose" / "config.yaml"
    goose_path.parent.mkdir(parents=True)
    goose_path.write_text(
        yaml.safe_dump(
            {
                "GOOSE_PROVIDER": "anthropic",
                "extensions": {
                    "developer": {"name": "Developer", "type": "builtin", "enabled": True},
                    "stale-srv": {"name": "stale-srv", "type": "stdio", "cmd": "echo", "args": []},
                },
            }
        ),
        encoding="utf-8",
    )


def test_engine_delete_unmanaged_servers_across_formats_and_rollback(fake_home: Path) -> None:
    _seed_unmanaged_servers(fake_home)
    state_dir = fake_home / ".config" / "mcpweave"
    engine = SyncEngine(home=fake_home)

    # 1. Dry-run touches nothing
    dry = engine.delete_servers(
        ["stale-srv", "nonexistent"],
        scope="user",
        state_dir=state_dir,
        dry_run=True,
    )
    assert dry.dry_run is True
    assert dry.applied is False
    assert dry.not_found == ["nonexistent"]
    assert len(dry.plans) == 3  # claude-code, codex, goose

    # 2. Real delete creates backup and surgically removes from JSON, TOML (preserving comment), YAML, and Claude local bucket
    res = engine.delete_servers(
        ["stale-srv", "local-only"],
        scope="user",
        state_dir=state_dir,
        dry_run=False,
    )
    assert res.applied is True
    assert res.backup_id is not None

    claude_doc = json.loads((fake_home / ".claude.json").read_text(encoding="utf-8"))
    assert claude_doc["theme"] == "dark"
    assert "stale-srv" not in claude_doc["mcpServers"]
    assert "keep-me" in claude_doc["mcpServers"]
    repo_mcps = claude_doc["projects"][str(fake_home / "repo-a")]["mcpServers"]
    assert "stale-srv" not in repo_mcps
    assert "local-only" not in repo_mcps

    codex_text = (fake_home / ".codex" / "config.toml").read_text(encoding="utf-8")
    assert "# Important Codex comment" in codex_text
    assert 'model = "gpt-5-codex"' in codex_text
    assert "stale-srv" not in codex_text
    assert "[mcp_servers.keep-me]" in codex_text

    goose_doc = yaml.safe_load((fake_home / ".config" / "goose" / "config.yaml").read_text(encoding="utf-8"))
    assert "developer" in goose_doc["extensions"]
    assert "stale-srv" not in goose_doc["extensions"]

    # 3. Rollback restores everything cleanly
    BackupManager(state_dir).restore_snapshot(res.backup_id)
    assert "stale-srv" in json.loads((fake_home / ".claude.json").read_text(encoding="utf-8"))["mcpServers"]
    assert "stale-srv" in (fake_home / ".codex" / "config.toml").read_text(encoding="utf-8")


def test_engine_delete_targeted_harness_only(fake_home: Path) -> None:
    _seed_unmanaged_servers(fake_home)
    state_dir = fake_home / ".config" / "mcpweave"
    engine = SyncEngine(home=fake_home)

    res = engine.delete_servers(
        ["stale-srv"],
        scope="user",
        state_dir=state_dir,
        targets=["codex"],
        dry_run=False,
    )
    assert res.applied is True
    assert "stale-srv" not in (fake_home / ".codex" / "config.toml").read_text(encoding="utf-8")
    # Untargeted harnesses stay untouched
    assert "stale-srv" in json.loads((fake_home / ".claude.json").read_text(encoding="utf-8"))["mcpServers"]


def test_cli_interactive_delete_inspect_enable_disable_rename(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    weave_home = fake_home / ".config" / "mcpweave"
    _seed_unmanaged_servers(fake_home)

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("MCPWEAVE_HOME", str(weave_home))
    monkeypatch.setattr("mcpweave.adapters.base.shutil.which", lambda _: None)

    # 1. inspect --json on unmanaged server
    r = runner.invoke(app, ["inspect", "stale-srv", "--json"])
    assert r.exit_code == 0, r.output
    inspected = json.loads(r.output)
    assert inspected["in_registry"] is False
    assert set(inspected["server"]["present_in"]) == {"claude-code", "codex", "goose"}

    # 2. Interactive `mcpweave delete`:
    #    - pick "stale-srv" by name
    #    - pick only "codex,goose" harnesses
    #    - confirm "y"
    r = runner.invoke(app, ["delete"], input="stale-srv\ncodex,goose\ny\n")
    assert r.exit_code == 0, r.output
    assert "stale-srv" not in (fake_home / ".codex" / "config.toml").read_text(encoding="utf-8")
    assert "stale-srv" in json.loads((fake_home / ".claude.json").read_text(encoding="utf-8"))["mcpServers"]

    # 3. Direct `mcpweave rm stale-srv --yes` removes remaining Claude entries
    r = runner.invoke(app, ["rm", "stale-srv", "--yes", "--json"])
    assert r.exit_code == 0, r.output
    assert json.loads(r.output)["applied"] is True
    assert "stale-srv" not in json.loads((fake_home / ".claude.json").read_text(encoding="utf-8"))["mcpServers"]

    # 4. Canonical enable / disable / rename lifecycle
    r = runner.invoke(app, ["init", "--json"])
    assert r.exit_code == 0, r.output
    r = runner.invoke(app, ["add", "Coolify", "--url", "https://coolify.example.com/mcp", "--sync"])
    assert r.exit_code == 0, r.output

    r = runner.invoke(app, ["disable", "Coolify", "--sync"])
    assert r.exit_code == 0, r.output
    assert load_config(weave_home / "servers.yaml").servers["Coolify"].enabled is False
    assert "Coolify" not in json.loads((fake_home / ".claude.json").read_text(encoding="utf-8"))["mcpServers"]

    r = runner.invoke(app, ["enable", "Coolify", "--sync"])
    assert r.exit_code == 0, r.output
    assert load_config(weave_home / "servers.yaml").servers["Coolify"].enabled is True
    assert "Coolify" in json.loads((fake_home / ".claude.json").read_text(encoding="utf-8"))["mcpServers"]

    r = runner.invoke(app, ["rename", "Coolify", "coolify", "--sync"])
    assert r.exit_code == 0, r.output
    cfg_after = load_config(weave_home / "servers.yaml")
    assert "Coolify" not in cfg_after.servers
    assert "coolify" in cfg_after.servers
    claude_after = json.loads((fake_home / ".claude.json").read_text(encoding="utf-8"))["mcpServers"]
    assert "Coolify" not in claude_after
    assert "coolify" in claude_after
