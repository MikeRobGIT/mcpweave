"""End-to-end tests for SyncEngine: sync, ownership pruning, drift protection, rollback, shared .mcp.json, adopt, doctor."""

from __future__ import annotations

import json
from pathlib import Path

from mcpweave.core.backups import BackupManager
from mcpweave.core.engine import SyncEngine
from mcpweave.core.models import ServerSpec, TargetConfig, WeaveConfig, WeaveSettings


def _sample_config() -> WeaveConfig:
    return WeaveConfig(
        targets={
            "claude-code": TargetConfig(enabled=True),
            "claude-desktop": TargetConfig(enabled=True),
            "codex": TargetConfig(enabled=True),
            "antigravity": TargetConfig(enabled=True),
            "minimax": TargetConfig(enabled=True),
            "zai": TargetConfig(enabled=True),
        },
        servers={
            "filesystem": ServerSpec(
                command="npx",
                args=["-y", "@modelcontextprotocol/server-filesystem", "/tmp"],
            ),
            "linear": ServerSpec(
                transport="http",
                url="https://mcp.linear.app/mcp",
                headers={"Authorization": "Bearer ${LINEAR_TOKEN}"},
            ),
            "legacy-sse": ServerSpec(
                transport="sse",
                url="https://legacy.example.com/sse",
            ),
        }
    )


def test_full_six_harness_sync_pruning_drift_and_rollback(fake_home: Path) -> None:
    cfg_dir = fake_home / ".config" / "mcpweave"
    cfg_dir.mkdir(parents=True)
    cfg_path = cfg_dir / "servers.yaml"
    env_path = cfg_dir / ".env"
    env_path.write_text("LINEAR_TOKEN=fake_linear_token_for_tests_987\n", encoding="utf-8")

    # Pre-seed Claude Code with existing state + unmanaged server, and Codex with comments
    claude_path = fake_home / ".claude.json"
    claude_path.write_text(
        json.dumps(
            {
                "theme": "dark",
                "mcpServers": {"personal-local": {"type": "stdio", "command": "echo"}},
            }
        ),
        encoding="utf-8",
    )
    codex_path = fake_home / ".codex" / "config.toml"
    codex_path.parent.mkdir(parents=True)
    codex_path.write_text('# User comment\nmodel = "gpt-5-codex"\n', encoding="utf-8")

    engine = SyncEngine(home=fake_home)
    cfg = _sample_config()

    # 1. Dry-run with secret resolution: verify redaction and zero writes
    dry = engine.sync(
        cfg,
        scope="user",
        config_path=cfg_path,
        state_dir=cfg_dir,
        resolve_secrets=True,
        dry_run=True,
    )
    assert dry.dry_run is True
    assert dry.applied is False
    assert len(dry.plans) == 6
    for plan in dry.plans:
        assert "fake_linear_token_for_tests_987" not in plan.diff_redacted
    # Antigravity file should not have been created on dry run
    assert not (fake_home / ".gemini" / "config" / "mcp_config.json").exists()

    # 2. Real sync
    res = engine.sync(
        cfg,
        scope="user",
        config_path=cfg_path,
        state_dir=cfg_dir,
        resolve_secrets=True,
    )
    assert res.applied is True
    assert res.backup_id is not None
    assert not res.errors

    # Verify all 6 target files exist and have expected surgical merges
    claude_doc = json.loads(claude_path.read_text(encoding="utf-8"))
    assert claude_doc["theme"] == "dark"
    assert "personal-local" in claude_doc["mcpServers"]
    assert "filesystem" in claude_doc["mcpServers"]
    assert claude_doc["mcpServers"]["linear"]["headers"]["Authorization"] == "Bearer fake_linear_token_for_tests_987"

    codex_text = codex_path.read_text(encoding="utf-8")
    assert "# User comment" in codex_text
    assert "[mcp_servers.filesystem]" in codex_text

    agy_doc = json.loads((fake_home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
    assert agy_doc["mcpServers"]["linear"]["url"] == "https://mcp.linear.app/mcp"
    # SSE was auto-bridged for Antigravity
    assert agy_doc["mcpServers"]["legacy-sse"]["command"] == "npx"
    assert "mcp-remote" in agy_doc["mcpServers"]["legacy-sse"]["args"]

    minimax_doc = json.loads((fake_home / ".minimax" / "mcp.json").read_text(encoding="utf-8"))
    assert minimax_doc["schemaVersion"] == 1
    assert minimax_doc["mcpServers"]["linear"]["type"] == "streamable-http"

    zai_doc = json.loads((fake_home / ".zcode" / "cli" / "config.json").read_text(encoding="utf-8"))
    assert zai_doc["mcp"]["servers"]["linear"]["server_url"] == "https://mcp.linear.app/mcp"

    # 3. Ownership pruning: remove `legacy-sse` from canonical config and re-sync
    del cfg.servers["legacy-sse"]
    res2 = engine.sync(cfg, scope="user", config_path=cfg_path, state_dir=cfg_dir, resolve_secrets=True)
    assert res2.applied is True
    claude_doc2 = json.loads(claude_path.read_text(encoding="utf-8"))
    assert "legacy-sse" not in claude_doc2["mcpServers"]
    assert "personal-local" in claude_doc2["mcpServers"]  # Unmanaged preserved!

    # 4. Drift detection: manually edit a managed server in Claude Code
    claude_doc2["mcpServers"]["filesystem"]["args"] = ["-y", "tampered"]
    claude_path.write_text(json.dumps(claude_doc2, indent=2), encoding="utf-8")

    # Sync without --force must refuse and keep tampered state untouched
    blocked = engine.sync(cfg, scope="user", config_path=cfg_path, state_dir=cfg_dir, resolve_secrets=True)
    assert blocked.applied is False
    assert any("Drift detected" in e for e in blocked.errors)

    # Status reports drift clearly
    status = engine.status(cfg, scope="user", config_path=cfg_path, state_dir=cfg_dir, resolve_secrets=True)
    claude_st = next(t for t in status.targets if t.target == "claude-code")
    assert claude_st.drifted_servers == ["filesystem"]
    assert claude_st.in_sync is False

    # Sync with --force repairs drift
    repaired = engine.sync(
        cfg,
        scope="user",
        config_path=cfg_path,
        state_dir=cfg_dir,
        resolve_secrets=True,
        force=True,
    )
    assert repaired.applied is True
    assert json.loads(claude_path.read_text(encoding="utf-8"))["mcpServers"]["filesystem"]["args"][-1] == "/tmp"

    # 5. Rollback to the very first snapshot removes newly created files and restores original Claude/Codex
    backups = BackupManager(cfg_dir)
    snaps = backups.list_snapshots()
    assert len(snaps) >= 2
    first_snap_id = res.backup_id
    backups.restore_snapshot(first_snap_id)

    assert not (fake_home / ".gemini" / "config" / "mcp_config.json").exists()
    restored_claude = json.loads(claude_path.read_text(encoding="utf-8"))
    assert list(restored_claude["mcpServers"].keys()) == ["personal-local"]


def test_project_scope_shared_mcp_json_coordination(fake_home: Path, fake_project: Path) -> None:
    cfg = WeaveConfig(
        targets={
            "claude-code": TargetConfig(enabled=True),
            "minimax": TargetConfig(enabled=True),
            "copilot-cli": TargetConfig(enabled=True),
            "codex": TargetConfig(enabled=True),
            "zai": TargetConfig(enabled=True),
        },
        servers={
            "shared-db": ServerSpec(command="npx", args=["-y", "pg-mcp"]),
            "claude-only": ServerSpec(command="node", args=["c.js"], only=["claude-code"]),
            "minimax-only": ServerSpec(
                transport="http",
                url="https://api.minimax.io/mcp",
                only=["minimax"],
            ),
        },
    )
    engine = SyncEngine(home=fake_home)
    cfg_path = fake_project / ".mcpweave.yaml"

    result = engine.sync(cfg, scope="project", config_path=cfg_path, project_dir=fake_project)
    assert result.applied is True

    # `.mcp.json` should be planned ONCE as a shared target for claude-code + minimax + copilot-cli
    mcp_json_plans = [p for p in result.plans if Path(p.path).name == ".mcp.json"]
    assert len(mcp_json_plans) == 1
    assert set(mcp_json_plans[0].targets) == {"claude-code", "minimax", "copilot-cli"}

    mcp_doc = json.loads((fake_project / ".mcp.json").read_text(encoding="utf-8"))
    assert set(mcp_doc["mcpServers"].keys()) == {"shared-db", "claude-only", "minimax-only"}
    assert mcp_doc["mcpServers"]["minimax-only"]["type"] == "http"

    # Codex and Z.ai project configs also created cleanly
    assert (fake_project / ".codex" / "config.toml").exists()
    assert (fake_project / ".zcode" / "config.json").exists()


def test_adopt_deduplicates_and_reports_conflicts(fake_home: Path) -> None:
    # Seed Claude Code and Codex with one shared identical server and one conflicting server
    (fake_home / ".claude.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "shared": {"type": "stdio", "command": "npx", "args": ["-y", "shared-mcp"]},
                    "conflict-srv": {"type": "stdio", "command": "npx", "args": ["-y", "v2"]},
                }
            }
        ),
        encoding="utf-8",
    )
    codex_path = fake_home / ".codex" / "config.toml"
    codex_path.parent.mkdir(parents=True)
    codex_path.write_text(
        '[mcp_servers.shared]\ncommand = "npx"\nargs = ["-y", "shared-mcp"]\n\n'
        '[mcp_servers.conflict-srv]\ncommand = "npx"\nargs = ["-y", "v1"]\n\n'
        '[mcp_servers.codex-unique]\nurl = "https://codex.example.com/mcp"\nbearer_token_env_var = "CODEX_TOK"\n',
        encoding="utf-8",
    )

    engine = SyncEngine(home=fake_home)
    cfg = WeaveConfig()
    cfg_path = fake_home / ".config" / "mcpweave" / "servers.yaml"
    report = engine.adopt(cfg, scope="user", config_path=cfg_path, write=True)

    assert report.written is True
    assert set(cfg.servers.keys()) == {"shared", "conflict-srv", "codex-unique"}
    assert len(report.conflicts) == 1
    assert report.conflicts[0].server_name == "conflict-srv"
    assert report.conflicts[0].chosen_source == "claude-code"
    assert cfg.servers["codex-unique"].headers == {"Authorization": "Bearer ${CODEX_TOK}"}


def test_doctor_flags_missing_binary_and_unset_env(fake_home: Path) -> None:
    cfg = WeaveConfig(
        settings=WeaveSettings(resolve_secrets=False),
        targets={"claude-code": TargetConfig(enabled=True)},
        servers={
            "broken": ServerSpec(
                command="definitely-not-a-real-binary-xyz-999",
                env={"API_KEY": "${DEFINITELY_UNSET_VAR_XYZ}"},
            )
        },
    )
    engine = SyncEngine(home=fake_home)
    cfg_path = fake_home / ".config" / "mcpweave" / "servers.yaml"
    report = engine.doctor(cfg, scope="user", config_path=cfg_path, targets=["claude-code"])

    assert report.ok is False
    assert any(c.check == "binary" and c.status == "fail" for c in report.checks)
    assert any(c.check == "env-vars" and c.status == "warn" for c in report.checks)
