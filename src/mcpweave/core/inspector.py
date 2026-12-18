"""MCP server intelligence: package extraction, npm/PyPI/GitHub maintenance checks, and live MCP tool probing."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from mcpweave.core.config import default_global_dir
from mcpweave.core.models import ServerSpec
from mcpweave.core.secrets import SecretResolver

Ecosystem = Literal["npm", "pypi", "remote", "local"]
Verdict = Literal["active", "aging", "stale", "deprecated", "archived", "remote", "local", "unknown"]
ProbeStatus = Literal["ok", "auth_required", "timeout", "error"]

CACHE_TTL_SECONDS = 24 * 60 * 60

_GITHUB_URL_RE = re.compile(r"github\.com[:/]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?(?:/|$|#|\?)")
_NPX_RUNNERS = {"npx", "bunx", "pnpx"}
_UVX_RUNNERS = {"uvx", "pipx"}


class PackageRef(BaseModel):
    """Extracted ecosystem package reference from a canonical `ServerSpec`."""

    ecosystem: Ecosystem
    package_name: str | None = None
    pinned_version: str | None = None
    github_repo: str | None = None
    endpoint_host: str | None = None


class MaintenanceInfo(BaseModel):
    """Maintenance & ecosystem health metadata from npm, PyPI, and GitHub."""

    ecosystem: Ecosystem
    package_name: str | None = None
    description: str | None = None
    latest_version: str | None = None
    pinned_version: str | None = None
    last_published_at: str | None = None
    days_since_update: int | None = None
    deprecated: str | None = None
    github_repo: str | None = None
    github_stars: int | None = None
    github_archived: bool = False
    github_last_push: str | None = None
    homepage: str | None = None
    verdict: Verdict = "unknown"
    verdict_reason: str = ""
    cached: bool = False
    fetched_at: str | None = None
    error: str | None = None


class ToolSummary(BaseModel):
    """Single tool exposed by a live MCP server via `tools/list`."""

    name: str
    description: str = ""
    param_count: int = 0
    estimated_tokens: int = 0


class ProbeResult(BaseModel):
    """Result of a live MCP protocol probe (`initialize` -> `tools/list`)."""

    status: ProbeStatus
    transport_used: str
    latency_ms: int = 0
    server_name: str | None = None
    server_version: str | None = None
    protocol_version: str | None = None
    tools: list[ToolSummary] = Field(default_factory=list)
    total_estimated_tokens: int = 0
    error: str | None = None


def _split_npm_pkg_version(raw: str) -> tuple[str, str | None]:
    """Split `@scope/pkg@1.2.3` or `pkg@latest` into `(name, version)`."""
    token = raw.strip().strip('"').strip("'")
    if token.startswith("@"):
        # Scoped package: @scope/name or @scope/name@ver
        slash_idx = token.find("/")
        if slash_idx == -1:
            return token, None
        at_idx = token.find("@", slash_idx + 1)
        if at_idx == -1:
            return token, None
        return token[:at_idx], token[at_idx + 1 :] or None
    if "@" in token:
        name, ver = token.split("@", 1)
        return name, ver or None
    return token, None


def _split_pypi_pkg_version(raw: str) -> tuple[str, str | None]:
    token = raw.strip().strip('"').strip("'")
    for sep in ("==", ">=", "<=", "~=", "@"):
        if sep in token:
            name, ver = token.split(sep, 1)
            return name.strip(), ver.strip() or None
    return token, None


def _extract_github_repo(text: str | None) -> str | None:
    if not text:
        return None
    m = _GITHUB_URL_RE.search(text)
    return m.group(1) if m else None


def extract_package_ref(spec: ServerSpec) -> PackageRef:
    """Heuristically extract npm/PyPI package or remote host details from a `ServerSpec`."""
    if spec.transport != "stdio":
        parsed = urllib.parse.urlparse(spec.url or "")
        return PackageRef(
            ecosystem="remote",
            endpoint_host=parsed.netloc or None,
            github_repo=_extract_github_repo(spec.url),
        )

    cmd_base = Path(spec.command or "").name.lower()
    args = list(spec.args)

    # Handle `npx`, `bunx`, `pnpx`, or `npm exec` / `yarn dlx`
    is_npm = cmd_base in _NPX_RUNNERS
    start_idx = 0
    if cmd_base in ("npm", "pnpm", "yarn", "bun") and args and args[0] in ("exec", "dlx", "x"):
        is_npm = True
        start_idx = 1

    if is_npm:
        pkg_token: str | None = None
        i = start_idx
        while i < len(args):
            a = args[i]
            if a.startswith("--package="):
                pkg_token = a.split("=", 1)[1]
                break
            if a in ("-p", "--package") and i + 1 < len(args):
                pkg_token = args[i + 1]
                break
            if a.startswith("-"):
                i += 1
                continue
            pkg_token = a
            break
        if pkg_token and not pkg_token.startswith((".", "/")):
            name, ver = _split_npm_pkg_version(pkg_token)
            return PackageRef(
                ecosystem="npm",
                package_name=name,
                pinned_version=ver,
                github_repo=_extract_github_repo(pkg_token),
            )

    # Handle `uvx` / `pipx run` / `uv tool run`
    is_pypi = cmd_base in _UVX_RUNNERS
    py_start = 0
    if cmd_base == "uv" and len(args) >= 2 and args[0] == "tool" and args[1] == "run":
        is_pypi = True
        py_start = 2
    elif cmd_base == "pipx" and args and args[0] == "run":
        is_pypi = True
        py_start = 1

    if is_pypi:
        pkg_token = None
        i = py_start
        while i < len(args):
            a = args[i]
            if a.startswith("--from="):
                pkg_token = a.split("=", 1)[1]
                break
            if a == "--from" and i + 1 < len(args):
                pkg_token = args[i + 1]
                break
            if a in ("--with", "--python", "-p") and i + 1 < len(args):
                i += 2
                continue
            if a.startswith("-"):
                i += 1
                continue
            pkg_token = a
            break
        if pkg_token and not pkg_token.startswith((".", "/")):
            gh = _extract_github_repo(pkg_token)
            if gh:
                return PackageRef(ecosystem="pypi", package_name=gh.split("/")[-1], github_repo=gh)
            name, ver = _split_pypi_pkg_version(pkg_token)
            return PackageRef(ecosystem="pypi", package_name=name, pinned_version=ver)

    return PackageRef(
        ecosystem="local",
        package_name=cmd_base or None,
        github_repo=_extract_github_repo(" ".join(args)),
    )


def _parse_iso_days_ago(iso_str: str | None) -> int | None:
    if not iso_str:
        return None
    try:
        cleaned = iso_str.replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = datetime.now(timezone.utc) - dt
        return max(0, delta.days)
    except ValueError:
        return None


def _http_get_json(url: str, *, timeout: float = 5.0, headers: dict[str, str] | None = None) -> dict[str, Any]:
    req_headers = {"User-Agent": "mcpweave/0.1.0", "Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _compute_verdict(info: MaintenanceInfo) -> tuple[Verdict, str]:
    if info.deprecated:
        return "deprecated", f"Deprecated on registry: {info.deprecated}"
    if info.github_archived:
        return "archived", "GitHub repository is archived (read-only)"

    days_candidates = [
        d
        for d in (
            _parse_iso_days_ago(info.last_published_at),
            _parse_iso_days_ago(info.github_last_push),
        )
        if d is not None
    ]
    if days_candidates:
        newest_days = min(days_candidates)
        info.days_since_update = newest_days
        if newest_days <= 180:
            return "active", f"Updated {newest_days}d ago"
        if newest_days <= 365:
            return "aging", f"Last updated {newest_days}d ago (6–12 months)"
        return "stale", f"No updates in {newest_days}d (> 1 year)"

    if info.ecosystem == "remote":
        return "remote", "Hosted remote MCP service"
    if info.ecosystem == "local":
        return "local", "Local custom script or binary"
    return "unknown", info.error or "No registry data available"


def _load_cache(cache_path: Path) -> dict[str, Any]:
    if not cache_path.exists():
        return {}
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_cache(cache_path: Path, data: dict[str, Any]) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def fetch_maintenance_info(
    spec: ServerSpec,
    *,
    cache_dir: Path | None = None,
    force_refresh: bool = False,
    timeout: float = 5.0,
) -> MaintenanceInfo:
    """Fetch (with 24h local cache) npm / PyPI / GitHub maintenance info for a `ServerSpec`."""
    ref = extract_package_ref(spec)
    info = MaintenanceInfo(
        ecosystem=ref.ecosystem,
        package_name=ref.package_name,
        pinned_version=ref.pinned_version,
        github_repo=ref.github_repo,
    )

    if ref.ecosystem == "remote":
        info.homepage = spec.url
        info.description = spec.description or f"Remote MCP endpoint ({ref.endpoint_host or spec.url})"
        info.verdict, info.verdict_reason = _compute_verdict(info)
        return info

    if ref.ecosystem == "local" and not ref.github_repo:
        info.description = spec.description or f"Local executable: {spec.command}"
        info.verdict, info.verdict_reason = _compute_verdict(info)
        return info

    cache_key = f"{ref.ecosystem}:{ref.package_name or ''}:{ref.github_repo or ''}"
    cdir = cache_dir or (default_global_dir() / "cache")
    cache_path = cdir / "maintenance.json"

    if not force_refresh:
        cache = _load_cache(cache_path)
        entry = cache.get(cache_key)
        if isinstance(entry, dict):
            ts = float(entry.get("_ts", 0))
            if (time.time() - ts) < CACHE_TTL_SECONDS:
                try:
                    cached_info = MaintenanceInfo.model_validate(entry["data"])
                    cached_info.cached = True
                    return cached_info
                except Exception:
                    pass

    try:
        if ref.ecosystem == "npm" and ref.package_name:
            encoded = urllib.parse.quote(ref.package_name, safe="")
            data = _http_get_json(f"https://registry.npmjs.org/{encoded}", timeout=timeout)
            info.description = data.get("description") or spec.description
            dist_tags = data.get("dist-tags") or {}
            latest = dist_tags.get("latest")
            info.latest_version = str(latest) if latest else None
            times = data.get("time") or {}
            if latest and latest in times:
                info.last_published_at = str(times[latest])
            elif "modified" in times:
                info.last_published_at = str(times["modified"])
            versions = data.get("versions") or {}
            latest_meta = versions.get(latest) if isinstance(versions, dict) and latest else {}
            if isinstance(latest_meta, dict) and latest_meta.get("deprecated"):
                info.deprecated = str(latest_meta["deprecated"])
            info.homepage = str(data.get("homepage")) if data.get("homepage") else None
            repo_field = data.get("repository")
            repo_url = repo_field.get("url") if isinstance(repo_field, dict) else str(repo_field or "")
            info.github_repo = _extract_github_repo(repo_url) or _extract_github_repo(info.homepage)

        elif ref.ecosystem == "pypi" and ref.package_name:
            encoded = urllib.parse.quote(ref.package_name, safe="")
            data = _http_get_json(f"https://pypi.org/pypi/{encoded}/json", timeout=timeout)
            pinfo = data.get("info") or {}
            info.description = pinfo.get("summary") or spec.description
            info.latest_version = str(pinfo.get("version")) if pinfo.get("version") else None
            info.homepage = pinfo.get("home_page") or None
            urls = data.get("urls") or []
            if isinstance(urls, list) and urls:
                info.last_published_at = urls[0].get("upload_time_iso_8601")
            project_urls = pinfo.get("project_urls") or {}
            if isinstance(project_urls, dict):
                for u in project_urls.values():
                    gh = _extract_github_repo(str(u))
                    if gh:
                        info.github_repo = gh
                        break
            if not info.github_repo:
                info.github_repo = _extract_github_repo(info.homepage)

        # Optional GitHub enrichment for stars, archived flag, and recent commit push
        if info.github_repo:
            gh_headers: dict[str, str] = {}
            gh_tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
            if gh_tok:
                gh_headers["Authorization"] = f"Bearer {gh_tok}"
            try:
                gh_data = _http_get_json(
                    f"https://api.github.com/repos/{info.github_repo}",
                    timeout=timeout,
                    headers=gh_headers,
                )
                info.github_stars = gh_data.get("stargazers_count")
                info.github_archived = bool(gh_data.get("archived", False))
                info.github_last_push = gh_data.get("pushed_at")
                if not info.description and gh_data.get("description"):
                    info.description = str(gh_data["description"])
                if not info.homepage and gh_data.get("html_url"):
                    info.homepage = str(gh_data["html_url"])
            except Exception:
                pass
    except Exception as exc:
        info.error = str(exc)

    info.fetched_at = datetime.now(timezone.utc).isoformat()
    info.verdict, info.verdict_reason = _compute_verdict(info)

    if not info.error:
        cache = _load_cache(cache_path)
        cache[cache_key] = {"_ts": time.time(), "data": info.model_dump(mode="json")}
        _save_cache(cache_path, cache)

    return info


def _parse_tools_list(tools_raw: Any) -> tuple[list[ToolSummary], int]:
    summaries: list[ToolSummary] = []
    total_tokens = 0
    if not isinstance(tools_raw, list):
        return summaries, 0
    for item in tools_raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", ""))
        desc = str(item.get("description", "")).strip()
        schema = item.get("inputSchema") or {}
        props = schema.get("properties") if isinstance(schema, dict) else {}
        param_count = len(props) if isinstance(props, dict) else 0
        # Rough context-window cost estimate (~4 chars per token for JSON tool schema)
        est_tokens = max(15, len(json.dumps(item, ensure_ascii=False)) // 4)
        total_tokens += est_tokens
        summaries.append(
            ToolSummary(
                name=name,
                description=desc,
                param_count=param_count,
                estimated_tokens=est_tokens,
            )
        )
    return summaries, total_tokens


def _probe_stdio(
    spec: ServerSpec,
    *,
    resolver: SecretResolver,
    timeout: float = 10.0,
) -> ProbeResult:
    t0 = time.monotonic()
    cmd = [spec.command or ""] + [resolver.resolve_str(a, resolve=True) for a in spec.args]
    child_env = os.environ.copy()
    for k, v in spec.env.items():
        child_env[k] = resolver.resolve_str(v, resolve=True)

    proc: subprocess.Popen[bytes] | None = None
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=child_env,
            cwd=spec.cwd or None,
            bufsize=0,
        )
        assert proc.stdin is not None and proc.stdout is not None
        stdout_fd = proc.stdout.fileno()
        read_buf = bytearray()

        def _send(obj: dict[str, Any]) -> None:
            proc.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
            proc.stdin.flush()

        def _read_response(expected_id: int, deadline: float) -> dict[str, Any]:
            import selectors

            sel = selectors.DefaultSelector()
            sel.register(stdout_fd, selectors.EVENT_READ)
            try:
                while True:
                    # Drain any complete lines already buffered before selecting on the OS fd
                    while b"\n" in read_buf:
                        nl_idx = read_buf.index(b"\n")
                        raw_line = bytes(read_buf[:nl_idx]).decode("utf-8", errors="replace").strip()
                        del read_buf[: nl_idx + 1]
                        if not raw_line.startswith("{"):
                            continue
                        try:
                            msg = json.loads(raw_line)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(msg, dict) and msg.get("id") == expected_id:
                            return msg

                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(f"Timed out waiting for MCP response (id={expected_id}) after {timeout:.0f}s")
                    events = sel.select(timeout=min(0.2, remaining))
                    if not events:
                        if proc.poll() is not None:
                            err_out = (proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else "").strip()
                            raise RuntimeError(f"Server exited early (code {proc.returncode}): {err_out[:240]}")
                        continue
                    chunk = os.read(stdout_fd, 8192)
                    if not chunk:
                        err_out = (proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else "").strip()
                        raise RuntimeError(f"Server closed stdout: {err_out[:240]}")
                    read_buf.extend(chunk)
            finally:
                sel.close()

        deadline = time.monotonic() + timeout
        _send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "mcpweave", "version": "0.1.0"},
                },
            }
        )
        init_resp = _read_response(1, deadline)
        if "error" in init_resp:
            raise RuntimeError(f"MCP initialize error: {init_resp['error']}")
        init_res = init_resp.get("result") or {}
        srv_info = init_res.get("serverInfo") or {}

        _send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        _send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools_resp = _read_response(2, deadline)
        if "error" in tools_resp:
            raise RuntimeError(f"MCP tools/list error: {tools_resp['error']}")

        tools, total_tokens = _parse_tools_list((tools_resp.get("result") or {}).get("tools"))
        latency_ms = int((time.monotonic() - t0) * 1000)
        return ProbeResult(
            status="ok",
            transport_used="stdio",
            latency_ms=latency_ms,
            server_name=srv_info.get("name"),
            server_version=srv_info.get("version"),
            protocol_version=init_res.get("protocolVersion"),
            tools=tools,
            total_estimated_tokens=total_tokens,
        )
    except TimeoutError as exc:
        return ProbeResult(
            status="timeout",
            transport_used="stdio",
            latency_ms=int((time.monotonic() - t0) * 1000),
            error=str(exc),
        )
    except Exception as exc:
        return ProbeResult(
            status="error",
            transport_used="stdio",
            latency_ms=int((time.monotonic() - t0) * 1000),
            error=str(exc),
        )
    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass


def _parse_http_jsonrpc_body(raw_body: str, content_type: str) -> dict[str, Any]:
    """Parse either plain JSON or SSE (`data: {...}`) Streamable HTTP responses."""
    if "text/event-stream" in content_type.lower() or raw_body.lstrip().startswith("event:") or raw_body.lstrip().startswith("data:"):
        last_json: dict[str, Any] = {}
        for line in raw_body.splitlines():
            if line.startswith("data:"):
                payload = line[len("data:") :].strip()
                if payload.startswith("{"):
                    try:
                        parsed = json.loads(payload)
                        if isinstance(parsed, dict) and ("result" in parsed or "error" in parsed):
                            last_json = parsed
                    except json.JSONDecodeError:
                        continue
        if last_json:
            return last_json
    return json.loads(raw_body)


def _probe_http(
    spec: ServerSpec,
    *,
    resolver: SecretResolver,
    timeout: float = 10.0,
) -> ProbeResult:
    t0 = time.monotonic()
    url = resolver.resolve_str(spec.url or "", resolve=True)
    base_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "User-Agent": "mcpweave/0.1.0",
    }
    for k, v in spec.headers.items():
        base_headers[k] = resolver.resolve_str(v, resolve=True)

    session_id: str | None = None

    def _post(payload: dict[str, Any], *, expect_body: bool = True) -> dict[str, Any]:
        nonlocal session_id
        hdrs = dict(base_headers)
        if session_id:
            hdrs["Mcp-Session-Id"] = session_id
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=hdrs,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
            if sid:
                session_id = sid
            body = resp.read().decode("utf-8", errors="replace")
            if not expect_body or not body.strip():
                return {}
            return _parse_http_jsonrpc_body(body, resp.headers.get("Content-Type", ""))

    try:
        init_resp = _post(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "mcpweave", "version": "0.1.0"},
                },
            }
        )
        if "error" in init_resp:
            raise RuntimeError(f"MCP initialize error: {init_resp['error']}")
        init_res = init_resp.get("result") or {}
        srv_info = init_res.get("serverInfo") or {}

        try:
            _post({"jsonrpc": "2.0", "method": "notifications/initialized"}, expect_body=False)
        except Exception:
            pass

        tools_resp = _post({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        if "error" in tools_resp:
            raise RuntimeError(f"MCP tools/list error: {tools_resp['error']}")

        tools, total_tokens = _parse_tools_list((tools_resp.get("result") or {}).get("tools"))
        return ProbeResult(
            status="ok",
            transport_used=spec.transport or "http",
            latency_ms=int((time.monotonic() - t0) * 1000),
            server_name=srv_info.get("name"),
            server_version=srv_info.get("version"),
            protocol_version=init_res.get("protocolVersion"),
            tools=tools,
            total_estimated_tokens=total_tokens,
        )
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return ProbeResult(
                status="auth_required",
                transport_used=spec.transport or "http",
                latency_ms=int((time.monotonic() - t0) * 1000),
                error=f"HTTP {exc.code}: Authentication / OAuth required",
            )
        return ProbeResult(
            status="error",
            transport_used=spec.transport or "http",
            latency_ms=int((time.monotonic() - t0) * 1000),
            error=f"HTTP {exc.code}: {exc.reason}",
        )
    except TimeoutError as exc:
        return ProbeResult(
            status="timeout",
            transport_used=spec.transport or "http",
            latency_ms=int((time.monotonic() - t0) * 1000),
            error=str(exc),
        )
    except Exception as exc:
        return ProbeResult(
            status="error",
            transport_used=spec.transport or "http",
            latency_ms=int((time.monotonic() - t0) * 1000),
            error=str(exc),
        )


def probe_mcp_server(
    spec: ServerSpec,
    *,
    resolver: SecretResolver | None = None,
    timeout: float = 10.0,
) -> ProbeResult:
    """Connect to an MCP server (stdio or Streamable HTTP) and run `initialize` -> `tools/list`."""
    res = resolver or SecretResolver()
    if spec.transport == "stdio":
        return _probe_stdio(spec, resolver=res, timeout=timeout)
    return _probe_http(spec, resolver=res, timeout=timeout)
