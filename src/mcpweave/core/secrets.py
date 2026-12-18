"""Environment variable interpolation, .env loading, and secret redaction."""

from __future__ import annotations

import os
import re
from pathlib import Path

ENV_REF_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
EXACT_ENV_REF_PATTERN = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
BEARER_ENV_REF_PATTERN = re.compile(r"^Bearer\s+\$\{([A-Za-z_][A-Za-z0-9_]*)\}$", re.IGNORECASE)


def extract_env_vars(value: str) -> list[str]:
    """Return all environment variable names referenced as `${VAR}` or `${VAR:-default}`."""
    return [match.group(1) for match in ENV_REF_PATTERN.finditer(value)]


def extract_exact_env_var(value: str) -> str | None:
    """If `value` is strictly `${VAR}` (no default, no extra text), return `VAR`."""
    match = EXACT_ENV_REF_PATTERN.match(value.strip())
    return match.group(1) if match else None


def extract_bearer_env_var(value: str) -> str | None:
    """If `value` is strictly `Bearer ${VAR}`, return `VAR`."""
    match = BEARER_ENV_REF_PATTERN.match(value.strip())
    return match.group(1) if match else None


def has_env_refs(value: str) -> bool:
    """Return True if string contains any `${VAR}` placeholder."""
    return bool(ENV_REF_PATTERN.search(value))


def load_dotenv(path: Path | None) -> dict[str, str]:
    """Parse a simple `.env` file without mutating `os.environ`."""
    if path is None or not path.exists() or not path.is_file():
        return {}

    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key:
            continue
        if (len(val) >= 2) and ((val[0] == val[-1] == '"') or (val[0] == val[-1] == "'")):
            val = val[1:-1]
        values[key] = val
    return values


class SecretResolver:
    """Resolves `${VAR}` / `${VAR:-default}` expressions and tracks secret values for redaction."""

    def __init__(
        self,
        env_file: Path | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self.env_file = env_file
        self._dotenv_values = load_dotenv(env_file)
        self._extra_env = dict(extra_env or {})
        self.resolved_secrets: set[str] = set()
        self.missing_vars: set[str] = set()

    def lookup(self, var_name: str) -> str | None:
        """Look up var in priority order: extra_env > os.environ > .env file."""
        if var_name in self._extra_env:
            return self._extra_env[var_name]
        if var_name in os.environ:
            return os.environ[var_name]
        if var_name in self._dotenv_values:
            return self._dotenv_values[var_name]
        return None

    def resolve_str(self, value: str, *, resolve: bool) -> str:
        """Resolve `${VAR}` placeholders when `resolve=True`; otherwise keep template intact."""
        if not resolve or not has_env_refs(value):
            return value

        def _replace(match: re.Match[str]) -> str:
            var_name = match.group(1)
            default_val = match.group(2)
            found = self.lookup(var_name)
            if found is not None:
                if len(found) >= 4:
                    self.resolved_secrets.add(found)
                return found
            if default_val is not None:
                return default_val
            self.missing_vars.add(var_name)
            return match.group(0)

        return ENV_REF_PATTERN.sub(_replace, value)

    def resolve_mapping(self, mapping: dict[str, str], *, resolve: bool) -> dict[str, str]:
        return {k: self.resolve_str(v, resolve=resolve) for k, v in mapping.items()}

    def redact(self, text: str) -> str:
        """Mask any resolved secret values in terminal diffs or logs."""
        redacted = text
        # Redact longest secrets first to avoid partial substring leakage
        for secret in sorted(self.resolved_secrets, key=len, reverse=True):
            if secret:
                redacted = redacted.replace(secret, "***REDACTED***")
        return redacted
