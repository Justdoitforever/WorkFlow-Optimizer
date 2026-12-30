"""Agents (blueprint 3). Each stage agent turns a StageInput into Proposals with evidence.

Agents never write payloads or approve anything; they only return proposals, which the
review gate (erw.services.approvals) applies after the analyst decides.

Importing this package registers the stage agents below in ``erw.agents.base.AGENTS``.
"""

from erw.agents import (  # noqa: F401  (register agents)
    doc_agents,
    doc_agents_flow,
    industry_fit_agent,
    release_agents,
    stage1_brief,
    stage2_business,
    stage2_data,
    stage2_esg,
    stage3_history,
    stage4_anchors,
    stage4_drivers,
    stage4_forecast,
    stage4_non_gaap,
    stage5_signals,
    stage5_valuation,
    stage6_view,
)
