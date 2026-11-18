"""Load the Analyst and Skeptic prompts and their version tags."""

import re
from dataclasses import dataclass
from pathlib import Path

_VERSION = re.compile(r"^Version:\s*([A-Za-z0-9_\-]+)", re.MULTILINE)


@dataclass(frozen=True)
class Prompt:
    text: str
    version: str


def load_prompt(path: Path) -> Prompt:
    """Read a prompt file. Every run logs its version, so it must have one."""
    text = Path(path).read_text(encoding="utf-8")
    match = _VERSION.search(text)
    if not match:
        raise ValueError(f"{path} has no 'Version: <name>' line; every prompt run must log its version")
    return Prompt(text=text, version=match.group(1))
