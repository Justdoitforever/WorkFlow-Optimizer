"""The analyst's arithmetic: rebuild the printed target from the method the report states.

Each piece is taken from the report first (the valuation sentence, then the report's estimate tables),
then from SEC filings where the report is silent (share count, net cash), and each carries its origin. The
rebuilt value is compared with the printed target. A piece that could not be read is not filled in: the
rebuild stops there, says which piece is missing, and shows what that piece would have to be for the target
to come out (an implied figure, labelled as such, never the analyst's).
"""

from __future__ import annotations

import calendar
import re
from datetime import date, timedelta
from typing import Any

from erw.ingest import target_method as tm
from erw.services.target_decoder import estimates as es
from erw.services.target_decoder.company import CompanyData
from erw.services.target_decoder.labels import (
    ASSUMED,
    FILINGS,
    IMPLIED,
    STATED,
    YOURS,
    fig,
    metric_name,
    show,
)

TOLERANCE = 0.03  # a rebuilt value within 3% of the printed target counts as reproduced (targets are rounded)
DCF_YEARS = 10  # the horizon used to say what a DCF needs after the years the report prints
KIND_LABEL = {
    "multiple": "A multiple on an estimate",
    "blend": "A blend of multiples",
    "dcf": "Discounted cash flow",
    "dcf_blend": "A blend of a discounted cash flow and multiples",
    "sotp": "Sum of the parts",
    "unknown": "Not stated",
}
MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}


def _date(text: str) -> date | None:
    try:
        return date.fromisoformat(str(text)[:10])
    except ValueError:
        return None


def _num(ov: dict[str, Any], key: str) -> float | None:
    v = ov.get(key)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def target_date(rec: tm.Recipe, report_date: date | None, ov: dict[str, Any]) -> tuple[date | None, str, str]:
    """(the date the target is for, how it was found, origin)."""
    if rec.target_date:
        m = re.match(r"([a-z]{3})[a-z]*[- ]'?(\d{2,4})", rec.target_date.lower())
        if m and m.group(1) in MONTHS:
            yr = int(m.group(2))
            yr = yr + 2000 if yr < 100 else yr
            mo = MONTHS[m.group(1)]
            return (
                date(yr, mo, calendar.monthrange(yr, mo)[1]),
                f"the report dates its target {rec.target_date}",
                STATED,
            )
        if rec.target_date.isdigit():
            yr = int(rec.target_date)
            yr = yr + 2000 if yr < 100 else yr
            return date(yr, 12, 31), f"the report gives a year-end {yr} target", STATED
    if report_date is None:
        return None, "the report's date is not known", ASSUMED
    months = _num(ov, "horizon_months")
    if months is not None:
        return (
            report_date + timedelta(days=round(months * 30.44)),
            f"{months:g} months from the report (typed)",
            YOURS,
        )
    if rec.horizon_months.value:
        n = rec.horizon_months.value
        return (
            report_date + timedelta(days=round(n * 30.44)),
            f"{n:g} months from the report, as it states",
            STATED,
        )
    return (
        report_date + timedelta(days=365),
        "12 months from the report (the usual horizon; the report does not state one)",
        ASSUMED,
    )


def _nearest_fy(d: date, fye_month: int | None) -> int:
    """The fiscal year whose end is nearest ``d``."""
    if not fye_month:
        return d.year if d.month > 6 else d.year - 1
    best = min(
        (d.year - 1, d.year, d.year + 1),
        key=lambda y: abs((date(y, fye_month, calendar.monthrange(y, fye_month)[1]) - d).days),
    )
    return best


def balance(
    values: list[dict[str, Any]], co: CompanyData, when: date | None, ov: dict[str, Any]
) -> dict[str, Any]:
    """Share count and net cash at the target date: the report's own projection for the fiscal year that
    ends nearest it when it prints one, else the latest filed balance sheet."""
    fy = _nearest_fy(when, co.fye_month) if when else None
    out: dict[str, Any] = {"fy": f"FY{fy}" if fy else "", "notes": []}
    typed = _num(ov, "shares")
    shares_rows = es.series(values, "diluted_shares")
    row = shares_rows.get(fy) if fy else None
    sane = row is not None and (not co.shares or 0.3 * co.shares <= float(row["value"]) <= 3 * co.shares)
    if typed is not None:
        out["shares"] = fig("Diluted shares", typed, "m", YOURS, key="shares")
    elif row is not None and sane:
        out["shares"] = fig(
            f"Diluted shares, FY{fy} ({'estimate' if row.get('role') == 'own' else 'reported'})",
            float(row["value"]),
            "m",
            STATED,
            "the report's table",
            row.get("page"),
            str(row.get("quote") or ""),
            key="shares",
        )
    elif co.shares:
        out["shares"] = fig(
            "Diluted shares, latest filing", co.shares, "m", FILINGS, co.bridge_source, key="shares"
        )
        if fy:
            out["notes"].append(
                f"The report prints no share count for FY{fy}, so today's filed count is used; a company "
                "that buys back shares will have fewer by the target date."
            )
    else:
        out["shares"] = fig("Diluted shares", None, "m", FILINGS, "not read", key="shares")
    typed_nc = _num(ov, "net_cash")
    nc_rows = es.net_cash_series(values)
    nrow = nc_rows.get(fy) if fy else None
    if typed_nc is not None:
        out["net_cash"] = fig("Net cash (debt if negative)", typed_nc, "usd_m", YOURS, key="net_cash")
    elif nrow is not None:
        out["net_cash"] = fig(
            f"Net cash (debt if negative), FY{fy}",
            float(nrow["net_cash"]),
            "usd_m",
            STATED,
            "the report's table",
            nrow.get("page"),
            str(nrow.get("quote") or ""),
            key="net_cash",
        )
    elif co.net_cash is not None and co.bridge:
        out["net_cash"] = fig(
            "Net cash (debt if negative), latest filing",
            co.net_cash,
            "usd_m",
            FILINGS,
            co.bridge_source,
            key="net_cash",
        )
    else:
        out["net_cash"] = fig("Net cash", None, "usd_m", FILINGS, "not read", key="net_cash")
    return out


def _estimate(
    c: tm.Component, values: list[dict[str, Any]], co: CompanyData, as_of: date | None, ov: dict[str, Any]
) -> tuple[dict[str, Any], str]:
    unit = "usd" if c.method in tm.PER_SHARE_METHODS else "usd_m"
    name = f"{c.period or c.period_text or 'estimate'} {metric_name(c.metric)}"
    typed = _num(ov, f"estimate.{c.method}")
    if typed is not None:
        return fig(name, typed, unit, YOURS, key=f"estimate.{c.method}"), ""
    if c.metric_value.value is not None:
        return (
            fig(
                name,
                c.metric_value.value,
                unit,
                STATED,
                "the valuation sentence",
                c.metric_value.page,
                c.metric_value.quote,
                key=f"estimate.{c.method}",
            ),
            "",
        )
    found, why = es.for_period(es.series(values, c.metric), c.period, co.fye_month, as_of)
    if found is None:
        return fig(name, None, unit, STATED, key=f"estimate.{c.method}"), why
    basis = {"non_gaap": "adjusted", "gaap": "GAAP"}.get(found.basis, "")
    label = f"{name}{' (' + basis + ')' if basis else ''}: {found.how}"
    f = fig(
        label,
        found.value,
        unit,
        found.origin,
        "the report's estimate table",
        found.page,
        found.quote,
        key=f"estimate.{c.method}",
    )
    return f, found.note


def _per_share_line(
    c: tm.Component, mult: float, est: float, shares: float | None, net_cash: float | None
) -> tuple[float | None, str, float, float]:
    """(value per share, the sum in words, a, b) where value per share = a x multiple + b."""
    if c.method in tm.PER_SHARE_METHODS:
        return mult * est, f"{mult:g}x × ${est:,.2f}", est, 0.0
    if not shares:
        return None, "needs a share count", 0.0, 0.0
    if c.method in tm.EQUITY_METHODS:
        return mult * est / shares, f"{mult:g}x × ${est:,.0f}M ÷ {shares:,.1f}M shares", est / shares, 0.0
    if net_cash is None:
        return None, "needs net cash to go from enterprise value to equity", 0.0, 0.0
    a, b = est / shares, net_cash / shares
    sign = "+" if net_cash >= 0 else "−"
    return (
        mult * a + b,
        f"({mult:g}x × ${est:,.0f}M {sign} ${abs(net_cash):,.0f}M net {'cash' if net_cash >= 0 else 'debt'}) "
        f"÷ {shares:,.1f}M shares",
        a,
        b,
    )


def _components(
    rec: tm.Recipe,
    values: list[dict[str, Any]],
    co: CompanyData,
    as_of: date | None,
    bal: dict[str, Any],
    ov: dict[str, Any],
    missing: list[dict[str, str]],
) -> list[dict[str, Any]]:
    shares, net_cash = bal["shares"]["value"], bal["net_cash"]["value"]
    out = []
    for c in rec.components:
        typed = _num(ov, f"multiple.{c.method}")
        if typed is not None:
            mult = fig(f"{c.method} multiple", typed, "x", YOURS, key=f"multiple.{c.method}")
        else:
            mult = fig(
                f"{c.method} multiple",
                c.multiple.value,
                "x",
                STATED,
                "the valuation sentence",
                c.multiple.page or c.page,
                c.multiple.quote or c.quote,
                key=f"multiple.{c.method}",
            )
        est, note = _estimate(c, values, co, as_of, ov)
        row: dict[str, Any] = {
            "method": c.method,
            "metric": c.metric,
            "period": c.period,
            "multiple": mult,
            "estimate": est,
            "notes": [note] if note and est["value"] is not None else [],
            "per_share": None,
            "sum": "",
            "a": None,
            "b": None,
            "shared_multiple": c.shared_multiple,
            "weight": c.weight,
        }
        if est["value"] is None:
            missing.append(
                {
                    "key": f"estimate.{c.method}",
                    "label": est["label"],
                    "why": f"{c.method}: {note or 'the estimate could not be read'}.",
                }
            )
        if mult["value"] is None:
            missing.append(
                {
                    "key": f"multiple.{c.method}",
                    "label": f"{c.method} multiple",
                    "why": f"The {c.method} multiple could not be read from the report.",
                }
            )
        if est["value"] is not None:
            probe = _per_share_line(c, 1.0, float(est["value"]), shares, net_cash)
            if probe[0] is None:
                key = "shares" if "share count" in probe[1] else "net_cash"
                if not any(m["key"] == key for m in missing):
                    missing.append(
                        {
                            "key": key,
                            "label": "Diluted shares" if key == "shares" else "Net cash",
                            "why": f"{c.method} {probe[1]}, which could not be read from the report or "
                            "the filings.",
                        }
                    )
            row["a"], row["b"] = (probe[2], probe[3]) if probe[0] is not None else (None, None)
            if probe[0] is None:
                row["notes"].append(probe[1])
        if est["value"] is not None and mult["value"] is not None:
            ps, text, _a, _b = _per_share_line(c, float(mult["value"]), float(est["value"]), shares, net_cash)
            row["per_share"], row["sum"] = ps, text
        out.append(row)
    return out


def _fy_end(fy: int, fye_month: int | None) -> date:
    m = fye_month or 12
    return date(fy, m, calendar.monthrange(fy, m)[1])


def _dcf(
    rec: tm.Recipe,
    values: list[dict[str, Any]],
    co: CompanyData,
    as_of: date | None,
    ov: dict[str, Any],
    target: float | None,
    missing: list[dict[str, str]],
) -> dict[str, Any]:
    """A DCF rebuilt from what the report prints: its free cash flow estimates, its discount rate and its
    terminal value. Reports print two to five years and run their DCF for ten, so the rebuild also says
    what the cash flows after the printed years have to do for the target to come out."""
    out: dict[str, Any] = {"figures": [], "rows": [], "notes": [], "value": None, "implied_growth": None}
    typed_w = _num(ov, "dcf.wacc")
    rate = rec.wacc if rec.wacc else rec.cost_of_equity
    w = typed_w if typed_w is not None else rate.value
    w_name = (
        "Discount rate (WACC)" if rec.wacc or not rec.cost_of_equity else "Discount rate (cost of equity)"
    )
    out["figures"].append(
        fig(
            w_name,
            w,
            "pct",
            YOURS if typed_w is not None else STATED,
            "",
            rate.page,
            rate.quote,
            key="dcf.wacc",
        )
    )
    typed_g = _num(ov, "dcf.terminal_growth")
    g = typed_g if typed_g is not None else rec.terminal_growth.value
    if g is not None or not rec.exit_multiple:
        out["figures"].append(
            fig(
                "Terminal growth",
                g,
                "pct",
                YOURS if typed_g is not None else STATED,
                "",
                rec.terminal_growth.page,
                rec.terminal_growth.quote,
                key="dcf.terminal_growth",
            )
        )
    if rec.exit_multiple:
        out["figures"].append(
            fig(
                "Exit multiple (EV/EBITDA)",
                rec.exit_multiple.value,
                "x",
                STATED,
                "",
                rec.exit_multiple.page,
                rec.exit_multiple.quote,
            )
        )
    if w is None:
        missing.append(
            {"key": "dcf.wacc", "label": "DCF discount rate", "why": "The DCF's discount rate was not read."}
        )
    if g is None and not rec.exit_multiple:
        missing.append(
            {
                "key": "dcf.terminal_growth",
                "label": "DCF terminal growth",
                "why": "The DCF's terminal growth (or exit multiple) was not read.",
            }
        )
    rows = es.series(values, "fcf", roles=("own",))
    if as_of is None:
        out["notes"].append("The report's date is not known, so its cash flows cannot be discounted.")
        return out
    first = es.fiscal_year_of(as_of, co.fye_month or 12)
    years = []
    y = first
    while y in rows:
        years.append(y)
        y += 1
    if not years:
        out["notes"].append(
            "The report prints no free cash flow estimates in a table that could be read, so its DCF cannot "
            "be rebuilt. The discount rate and terminal value above are what it states."
        )
        missing.append(
            {
                "key": "",
                "label": "Free cash flow estimates",
                "why": "No free cash flow estimates by year were read from the report's tables.",
            }
        )
        return out
    if w is None or (g is None and not rec.exit_multiple):
        return out
    shares, net_cash = co.shares, co.net_cash
    if _num(ov, "shares") is not None:
        shares = _num(ov, "shares")
    if _num(ov, "net_cash") is not None:
        net_cash = _num(ov, "net_cash")
    if not shares or net_cash is None:
        out["notes"].append(
            "The DCF needs today's share count and net cash from the filings, which were not read."
        )
        return out
    ebitda = es.series(values, "ebitda", roles=("own",))

    def value_with(extra_growth: float | None) -> tuple[float | None, list[dict[str, Any]]]:
        table: list[dict[str, Any]] = []
        pv_sum, last_fcf, last_t = 0.0, 0.0, 0.0
        for fy in years:
            t = max((_fy_end(fy, co.fye_month) - as_of).days / 365.25, 0.0)
            frac = min(1.0, t) if fy == first else 1.0
            fcf = float(rows[fy]["value"])
            pv = frac * fcf / (1 + w) ** t
            pv_sum += pv
            last_fcf, last_t = fcf, t
            table.append(
                {
                    "year": f"FY{fy}",
                    "fcf": fcf,
                    "counted": frac,
                    "years_out": t,
                    "pv": pv,
                    "origin": STATED,
                    "page": rows[fy].get("page"),
                }
            )
        if extra_growth is not None:
            fy = years[-1]
            while last_t < DCF_YEARS - 0.5:
                fy += 1
                last_t += 1
                last_fcf *= 1 + extra_growth
                pv = last_fcf / (1 + w) ** last_t
                pv_sum += pv
                table.append(
                    {
                        "year": f"FY{fy}",
                        "fcf": last_fcf,
                        "counted": 1.0,
                        "years_out": last_t,
                        "pv": pv,
                        "origin": IMPLIED,
                        "page": None,
                    }
                )
        if rec.exit_multiple and g is None:
            e = ebitda.get(years[-1])
            if e is None or extra_growth is not None:
                return None, table
            tv = float(rec.exit_multiple.value or 0.0) * float(e["value"])
        else:
            assert g is not None
            if w - g <= 1e-6:
                return None, table
            tv = last_fcf * (1 + g) / (w - g)
        pv_tv = tv / (1 + w) ** last_t
        ev = pv_sum + pv_tv
        table.append(
            {
                "year": "Terminal value",
                "fcf": tv,
                "counted": 1.0,
                "years_out": last_t,
                "pv": pv_tv,
                "origin": IMPLIED,
                "page": None,
            }
        )
        return (ev + net_cash) / shares, table

    v, table = value_with(None)
    out["rows"], out["value"] = table, v
    out["figures"] += [
        fig(
            "Diluted shares, latest filing",
            shares,
            "m",
            YOURS if _num(ov, "shares") is not None else FILINGS,
            co.bridge_source,
        ),
        fig(
            "Net cash (debt if negative), latest filing",
            net_cash,
            "usd_m",
            YOURS if _num(ov, "net_cash") is not None else FILINGS,
            co.bridge_source,
        ),
    ]
    last = years[-1]
    out["printed_years"] = f"FY{first}" + (f" to FY{last}" if last != first else "")
    if v is None:
        out["notes"].append("The terminal value could not be worked out from what the report prints.")
        return out
    out["notes"].append(
        f"Rebuilt from the free cash flow the report prints ({out['printed_years']}), discounted from the "
        f"report's date, with the terminal value taken straight after FY{last}. The report's own DCF "
        "almost certainly runs further than the years it prints."
    )
    if target and g is not None and abs(v / target - 1) > TOLERANCE:
        lo, hi = -0.5, 1.0
        v_lo, v_hi = value_with(lo)[0], value_with(hi)[0]
        if v_lo is not None and v_hi is not None and v_lo <= target <= v_hi:
            for _ in range(70):
                mid = (lo + hi) / 2
                vm = value_with(mid)[0]
                if vm is None:
                    break
                lo, hi = (mid, hi) if vm < target else (lo, mid)
            growth = (lo + hi) / 2
            out["implied_growth"] = fig(
                f"Free cash flow growth needed each year after FY{last}, until year {DCF_YEARS}, for the DCF "
                "to give the target",
                growth,
                "pct",
                IMPLIED,
                f"solved with the stated discount rate and terminal growth; FY{last} cash flow as printed",
            )
            out["implied_rows"] = value_with(growth)[1]
        else:
            out["notes"].append(
                f"No growth rate between -50% and +100% a year after FY{last} makes this DCF give the target."
            )
    return out


def rebuild(
    rec: tm.Recipe, doc: dict[str, Any], co: CompanyData, ov: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The target rebuilt from the stated method, and how it compares with the printed target."""
    ov = ov or {}
    values = [v for v in doc.get("values") or [] if isinstance(v, dict)]
    as_of = _date(str(doc.get("report_date") or ""))
    missing: list[dict[str, str]] = []
    typed_target = _num(ov, "target")
    target = typed_target if typed_target is not None else rec.target.value
    target_fig = fig(
        "Price target",
        target,
        "usd",
        YOURS if typed_target is not None else STATED,
        "",
        rec.target.page,
        rec.target.quote,
        key="target",
    )
    if target is None:
        missing.append(
            {"key": "target", "label": "Price target", "why": "No price target was read from the report."}
        )
    when, when_how, when_origin = target_date(rec, as_of, ov)
    bal = balance(values, co, when, ov)
    out: dict[str, Any] = {
        "kind": rec.kind,
        "kind_label": KIND_LABEL.get(rec.kind, rec.kind),
        "target": target_fig,
        "target_date": when.isoformat() if when else "",
        "target_date_how": when_how,
        "target_date_origin": when_origin,
        "balance": bal,
        "components": [],
        "dcf": None,
        "cash_per_share": None,
        "value": None,
        "diff": None,
        "diff_pct": None,
        "reproduced": None,
        "implied": [],
        "notes": [*bal["notes"]],
        "missing": missing,
        "verdict": "",
        "weights_origin": "",
    }
    if rec.cash_per_share:
        out["cash_per_share"] = fig(
            "Cash per share added",
            rec.cash_per_share.value,
            "usd",
            STATED,
            "",
            rec.cash_per_share.page,
            rec.cash_per_share.quote,
        )
    extra = float(rec.cash_per_share.value or 0.0)

    if rec.kind == "sotp":
        parts = [c for c in rec.components if c.per_share.value is not None]
        out["components"] = [
            {
                "method": "SOTP",
                "segment": c.segment,
                "per_share": c.per_share.value,
                "multiple": fig("multiple", c.multiple.value, "x", STATED, "", c.page, c.quote),
                "estimate": fig(
                    c.segment, c.per_share.value, "usd", STATED, "", c.per_share.page, c.per_share.quote
                ),
                "sum": "",
                "notes": [],
                "weight": None,
            }
            for c in parts
        ]
        if parts:
            out["value"] = sum(float(c.per_share.value or 0.0) for c in parts) + extra
        else:
            out["verdict"] = (
                "The report says the target is a sum of the parts but prints no value per share for each "
                "part in a sentence that could be read, so the sum cannot be checked."
            )
    elif rec.kind in ("multiple", "blend", "dcf", "dcf_blend"):
        comps = _components(rec, values, co, as_of, bal, ov, missing)
        out["components"] = comps
        dcf = _dcf(rec, values, co, as_of, ov, target, missing) if rec.kind in ("dcf", "dcf_blend") else None
        out["dcf"] = dcf
        parts_n = len(comps) + (1 if dcf is not None else 0)
        stated_w = rec.weights_stated and all(c["weight"] is not None for c in comps)
        weights = [float(c["weight"]) for c in comps] if stated_w else [1 / parts_n] * len(comps)
        dcf_w = (rec.dcf_weight if stated_w and rec.dcf_weight is not None else 1 / parts_n) if dcf else 0.0
        if stated_w and dcf and rec.dcf_weight is None:
            dcf_w = max(0.0, 1 - sum(weights))
        for c, wgt in zip(comps, weights, strict=True):
            c["weight"] = wgt
        if parts_n > 1:
            out["weights_origin"] = STATED if stated_w else ASSUMED
            if not stated_w:
                out["notes"].append(
                    "The report does not state how the methods are weighted; equal weights are used here."
                )
        if dcf is not None:
            dcf["weight"] = dcf_w
        if any(c["shared_multiple"] for c in comps):
            out["notes"].append(
                "The report prints one multiple for several measures; it is read as applying to each."
            )
        known = [c for c in comps if c["per_share"] is not None]
        dcf_ok = dcf is None or dcf.get("value") is not None
        if len(known) == len(comps) and dcf_ok and parts_n:
            total = sum(float(c["per_share"]) * float(c["weight"]) for c in comps)
            if dcf is not None:
                total += float(dcf["value"]) * dcf_w
            out["value"] = total + extra
        # a multiple that was not read, or a target that does not come out: the multiple the target needs
        if target is not None and dcf_ok:
            usable = [c for c in comps if c["a"] is not None]
            unknown = [c for c in usable if c["multiple"]["value"] is None]
            one_shared = len(comps) > 1 and all(c["shared_multiple"] for c in comps)
            fixed = extra + (float(dcf["value"]) * dcf_w if dcf is not None else 0.0)
            if len(usable) == len(comps) and comps:
                if len(unknown) == 1:
                    rest = sum(float(c["per_share"]) * float(c["weight"]) for c in comps if c not in unknown)
                    u = unknown[0]
                    m = (target - fixed - rest - float(u["b"]) * float(u["weight"])) / (
                        float(u["a"]) * float(u["weight"])
                    )
                    out["implied"].append(
                        fig(
                            f"{u['method']} multiple the target needs",
                            m,
                            "x",
                            IMPLIED,
                            "solved from the printed target and the pieces above",
                            key="implied_multiple",
                        )
                    )
                elif len(comps) == 1 or one_shared or (unknown and len(unknown) == len(comps)):
                    a = sum(float(c["a"]) * float(c["weight"]) for c in comps)
                    b = sum(float(c["b"]) * float(c["weight"]) for c in comps)
                    if abs(a) > 1e-12:
                        name = comps[0]["method"] if len(comps) == 1 else "/".join(c["method"] for c in comps)
                        out["implied"].append(
                            fig(
                                f"{name} multiple the target needs",
                                (target - fixed - b) / a,
                                "x",
                                IMPLIED,
                                "solved from the printed target and the pieces above",
                                key="implied_multiple",
                            )
                        )
        # an estimate that was not read, with its multiple stated: the estimate the target needs
        if target is not None and dcf_ok and comps:
            no_est = [c for c in comps if c["estimate"]["value"] is None]
            others = [c for c in comps if c not in no_est]
            if (
                len(no_est) == 1
                and no_est[0]["multiple"]["value"] is not None
                and all(c["per_share"] is not None for c in others)
            ):
                u = no_est[0]
                fixed = extra + (float(dcf["value"]) * dcf_w if dcf is not None else 0.0)
                rest = sum(float(c["per_share"]) * float(c["weight"]) for c in others)
                need = (target - fixed - rest) / float(u["weight"])  # this method's value per share
                mult = float(u["multiple"]["value"])
                shares, net_cash = bal["shares"]["value"], bal["net_cash"]["value"]
                est_needed: float | None = None
                if u["method"] in tm.PER_SHARE_METHODS:
                    est_needed = need / mult
                elif shares and u["method"] in tm.EQUITY_METHODS:
                    est_needed = need * shares / mult
                elif shares and net_cash is not None:
                    est_needed = (need * shares - net_cash) / mult
                if est_needed is not None:
                    out["implied"].append(
                        fig(
                            f"{u['period'] or 'The'} {metric_name(u['metric'])} the target needs at "
                            f"{mult:g}x {u['method']}",
                            est_needed,
                            u["estimate"]["unit"],
                            IMPLIED,
                            "solved from the printed target, the stated multiple and the pieces above",
                            key="implied_estimate",
                        )
                    )
    if target is not None and out["value"] is not None:
        out["diff"] = out["value"] - target
        out["diff_pct"] = out["value"] / target - 1
        out["reproduced"] = abs(out["diff_pct"]) <= TOLERANCE
    out["verdict"] = out["verdict"] or _verdict(out, rec)
    return out


def _verdict(a: dict[str, Any], rec: tm.Recipe) -> str:
    target = a["target"]["value"]
    if target is None:
        return "No price target was read, so there is nothing to rebuild."
    if rec.kind == "unknown":
        return "The report does not say how the target was set in a sentence that could be read."
    if a["value"] is None:
        needs = "; ".join(m["why"] for m in a["missing"]) or "a piece of the method could not be read"
        tail = ""
        if a["implied"]:
            i = a["implied"][0]
            tail = (
                f" For the target to come out: {i['label']} = {show(i['value'], i['unit'])} (implied, "
                "not the analyst's figure)."
            )
        return f"The stated method could not be rebuilt: {needs}{tail}"
    sign = "above" if a["diff"] > 0 else "below"
    if a["reproduced"]:
        return (
            f"The stated method reproduces the target: ${a['value']:,.2f} against the printed ${target:,.2f} "
            f"({a['diff_pct']:+.1%})."
        )
    tail = ""
    if a["implied"]:
        i = a["implied"][0]
        tail = (
            f" On the same figures the printed target needs: {i['label']} = "
            f"{show(i['value'], i['unit'])} (implied)."
        )
    if rec.kind in ("dcf", "dcf_blend") and (a.get("dcf") or {}).get("implied_growth"):
        ig = a["dcf"]["implied_growth"]
        tail += (
            f" The DCF reaches the target if free cash flow grows {ig['value']:.1%} a year after the "
            "printed years."
        )
    return (
        f"The stated method does not reproduce the target: it gives ${a['value']:,.2f}, "
        f"{abs(a['diff_pct']):.1%} "
        f"{sign} the printed ${target:,.2f}.{tail}"
    )


def implied_multiples(
    rec: tm.Recipe, doc: dict[str, Any], co: CompanyData, a: dict[str, Any]
) -> list[dict[str, Any]]:
    """What the printed target is as a multiple of the report's own estimates, for a target whose method
    was not read. Every one of these is implied, none is the analyst's."""
    target = a["target"]["value"]
    if target is None:
        return []
    values = [v for v in doc.get("values") or [] if isinstance(v, dict)]
    shares, net_cash = a["balance"]["shares"]["value"], a["balance"]["net_cash"]["value"]
    as_of = _date(str(doc.get("report_date") or ""))
    first = es.fiscal_year_of(as_of, co.fye_month or 12) if as_of else None
    out = []
    for method, metric in (
        ("P/E", "eps"),
        ("EV/FCF", "fcf"),
        ("EV/EBITDA", "ebitda"),
        ("EV/Sales", "revenue"),
    ):
        rows = es.series(values, metric, roles=("own",))
        for fy in sorted(rows)[:3]:
            if first and fy < first:
                continue
            est = float(rows[fy]["value"])
            if est <= 0:
                continue
            if method == "P/E":
                m = target / est
            elif shares and net_cash is not None:
                m = (target * shares - net_cash) / est
            else:
                continue
            out.append(
                fig(
                    f"{method} on the report's FY{fy} estimate",
                    m,
                    "x",
                    IMPLIED,
                    "the printed target divided by the report's own estimate",
                    rows[fy].get("page"),
                )
            )
    return out
