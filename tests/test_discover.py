"""Tests for cross-harness discovery, selection parser, conflict resolution, and interactive onboarding."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mcpweave.cli.app import app
from mcpweave.cli.render import parse_selection, redact_display_endpoint
from mcpweave.core.config import load_config
from mcpweave.core.engine import SyncEngine
from mcpweave.core.models import WeaveConfig

runner = CliRunner()


def test_parse_selection_modes() -> None:
    items = ["github", "linear", "postgres", "sentry"]
    assert parse_selection("all", items) == items
    assert parse_selection("", items) == items
    assert parse_selection("none", items) == []
    assert parse_selection("1,3", items) == ["github", "postgres"]
    assert parse_selection("2-4", items) == ["linear", "postgres", "sentry"]
    assert parse_selection("all,-2", items) == ["github", "postgres", "sentry"]
    assert parse_selection("-1,-4", items) == ["linear", "postgres"]
    assert parse_selection("linear, sentry", items) == ["linear", "sentry"]

    with pytest.raises(ValueError):
        parse_selection("99", items)
    with pytest.raises(ValueError):
        parse_selection("unknown-srv", items)


def _seed_multi_harness_home(home: Path) -> None:
    # Claude Code has: github (v2), linear
    (home / ".claude.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "github": {"type": "stdio", "command": "npx", "args": ["-y", "@mcp/github@2"]},
                    "linear": {"type": "http", "url": "https://mcp.linear.app/mcp"},
                }
            }
        ),
        encoding="utf-8",
    )
    # Codex has: github (v1 - conflict!), postgres (unique to codex)
    codex_path = home / ".codex" / "config.toml"
    codex_path.parent.mkdir(parents=True)
    codex_path.write_text(
        '[mcp_servers.github]\ncommand = "npx"\nargs = ["-y", "@mcp/github@1"]\n\n'
        '[mcp_servers.postgres]\ncommand = "uvx"\nargs = ["mcp-postgres"]\n',
        encoding="utf-8",
    )
    # Antigravity has: z-only? No, let's give it antigravity-local (unique)
    agy_path = home / ".gemini" / "config" / "mcp_config.json"
    agy_path.parent.mkdir(parents=True)
    agy_path.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "sqlite": {"command": "sqlite-mcp", "args": ["/tmp/test.db"]},
                }
            }
        ),
        encoding="utf-8",
    )


def test_engine_discover_and_selective_adopt(fake_home: Path) -> None:
    _seed_multi_harness_home(fake_home)
    engine = SyncEngine(home=fake_home)

    report = engine.discover(WeaveConfig(), scope="user")
    assert set(report.scanned_targets) >= {"claude-code", "codex", "antigravity"}
    by_name = {s.name: s for s in report.servers}
    assert set(by_name.keys()) == {"github", "linear", "postgres", "sqlite"}

    # github differs between claude-code and codex
    assert by_name["github"].has_conflict is True
    assert by_name["github"].present_in == ["claude-code", "codex"]
    assert "antigravity" in by_name["github"].missing_from

    # linear is only in claude-code, missing from codex and antigravity
    assert by_name["linear"].has_conflict is False
    assert by_name["linear"].present_in == ["claude-code"]
    assert "codex" in by_name["linear"].missing_from
    assert "antigravity" in by_name["linear"].missing_from

    # Selectively adopt ONLY github (picking codex's v1!) and sqlite
    cfg = WeaveConfig()
    cfg_path = fake_home / ".config" / "mcpweave" / "servers.yaml"
    adopted = engine.adopt(
        cfg,
        scope="user",
        config_path=cfg_path,
        include_servers=["github", "sqlite"],
        source_choices={"github": "codex"},
        write=True,
    )
    assert adopted.written is True
    assert set(cfg.servers.keys()) == {"github", "sqlite"}
    assert cfg.servers["github"].args == ["-y", "@mcp/github@1"]  # User chose codex's definition!


def test_cli_discover_and_interactive_onboard_flow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    weave_home = fake_home / ".config" / "mcpweave"
    _seed_multi_harness_home(fake_home)

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("MCPWEAVE_HOME", str(weave_home))
    monkeypatch.setattr("mcpweave.adapters.base.shutil.which", lambda _: None)

    # 1. Read-only `discover --json`
    r = runner.invoke(app, ["discover", "--json"])
    assert r.exit_code == 0, r.output
    data = json.loads(r.output)
    names = [s["name"] for s in data["servers"]]
    assert names == ["github", "linear", "postgres", "sqlite"]

    # 2. Interactive `onboard`:
    #    - Select servers: "1,2,4" -> github, linear, sqlite (skipping postgres!)
    #    - Resolve conflict for github: pick "codex"
    #    - Target harnesses: "claude-code,codex,antigravity,zai"
    #    - Confirm sync now: "y"
    stdin_answers = "1,2,4\ncodex\nclaude-code,codex,antigravity,zai\ny\n"
    r = runner.invoke(app, ["onboard"], input=stdin_answers)
    assert r.exit_code == 0, r.output

    # Verify servers.yaml has ONLY the 3 selected servers, with codex's version of github
    saved_cfg = load_config(weave_home / "servers.yaml")
    assert set(saved_cfg.servers.keys()) == {"github", "linear", "sqlite"}
    assert saved_cfg.servers["github"].args == ["-y", "@mcp/github@1"]

    # Verify all 4 chosen harnesses now have github, linear, and sqlite synced!
    agy_doc = json.loads((fake_home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
    assert set(agy_doc["mcpServers"].keys()) == {"github", "linear", "sqlite"}

    zai_doc = json.loads((fake_home / ".zcode" / "cli" / "config.json").read_text(encoding="utf-8"))
    assert set(zai_doc["mcp"]["servers"].keys()) == {"github", "linear", "sqlite"}
    assert zai_doc["mcp"]["servers"]["linear"]["server_url"] == "https://mcp.linear.app/mcp"

    # Codex still preserves unmanaged `postgres` while getting `linear`, `sqlite`, and `github`!
    codex_text = (fake_home / ".codex" / "config.toml").read_text(encoding="utf-8")
    assert "[mcp_servers.postgres]" in codex_text
    assert "[mcp_servers.linear]" in codex_text
    assert "[mcp_servers.sqlite]" in codex_text


def test_discover_detects_similar_name_and_same_endpoint_duplicates(fake_home: Path) -> None:
    (fake_home / ".claude.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "coolify": {"type": "http", "url": "https://coolify.example.com/mcp"},
                    "alias-one": {"type": "http", "url": "https://shared.example.com/mcp"},
                }
            }
        ),
        encoding="utf-8",
    )
    codex_path = fake_home / ".codex" / "config.toml"
    codex_path.parent.mkdir(parents=True)
    codex_path.write_text(
        '[mcp_servers.Coolify]\nurl = "https://other.example.com/mcp"\n\n'
        '[mcp_servers.alias-two]\nurl = "https://shared.example.com/mcp/"\n',
        encoding="utf-8",
    )

    engine = SyncEngine(home=fake_home)
    report = engine.discover(WeaveConfig(), scope="user")

    assert report.harness_server_counts["claude-code"] == 2
    assert report.harness_server_counts["codex"] == 2

    reasons = {(g.reason, tuple(g.server_names)) for g in report.possible_duplicates}
    assert ("similar_name", ("Coolify", "coolify")) in reasons
    assert ("same_endpoint", ("alias-one", "alias-two")) in reasons


def test_redact_display_endpoint_masks_inline_secrets() -> None:
    cmd = 'bunx -y @21st-dev/magic API_KEY="secret12345" --flag'
    masked = redact_display_endpoint(cmd)
    assert "secret12345" not in masked
    assert "API_KEY=***" in masked

    url = "https://mcp.example.com/mcp?token=abc999&mode=fast"
    masked_url = redact_display_endpoint(url)
    assert "abc999" not in masked_url
    assert "token=***&mode=fast" in masked_url


def test_claude_code_discovers_local_projects_and_enabled_plugins(fake_home: Path) -> None:
    plugin_dir = fake_home / ".claude" / "plugins" / "cache" / "demo-plugin"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / ".mcp.json").write_text(
        json.dumps({"plugin-srv": {"type": "http", "url": "https://plugin.example.com/mcp"}}),
        encoding="utf-8",
    )

    (fake_home / ".claude" / "settings.json").write_text(
        json.dumps(
            {
                "enabledPlugins": {"demo-plugin@official": True, "disabled@official": False},
                "mcpServers": {"from-settings": {"command": "npx", "args": ["-y", "s-mcp"]}},
            }
        ),
        encoding="utf-8",
    )
    (fake_home / ".claude" / "plugins" / "installed_plugins.json").write_text(
        json.dumps(
            {
                "version": 2,
                "plugins": {
                    "demo-plugin@official": [{"installPath": str(plugin_dir)}],
                },
            }
        ),
        encoding="utf-8",
    )

    project_a = fake_home / "work" / "repo-a"
    (fake_home / ".claude.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "global-srv": {"type": "http", "url": "https://global.example.com/mcp"},
                },
                "projects": {
                    str(fake_home.resolve()): {
                        "mcpServers": {
                            "home-local-srv": {"command": "npx", "args": ["-y", "home-mcp"]},
                        }
                    },
                    str(project_a.resolve()): {
                        "mcpServers": {
                            "repo-only-srv": {"command": "uvx", "args": ["repo-mcp"]},
                        }
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    engine = SyncEngine(home=fake_home)

    # Full discovery includes global + $HOME local + repo local + settings + enabled plugin
    full = engine.discover(WeaveConfig(), scope="user", targets=["claude-code"])
    by_name = {s.name: s for s in full.servers}
    assert set(by_name.keys()) == {"global-srv", "home-local-srv", "repo-only-srv", "from-settings", "plugin-srv"}
    assert by_name["global-srv"].source_origins["claude-code"] == ["primary"]
    assert by_name["home-local-srv"].source_origins["claude-code"] == ["local:~"]
    assert by_name["repo-only-srv"].source_origins["claude-code"] == ["project:work/repo-a"]
    assert by_name["plugin-srv"].source_origins["claude-code"] == ["plugin:demo-plugin"]

    # With include_local_projects=False (--global-only), repo-only-srv is excluded
    global_only = engine.discover(
        WeaveConfig(),
        scope="user",
        targets=["claude-code"],
        include_local_projects=False,
    )
    assert "repo-only-srv" not in {s.name for s in global_only.servers}
    assert "global-srv" in {s.name for s in global_only.servers}
    assert "home-local-srv" in {s.name for s in global_only.servers}


def test_cli_project_scope_discover_with_dir_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    repo = tmp_path / "my-repo"
    repo.mkdir()

    # Project `.mcp.json` + Claude Code local-scope entry in `~/.claude.json` for `repo`
    (repo / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"repo-db": {"type": "stdio", "command": "npx", "args": ["-y", "pg-mcp"]}}}),
        encoding="utf-8",
    )
    (fake_home / ".claude.json").write_text(
        json.dumps(
            {
                "projects": {
                    str(repo.resolve()): {
                        "mcpServers": {
                            "claude-local-repo": {"type": "http", "url": "https://repo.example.com/mcp"},
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setattr("mcpweave.adapters.base.shutil.which", lambda _: None)

    r = runner.invoke(app, ["discover", "--dir", str(repo), "--json"])
    assert r.exit_code == 0, r.output
    data = json.loads(r.output)
    assert data["scope"] == "project"
    names = {s["name"] for s in data["servers"]}
    assert names == {"repo-db", "claude-local-repo"}
    by_name = {s["name"]: s for s in data["servers"]}
    # `claude-local-repo` came from ~/.claude.json, NOT shared `.mcp.json`
    assert by_name["claude-local-repo"]["present_in"] == ["claude-code"]
    assert set(by_name["repo-db"]["present_in"]) == {"claude-code", "minimax", "copilot-cli"}
