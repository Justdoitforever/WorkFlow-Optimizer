"""The Broker targets page: the summary renders for every outcome, and an upload whose company cannot be
confirmed is not stored."""

from __future__ import annotations

from typing import Any

import pytest

from app.pages import broker_targets as page
from app.registry import TABS
from erw.services import research_docs as rd
from erw.services import target_decoder as td
from tests.unit.target_decoder import synth
from tests.unit.target_decoder.test_decode import DCF_BLEND, EV_EBITDA, LOST, NO_METHOD, PE, SOTP, decode


def text(node: Any) -> str:
    """Every string in a Dash component tree."""
    if node is None:
        return ""
    if isinstance(node, (str, int, float)):
        return str(node)
    if isinstance(node, (list, tuple)):
        return " ".join(text(n) for n in node)
    return text(getattr(node, "children", None))


def test_the_tab_is_registered() -> None:
    assert page.TAB_ID in [t.id for t in TABS]


@pytest.mark.parametrize(
    "sample,target",
    [
        (PE, 55.0),
        (EV_EBITDA, 50.0),
        (DCF_BLEND, 50.0),
        (SOTP, 50.0),
        (LOST, 50.0),
        (NO_METHOD, 50.0),
        (NO_METHOD, None),
    ],
)
def test_the_summary_renders_for_every_outcome(sample: str, target: float | None) -> None:
    d = decode(sample, target)
    out = text(page.summary(d))
    for part in (
        "1. What the report states",
        "2. The analyst's arithmetic",
        "3. What the target needs",
        "4. Flags",
    ):
        assert part in out
    assert d["headline"] in out
    assert "5. What could not be read" in out


def test_a_decoded_report_shows_the_rebuilt_value_and_both_readings() -> None:
    out = text(page.summary(decode(EV_EBITDA, 50.0)))
    assert "$49.40" in out and "reproduced" in out
    assert "Today's share price" in out and "The broker's target" in out
    assert "The company's filed history" in out
    assert "Cost of capital one point either side" in out


def test_what_was_not_read_is_listed_with_a_box_to_type_it() -> None:
    d = decode(LOST, 50.0)
    view = page.summary(d)
    out = text(view)
    assert "EV/EBITDA multiple could not be read" in out
    assert "not the analyst's" in out
    ids: list[Any] = []

    def walk(n: Any) -> None:
        if isinstance(n, (list, tuple)):
            for x in n:
                walk(x)
        elif hasattr(n, "children"):
            if isinstance(getattr(n, "id", None), dict):
                ids.append(n.id)
            walk(n.children)
        elif isinstance(getattr(n, "id", None), dict):
            ids.append(n.id)

    walk(view)
    keys = [i["key"] for i in ids if i.get("type") == "tgt-ov"]
    assert "multiple.EV/EBITDA" in keys and "cost_of_capital" in keys
    assert not [k for k in keys if k.startswith("dcf.")]  # not a DCF report


def test_a_financial_company_shows_the_reason_instead_of_the_expectations() -> None:
    co = synth.company(enterprise_ok=False, enterprise_reason="This is a financial company (bank).")
    out = text(page.summary(decode(PE, 55.0, co=co)))
    assert "This is a financial company (bank)." in out
    assert "Forecast period implied" not in out
    assert "$55.00" in out  # the analyst's arithmetic is still shown


def test_the_side_by_side_table_has_a_row_per_report() -> None:
    ds = [decode(PE, 55.0), decode(LOST, 50.0)]
    out = text(page.side_table(td.side_by_side(ds), "doc_test"))
    assert out.count("Example Securities") == 2
    assert "needs 11.1x" in out and "20x P/E FY2027" in out


def test_the_open_button_carries_the_report() -> None:
    b = page.open_button("run_1", "doc_a")
    assert b.id == {"type": "tgt-open", "run": "run_1", "doc": "doc_a"}


def test_an_upload_is_not_stored_when_sec_cannot_confirm_the_ticker(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(rd, "root", lambda: tmp_path)

    def dead() -> Any:
        raise OSError("403 Forbidden")

    monkeypatch.setattr("erw.ingest.sec.default_client", dead)
    msg = page.add_report("nwt", "note.pdf", b"%PDF-1.4 not a real file")
    assert "not stored" in msg and "SEC EDGAR could not be read" in msg and "403" in msg
    assert not list(tmp_path.rglob("doc_*.json"))


def test_an_upload_for_a_ticker_sec_does_not_list_is_not_stored(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(rd, "root", lambda: tmp_path)

    class Client:
        def resolve(self, _q: str) -> None:
            return None

    monkeypatch.setattr("erw.ingest.sec.default_client", lambda: Client())
    msg = page.add_report("ZZZZ", "note.pdf", b"%PDF-1.4")
    assert "not stored" in msg and "no company under the ticker ZZZZ" in msg
    assert not list(tmp_path.rglob("doc_*.json"))
