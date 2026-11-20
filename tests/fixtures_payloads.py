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
        "key_questions": [
            {"question": "Is the membership model durable?", "stage": 2, "why": "Drives the forecast"},
            {"question": "What does the price imply?", "stage": 5, "why": "Market expectations"},
        ],
    },
    StageId.BUSINESS: {
        "peers": [{"ticker": "WMT"}, {"ticker": "BJ"}, {"ticker": "TGT"}],
        "kpis": [{"name": "Renewal rate", "definition": "US/Canada renewal", "source": "10-K"}],
    },
    StageId.HISTORY: {},
    StageId.FORECAST: {},
    StageId.VALUATION: {"methods": [{"method": "dcf", "value_per_share": 900, "weight": 1.0}]},
    StageId.VIEW: {
        # meets the buy-side memo template (the VALID brief is buy-side)
        "rating_or_conviction": "Own — medium conviction",
        "position_size": "2% of the portfolio",
        "variant_view": "Renewal stays above 90% longer than the price implies",
        "thesis_breaks": ["US renewal below 89% for two quarters"],
        "premortem": "Wrong if membership fee hikes start to dent renewal",
        "kpis_to_monitor": ["US/Canada renewal rate"],
        "claims": [{"text": "Renewal is 90%", "claim_type": "reported_fact", "evidence_ids": ["ev_1"]}],
        "key_question_answers": [
            {
                "question": "Is the membership model durable?",
                "answer": "Yes: renewal has held near 90% for a decade.",
                "claim_type": "reported_fact",
                "evidence_ids": ["ev_1"],
            },
            {
                "question": "What does the price imply?",
                "answer": "Roughly the base case.",
                "claim_type": "analyst_judgment",
            },
        ],
    },
}
