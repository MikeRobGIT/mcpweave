"""Tests for MCP server inspector (package extraction, maintenance checks, live stdio/HTTP probing) and Discover Explorer TUI."""

from __future__ import annotations

import json
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from prompt_toolkit.application import Application
from prompt_toolkit.input.defaults import create_pipe_input
from prompt_toolkit.output import DummyOutput

from mcpweave.cli.explorer import ExplorerAction, ExplorerState, run_discover_explorer
from mcpweave.core.inspector import (
    MaintenanceInfo,
    ProbeResult,
    ToolSummary,
    extract_package_ref,
    fetch_maintenance_info,
    probe_mcp_server,
)
from mcpweave.core.models import DiscoveredServer, DiscoveryReport, ServerSpec


def test_extract_package_ref_across_ecosystems() -> None:
    npm_scoped = extract_package_ref(
        ServerSpec(command="npx", args=["-y", "@modelcontextprotocol/server-github@0.6.2"])
    )
    assert npm_scoped.ecosystem == "npm"
    assert npm_scoped.package_name == "@modelcontextprotocol/server-github"
    assert npm_scoped.pinned_version == "0.6.2"

    bunx_flag = extract_package_ref(
        ServerSpec(command="bunx", args=["-y", "--package=task-master-ai", "task-master-ai"])
    )
    assert bunx_flag.ecosystem == "npm"
    assert bunx_flag.package_name == "task-master-ai"

    uvx_pkg = extract_package_ref(ServerSpec(command="uvx", args=["mcp-server-git==0.4.0"]))
    assert uvx_pkg.ecosystem == "pypi"
    assert uvx_pkg.package_name == "mcp-server-git"
    assert uvx_pkg.pinned_version == "0.4.0"

    remote = extract_package_ref(ServerSpec(transport="http", url="https://mcp.linear.app/mcp"))
    assert remote.ecosystem == "remote"
    assert remote.endpoint_host == "mcp.linear.app"

    local = extract_package_ref(ServerSpec(command="/usr/local/bin/my-tool", args=["--serve"]))
    assert local.ecosystem == "local"
    assert local.package_name == "my-tool"


def test_fetch_maintenance_info_verdicts_and_caching(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    recent_iso = (datetime.now(timezone.utc) - timedelta(days=12)).isoformat()
    old_iso = (datetime.now(timezone.utc) - timedelta(days=500)).isoformat()
    calls: list[str] = []

    def _fake_get(url: str, *, timeout: float = 5.0, headers: dict[str, str] | None = None) -> dict[str, Any]:
        calls.append(url)
        if "registry.npmjs.org/active-mcp" in url:
            return {
                "description": "Active MCP server",
                "dist-tags": {"latest": "2.1.0"},
                "time": {"2.1.0": recent_iso},
                "versions": {"2.1.0": {}},
                "repository": {"url": "git+https://github.com/acme/active-mcp.git"},
            }
        if "api.github.com/repos/acme/active-mcp" in url:
            return {"stargazers_count": 1420, "archived": False, "pushed_at": recent_iso}
        if "registry.npmjs.org/old-dep-mcp" in url:
            return {
                "description": "Old deprecated MCP",
                "dist-tags": {"latest": "0.1.0"},
                "time": {"0.1.0": old_iso},
                "versions": {"0.1.0": {"deprecated": "Use new-mcp instead"}},
            }
        raise RuntimeError(f"Unexpected URL {url}")

    monkeypatch.setattr("mcpweave.core.inspector._http_get_json", _fake_get)
    cache_dir = tmp_path / "cache"

    active_spec = ServerSpec(command="npx", args=["-y", "active-mcp"])
    info = fetch_maintenance_info(active_spec, cache_dir=cache_dir)
    assert info.verdict == "active"
    assert info.latest_version == "2.1.0"
    assert info.github_stars == 1420
    assert info.cached is False

    # Second call hits local 24h cache without network calls
    calls_before = len(calls)
    cached_info = fetch_maintenance_info(active_spec, cache_dir=cache_dir)
    assert cached_info.cached is True
    assert len(calls) == calls_before

    dep_spec = ServerSpec(command="npx", args=["-y", "old-dep-mcp"])
    dep_info = fetch_maintenance_info(dep_spec, cache_dir=cache_dir)
    assert dep_info.verdict == "deprecated"
    assert "Use new-mcp instead" in (dep_info.deprecated or "")


def test_probe_mcp_server_stdio_live_jsonrpc(tmp_path: Path) -> None:
    """Spawn a real mock MCP stdio server and verify initialize + tools/list + token estimate."""
    mock_srv = tmp_path / "mock_mcp.py"
    mock_srv.write_text(
        """
import json, sys
print("Starting mock server banner...", flush=True)
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    if method == "initialize":
        resp = {
            "jsonrpc": "2.0",
            "id": msg["id"],
            "result": {
                "protocolVersion": "2025-03-26",
                "serverInfo": {"name": "mock-stdio-mcp", "version": "1.2.3"},
                "capabilities": {"tools": {}},
            },
        }
        print(json.dumps(resp), flush=True)
    elif method == "tools/list":
        resp = {
            "jsonrpc": "2.0",
            "id": msg["id"],
            "result": {
                "tools": [
                    {
                        "name": "search_issues",
                        "description": "Search GitHub issues by query",
                        "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}, "limit": {"type": "integer"}}},
                    },
                    {
                        "name": "get_pr",
                        "description": "Fetch pull request details",
                        "inputSchema": {"type": "object", "properties": {"id": {"type": "integer"}}},
                    },
                ]
            },
        }
        print(json.dumps(resp), flush=True)
""",
        encoding="utf-8",
    )

    spec = ServerSpec(command=sys.executable, args=[str(mock_srv)])
    res = probe_mcp_server(spec, timeout=5.0)
    assert res.status == "ok", res.error
    assert res.server_name == "mock-stdio-mcp"
    assert res.server_version == "1.2.3"
    assert [t.name for t in res.tools] == ["search_issues", "get_pr"]
    assert res.tools[0].param_count == 2
    assert res.total_estimated_tokens > 0


def test_probe_mcp_server_streamable_http_and_auth_required(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Streamable HTTP probing (SSE framed response + session header) and HTTP 401 handling."""
    import urllib.error

    class _FakeResp:
        def __init__(self, body: bytes, headers: dict[str, str]) -> None:
            self._body = body
            self.headers = headers

        def read(self) -> bytes:
            return self._body

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    def _fake_urlopen(req: Any, timeout: float = 10.0) -> _FakeResp:
        if req.full_url.endswith("/auth"):
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)
        body = json.loads(req.data.decode("utf-8"))
        method = body.get("method")
        if method == "initialize":
            payload = {
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {
                    "protocolVersion": "2025-03-26",
                    "serverInfo": {"name": "mock-http-mcp", "version": "2.0.0"},
                },
            }
            sse = f"event: message\ndata: {json.dumps(payload)}\n\n".encode("utf-8")
            return _FakeResp(sse, {"Content-Type": "text/event-stream", "Mcp-Session-Id": "sess-42"})
        if method == "notifications/initialized":
            return _FakeResp(b"", {"Content-Type": "application/json"})
        if method == "tools/list":
            assert req.get_header("Mcp-session-id") == "sess-42"
            payload = {
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {
                    "tools": [{"name": "list_projects", "description": "List cloud projects", "inputSchema": {}}]
                },
            }
            return _FakeResp(json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json"})
        raise AssertionError(f"Unexpected method {method}")

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)

    ok_res = probe_mcp_server(ServerSpec(transport="http", url="https://mcp.example.com/mcp"), timeout=5.0)
    assert ok_res.status == "ok", ok_res.error
    assert ok_res.server_name == "mock-http-mcp"
    assert [t.name for t in ok_res.tools] == ["list_projects"]

    auth_res = probe_mcp_server(ServerSpec(transport="http", url="https://mcp.example.com/auth"), timeout=5.0)
    assert auth_res.status == "auth_required"


def test_discover_explorer_tui_navigation_detail_and_actions() -> None:
    """Exercise the real Discover Explorer TUI: down -> Enter (detail) -> Esc (back) -> d (delete action)."""
    report = DiscoveryReport(
        scope="user",
        config_path="/tmp/servers.yaml",
        scanned_targets=["claude-code", "codex"],
        installed_targets=["claude-code", "codex"],
        harness_server_counts={"claude-code": 2, "codex": 1},
        servers=[
            DiscoveredServer(
                name="github",
                sources={
                    "claude-code": ServerSpec(command="npx", args=["-y", "@modelcontextprotocol/server-github"]),
                    "codex": ServerSpec(command="npx", args=["-y", "@modelcontextprotocol/server-github"]),
                },
                present_in=["claude-code", "codex"],
                recommended_source="claude-code",
            ),
            DiscoveredServer(
                name="linear",
                sources={"claude-code": ServerSpec(transport="http", url="https://mcp.linear.app/mcp")},
                present_in=["claude-code"],
                missing_from=["codex"],
                recommended_source="claude-code",
            ),
        ],
    )

    preloaded_maint = {
        "github": MaintenanceInfo(ecosystem="npm", package_name="@modelcontextprotocol/server-github", verdict="active"),
        "linear": MaintenanceInfo(ecosystem="remote", verdict="remote", description="Linear MCP"),
    }
    preloaded_probe = {
        "linear": ProbeResult(
            status="ok",
            transport_used="http",
            latency_ms=120,
            tools=[ToolSummary(name="list_issues", description="List Linear issues", param_count=1, estimated_tokens=40)],
            total_estimated_tokens=40,
        )
    }

    with create_pipe_input() as pipe_input:
        def _test_app(*args: Any, **kwargs: Any) -> Application[Any]:
            kwargs["input"] = pipe_input
            kwargs["output"] = DummyOutput()
            return Application(*args, **kwargs)

        # Down -> moves to 'linear'; Enter -> opens Detail View; 'd' -> triggers delete action on 'linear'
        pipe_input.send_text("\x1b[B\rd")
        action = run_discover_explorer(
            report,
            maintenance_cache=preloaded_maint,
            probe_cache=preloaded_probe,
            app_factory=_test_app,
        )

    assert action == ExplorerAction(kind="delete", server_name="linear")


def test_discover_explorer_clicking_empty_space_does_not_open_detail_or_quit() -> None:
    """Clicking empty space below the list or to the right of footer buttons must be a no-op."""
    report = DiscoveryReport(
        scope="user",
        config_path="/tmp/servers.yaml",
        scanned_targets=["codex"],
        installed_targets=["codex"],
        harness_server_counts={"codex": 2},
        servers=[
            DiscoveredServer(
                name="github",
                sources={"codex": ServerSpec(command="npx", args=["-y", "gh"])},
                present_in=["codex"],
                recommended_source="codex",
            ),
            DiscoveredServer(
                name="linear",
                sources={"codex": ServerSpec(transport="http", url="https://mcp.linear.app/mcp")},
                present_in=["codex"],
                recommended_source="codex",
            ),
        ],
    )

    with create_pipe_input() as pipe_input:
        def _test_app(*args: Any, **kwargs: Any) -> Application[Any]:
            kwargs["input"] = pipe_input
            kwargs["output"] = DummyOutput()
            return Application(*args, **kwargs)

        # Click empty space below list (x=10, y=15) AND empty space right of footer (x=78, y=40),
        # then press Esc: if still in list mode, Esc quits immediately with kind='quit'.
        # (If the empty click had opened detail view, Esc would stay in list and 's' would return kind='sync'!)
        pipe_input.send_text("\x1b[<0;10;15M\x1b[<0;10;15m\x1b[<0;78;40M\x1b[<0;78;40m\x1bs")
        action = run_discover_explorer(report, app_factory=_test_app)

    assert action == ExplorerAction(kind="quit")
