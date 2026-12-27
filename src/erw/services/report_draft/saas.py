"""Stage 6 drafting for a software company valued by stage (Stage 5's ``saas`` block): the valuation text
names each method, its weight and the multiple's basis (NTM, before or after SBC, non-GAAP), and the
estimates text covers ARR, retention, the operating-margin bridge and FCF after SBC, each citing its
exhibit. Exhibits whose data the company does not report are left out, and the draft notes which.
"""

from __future__ import annotations

from typing import Any

from erw.exhibits import saas as sx
from erw.services.report_draft.writer import ASSUMPTION, FACT, Writer, join_names, money, musd, pct, times

METHOD_WORDS = {
    "ev_sales": "EV/NTM revenue",
    "ev_fcf": "EV/NTM FCF",
    "pe": "P/E",
    "dcf": "our DCF",
}


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def block(c: Any) -> dict[str, Any]:
    return sx.saas_block(c.d)


def method_phrase(w: dict[str, Any], pt: dict[str, Any], sa: dict[str, Any]) -> str:
    """ "60% EV/NTM revenue at 9.5x" / "30% P/E on non-GAAP EPS at 28.0x" / "40% our DCF ($212.40)"."""
    m = str(w.get("method") or "")
    word = METHOD_WORDS.get(m, str(w.get("label") or m))
    x = None
    if m == pt.get("method"):
        x = _f(pt.get("multiple"))
    else:
        row: dict[str, Any] = next((r for r in pt.get("cross_checks") or [] if r.get("method") == m), {})
        x = _f(row.get("multiple"))
        if m == "pe" and row.get("earnings_basis"):
            word = "P/E on non-GAAP EPS" if row["earnings_basis"] == "non_gaap" else "P/E on GAAP EPS"
    if m == "ev_fcf":
        word += " (FCF before SBC)" if "before SBC" in str(w.get("label") or "") else " (FCF after SBC)"
    if m == "dcf":
        return f"{pct(_f(w.get('weight')), 0)} {word} ({money(_f(w.get('value')))})"
    return f"{pct(_f(w.get('weight')), 0)} {word}" + (f" at {times(x)}" if x is not None else "")


def valuation_lines(c: Any, w: Writer) -> None:
    """The software valuation paragraph: stage and weights, the NTM basis, the growth-adjusted fit, the
    Rule of 40 and the SaaS DCF (SBC treatment, fade, terminal margin)."""
    sa = block(c)
    if not sa:
        return
    val = c.d.valuation or {}
    pt = val.get("price_target") or {}
    stage = sa.get("stage") or {}
    ws = [x for x in pt.get("weights") or [] if isinstance(x, dict)]
    w.lead("How we value a software company at this stage")
    if ws:
        w.say(
            f"As a {str(stage.get('label') or 'software company').lower()} company, our price target weights "
            + join_names([method_phrase(x, pt, sa) for x in ws]),
            ASSUMPTION,
            c.r(5),
        ).cite("valuation_summary", "football_field")
    co = sa.get("company_ntm") or {}
    med = sa.get("peer_medians") or {}
    if _f(co.get("ev_ntm_revenue")) is not None:
        line = (
            f"At {money(_f(co.get('price')))} the shares trade at {times(_f(co['ev_ntm_revenue']))} EV/NTM "
            f"revenue, on our next-twelve-month revenue of {musd(_f(co.get('revenue')))} "
            f"({co.get('revenue_source', '')})"
        )
        m = (med.get("ev_sales") or {}).get("median")
        if _f(m) is not None:
            line += (
                f", against a median of {times(_f(m))} for {med['ev_sales']['n']} peers "
                f"({sa.get('peer_source') or 'peer data'})"
            )
        w.say(line, ASSUMPTION, c.r(5)).cite("comps")
    reg = sa.get("regression") or {}
    if reg.get("fits"):
        if reg.get("usable"):
            f = reg["fits"][reg["x"]]
            w.say(
                f"Across {reg['n']} peers, EV/NTM revenue rises with {str(f.get('x_label') or '').lower()} "
                f"(R² {reg['r2']:.2f}); at our {pct(_f(f.get('x0')), 0)} the line implies "
                f"{times(_f(reg.get('implied')))}",
                ASSUMPTION,
                c.r(5),
            ).cite("saas_ev_ntm_growth")
        else:
            w.say(
                "We show EV/NTM revenue against growth across peers but do not set the target on it: "
                + str(reg.get("reason") or "")
                .removeprefix("Shown, not used as the main method: ")
                .rstrip("."),
                ASSUMPTION,
                c.r(5),
            ).cite("saas_ev_ntm_growth")
    if _f(co.get("rule_of_40")) is not None:
        w.say(
            f"Our NTM revenue growth of {pct(_f(co.get('growth')), 0)} and FCF margin before SBC of "
            f"{pct(_f(co.get('fcf_pre_sbc_margin')), 0)} give a Rule of 40 score of "
            f"{pct(_f(co['rule_of_40']), 0)}",
            ASSUMPTION,
            c.r(4, 5),
        ).cite("saas_rule_of_40")
    d = (sa.get("dcf") or {}).get("base") or {}
    if _f(d.get("per_share")) is not None:
        tm = d.get("terminal_margin") or {}
        how = "as a cost" if d.get("treatment") == "deduct" else "through the dilution it causes"
        w.say(
            f"Our DCF counts stock-based compensation {how}: "
            + str(d.get("sbc_note") or "").split(": ", 1)[-1],
            ASSUMPTION,
            c.r(5),
        )
        if d.get("fade_years"):
            w.say(str(d.get("fade_note") or "").split(" The Stage 4")[0], ASSUMPTION, c.r(4, 5))
        w.say(
            f"The terminal FCF margin after SBC is {pct(_f(tm.get('value')))}, from "
            f"{tm.get('source', 'the model')}, and the DCF gives {money(_f(d['per_share']))} per share",
            ASSUMPTION,
            c.r(5),
        ).cite("sens_saas_dcf_margin_x_growth")
    w.end()


def estimates_lines(c: Any, w: Writer) -> None:
    """ARR, retention and cRPO, the operating-margin bridge and FCF after SBC, each citing its exhibit, and a
    note naming the software exhibits the company's data cannot support."""
    if not block(c):
        return
    d = c.d
    w.lead("Software metrics")
    arr = sx.arr_rows(d)
    nn = [
        (p, v)
        for p, v in zip(arr.get("periods") or [], arr.get("net_new") or [], strict=False)
        if v is not None
    ]
    if nn:
        n_hist = int(arr.get("n_hist") or 0)
        hist = [
            (p, v) for i, (p, v) in enumerate(zip(arr["periods"], arr["net_new"], strict=False)) if i < n_hist
        ]
        hist = [(p, v) for p, v in hist if v is not None]
        if hist:
            p, v = hist[-1]
            close = arr["closing"][n_hist - 1]
            w.say(f"Net new ARR was {musd(v)} in {p}, taking ending ARR to {musd(close)}", FACT, c.r(3)).cite(
                "saas_arr_bridge"
            )
    ret = sx.retention(d)
    if ret["nrr"]:
        p, v = ret["nrr"][-1]
        w.say(f"Net revenue retention was {pct(v, 0)} in {p}", FACT, c.r(3)).cite("saas_retention")
    if ret["crpo_growth"]:
        p, v = ret["crpo_growth"][-1]
        w.say(f"Current RPO grew {pct(v, 0)} year on year in {p}", FACT, c.r(3)).cite("saas_retention")
    mb = sx.margin_bridge(d)
    if mb:
        big = max(mb["steps"], key=lambda s: abs(s[1]))
        w.say(
            f"We model the GAAP operating margin moving from {pct(mb['start'])} in {mb['from']} to "
            f"{pct(mb['end'])} by {mb['to']}, the largest change from {big[0].lower()} "
            f"({big[1] * 100:+.1f} points)",
            ASSUMPTION,
            c.r(4),
        ).cite("saas_margin_bridge")
    fs = sx.fcf_sbc(d)
    if fs and fs.get("n_hist"):
        i = fs["n_hist"] - 1
        w.say(
            f"In {fs['periods'][i]} free cash flow was {musd(fs['pre'][i])} and free cash flow after SBC "
            f"{musd(fs['after'][i])}, less stock-based compensation of "
            f"{musd(fs['pre'][i] - fs['after'][i])}",
            FACT,
            c.r(3),
        ).cite("saas_fcf_sbc")
    gone = sx.left_out(d)
    if gone:
        w.note(
            "Not shown, as the data is not reported: " + "; ".join(f"{name} ({why})" for name, why in gone)
        )
    w.end()
