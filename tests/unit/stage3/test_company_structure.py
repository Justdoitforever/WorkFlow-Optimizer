"""Gap 4 of the ADBE dress rehearsal: each company's statements follow its own filing (face-statement
splits, lines only earlier reports showed, calculation subtotals checked per year) and carry the model
keys Stage 4 reads. No network: in-memory statements and the ACME fixture filing."""

from __future__ import annotations

import json

from erw.engine import gap_audit as gaps
from erw.engine import statements as S
from erw.engine.history import history_table
from erw.ingest import company_lines as CL
from erw.ingest.filing import Statement, StatementLine, calc_children, parse_structure, statement_members
from erw.ingest.model_tags import model_key
from erw.ingest.sec import SecClient, SecError
from erw.ingest.xbrl import ReportedFact, calendar
from erw.services.verify import check_fact

from .test_company_lines import CIK, COMPANYFACTS, FIX, SUBMISSIONS, fetch


# ------------------------------------------------------------------ filing structure
def test_statement_members_and_calc_children_from_the_linkbases():
    pre = (FIX / "acme-20251231_pre.xml").read_bytes()
    cal = (FIX / "acme-20251231_cal.xml").read_bytes()
    sts = {s.kind: s for s in parse_structure((FIX / "FilingSummary.xml").read_bytes(), pre, cal, None)}
    assert sts["income"].members == {"srt:ProductOrServiceAxis": ["acme:GadgetsMember"]}
    assert sts["balance"].calc_children == {
        "us-gaap:Assets": ["us-gaap:CashAndCashEquivalentsAtCarryingValue", "acme:WidgetInventory"]
    }
    # pure helpers on hand-made arcs: a domain is not a member; the statement's own role comes first
    arcs = {
        "r": [
            {"from": "srt:ProductOrServiceAxis", "to": "srt:ProductsAndServicesDomain", "order": 1},
            {"from": "srt:ProductsAndServicesDomain", "to": "x:BMember", "order": 2},
            {"from": "srt:ProductsAndServicesDomain", "to": "x:AMember", "order": 1},
        ]
    }
    assert statement_members("r", arcs) == {"srt:ProductOrServiceAxis": ["x:AMember", "x:BMember"]}
    cal_arcs = {
        "other": [{"from": "T", "to": "z"}],
        "r": [{"from": "T", "to": "a"}, {"from": "T", "to": "b"}],
    }
    assert calc_children("r", cal_arcs) == {"T": ["a", "b"]}


# ------------------------------------------------------------------ company lines
def _line(line_id, concept, style="item", depth=0, standard=False, statement="income", parent=""):
    return CL.CompanyLine(
        line_id, statement, line_id, depth, 0, style, "flow", concept, standard, False, parent=parent
    )


def _sl(concept, calc_parent="", weight=0.0, parent="", depth=0, abstract=False):
    return StatementLine(
        concept,
        concept.split(":")[-1],
        depth,
        0,
        parent=parent,
        abstract=abstract,
        calc_parent=calc_parent,
        weight=weight,
    )


def test_face_split_is_shown_only_when_its_members_add_up():
    rev = _line("revenue", "us-gaap:Revenues", standard=True)
    rows = {"us-gaap:Revenues": [{"start": "2025-01-01", "end": "2025-12-31", "val": 900.0, "filed": "f"}]}

    def dim(v):
        return [
            {"start": "2025-01-01", "end": "2025-12-31", "val": v, "filed": "f", "form": "10-K", "accn": "a"}
        ]

    members = {"srt:ProductOrServiceAxis": ["x:SubsMember", "x:ProdMember"]}
    out = CL.CompanyStatements(filing=None)  # type: ignore[arg-type]
    ok = {
        ("us-gaap:Revenues", "srt:ProductOrServiceAxis", "x:SubsMember"): dim(600.0),
        ("us-gaap:Revenues", "srt:ProductOrServiceAxis", "x:ProdMember"): dim(300.0),
    }
    lines = CL._with_members("income", members, [rev], ok, rows, {}, ["2025-12-31"], [], "1", out)
    assert [ln.line_id for ln in lines] == [
        "revenue",
        "co.income.m.us-gaap.revenues.x.subsmember",
        "co.income.m.us-gaap.revenues.x.prodmember",
    ]
    sub = lines[1]
    assert (sub.parent, sub.calc_parent, sub.weight, sub.label) == ("revenue", "revenue", 1.0, "Subs")
    assert sub.tags()["dims"] == {"srt:ProductOrServiceAxis": "x:SubsMember"}
    assert "model_key" not in sub.tags()  # a component of a total: never summed into a model key
    assert {f.value for ln, f in out.facts if ln is sub} == {600.0}
    # members that don't add up to the line (a column of VIEs, a partial "of which") are not a split
    partial = dict(ok)
    partial[("us-gaap:Revenues", "srt:ProductOrServiceAxis", "x:ProdMember")] = dim(100.0)
    out2 = CL.CompanyStatements(filing=None)  # type: ignore[arg-type]
    rev2 = _line("revenue", "us-gaap:Revenues", standard=True)
    lines2 = CL._with_members("income", members, [rev2], partial, rows, {}, ["2025-12-31"], [], "1", out2)
    assert [ln.line_id for ln in lines2] == ["revenue"] and not out2.facts


def test_fixture_filing_partial_split_left_out_and_calc_parents_set(tmp_path):
    client = SecClient("Test test@example.com", tmp_path, fetch=fetch, sleep=lambda s: None)
    cs = CL.company_statements(client, CIK, COMPANYFACTS, years=2, quarters=0)
    assert not any(ln.dims for ln in cs.lines["income"])  # Gadgets 300 of revenue 900: not a split
    bs = {ln.line_id: ln for ln in cs.lines["balance"]}
    assert (bs["cash"].calc_parent, bs["cash"].weight) == ("total_assets", 1.0)
    assert bs["co.balance.acme.widgetinventory"].calc_parent == "total_assets"
    assert "calc_parent" in bs["cash"].as_line()


def test_earlier_report_lines_are_merged_and_checked_their_own_way():
    """Latest: net income = pre-tax - tax. Two years ago: net income incl. NCI = pre-tax - tax, and net
    income = that - NCI. The NCI lines come back for those years, with that year's way of adding up."""
    latest = Statement(
        "r",
        "Income",
        "income",
        "R4.htm",
        [
            _sl("us-gaap:Pretax", "us-gaap:NetIncomeLoss", 1.0),
            _sl("us-gaap:Tax", "us-gaap:NetIncomeLoss", -1.0),
            _sl("us-gaap:NetIncomeLoss"),
        ],
        calc_children={"us-gaap:NetIncomeLoss": ["us-gaap:Pretax", "us-gaap:Tax"]},
    )
    older = Statement(
        "r",
        "Income",
        "income",
        "R4.htm",
        [
            _sl("us-gaap:Pretax", "us-gaap:ProfitLoss", 1.0),
            _sl("us-gaap:Tax", "us-gaap:ProfitLoss", -1.0),
            _sl("us-gaap:ProfitLoss", "us-gaap:NetIncomeLoss", 1.0),
            _sl("us-gaap:Nci", "us-gaap:NetIncomeLoss", -1.0),
            _sl("us-gaap:NetIncomeLoss"),
        ],
        calc_children={
            "us-gaap:ProfitLoss": ["us-gaap:Pretax", "us-gaap:Tax"],
            "us-gaap:NetIncomeLoss": ["us-gaap:ProfitLoss", "us-gaap:Nci"],
        },
    )
    filed, historic = CL._merged_lines(latest, [older])
    assert [ln.concept for ln in filed] == [
        "us-gaap:Pretax",
        "us-gaap:Tax",
        "us-gaap:ProfitLoss",
        "us-gaap:Nci",
        "us-gaap:NetIncomeLoss",
    ]
    assert historic == {"us-gaap:ProfitLoss", "us-gaap:Nci"}
    lines = [
        _line("pretax_income", "us-gaap:Pretax", standard=True),
        _line("income_tax", "us-gaap:Tax", standard=True),
        _line("co.income.pl", "us-gaap:ProfitLoss", "subtotal"),
        _line("co.income.nci", "us-gaap:Nci"),
        _line("net_income", "us-gaap:NetIncomeLoss", "subtotal", standard=True),
    ]
    CL._calc_and_tags("income", latest, lines, [("old-accn", older)])
    by = {ln.line_id: ln for ln in lines}
    assert (by["pretax_income"].calc_parent, by["income_tax"].weight) == ("net_income", -1.0)
    assert by["co.income.nci"].calc_alt == [{"set": "old-accn", "parent": "net_income", "weight": -1.0}]
    assert {"set": "old-accn", "parent": "co.income.pl", "weight": 1.0} in by["pretax_income"].calc_alt

    # the checks: FY2022 adds up only the old way, FY2025 only the new way; both pass
    payload_lines = [ln.as_line() for ln in lines]
    facts = []
    for key, v22, v25 in [
        ("pretax_income", 100.0, 200.0),
        ("income_tax", 20.0, 40.0),
        ("co.income.pl", 80.0, None),
        ("co.income.nci", 5.0, None),
        ("net_income", 75.0, 160.0),
    ]:
        for end, v in (("2022-12-31", v22), ("2025-12-31", v25)):
            if v is not None:
                facts.append(
                    {
                        "line_item": key,
                        "period": f"FY {end[:4]}-01-01..{end}",
                        "value": v,
                        "unit": "USD",
                        "scale": 1_000_000,
                        "status": "approved",
                        **({"line_label": key, "statement": "income"} if key.startswith("co.") else {}),
                    }
                )
    checks = S.subtotal_checks(S.build(facts, "annual", lines=payload_lines), payload_lines)
    ni = [c for c in checks if c.key == "net_income"]
    assert {c.column for c in ni} == {"FY2022", "FY2025"} and all(c.ok for c in ni)
    # a wrong figure fails, whichever way is tried
    facts = [
        {**f, "value": 70.0} if f["line_item"] == "net_income" and "2022" in f["period"] else f for f in facts
    ]
    bad = [
        c for c in S.subtotal_checks(S.build(facts, "annual", lines=payload_lines), payload_lines) if not c.ok
    ]
    assert [(c.key, c.column) for c in bad] == [("net_income", "FY2022")]


def test_retagged_line_keeps_one_line_and_its_older_figures():
    """The same line under an old tag (equal figures where both have one) is dropped; its older years
    move onto the line kept, and a standard line always stays (the forecast reads it)."""

    def rf(end, v):
        return ReportedFact("x", "x", f"FY {end}", "FY", end, v, "USD", "x:X", "10-K", "a", "f", "u")

    cur = _line("co.income.new", "x:New")
    old = _line("co.income.old", "x:Old")
    old.historic = True
    out = CL.CompanyStatements(filing=None)  # type: ignore[arg-type]
    out.facts = [
        (cur, rf("2025-12-31", 5.0)),
        (cur, rf("2024-12-31", 4.0)),
        (old, rf("2024-12-31", 4.0)),
        (old, rf("2023-12-31", 3.0)),
    ]
    kept, aliases = CL._drop_retagged([cur, old], out, {})
    assert [ln.line_id for ln in kept] == ["co.income.new"] and aliases["x:Old"] is cur
    assert sorted(f.end for ln, f in out.facts if ln is cur) == ["2023-12-31", "2024-12-31", "2025-12-31"]

    # a standard line under the old tag wins over the company tag: the company's label and place kept
    co = _line("co.income.pretaxodd", "x:Odd", depth=1, parent="h")
    co.label = "INCOME BEFORE TAXES"
    std = _line("pretax_income", "us-gaap:Pretax", standard=True)
    std.historic = True
    out = CL.CompanyStatements(filing=None)  # type: ignore[arg-type]
    out.facts = [(co, rf("2025-12-31", 9.0)), (co, rf("2024-12-31", 8.0))]
    kept, aliases = CL._drop_retagged([co, std], out, {"pretax_income": {("FY", "2024-12-31"): 8.0}})
    assert [ln.line_id for ln in kept] == ["pretax_income"]
    assert (kept[0].label, kept[0].depth, kept[0].parent, kept[0].merged) == (
        "INCOME BEFORE TAXES",
        1,
        "h",
        True,
    )
    assert [(ln.line_id, f.end) for ln, f in out.facts] == [("pretax_income", "2025-12-31")]
    # all-zero figures say nothing: not a duplicate
    z1, z2 = _line("co.income.a", "x:A"), _line("co.income.b", "x:B")
    z2.historic = True
    out = CL.CompanyStatements(filing=None)  # type: ignore[arg-type]
    out.facts = [(z1, rf("2024-12-31", 0.0)), (z2, rf("2024-12-31", 0.0))]
    kept, _ = CL._drop_retagged([z1, z2], out, {})
    assert len(kept) == 2


def test_unreadable_earlier_report_is_said_and_nothing_is_added(tmp_path):
    """An earlier 10-K that can't be read: a note naming it, and only the latest report's lines."""
    old_accn = "0000000001-25-000009"
    sub = json.loads(json.dumps(SUBMISSIONS))
    recent = sub["filings"]["recent"]
    recent["accessionNumber"].append(old_accn)
    recent["form"].append("10-K")
    recent["filingDate"].append("2025-02-20")

    def fetch2(url, headers):
        if "submissions/" in url:
            return json.dumps(sub).encode()
        if old_accn.replace("-", "") in url:
            raise SecError(f"SEC returned HTTP 403 for {url}")
        return fetch(url, headers)

    client = SecClient("Test test@example.com", tmp_path, fetch=fetch2, sleep=lambda s: None)
    cs = CL.company_statements(client, CIK, COMPANYFACTS, years=3, quarters=0)
    base = CL.company_statements(
        SecClient("Test test@example.com", tmp_path / "b", fetch=fetch, sleep=lambda s: None),
        CIK,
        COMPANYFACTS,
        years=3,
        quarters=0,
    )
    assert any(old_accn in n and "not read" in n for n in cs.notes)
    assert [ln.line_id for ln in cs.lines["balance"]] == [ln.line_id for ln in base.lines["balance"]]
    assert not any(ln.historic for lines in cs.lines.values() for ln in lines)


# ------------------------------------------------------------------ model keys
def test_model_keys_by_concept_then_label_never_guessing_a_standard_concept():
    assert (
        model_key("income", "us-gaap:ResearchAndDevelopmentExpenseSoftwareExcludingAcquiredInProcessCost")
        == "rd"
    )
    assert model_key("income", "us-gaap:SellingAndMarketingExpense") == "sga"
    assert model_key("balance", "us-gaap:ContractWithCustomerLiabilityCurrent") == "deferred_revenue"
    assert model_key("balance", "us-gaap:Deposits") == "deposits"
    assert model_key("kpi", "us-gaap:RevenueRemainingPerformanceObligation") == "rpo"
    assert (
        model_key(
            "income", "abc:OperatingExpensesAmortizationOfPurchasedIntangibles", "Amortization of intangibles"
        )
        == "amortization_intangibles"
    )
    # a us-gaap concept outside the table is not read by its label
    assert model_key("income", "us-gaap:OtherNonrecurringExpense", "Research and development") == ""
    assert model_key("income", "us-gaap:MarketingAndAdvertisingExpense") == ""  # part of SG&A, not it


def test_calc_child_of_a_line_with_the_same_key_carries_no_key():
    total = _line("co.balance.dr", "us-gaap:ContractWithCustomerLiability", "subtotal", statement="balance")
    part = _line("co.balance.drc", "us-gaap:ContractWithCustomerLiabilityCurrent", statement="balance")
    st = Statement(
        "r",
        "BS",
        "balance",
        "R2.htm",
        [_sl(part.concept, total.concept, 1.0), _sl(total.concept)],
        calc_children={total.concept: [part.concept]},
    )
    CL._calc_and_tags("balance", st, [part, total])
    assert (total.model_key, part.model_key) == ("deferred_revenue", "")


def test_history_sums_tagged_lines_only_where_the_company_has_no_line_of_its_own():
    def fact(item, end, v, key=""):
        return {
            "line_item": item,
            "period": f"FY {end[:4]}-01-01..{end}",
            "value": v,
            "scale": 1_000_000,
            "unit": "USD",
            "status": "approved",
            "line_label": item,
            **({"model_key": key} if key else {}),
        }

    facts = [
        fact("revenue", "2024-12-31", 100.0),
        fact("revenue", "2025-12-31", 120.0),
        fact("co.income.sm", "2023-12-31", 9.0, "sga"),
        fact("co.income.sm", "2024-12-31", 10.0, "sga"),
        fact("co.income.ga", "2024-12-31", 5.0, "sga"),
        fact("co.income.sm", "2025-12-31", 11.0, "sga"),
        fact("co.income.ga", "2025-12-31", 6.0, "sga"),
        fact("co.income.ga", "2023-12-31", 4.0, "sga"),
        fact("co.income.rd", "2025-12-31", 30.0, "rd"),
        fact("rd", "2025-12-31", 31.0),
        fact("co.income.x", "2022-12-31", 1.0, "restructuring"),
        fact("co.income.x", "2024-12-31", 1.0, "restructuring"),
        fact("co.income.y", "2023-12-31", 2.0, "restructuring"),
    ]
    t = history_table(facts)
    assert t.flows["sga"] == {"2023-12-31": 13.0, "2024-12-31": 15.0, "2025-12-31": 17.0}
    assert "sum of company lines" in t.sources["sga@2024-12-31"]
    assert t.flows["rd"] == {"2025-12-31": 31.0}  # the company's own line wins
    # x has 2022 and 2024 but not 2023 (a gap, not a zero): 2023 is not summed
    assert t.flows["restructuring"] == {"2022-12-31": 1.0, "2024-12-31": 1.0}


# ------------------------------------------------------------------ checks and the audit
def test_subtotal_checks_absent_line_counts_as_zero_and_hidden_line_drops_the_check():
    lines = [
        {
            "line_id": "co.income.a",
            "calc_parent": "total_opex",
            "weight": 1.0,
            "order": 0,
            "statement": "income",
            "label": "A",
        },
        {
            "line_id": "co.income.b",
            "calc_parent": "total_opex",
            "weight": 1.0,
            "order": 1,
            "statement": "income",
            "label": "B",
        },
    ]

    def fact(item, fy, v):
        return {
            "line_item": item,
            "period": f"FY {fy}-01-01..{fy}-12-31",
            "value": v,
            "scale": 1_000_000,
            "unit": "USD",
            "status": "approved",
            **({"line_label": item, "statement": "income"} if item.startswith("co.") else {}),
        }

    facts = [
        fact("co.income.a", 2024, 3.0),
        fact("co.income.b", 2024, 2.0),
        fact("total_opex", 2024, 5.0),
        fact("co.income.a", 2025, 4.0),
        fact("total_opex", 2025, 4.0),
    ]  # B shown in 2024 only
    checks = S.subtotal_checks(S.build(facts, "annual", lines=lines), lines)
    assert [(c.column, c.ok) for c in checks] == [("FY2024", True), ("FY2025", True)]
    hidden = [*lines, {"line_id": "co.income.b", "hidden": True}]
    assert S.subtotal_checks(S.build(facts, "annual", lines=hidden), hidden) == []
    titles = gaps.subtotal_gaps(
        [*facts, fact("co.income.a", 2023, 1.0), fact("total_opex", 2023, 9.0)], lines
    )
    assert len(titles) == 1 and "FY2023" in titles[0][0] and "off by 8" in titles[0][1]


def test_footing_reads_interest_inside_other_income_from_the_calc_parent():
    def fact(item, v):
        return {"line_item": item, "period": "FY 2025-01-01..2025-12-31", "value": v, "status": "approved"}

    rows = [
        fact("operating_income", 100.0),
        fact("other_income", 10.0),
        fact("interest_expense", 5.0),
        fact("pretax_income", 110.0),
    ]
    assert gaps.footing(rows, []) and gaps.footing(rows, [])[0].check == "pretax"
    assert gaps.footing(rows, [{"line_id": "interest_expense", "calc_parent": "other_income"}]) == []


def test_quarters_shown_start_at_a_fiscal_year_so_its_q4_can_be_derived():
    def q(end, start):
        return {"start": start, "end": end, "val": 1.0, "form": "10-Q", "accn": "a", "filed": end, "fy": 0}

    def fy(end, start):
        return {"start": start, "end": end, "val": 4.0, "form": "10-K", "accn": "k", "filed": end}

    rows = [fy("2023-12-31", "2023-01-01"), fy("2024-12-31", "2024-01-01")]
    for y in (2024, 2025):
        rows += [q(f"{y}-03-31", f"{y}-01-01"), q(f"{y}-06-30", f"{y}-04-01"), q(f"{y}-09-30", f"{y}-07-01")]
    cf = {"cik": 1, "facts": {"us-gaap": {"Revenues": {"units": {"USD": rows}}}}}
    _fy, quarters = calendar(cf, years=2, quarters=4)
    # the latest 4 quarter ends start mid-2024: 2024's Q1 is added so Q4 2024 = FY - Q1 - Q2 - Q3
    assert quarters[0] == "2024-03-31" and len(quarters) == 6


def test_verify_skips_dimensional_lines_but_checks_filed_kpis():
    member = {
        "line_item": "co.income.m.us-gaap.revenues.x.subsmember",
        "period": "FY 2025-01-01..2025-12-31",
        "value": 600.0,
        "scale": 1_000_000,
        "unit": "USD",
        "source": "10-K a filed f; us-gaap:Revenues; u",
        "dims": {"srt:ProductOrServiceAxis": "x:S"},
    }
    assert check_fact(member, COMPANYFACTS).detail.startswith("segment figure")
    rpo = {
        "line_item": "co.segments.filed.RevenueRemainingPerformanceObligation",
        "statement": "segments",
        "period": "at 2025-12-31",
        "value": 5.0,
        "scale": 1_000_000,
        "unit": "USD",
        "source": (
            "10-K 0000000001-26-000001 filed 2026-02-20; us-gaap:RevenueRemainingPerformanceObligation; u"
        ),
    }
    assert not check_fact(rpo, COMPANYFACTS).detail.startswith("segment figure")


def test_footing_leaves_totals_the_filing_defines_to_the_subtotal_checks():
    def fact(item, v):
        return {"line_item": item, "period": "FY 2025-01-01..2025-12-31", "value": v, "status": "approved"}

    rows = [fact("pretax_income", 110.0), fact("income_tax", 20.0), fact("net_income", 80.0)]
    assert [g.check for g in gaps.footing(rows, [])] == ["net_income"]
    filed = [{"line_id": "income_tax", "calc_parent": "net_income", "weight": -1.0}]
    assert gaps.footing(rows, filed) == []  # subtotal_gaps raises it once, with the filing's lines
