"""Comprehensive unit & roundtrip tests for all 22 extended harness adapters (28 total)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import tomlkit
import yaml

from mcpweave.adapters import default_registry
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
from mcpweave.adapters.mistral_vibe import MistralVibeAdapter
from mcpweave.adapters.opencode import OpenCodeAdapter
from mcpweave.core.engine import SyncEngine
from mcpweave.core.models import ServerSpec, TargetConfig, WeaveConfig
from mcpweave.core.secrets import SecretResolver


def test_registry_has_all_28_harnesses() -> None:
    reg = default_registry()
    assert len(reg.ids()) == 28
    expected = {
        "claude-code", "claude-desktop", "codex", "antigravity", "minimax", "zai",
        "cursor", "windsurf", "vscode", "zed", "kiro", "trae",
        "cline", "roo-code", "kilo-code", "continue",
        "gemini-cli", "copilot-cli", "opencode", "goose", "amp",
        "factory", "qwen-code", "amazon-q", "augment", "crush", "kimi", "mistral-vibe",
    }
    assert set(reg.ids()) == expected


def test_cursor_env_var_translation_roundtrip() -> None:
    adapter = CursorAdapter()
    spec = ServerSpec(
        command="npx",
        args=["-y", "@modelcontextprotocol/server-github"],
        env={"GITHUB_TOKEN": "${GITHUB_TOKEN}"},
    )
    compiled, notes = adapter.compile_server("github", spec, TargetConfig(), SecretResolver())
    assert notes == []
    assert compiled == {
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-github"],
        "env": {"GITHUB_TOKEN": "${env:GITHUB_TOKEN}"},
    }
    rt = adapter.parse_server("github", compiled)
    assert rt is not None and rt.env == {"GITHUB_TOKEN": "${GITHUB_TOKEN}"}


def test_vscode_uses_servers_root_key_and_jsonc_tolerance() -> None:
    adapter = VSCodeAdapter()
    existing_jsonc = """{
      // User VS Code MCP config
      "inputs": [{"id": "tok", "type": "promptString"}],
      "servers": {
        "manual-srv": {"type": "stdio", "command": "echo",},
      },
    }"""
    spec = ServerSpec(transport="http", url="https://mcp.example.com/mcp", headers={"X-Key": "${API_KEY}"})
    compiled, _ = adapter.compile_server("api", spec, TargetConfig(), SecretResolver())
    assert compiled == {"type": "http", "url": "https://mcp.example.com/mcp", "headers": {"X-Key": "${env:API_KEY}"}}

    rendered, unmanaged, _ = adapter.render_document(existing_jsonc, {"api": compiled}, set(), TargetConfig())
    doc = json.loads(rendered)
    assert doc["inputs"][0]["id"] == "tok"
    assert "manual-srv" in doc["servers"]
    assert "api" in doc["servers"]
    assert unmanaged == ["manual-srv"]


def test_zed_context_servers_nested_command_and_jsonc() -> None:
    adapter = ZedAdapter()
    existing = """{
      // Zed editor settings
      "theme": "One Dark",
      "context_servers": {
        "existing": {"command": {"path": "foo", "args": []}},
      },
    }"""
    stdio = ServerSpec(command="npx", args=["-y", "my-mcp"], env={"DEBUG": "1"})
    http = ServerSpec(transport="http", url="https://mcp.zed.dev/mcp")
    c_stdio, _ = adapter.compile_server("local", stdio, TargetConfig(), SecretResolver())
    c_http, _ = adapter.compile_server("remote", http, TargetConfig(), SecretResolver())
    assert c_stdio == {"command": {"path": "npx", "args": ["-y", "my-mcp"], "env": {"DEBUG": "1"}}}
    assert c_http == {"url": "https://mcp.zed.dev/mcp"}

    rendered, unmanaged, _ = adapter.render_document(
        existing, {"local": c_stdio, "remote": c_http}, set(), TargetConfig()
    )
    doc = json.loads(rendered)
    assert doc["theme"] == "One Dark"
    assert unmanaged == ["existing"]
    rt = adapter.parse_server("local", doc["context_servers"]["local"])
    assert rt is not None and rt.command == "npx" and rt.env == {"DEBUG": "1"}


def test_opencode_v1_v2_and_env_syntax_roundtrip() -> None:
    adapter = OpenCodeAdapter()
    stdio = ServerSpec(command="npx", args=["-y", "srv"], env={"API_KEY": "${API_KEY}"}, cwd="/tmp")
    remote = ServerSpec(transport="http", url="https://mcp.example.com/mcp", headers={"Authorization": "Bearer ${TOK}"})
    c_stdio, notes1 = adapter.compile_server("local", stdio, TargetConfig(), SecretResolver())
    c_remote, notes2 = adapter.compile_server("remote", remote, TargetConfig(), SecretResolver())
    assert notes1 == [] and notes2 == []
    assert c_stdio == {
        "type": "local",
        "command": ["npx", "-y", "srv"],
        "enabled": True,
        "environment": {"API_KEY": "{env:API_KEY}"},
        "cwd": "/tmp",
    }
    assert c_remote == {
        "type": "remote",
        "url": "https://mcp.example.com/mcp",
        "enabled": True,
        "headers": {"Authorization": "Bearer {env:TOK}"},
    }

    # v2 nested mcp.servers detection
    v2_existing = json.dumps({"model": "claude", "mcp": {"servers": {"keep": {"type": "remote", "url": "https://k"}}}})
    rendered, unmanaged, _ = adapter.render_document(v2_existing, {"local": c_stdio}, set(), TargetConfig())
    doc = json.loads(rendered)
    assert "keep" in doc["mcp"]["servers"]
    assert "local" in doc["mcp"]["servers"]
    assert unmanaged == ["keep"]

    # Roundtrip back to canonical `${VAR}`
    rt = adapter.parse_server("local", c_stdio)
    assert rt is not None and rt.env == {"API_KEY": "${API_KEY}"}
    rt2 = adapter.parse_server("remote", c_remote)
    assert rt2 is not None and rt2.headers == {"Authorization": "Bearer ${TOK}"}


def test_goose_yaml_extensions_preserves_builtin() -> None:
    adapter = GooseAdapter()
    existing_yaml = yaml.safe_dump(
        {
            "GOOSE_PROVIDER": "anthropic",
            "extensions": {
                "developer": {"name": "Developer", "type": "builtin", "enabled": True},
                "old-managed": {"name": "old", "type": "stdio", "cmd": "old"},
            },
        }
    )
    stdio = ServerSpec(command="uvx", args=["mcp-server-git"], env={"MODE": "ro"}, timeout_ms=45000)
    http = ServerSpec(transport="http", url="https://mcp.goose.ai/mcp")
    c_stdio, _ = adapter.compile_server("git", stdio, TargetConfig(), SecretResolver())
    c_http, _ = adapter.compile_server("cloud", http, TargetConfig(), SecretResolver())
    assert c_stdio is not None and c_stdio["cmd"] == "uvx" and c_stdio["timeout"] == 45
    assert c_http is not None and c_http["type"] == "streamable_http" and c_http["uri"] == "https://mcp.goose.ai/mcp"

    rendered, unmanaged, _ = adapter.render_document(
        existing_yaml, {"git": c_stdio, "cloud": c_http}, {"old-managed"}, TargetConfig()
    )
    doc = yaml.safe_load(rendered)
    assert doc["GOOSE_PROVIDER"] == "anthropic"
    assert "developer" in doc["extensions"]
    assert "old-managed" not in doc["extensions"]
    assert unmanaged == ["developer"]
    # Builtin extensions are ignored during adopt
    assert adapter.parse_server("developer", doc["extensions"]["developer"]) is None
    rt = adapter.parse_server("cloud", doc["extensions"]["cloud"])
    assert rt is not None and rt.url == "https://mcp.goose.ai/mcp"


def test_continue_yaml_list_surgical_merge() -> None:
    adapter = ContinueAdapter()
    existing = yaml.safe_dump(
        {
            "name": "My Config",
            "version": "1.0.0",
            "schema": "v1",
            "models": [{"name": "Claude"}],
            "mcpServers": [
                {"name": "manual", "type": "stdio", "command": "echo"},
                {"name": "stale-managed", "type": "stdio", "command": "old"},
            ],
        }
    )
    spec = ServerSpec(command="npx", args=["-y", "mcp-sqlite"])
    compiled, _ = adapter.compile_server("sqlite", spec, TargetConfig(), SecretResolver())
    assert compiled is not None

    rendered, unmanaged, _ = adapter.render_document(
        existing, {"sqlite": compiled}, {"stale-managed"}, TargetConfig()
    )
    doc = yaml.safe_load(rendered)
    assert doc["models"] == [{"name": "Claude"}]
    names = [s["name"] for s in doc["mcpServers"]]
    assert names == ["manual", "sqlite"]
    assert unmanaged == ["manual"]


def test_mistral_vibe_lossless_toml_array_of_tables() -> None:
    adapter = MistralVibeAdapter()
    existing = (
        "# Mistral Vibe settings\n"
        'active_model = "devstral-2"\n\n'
        "[[mcp_servers]]\n"
        'name = "unmanaged"\n'
        'transport = "stdio"\n'
        'command = "echo"\n'
    )
    http = ServerSpec(
        transport="http",
        url="https://api.mistral.ai/mcp",
        headers={"Authorization": "Bearer ${MISTRAL_API_KEY}"},
    )
    compiled, _ = adapter.compile_server("mistralai", http, TargetConfig(), SecretResolver())
    assert compiled == {
        "name": "mistralai",
        "transport": "streamable-http",
        "url": "https://api.mistral.ai/mcp",
        "auth": {"type": "static", "api_key_env": "MISTRAL_API_KEY"},
    }

    rendered, unmanaged, _ = adapter.render_document(existing, {"mistralai": compiled}, set(), TargetConfig())
    assert "# Mistral Vibe settings" in rendered
    assert 'active_model = "devstral-2"' in rendered
    assert unmanaged == ["unmanaged"]
    parsed_doc = tomlkit.parse(rendered)
    assert len(parsed_doc["mcp_servers"]) == 2
    raw = adapter.read_raw_servers(rendered)
    rt = adapter.parse_server("mistralai", raw["mistralai"])
    assert rt is not None and rt.headers == {"Authorization": "Bearer ${MISTRAL_API_KEY}"}


def test_gemini_cli_and_qwen_code_httpurl_vs_url() -> None:
    for adapter in (GeminiCliAdapter(), QwenCodeAdapter()):
        http_c, _ = adapter.compile_server(
            "http-srv", ServerSpec(transport="http", url="https://a/mcp"), TargetConfig(), SecretResolver()
        )
        sse_c, _ = adapter.compile_server(
            "sse-srv", ServerSpec(transport="sse", url="https://a/sse"), TargetConfig(), SecretResolver()
        )
        assert http_c == {"httpUrl": "https://a/mcp"}
        assert sse_c == {"url": "https://a/sse"}
        assert adapter.parse_server("http-srv", http_c).transport == "http"  # type: ignore[union-attr]
        assert adapter.parse_server("sse-srv", sse_c).transport == "sse"  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "adapter_cls",
    [
        WindsurfAdapter,
        TraeAdapter,
        KiroAdapter,
        ClineAdapter,
        RooCodeAdapter,
        KiloCodeAdapter,
        CopilotCliAdapter,
        AmpAdapter,
        FactoryAdapter,
        AmazonQAdapter,
        AugmentAdapter,
        CrushAdapter,
        KimiAdapter,
    ],
)
def test_remaining_adapters_compile_render_and_roundtrip(adapter_cls: type) -> None:
    adapter = adapter_cls()
    resolver = SecretResolver()
    stdio = ServerSpec(command="npx", args=["-y", "demo-mcp"], env={"LOG": "info"})
    remote = ServerSpec(transport="http", url="https://mcp.demo.dev/mcp", headers={"X-Test": "ok"})

    c_stdio, _ = adapter.compile_server("demo-stdio", stdio, TargetConfig(), resolver)
    c_remote, _ = adapter.compile_server("demo-http", remote, TargetConfig(), resolver)
    assert c_stdio is not None and c_remote is not None

    rendered, unmanaged, hashes = adapter.render_document(
        None,
        {"demo-stdio": c_stdio, "demo-http": c_remote},
        set(),
        TargetConfig(),
    )
    assert unmanaged == []
    assert set(hashes.keys()) == {"demo-stdio", "demo-http"}

    raw_back = adapter.read_raw_servers(rendered)
    assert set(raw_back.keys()) == {"demo-stdio", "demo-http"}

    rt_stdio = adapter.parse_server("demo-stdio", raw_back["demo-stdio"])
    rt_http = adapter.parse_server("demo-http", raw_back["demo-http"])
    assert rt_stdio is not None and rt_stdio.command == "npx"
    assert rt_http is not None and rt_http.url == "https://mcp.demo.dev/mcp"


def test_sync_all_28_harnesses_end_to_end(fake_home: Path) -> None:
    cfg = WeaveConfig(
        servers={
            "filesystem": ServerSpec(command="npx", args=["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]),
            "linear": ServerSpec(transport="http", url="https://mcp.linear.app/mcp"),
        }
    )
    engine = SyncEngine(home=fake_home)
    cfg_dir = fake_home / ".config" / "mcpweave"
    res = engine.sync(cfg, scope="user", config_path=cfg_dir / "servers.yaml", state_dir=cfg_dir)
    assert res.applied is True
    assert not res.errors
    assert len(res.plans) == 28
    # Every single one of the 28 target config files was written cleanly and is now in sync
    for p in res.plans:
        assert Path(p.path).exists()
    status = engine.status(cfg, scope="user", config_path=cfg_dir / "servers.yaml", state_dir=cfg_dir)
    assert len(status.targets) == 28
    assert all(t.in_sync for t in status.targets)
