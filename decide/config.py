"""Settings for the Decide stage (steps 5-6: Analyst and Skeptic)."""

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

CENTRAL = ZoneInfo("America/Chicago")
PROMPT_DIR = Path(__file__).parent / "prompts"

# Loop limits from docs/code_checks.md and design_decisions.md.
MAX_REVIEW_ROUND = 2  # Skeptic rounds are 0, 1, 2: at most two pushbacks
MAX_ANALYST_ATTEMPTS = 2  # per round, when a draft fails the code checks
MAX_SKEPTIC_ATTEMPTS = 2  # per round, when a review fails the code checks


@dataclass(frozen=True)
class DecideSettings:
    model: str = "claude-opus-5-5"
    effort: str = "high"
    max_tokens: int = 16000
    max_tool_turns: int = 12
    analyst_prompt: Path = PROMPT_DIR / "analyst.md"
    skeptic_prompt: Path = PROMPT_DIR / "skeptic.md"

    @classmethod
    def from_env(cls) -> "DecideSettings":
        """Defaults, overridable with DECIDE_MODEL and DECIDE_EFFORT."""
        return cls(
            model=os.environ.get("DECIDE_MODEL", cls.model),
            effort=os.environ.get("DECIDE_EFFORT", cls.effort),
        )
