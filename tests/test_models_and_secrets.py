"""Unit tests for canonical Pydantic models, secret resolution, and config persistence."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from mcpweave.core.config import load_config, save_config
from mcpweave.core.models import ServerOverride, ServerSpec, TargetConfig, WeaveConfig
from mcpweave.core.secrets import SecretResolver, extract_bearer_env_var, extract_exact_env_var


def test_server_spec_infers_transport_and_validates() -> None:
    stdio = ServerSpec(command="npx", args=["-y", "@modelcontextprotocol/server-github"])
    assert stdio.transport == "stdio"

    remote = ServerSpec(url="https://mcp.example.com/mcp")
    assert remote.transport == "http"

    with pytest.raises(ValidationError):
        ServerSpec(command="npx", url="https://mcp.example.com/mcp")

    with pytest.raises(ValidationError):
        ServerSpec(command="npx", only=["codex"], exclude=["codex"])


def test_server_spec_profiles_and_overrides() -> None:
    spec = ServerSpec(
        command="npx",
        args=["-y", "my-mcp"],
        env={"A": "1", "TOKEN": "${TOK}"},
        profiles=["work"],
        exclude=["claude-desktop"],
        overrides={
            "codex": ServerOverride(env={"B": "2"}, timeout_ms=45000),
            "zai": ServerOverride(enabled=False),
        },
    )

    assert spec.applies_to("claude-code", profile="work") is True
    assert spec.applies_to("claude-code", profile="personal") is False
    assert spec.applies_to("claude-desktop", profile="work") is False
    assert spec.applies_to("zai", profile="work") is False

    codex_spec = spec.resolved_for_target("codex")
    assert codex_spec.env == {"A": "1", "TOKEN": "${TOK}", "B": "2"}
    assert codex_spec.timeout_ms == 45000


def test_secret_resolver_and_redaction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        '# comment\nexport GITHUB_TOKEN="fake_github_token_for_tests_123"\nFALLBACK_VAR=\'from_dotenv\'\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("OS_SECRET", "os_secret_value_999")

    resolver = SecretResolver(env_file=env_file)
    assert resolver.resolve_str("Bearer ${GITHUB_TOKEN}", resolve=True) == "Bearer fake_github_token_for_tests_123"
    assert resolver.resolve_str("${OS_SECRET}", resolve=True) == "os_secret_value_999"
    assert resolver.resolve_str("${MISSING_VAR:-safe-default}", resolve=True) == "safe-default"
    assert resolver.resolve_str("${UNSET_NO_DEFAULT}", resolve=True) == "${UNSET_NO_DEFAULT}"
    assert "UNSET_NO_DEFAULT" in resolver.missing_vars

    # Redaction masks resolved secrets
    sample_diff = "+ Authorization: Bearer fake_github_token_for_tests_123\n+ Key: os_secret_value_999"
    redacted = resolver.redact(sample_diff)
    assert "fake_github_token_for_tests_123" not in redacted
    assert "os_secret_value_999" not in redacted
    assert redacted.count("***REDACTED***") == 2

    # Helpers
    assert extract_exact_env_var("${GITHUB_TOKEN}") == "GITHUB_TOKEN"
    assert extract_exact_env_var("prefix-${GITHUB_TOKEN}") is None
    assert extract_bearer_env_var("Bearer ${API_KEY}") == "API_KEY"
    assert extract_bearer_env_var("Basic ${API_KEY}") is None


def test_config_yaml_roundtrip(tmp_path: Path) -> None:
    cfg = WeaveConfig(
        targets={"codex": TargetConfig(enabled=True), "zai": TargetConfig(enabled=False)},
        servers={
            "github": ServerSpec(
                command="npx",
                args=["-y", "@modelcontextprotocol/server-github"],
                env={"GITHUB_PERSONAL_ACCESS_TOKEN": "${GITHUB_PERSONAL_ACCESS_TOKEN}"},
            ),
            "linear": ServerSpec(
                transport="http",
                url="https://mcp.linear.app/mcp",
                headers={"Authorization": "Bearer ${LINEAR_API_KEY}"},
            ),
        },
    )
    path = tmp_path / "servers.yaml"
    save_config(cfg, path)
    loaded = load_config(path)
    assert loaded.servers["github"].command == "npx"
    assert loaded.servers["linear"].url == "https://mcp.linear.app/mcp"
    assert loaded.targets["zai"].enabled is False
