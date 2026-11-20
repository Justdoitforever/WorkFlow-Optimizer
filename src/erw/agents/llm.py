"""LLM provider hook (blueprint 3, agent chat and AI-assisted agents). DISABLED by default.

Nothing in the app calls a paid AI service. This module defines the interface an AI-backed agent or the
agent panel's "Ask the agent" box would use, and a disabled default. To enable one later:

1. Pick a provider and a monthly budget (the user decides; no key is set up automatically).
2. Set in ``.env``: ``ERW_LLM_PROVIDER`` (e.g. ``anthropic``), ``ERW_LLM_MODEL``, ``ERW_LLM_API_KEY``
   and ``ERW_LLM_MONTHLY_BUDGET_USD``.
3. Implement a class with ``available``, ``name`` and ``complete`` below and return it from ``provider()``.

Rules any provider must keep: answers cite only documents in the run (Add inputs, filings already used),
quotes are checked against their source, arithmetic stays in Python, and output enters only as AI-draft
proposals the analyst decides on.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Protocol


@dataclass
class LLMReply:
    text: str
    cited: list[str]  # evidence refs the reply relies on


class LLMProvider(Protocol):
    name: str

    @property
    def available(self) -> bool: ...

    def complete(self, prompt: str, context: list[str]) -> LLMReply: ...


class DisabledProvider:
    """Default: no AI service configured. ``complete`` refuses so nothing is ever sent anywhere."""

    name = "disabled"

    @property
    def available(self) -> bool:
        return False

    def complete(self, prompt: str, context: list[str]) -> LLMReply:
        raise RuntimeError("No AI provider is configured (ERW_LLM_PROVIDER is not set).")

    @staticmethod
    def reason() -> str:
        return (
            "Ask the agent needs an AI provider and a monthly budget, which are not set up. "
            "Set ERW_LLM_PROVIDER, ERW_LLM_MODEL, ERW_LLM_API_KEY and ERW_LLM_MONTHLY_BUDGET_USD in .env "
            "once you have chosen them (see src/erw/agents/llm.py)."
        )


def provider() -> LLMProvider | DisabledProvider:
    """The configured provider. Only the disabled default exists today, whatever the settings say."""
    _ = os.environ.get("ERW_LLM_PROVIDER", "")  # read for future use; no provider is implemented yet
    return DisabledProvider()
