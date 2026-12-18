"""Deep unit tests for all 6 harness adapters."""

from __future__ import annotations

import json
from pathlib import Path

import tomlkit

from mcpweave.adapters.antigravity import AntigravityAdapter
from mcpweave.adapters.claude_code import ClaudeCodeAdapter
from mcpweave.adapters.claude_desktop import ClaudeDesktopAdapter
from mcpweave.adapters.codex import CodexAdapter
from mcpweave.adapters.minimax import MiniMaxAdapter
from mcpweave.adapters.zai import ZaiAdapter
from mcpweave.core.models import ServerSpec, TargetConfig
from mcpweave.core.secrets import SecretResolver


def test_claude_code_surgical_merge_preserves_state() -> None:
    adapter = ClaudeCodeAdapter()
    existing = json.dumps(
        {
            "numStartups": 42,
            "oauthAccount": {"email": "dev@example.com"},
            "mcpServers": {
                "manual-server": {"type": "stdio", "command": "python3", "args": ["tool.py"]},
                "old-managed": {"type": "stdio", "command": "old"},
            },
        }
    )

    resolver = SecretResolver()
    spec = ServerSpec(
        transport="http",
        url="https://mcp.linear.app/mcp",
        headers={"Authorization": "Bearer ${LINEAR_TOKEN}"},
    )
    compiled, notes = adapter.compile_server("linear", spec, TargetConfig(), resolver)
    assert notes == []
    assert compiled == {
        "type": "http",
        "url": "https://mcp.linear.app/mcp",
        "headers": {"Authorization": "Bearer ${LINEAR_TOKEN}"},
    }

    rendered, unmanaged, hashes = adapter.render_document(
        existing,
        {"linear": compiled},
        previously_managed={"old-managed"},
        target_cfg=TargetConfig(),
    )
    doc = json.loads(rendered)
    assert doc["numStartups"] == 42
    assert doc["oauthAccount"]["email"] == "dev@example.com"
    assert "manual-server" in doc["mcpServers"]
    assert "old-managed" not in doc["mcpServers"]
    assert doc["mcpServers"]["linear"]["type"] == "http"
    assert unmanaged == ["manual-server"]
    assert "linear" in hashes

    # Roundtrip parse
    parsed = adapter.parse_server("linear", doc["mcpServers"]["linear"])
    assert parsed is not None
    assert parsed.transport == "http"
    assert parsed.url == "https://mcp.linear.app/mcp"


def test_claude_desktop_bridges_remote_servers() -> None:
    adapter = ClaudeDesktopAdapter()
    resolver = SecretResolver()
    remote = ServerSpec(
        transport="http",
        url="https://mcp.example.com/mcp",
        headers={"Authorization": "Bearer static-tok"},
    )

    compiled, notes = adapter.compile_server("remote", remote, TargetConfig(), resolver)
    assert compiled is not None
    assert compiled["command"] == "npx"
    assert compiled["args"] == [
        "-y",
        "mcp-remote",
        "https://mcp.example.com/mcp",
        "--header",
        "Authorization: Bearer static-tok",
    ]
    assert any(n.level == "info" and "mcp-remote" in n.message for n in notes)

    # When bridging disabled, remote server is skipped with warning
    skipped, skip_notes = adapter.compile_server(
        "remote",
        remote,
        TargetConfig(bridge_unsupported_transports=False),
        resolver,
    )
    assert skipped is None
    assert any(n.level == "warning" for n in skip_notes)


def test_codex_lossless_toml_and_secret_compilation() -> None:
    adapter = CodexAdapter()
    existing_toml = (
        "# Top-level Codex user config\n"
        'model = "gpt-5-codex"\n'
        'approval_policy = "on-request"\n\n'
        "[mcp_servers.unmanaged_local]\n"
        'command = "my-custom-bin"\n\n'
        "[mcp_servers.removed_managed]\n"
        'command = "old-bin"\n\n'
        '[projects."/Users/dev/app"]\n'
        'trust_level = "trusted"\n'
    )

    resolver = SecretResolver()
    stdio_spec = ServerSpec(
        command="npx",
        args=["-y", "@modelcontextprotocol/server-github"],
        cwd="/tmp",
        env={"GITHUB_TOKEN": "${GITHUB_TOKEN}", "LOG_LEVEL": "info"},
        timeout_ms=30000,
    )
    http_spec = ServerSpec(
        transport="http",
        url="https://api.example.com/mcp",
        headers={
            "Authorization": "Bearer ${EXAMPLE_TOKEN}",
            "X-API-Key": "${CUSTOM_KEY}",
            "X-Static": "v1",
        },
    )

    c_stdio, n1 = adapter.compile_server("github", stdio_spec, TargetConfig(), resolver)
    c_http, n2 = adapter.compile_server("remote", http_spec, TargetConfig(), resolver)
    assert n1 == []
    assert n2 == []
    assert c_stdio is not None and c_http is not None

    assert c_stdio["env_vars"] == ["GITHUB_TOKEN"]
    assert c_stdio["env"] == {"LOG_LEVEL": "info"}
    assert c_stdio["tool_timeout_sec"] == 30

    assert c_http["bearer_token_env_var"] == "EXAMPLE_TOKEN"
    assert c_http["env_http_headers"] == {"X-API-Key": "CUSTOM_KEY"}
    assert c_http["http_headers"] == {"X-Static": "v1"}

    rendered, unmanaged, _ = adapter.render_document(
        existing_toml,
        {"github": c_stdio, "remote": c_http},
        previously_managed={"removed_managed"},
        target_cfg=TargetConfig(),
    )

    # Verify comments and unrelated sections are preserved!
    assert "# Top-level Codex user config" in rendered
    assert 'model = "gpt-5-codex"' in rendered
    assert 'trust_level = "trusted"' in rendered
    assert "unmanaged_local" in rendered
    assert "removed_managed" not in rendered
    assert unmanaged == ["unmanaged_local"]

    # Parse back with tomlkit and verify roundtrip adopt
    parsed_doc = tomlkit.parse(rendered)
    assert parsed_doc["mcp_servers"]["github"]["env_vars"] == ["GITHUB_TOKEN"]

    raw_back = adapter.read_raw_servers(rendered)
    rt_stdio = adapter.parse_server("github", raw_back["github"])
    rt_http = adapter.parse_server("remote", raw_back["remote"])
    assert rt_stdio is not None and rt_stdio.env == {"GITHUB_TOKEN": "${GITHUB_TOKEN}", "LOG_LEVEL": "info"}
    assert rt_http is not None and rt_http.headers == {
        "Authorization": "Bearer ${EXAMPLE_TOKEN}",
        "X-API-Key": "${CUSTOM_KEY}",
        "X-Static": "v1",
    }


def test_antigravity_streamable_http_and_sse_bridge(fake_home: Path) -> None:
    adapter = AntigravityAdapter()
    resolver = SecretResolver()

    # Legacy path fallback detection
    legacy_path = fake_home / ".gemini" / "antigravity" / "mcp_config.json"
    legacy_path.parent.mkdir(parents=True)
    legacy_path.write_text('{"mcpServers": {}}', encoding="utf-8")
    assert adapter.default_user_path(home=fake_home) == legacy_path

    # Primary path takes precedence if present
    primary_path = fake_home / ".gemini" / "config" / "mcp_config.json"
    primary_path.parent.mkdir(parents=True)
    primary_path.write_text('{"mcpServers": {}}', encoding="utf-8")
    assert adapter.default_user_path(home=fake_home) == primary_path

    # Streamable HTTP uses `url` by default (or `serverUrl` with option)
    http_spec = ServerSpec(transport="http", url="https://mcp.company.com/mcp")
    c_http, _ = adapter.compile_server("corp", http_spec, TargetConfig(), resolver)
    assert c_http == {"url": "https://mcp.company.com/mcp"}

    c_legacy, _ = adapter.compile_server(
        "corp",
        http_spec,
        TargetConfig(options={"use_legacy_server_url": True}),
        resolver,
    )
    assert c_legacy == {"serverUrl": "https://mcp.company.com/mcp"}

    # Legacy SSE auto-bridges via mcp-remote
    sse_spec = ServerSpec(transport="sse", url="https://old.example.com/sse")
    c_sse, sse_notes = adapter.compile_server("legacy-sse", sse_spec, TargetConfig(), resolver)
    assert c_sse == {"command": "npx", "args": ["-y", "mcp-remote", "https://old.example.com/sse"]}
    assert any("mcp-remote" in n.message for n in sse_notes)

    # Parse both url and serverUrl
    assert adapter.parse_server("a", {"serverUrl": "https://x/mcp"}).url == "https://x/mcp"  # type: ignore[union-attr]
    assert adapter.parse_server("b", {"url": "https://y/mcp"}).url == "https://y/mcp"  # type: ignore[union-attr]


def test_minimax_user_and_project_schemas() -> None:
    adapter = MiniMaxAdapter()
    resolver = SecretResolver()
    spec = ServerSpec(
        transport="http",
        url="https://mcp.example.com/mcp",
        headers={"Authorization": "Bearer ${KEY}"},
        timeout_ms=25000,
        description="Remote API",
    )

    c_user, _ = adapter.compile_server("api", spec, TargetConfig(), resolver, scope="user")
    assert c_user is not None
    assert c_user["type"] == "streamable-http"
    assert c_user["timeout"] == 25000
    assert c_user["description"] == "Remote API"

    # Project scope uses "http" for `.mcp.json` interoperability with Claude Code
    c_proj, _ = adapter.compile_server("api", spec, TargetConfig(), resolver, scope="project")
    assert c_proj is not None
    assert c_proj["type"] == "http"

    rendered, _, _ = adapter.render_document(None, {"api": c_user}, set(), TargetConfig())
    doc = json.loads(rendered)
    assert doc["schemaVersion"] == 1
    assert "api" in doc["mcpServers"]


def test_zai_nested_mcp_servers_surgical_merge() -> None:
    adapter = ZaiAdapter()
    existing = json.dumps(
        {
            "theme": "dark",
            "model": "glm-4.7",
            "mcp": {
                "autoApprove": True,
                "servers": {
                    "z-native": {"type": "stdio", "command": "npx", "args": ["-y", "@z_ai/mcp-server"]},
                },
            },
        }
    )
    resolver = SecretResolver()
    spec = ServerSpec(
        transport="http",
        url="https://api.z.ai/api/mcp/web_search_prime/mcp",
        headers={"Authorization": "Bearer raw-key"},
        timeout_ms=60000,
    )
    compiled, _ = adapter.compile_server("web-search", spec, TargetConfig(), resolver)
    assert compiled == {
        "type": "http",
        "server_url": "https://api.z.ai/api/mcp/web_search_prime/mcp",
        "headers": {"Authorization": "Bearer raw-key"},
        "timeout": 60000,
    }

    rendered, unmanaged, _ = adapter.render_document(
        existing,
        {"web-search": compiled},
        previously_managed=set(),
        target_cfg=TargetConfig(),
    )
    doc = json.loads(rendered)
    assert doc["theme"] == "dark"
    assert doc["mcp"]["autoApprove"] is True
    assert "z-native" in doc["mcp"]["servers"]
    assert doc["mcp"]["servers"]["web-search"]["server_url"] == "https://api.z.ai/api/mcp/web_search_prime/mcp"
    assert unmanaged == ["z-native"]

    rt = adapter.parse_server("web-search", doc["mcp"]["servers"]["web-search"])
    assert rt is not None
    assert rt.url == "https://api.z.ai/api/mcp/web_search_prime/mcp"
    assert rt.timeout_ms == 60000
