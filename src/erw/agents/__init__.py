"""Agents (blueprint 3). Each stage agent turns a StageInput into Proposals with evidence.

Agents never write payloads or approve anything; they only return proposals, which the
review gate (erw.services.approvals) applies after the analyst decides.
"""
