"""Read ERCOT credentials from the environment. Never logs or returns values."""

from __future__ import annotations

import os
from collections.abc import MutableMapping
from pathlib import Path

from sense.config import REPO_ROOT

# The names gridstatus.ErcotAPI reads.
ERCOT_ENV_VARS = (
    "ERCOT_API_USERNAME",
    "ERCOT_API_PASSWORD",
    "ERCOT_PUBLIC_API_SUBSCRIPTION_KEY",
)
# Older names, used by the team's first .env.example. gridstatus does not read them,
# so an old .env that still has them gets a hint to rename them (INC-001).
_OLD_NAMES = ("ERCOT_USERNAME", "ERCOT_PASSWORD", "ERCOT_SUBSCRIPTION_KEY")


class MissingCredentialsError(RuntimeError):
    """Raised when ERCOT credentials are not in the environment."""


def load_env_file(
    path: Path | None = None,
    env: MutableMapping[str, str] | None = None,
) -> list[str]:
    """Copy KEY=VALUE lines from a .env file into ``env`` without overriding.

    The file is ``path``, else $SENSE_ENV_FILE, else .env at the repo root.
    Returns the key *names* that were loaded, never the values.
    """
    env = os.environ if env is None else env
    path = path or Path(os.environ.get("SENSE_ENV_FILE", REPO_ROOT / ".env"))
    if not path.is_file():
        return []
    loaded = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():  # -sig: Notepad may add a BOM
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        key, value = key.strip(), value.strip().strip("'\"")
        if key and key not in env:
            env[key] = value
            loaded.append(key)
    return loaded


def check_ercot_credentials(env: MutableMapping[str, str] | None = None) -> None:
    """Raise MissingCredentialsError naming any missing variable (names only)."""
    env = os.environ if env is None else env
    missing = [name for name in ERCOT_ENV_VARS if not env.get(name, "").strip()]
    if not missing:
        return
    message = f"Missing ERCOT credentials: {', '.join(missing)}. Add them to .env."
    old = [name for name in _OLD_NAMES if env.get(name, "").strip()]
    if old:
        message += (
            f" Found {', '.join(old)}, older names that gridstatus does not read; "
            f"rename them to {', '.join(ERCOT_ENV_VARS)}."
        )
    raise MissingCredentialsError(message)
