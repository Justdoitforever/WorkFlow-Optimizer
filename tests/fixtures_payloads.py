"""Minimal payloads that pass each stage's approval rule."""

from erw.domain.models import StageId

VALID = {
    StageId.BRIEF: {
        "question": "Is COST worth buying at today's price?",
        "company": {"name": "Costco", "ticker": "COST", "cik": "0000909832"},
        "as_of_date": "2026-11-19",
        "horizon": "12 months",
        "framing": "buy_side",
        "run_type": "new_idea",
        "deliverables": ["memo", "model"],
        "decision_criteria": ["Buy if IRR > 10%", "Sell if membership renewal < 89%"],
        "deadline": "2026-12-01",
    },
    StageId.BUSINESS: {
        "peers": [{"ticker": "WMT"}, {"ticker": "BJ"}, {"ticker": "TGT"}],
        "kpis": [{"name": "Renewal rate", "definition": "US/Canada renewal", "source": "10-K"}],
    },
    StageId.HISTORY: {},
    StageId.FORECAST: {},
    StageId.VALUATION: {"methods": [{"method": "dcf", "value_per_share": 900, "weight": 1.0}]},
    StageId.VIEW: {
        "claims": [{"text": "Renewal is 90%", "claim_type": "reported_fact", "evidence_ids": ["ev_1"]}]
    },
}
