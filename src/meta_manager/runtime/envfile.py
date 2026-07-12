"""Minimal dotenv-style envFile loader for stdio upstreams."""

from __future__ import annotations

from pathlib import Path


def load_env_file(path: str | Path) -> dict[str, str]:
    """Parse KEY=VALUE lines; ignores comments and blank lines.

    Does not expand shell variables. Quotes around values are stripped.
    """
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"envFile not found: {p}")
    out: dict[str, str] = {}
    for line in p.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("export "):
            s = s[7:].strip()
        if "=" not in s:
            continue
        key, _, val = s.partition("=")
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            out[key] = val
    return out


def merge_stdio_env(
    env: dict[str, str] | None,
    env_file: str | None,
    *,
    base_dir: str | Path | None = None,
) -> dict[str, str] | None:
    """Merge envFile then explicit env (explicit wins). Returns None if empty."""
    merged: dict[str, str] = {}
    if env_file:
        path = Path(env_file)
        if not path.is_absolute() and base_dir is not None:
            path = Path(base_dir) / path
        merged.update(load_env_file(path))
    if env:
        merged.update(env)
    return merged or None
