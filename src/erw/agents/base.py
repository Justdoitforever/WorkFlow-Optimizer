"""Agent interface. Stage agents (one module per stage, e.g. agents/stage2_business.py) implement it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from erw.domain.models import Proposal, StageId, StageInput


@dataclass
class AgentContext:
    run_id: str
    stage: StageId
    input: StageInput  # inherited approved outputs + overrides + user inputs
    current_payload: dict[str, Any] = field(default_factory=dict)
    review_note: str = ""  # send-back or stale note the agent should address
    parent_output_ids: list[str] = field(default_factory=list)  # approved upstream versions in use
    notes: list[str] = field(default_factory=list)  # remarks the agent leaves for the run history
    # the approved outputs earlier versions of this stage were written on, newest first (read on demand)
    previous: Callable[[], list[dict[str, Any]]] = field(default=list)


class StageAgent(Protocol):
    agent_id: str
    stage: StageId

    def propose(self, ctx: AgentContext) -> list[Proposal]: ...


AGENTS: dict[StageId, StageAgent] = {}
# agents that run after the stage's main agent and add their proposals to the same run (e.g. the
# uploaded-documents agents in erw.agents.doc_agents)
EXTRA_AGENTS: dict[StageId, list[StageAgent]] = {}


def register(agent: StageAgent) -> StageAgent:
    AGENTS[agent.stage] = agent
    return agent


def register_extra(agent: StageAgent) -> StageAgent:
    extras = EXTRA_AGENTS.setdefault(agent.stage, [])
    extras[:] = [a for a in extras if a.agent_id != agent.agent_id] + [agent]
    return agent
