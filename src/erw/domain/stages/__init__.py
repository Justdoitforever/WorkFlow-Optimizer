"""Ordered stage registry. Stage work edits only its own stageN_*.py module."""

from __future__ import annotations

from erw.domain.models import StageId
from erw.domain.stages.base import StageSpec
from erw.domain.stages.stage1_brief import BriefStage
from erw.domain.stages.stage2_business import BusinessStage
from erw.domain.stages.stage3_history import HistoryStage
from erw.domain.stages.stage4_forecast import ForecastStage
from erw.domain.stages.stage5_valuation import ValuationStage
from erw.domain.stages.stage6_view import ViewStage

STAGES: dict[StageId, StageSpec] = {
    s.id: s
    for s in (BriefStage(), BusinessStage(), HistoryStage(), ForecastStage(), ValuationStage(), ViewStage())
}

__all__ = ["STAGES", "StageSpec"]
