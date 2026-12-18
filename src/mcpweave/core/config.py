"""Configuration discovery, loading, saving, and defaults for mcpweave."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

from mcpweave.core.models import Scope, WeaveConfig

GLOBAL_DIR_ENV = "MCPWEAVE_HOME"
GLOBAL_CONFIG_FILENAME = "servers.yaml"
PROJECT_CONFIG_FILENAME = ".mcpweave.yaml"


def default_global_dir() -> Path:
    """Return global mcpweave config directory (`~/.config/mcpweave` or `$MCPWEAVE_HOME`)."""
    override = os.environ.get(GLOBAL_DIR_ENV)
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg).expanduser() / "mcpweave"
    return Path.home() / ".config" / "mcpweave"


def resolve_config_path(
    scope: Scope,
    config_path: Path | None = None,
    project_dir: Path | None = None,
) -> Path:
    """Resolve the canonical config YAML path for the requested scope."""
    if config_path is not None:
        return config_path.expanduser().resolve()
    if scope == "project":
        root = (project_dir or Path.cwd()).expanduser().resolve()
        return root / PROJECT_CONFIG_FILENAME
    return default_global_dir() / GLOBAL_CONFIG_FILENAME


def resolve_state_dir(
    scope: Scope,
    config_path: Path | None = None,
    project_dir: Path | None = None,
) -> Path:
    """Return directory storing state.json and rolling backups for the scope."""
    if scope == "project":
        root = (project_dir or (config_path.parent if config_path else Path.cwd())).expanduser().resolve()
        return root / ".mcpweave"
    if config_path is not None:
        return config_path.expanduser().resolve().parent
    return default_global_dir()


def resolve_env_file(config: WeaveConfig, config_path: Path) -> Path | None:
    """Resolve the optional `.env` file path referenced by config settings."""
    if config.settings.env_file:
        p = Path(config.settings.env_file).expanduser()
        if not p.is_absolute():
            p = config_path.parent / p
        return p
    sibling = config_path.parent / ".env"
    return sibling if sibling.exists() else None


def load_config(path: Path) -> WeaveConfig:
    """Load and validate a canonical `WeaveConfig` YAML file."""
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError(f"Expected YAML mapping at root of {path}")
    return WeaveConfig.model_validate(raw)


def _strip_empty_defaults(data: dict[str, Any]) -> dict[str, Any]:
    """Prune noisy empty defaults so generated YAML stays clean and human-friendly."""
    out = dict(data)
    if "servers" in out and isinstance(out["servers"], dict):
        cleaned_servers: dict[str, Any] = {}
        for name, spec in out["servers"].items():
            s = dict(spec)
            if s.get("enabled") is True:
                s.pop("enabled", None)
            for key in ("description", "cwd", "url", "command", "timeout_ms"):
                if s.get(key) is None:
                    s.pop(key, None)
            for key in ("args", "env", "headers", "profiles", "only", "exclude", "overrides"):
                if not s.get(key):
                    s.pop(key, None)
            cleaned_servers[name] = s
        out["servers"] = cleaned_servers

    if "targets" in out and isinstance(out["targets"], dict):
        cleaned_targets: dict[str, Any] = {}
        for tid, tcfg in out["targets"].items():
            t = dict(tcfg)
            if t.get("path") is None:
                t.pop("path", None)
            if t.get("resolve_secrets") is None:
                t.pop("resolve_secrets", None)
            if t.get("bridge_unsupported_transports") is True:
                t.pop("bridge_unsupported_transports", None)
            if not t.get("options"):
                t.pop("options", None)
            cleaned_targets[tid] = t
        out["targets"] = cleaned_targets

    if "settings" in out and isinstance(out["settings"], dict):
        st = dict(out["settings"])
        if st.get("default_profile") is None:
            st.pop("default_profile", None)
        if st.get("env_file") is None:
            st.pop("env_file", None)
        if st.get("resolve_secrets") is False:
            st.pop("resolve_secrets", None)
        if st.get("backup_keep") == 20:
            st.pop("backup_keep", None)
        if st:
            out["settings"] = st
        else:
            out.pop("settings", None)

    return out


def dump_config_yaml(config: WeaveConfig) -> str:
    """Serialize `WeaveConfig` into clean, readable YAML."""
    raw = config.model_dump(mode="python")
    cleaned = _strip_empty_defaults(raw)
    header = "# mcpweave canonical MCP server registry\n# Docs: https://github.com/MikeRobGIT/mcpweave\n\n"
    body = yaml.safe_dump(cleaned, sort_keys=False, allow_unicode=True, default_flow_style=False)
    return header + body


def save_config(config: WeaveConfig, path: Path) -> None:
    """Write `WeaveConfig` atomically to `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    content = dump_config_yaml(config)
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write(content)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp_path, path)
