"""Transcript parsing and sentiment aggregation, with a keyword stand-in for FinBERT.

The real model is exercised only when ERW_FINBERT_TEST=1 (it needs torch and a 440 MB download).
"""

from __future__ import annotations

import os

import pytest

from erw.nlp import finbert
from erw.nlp.transcript import PREPARED, QA, parse_turns, sentences

# A made-up call for a made-up company (no real transcript text in the repo).
CALL = """
Northwind Foods Q3 Fiscal 2026 Earnings Call

Operator
Good day and welcome. This call is being recorded. I will now turn the call over to Ann Lee.

Ann Lee -- Head of Investor Relations
Thank you. Today's remarks include forward-looking statements. With me are Sam Ortiz and Priya Rao.

Sam Ortiz -- Chief Executive Officer
Revenue grew 12% to a record $4.1 billion this quarter. Comparable sales were strong in every region.
Membership renewal rates improved again and reached an all-time high.

Priya Rao -- Chief Financial Officer
Gross margin declined 80 basis points because of higher freight costs.
We expect freight headwinds to persist into next quarter.
We are raising full-year guidance for earnings per share.

Question-and-Answer Session

Operator
Our first question comes from Dana Kim with Example Securities. Your line is open.

Dana Kim -- Analyst
Can you talk about the weak results in the frozen category this quarter?

Sam Ortiz -- Chief Executive Officer
Frozen sales fell sharply and we lost share to discount competitors. We are cutting prices to recover volume.
"""

POS = ("record", "strong", "improved", "high", "grew", "raising")
NEG = ("declined", "headwind", "weak", "fell", "lost", "cutting")


class KeywordBackend:
    model_id = "keyword-test"

    def score(self, texts):
        out = []
        for t in texts:
            low = t.lower()
            p, n = sum(w in low for w in POS), sum(w in low for w in NEG)
            if p > n:
                out.append({"positive": 0.8, "negative": 0.1, "neutral": 0.1})
            elif n > p:
                out.append({"positive": 0.1, "negative": 0.8, "neutral": 0.1})
            else:
                out.append({"positive": 0.1, "negative": 0.1, "neutral": 0.8})
        return out


def test_turns_have_speakers_roles_and_sections():
    turns = parse_turns(CALL)
    speakers = [t.speaker for t in turns]
    assert "Sam Ortiz" in speakers and "Priya Rao" in speakers and "Dana Kim" in speakers
    sam = [t for t in turns if t.speaker == "Sam Ortiz"]
    assert sam[0].role == "Chief Executive Officer"
    assert sam[0].section == PREPARED and sam[-1].section == QA


def test_operator_and_boilerplate_are_dropped():
    texts = [s.text for s in sentences(CALL)]
    assert not any("recorded" in t or "line is open" in t or "forward-looking" in t for t in texts)
    assert all(s.speaker not in ("Operator", "Unknown") for s in sentences(CALL))  # title line dropped


def test_analyze_aggregates_tone():
    res = finbert.analyze(CALL, KeywordBackend(), source="Northwind Q3 FY26")
    assert res.sentences == len(res.scored) > 6
    assert -1 <= res.tone <= 1
    assert abs(res.positive_share + res.negative_share + res.neutral_share - 1) < 1e-9
    sections = {g.name: g for g in res.by_section}
    assert sections["Q&A"].tone < sections["Prepared remarks"].tone  # the Q&A here is the gloomy part
    assert res.most_negative and all(s.label == "negative" for s in res.most_negative)
    assert res.most_positive and all(s.label == "positive" for s in res.most_positive)
    assert res.outlook is not None and res.outlook.sentences >= 2
    summary = res.summary()
    assert summary["claim_type"] == "ai_generated" and summary["source"] == "Northwind Q3 FY26"
    assert "scored" not in summary


def test_empty_text_raises():
    with pytest.raises(ValueError):
        finbert.analyze("Operator\nThank you.", KeywordBackend())


@pytest.mark.slow
@pytest.mark.skipif(
    os.environ.get("ERW_FINBERT_TEST") != "1", reason="set ERW_FINBERT_TEST=1 to run the model"
)
def test_real_finbert_ranks_clear_cases():  # pragma: no cover - optional, slow
    res = finbert.analyze(CALL, finbert.FinBertBackend())
    worst = res.most_negative[0].text.lower()
    assert any(w in worst for w in NEG)
    assert res.by_section[0].tone > res.by_section[-1].tone
    assert res.most_negative[0].drivers and res.most_negative[0].drivers[0]["impact"] < 0


def test_explain_finds_driving_words_by_occlusion():
    # one cue word: the simple occlusion fallback (used by backends without attribute()) finds it
    drivers = finbert.explain(["Gross margin declined because of freight costs."], KeywordBackend())[0]
    words = [d["word"] for d in drivers]
    assert words == ["declined"]
    assert all(d["impact"] < 0 for d in drivers)
    assert "of" not in words  # function words are never reasons


def test_summary_quotes_carry_why():
    q = finbert.analyze(CALL, KeywordBackend()).summary()["most_negative"][0]
    assert {"speaker", "role", "section", "text", "tone", "drivers", "why"} <= q.keys()
    assert q["drivers"] and q["why"].startswith("Read as negative mainly because of")


def test_top_drivers_keeps_direction_and_drops_fillers():
    attrs = [("Revenue", 0.05), ("grew", 0.6), ("to", 0.3), ("a", 0.1), ("record", 0.4), ("despite", -0.2)]
    words = [d["word"] for d in finbert._top_drivers(attrs)]
    assert words == ["grew", "record"]
