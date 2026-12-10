"""Runtime settings shared by the model loop and the toolbox.

Kept in its own module so `tools.py` and `agent.py` can both read the same
object without importing each other.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass


@dataclass
class Config:
    """Settings from the evaluator's environment, all overridable with PLE_*."""

    model: str
    effort: str | None
    max_output_tokens: int
    context_tokens: int
    result_chars: int
    vision: bool
    verify_rounds: int
    # Tool names to keep; empty means every tool. PLE_TOOLS makes tool
    # ablations a runtime switch, so one code state serves every run.
    tools: frozenset[str] = frozenset()

    @classmethod
    def from_env(cls) -> "Config":
        model = os.environ.get("MODEL_NAME") or "unknown"
        lowered = model.lower()
        effort = os.environ.get("PLE_EFFORT")
        if effort is None:
            if any(key in lowered for key in ("claude", "glm")):
                effort = "max"
            elif any(key in lowered for key in ("llama", "gemma", "maverick")):
                effort = None
            else:
                effort = "high"
        if effort.lower() in ("", "none", "off", "default"):
            effort = None
        small = any(key in lowered for key in ("gemma", "llama"))
        return cls(
            model=model,
            effort=effort,
            max_output_tokens=int(
                os.environ.get("PLE_MAX_OUTPUT_TOKENS", "8192" if small else "32000")
            ),
            context_tokens=int(os.environ.get("PLE_CONTEXT_TOKENS", "150000")),
            result_chars=int(os.environ.get("PLE_RESULT_CHARS", "20000")),
            vision=any(key in lowered for key in ("claude", "gemini", "gpt"))
            and os.environ.get("PLE_VISION") != "0",
            verify_rounds=int(os.environ.get("PLE_VERIFY_ROUNDS", "2")),
            tools=frozenset(
                part
                for part in re.split(r"[\s,]+", os.environ.get("PLE_TOOLS", ""))
                if part
            ),
        )
