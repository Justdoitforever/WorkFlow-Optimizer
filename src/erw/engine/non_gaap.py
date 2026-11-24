"""Non-GAAP earnings: the company's reconciliation in history and a reconciliation layer on the forecast.

GAAP stays the base of the three statements (:mod:`erw.engine.model3`). Non-GAAP is a reconciliation on
top: GAAP operating income + adjustments = non-GAAP operating income; GAAP net income + pre-tax
adjustments - their tax effect = non-GAAP net income; / diluted shares = non-GAAP EPS. Each case gets its
own layer, because the adjustments follow that case's revenue, SBC and intangibles.

Configuration (``schedules.non_gaap`` in the Stage 4 payload, proposed by the agent, edited by the
analyst)::

    status        company | reconstructed | none | unmatched | no_releases | unreadable
    use           bool: build the layer (off for companies the Street quotes on GAAP)
    street        {basis, label, why}: which basis the brokers use (erw.engine.basis.street_basis)
    note          what was read and from where
    history       [{period, gaap_operating_income, non_gaap_operating_income, gaap_net_income,
                    non_gaap_net_income, gaap_eps, non_gaap_eps, adjustments: [{line, label, value,
                    section}], source: {filed, accession, url, exhibit}}]
    lines         [{line, label, section, method, include, values: {period: value}, note}]
    tax_rate      {value, note}: tax effect as a % of the pre-tax adjustments

Forecast methods per line: ``model_sbc`` (the model's SBC line, so it follows the SBC % revenue driver),
``model_amortization`` (the model's intangibles amortisation x ``values`` share, default 1.0),
``pct_revenue`` (``values`` are % of revenue) and ``amount`` (``values`` in $M; one-off items default to
none, since nobody forecasts a restructuring the company has not announced).
"""

from __future__ import annotations

from typing import Any

LINES: list[tuple[str, str, str]] = [
    # (line id, label, section: operating | below)
    ("sbc", "Stock-based compensation", "operating"),
    ("amortization_intangibles", "Amortization of acquired intangibles", "operating"),
    ("acquisition_costs", "Acquisition-related costs", "operating"),
    ("restructuring", "Restructuring", "operating"),
    ("impairment", "Impairments", "operating"),
    ("litigation", "Litigation and contingencies", "operating"),
    ("other", "Other operating adjustments", "operating"),
    ("investment_gains", "Gains / losses on investments", "below"),
    ("other_below", "Other non-operating items", "below"),
]
LABEL = {k: lbl for k, lbl, _ in LINES} | {"tax_effect": "Tax effect of adjustments"}
SECTION = {k: s for k, _l, s in LINES}
METHODS = {
    "model_sbc": "the model's SBC (SBC % revenue driver)",
    "model_amortization": "share of the model's intangibles amortisation",
    "pct_revenue": "% of revenue",
    "amount": "$M per year",
}
TAX_RATE_BOUNDS = (0.0, 0.40)


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# ------------------------------------------------------------------ history
def anchors(table: Any) -> dict[str, dict[str, Any]]:
    """Reported GAAP figures per fiscal year (from a :class:`erw.engine.history.HistoryTable`), to match
    the company's reconciliation columns against."""
    from erw.engine.history import fy_label

    out = {}
    for end in table.fy_ends:
        a = {
            "fy_end": end,
            "operating_income": table.flow("operating_income", end),
            "net_income": table.flow("net_income", end),
            "eps_diluted": table.flow("eps_diluted", end),
        }
        if a["operating_income"] is not None or a["net_income"] is not None:
            out[fy_label(end)] = a
    return out


def history_rows(years: list[Any]) -> list[dict[str, Any]]:
    """The reader's :class:`~erw.ingest.non_gaap_recon.YearRecon` objects as payload rows."""
    rows = []
    for y in years:
        rows.append(
            {
                "period": y.period,
                "gaap_operating_income": y.gaap_operating_income,
                "non_gaap_operating_income": y.non_gaap_operating_income,
                "gaap_net_income": y.gaap_net_income,
                "non_gaap_net_income": y.non_gaap_net_income,
                "gaap_eps": y.gaap_eps,
                "non_gaap_eps": y.non_gaap_eps,
                "adjustments": [
                    {
                        "line": _line_of(a.line, a.section),
                        "label": a.label,
                        "value": round(a.value, 3),
                        "section": "operating" if a.section == "operating_income" else "below",
                    }
                    for a in y.adjustments
                ],
                "source": {k: v for k, v in y.source.items() if k != "tables"},
            }
        )
    return sorted(rows, key=lambda r: r["period"])


def _line_of(line: str, section: str) -> str:
    if line == "tax_effect":
        return "tax_effect"
    if section != "operating_income":
        return "investment_gains" if line == "investment_gains" else "other_below"
    return line if line in SECTION else "other"


def by_line(row: dict[str, Any]) -> dict[str, float]:
    """One history row's adjustments summed per line id."""
    out: dict[str, float] = {}
    for a in row.get("adjustments") or []:
        line = LEGACY.get(a["line"], a["line"])
        out[line] = out.get(line, 0.0) + float(a["value"])
    return out


LEGACY = {"amort_intangibles": "amortization_intangibles"}  # first id used (6bcb62d)


# ------------------------------------------------------------------ setup (agent defaults)
def setup(
    status: str,
    note: str,
    history: list[dict[str, Any]],
    base: dict[str, Any],
    street: dict[str, Any] | None = None,
    latest_lines: list[str] | None = None,
    latest_release: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Default ``schedules.non_gaap`` for one company.

    The layer is on when the company's own reconciliation was read; it is off (and says why) when the
    company reports GAAP earnings only, or when its releases could not be read or matched. Lines the
    company does not use are not forecast."""
    periods = list(base.get("periods") or [])
    last = history[-1] if history else {}
    seen = by_line(last) if last else {}
    used_ever = {a["line"] for r in history for a in r.get("adjustments") or []}
    latest = set(latest_lines or [])
    lines: list[dict[str, Any]] = []
    for line, label, section in LINES:
        if line not in used_ever:
            continue
        cfg: dict[str, Any] = {"line": line, "label": label, "section": section, "include": True, "note": ""}
        if line == "sbc":
            cfg["method"] = "model_sbc" if base.get("sbc") is not None else "pct_revenue"
            if cfg["method"] == "pct_revenue":
                rev = _f(base.get("revenue"))
                pct = seen.get("sbc", 0.0) / rev if rev else 0.0
                cfg["values"] = {p: round(pct, 4) for p in periods}
            else:
                cfg["values"] = {}
            if latest and "sbc" not in latest and latest_release:
                cfg["include"] = False
                cfg["note"] = (
                    f"The company's newest results release ({latest_release.get('filed')}) no longer "
                    "excludes stock-based compensation from its non-GAAP measures, so it is not added back."
                )
        elif line == "amortization_intangibles" and base.get("intangibles"):
            cfg["method"] = "model_amortization"
            cfg["values"] = {}  # blank = scaled to the company's last reported year (see build)
            cfg["note"] = (
                "Follows the run-off of the model's intangibles schedule, scaled so the first forecast "
                "year starts at the company's last reported figure. Enter a share to override."
            )
        elif line == "amortization_intangibles":
            rev = _f(base.get("revenue"))
            pct = seen.get(line, 0.0) / rev if rev else 0.0
            cfg["method"] = "pct_revenue"
            cfg["values"] = {p: round(pct, 4) for p in periods}
            cfg["note"] = "Held at the last reported year's % of revenue (no intangibles schedule)."
        elif section == "operating" and _recurring(history, line):
            cfg["method"] = "amount"
            cfg["values"] = {p: round(seen.get(line, 0.0), 2) for p in periods}
            cfg["note"] = (
                f"Reported in each of the last {RECURRING_YEARS} years: held at the last year's "
                f"{seen.get(line, 0.0):,.0f}."
            )
        else:
            cfg["method"] = "amount"
            cfg["values"] = {p: 0.0 for p in periods}
            cfg["note"] = (
                "None assumed: one-off items are forecast only when the company has announced them. "
                f"Last reported year: {seen.get(line, 0.0):,.0f}."
            )
        lines.append(cfg)
    tax = _tax_rate(last, base)
    street = street or {}
    use = status in ("company", "reconstructed")
    if use and street.get("basis") == "gaap" and street.get("brokers", {}).get("gaap"):
        note += " The brokers in your uploads quote GAAP earnings; the layer is shown for reference."
    return {
        "status": status,
        "use": use,
        "street": {k: street.get(k) for k in ("basis", "label", "why")} if street else {},
        "note": note.strip(),
        "history": history,
        "lines": lines,
        "tax_rate": tax,
    }


RECURRING_YEARS = 3


def _recurring(history: list[dict[str, Any]], line: str) -> bool:
    """Reported every one of the last three years, same sign, no year more than 3x another: a recurring
    charge (e.g. acquisition costs that include amortisation), not a one-off."""
    vals = [by_line(r).get(line) for r in history[-RECURRING_YEARS:]]
    if len(vals) < RECURRING_YEARS or any(v is None or v == 0 for v in vals):
        return False
    nums = [float(v) for v in vals if v is not None]
    if not (all(v > 0 for v in nums) or all(v < 0 for v in nums)):
        return False
    a = [abs(v) for v in nums]
    return max(a) <= 3 * min(a)


def _tax_rate(last: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    lines = by_line(last) if last else {}
    pretax = sum(v for k, v in lines.items() if k != "tax_effect")
    tax = lines.get("tax_effect")
    lo, hi = TAX_RATE_BOUNDS
    if tax is not None and pretax:
        rate = -tax / pretax
        if lo <= rate <= hi:
            return {
                "value": round(rate, 4),
                "note": f"{last['period']}: tax effect {tax:,.0f} on pre-tax adjustments {pretax:,.0f}, "
                "from the company's reconciliation.",
            }
    pt, it = _f(base.get("pretax_income")), _f(base.get("income_tax"))
    if pt and it is not None and lo <= it / pt <= hi:
        return {"value": round(it / pt, 4), "note": "GAAP effective tax rate of the base year (estimate)."}
    return {"value": 0.21, "note": "US federal statutory rate (estimate): no tax effect reported."}


# ------------------------------------------------------------------ the layer on one case
def _row(st: dict[str, Any], part: str, key: str) -> list[float | None]:
    return list((st.get(part) or {}).get(key) or [])


def build(cfg: dict[str, Any] | None, st: dict[str, Any]) -> dict[str, Any] | None:
    """The non-GAAP reconciliation for one case's statements (``model3.project`` output), base year first.
    None when the layer is off or the statements are not the linked model's."""
    if not cfg or not cfg.get("use") or not st.get("periods"):
        return None
    cols: list[str] = list(st["periods"])
    n = len(cols)
    inc = st.get("income_statement") or {}
    rev = _row(st, "income_statement", "revenue")
    oi = _row(st, "income_statement", "operating_income")
    ni = _row(st, "income_statement", "net_income")
    shares = _row(st, "income_statement", "diluted_shares")
    gaap_eps = _row(st, "income_statement", "eps_diluted")
    sbc = _row(st, "income_statement", "sbc")
    amort = list(((st.get("schedules") or {}).get("intangibles") or {}).get("amortization") or [])
    if len(rev) != n or len(oi) != n or not inc:
        return None
    hist = {str(r.get("period")): r for r in cfg.get("history") or []}
    base_hist = hist.get(str(cols[0]).rstrip("A"))
    rate = _f((cfg.get("tax_rate") or {}).get("value")) or 0.0
    lines_out = []
    op_total = [0.0] * n
    below_total = [0.0] * n
    for c in cfg.get("lines") or []:
        vals: list[float | None] = [None] * n
        if base_hist:
            vals[0] = by_line(base_hist).get(c["line"], 0.0)
        for i in range(1, n):
            if not c.get("include", True):
                vals[i] = 0.0
                continue
            p = cols[i]
            v = _f((c.get("values") or {}).get(p))
            m = c.get("method")
            r = _f(rev[i]) or 0.0
            if m == "model_sbc":
                vals[i] = _f(sbc[i]) if i < len(sbc) else 0.0
            elif m == "model_amortization":
                share = v if v is not None else _amort_share(base_hist, c["line"], amort)
                vals[i] = (_f(amort[i]) or 0.0) * share if i < len(amort) else 0.0
            elif m == "pct_revenue":
                vals[i] = r * (v or 0.0)
            else:
                vals[i] = v or 0.0
        for i in range(n):
            x = vals[i] or 0.0
            if c.get("section") == "below":
                below_total[i] += x
            else:
                op_total[i] += x
        lines_out.append(
            {
                "line": c["line"],
                "label": c.get("label") or LABEL.get(c["line"], c["line"]),
                "section": c.get("section", "operating"),
                "values": [_r(v) for v in vals],
                "include": c.get("include", True),
            }
        )
    ng_oi: list[float | None] = []
    margin: list[float | None] = []
    pretax: list[float | None] = []
    tax: list[float | None] = []
    ng_ni: list[float | None] = []
    eps: list[float | None] = []
    for i in range(n):
        if i == 0 and base_hist:
            ng_oi.append(_f(base_hist.get("non_gaap_operating_income")))
            t0 = by_line(base_hist).get("tax_effect")
            pretax.append(op_total[0] + below_total[0])
            tax.append(t0)
            ng_ni.append(_f(base_hist.get("non_gaap_net_income")))
            eps.append(_f(base_hist.get("non_gaap_eps")))
        elif i == 0:
            ng_oi.append(None)
            pretax.append(None)
            tax.append(None)
            ng_ni.append(None)
            eps.append(None)
        else:
            o = (_f(oi[i]) or 0.0) + op_total[i]
            pt = op_total[i] + below_total[i]
            t = -rate * pt
            nn = (_f(ni[i]) or 0.0) + pt + t
            sh = _f(shares[i]) if i < len(shares) else None
            ng_oi.append(o)
            pretax.append(pt)
            tax.append(t)
            ng_ni.append(nn)
            eps.append(nn / sh if sh else None)
        rv, o_i = _f(rev[i]), ng_oi[i]
        margin.append(o_i / rv if o_i is not None and rv else None)
    return {
        "basis": "non_gaap",
        "periods": cols,
        "lines": lines_out,
        "gaap_operating_income": [_r(v) for v in oi],
        "operating_income": [_r(v) for v in ng_oi],
        "operating_margin": [None if v is None else round(v, 4) for v in margin],
        "pretax_adjustments": [_r(v) for v in pretax],
        "tax_effect": [_r(v) for v in tax],
        "tax_rate": rate,
        "gaap_net_income": [_r(v) for v in ni],
        "net_income": [_r(v) for v in ng_ni],
        "gaap_eps": [_r(v) for v in gaap_eps],
        "eps": [_r(v) for v in eps],
        "diluted_shares": [_r(v) for v in shares],
        "base_source": (base_hist or {}).get("source") or {},
    }


def _amort_share(base_hist: dict[str, Any] | None, line: str, amort: list[Any]) -> float:
    """Share of the model's amortisation that is the company's acquired-intangibles add-back: the last
    reported add-back / the model's first forecast year (1.0 when either is missing)."""
    reported = by_line(base_hist).get(line) if base_hist else None
    first = _f(amort[1]) if len(amort) > 1 else None
    if reported and first:
        return reported / first
    return 1.0


def _r(v: Any) -> float | None:
    return round(float(v), 2) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def attach(statements: dict[str, Any], cfg: dict[str, Any] | None) -> None:
    """Add ``non_gaap`` to every case's statements (in place); remove it when the layer is off."""
    for st in statements.values():
        layer = build(cfg, st) if isinstance(st, dict) else None
        if layer is None:
            st.pop("non_gaap", None)
        else:
            st["non_gaap"] = layer


def eps_basis(cfg: dict[str, Any] | None) -> str:
    """Which EPS the valuation should use by default: the Street's basis when the layer exists."""
    if not cfg or not cfg.get("use"):
        return "gaap"
    street = (cfg.get("street") or {}).get("basis")
    if street in ("gaap", "non_gaap"):
        return str(street)
    return "non_gaap" if cfg.get("status") == "company" else "gaap"


def comparison_basis(forecast: dict[str, Any], street_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Which basis a report compares the model's earnings with the Street's on: ``{basis, layer, why}``.

    Non-GAAP only when the Stage 4 layer is on, the base case has a non-GAAP EPS forecast, and at least
    one Street source for the company quotes an earnings line on a non-GAAP basis (labelled as such:
    a figure whose basis is not stated never counts). Otherwise GAAP, the linked model's own basis."""
    from erw.engine import basis as bs

    cfg = (forecast.get("schedules") or {}).get("non_gaap") or {}
    st = (forecast.get("statements") or {}).get("base") or {}
    layer = st.get("non_gaap") if isinstance(st, dict) else None
    if not cfg.get("use") or not isinstance(layer, dict):
        return {"basis": bs.GAAP, "layer": {}, "why": "the Stage 4 non-GAAP layer is off"}
    periods = list(layer.get("periods") or [])
    eps = list(layer.get("eps") or [])
    if not any(_f(v) is not None for p, v in zip(periods, eps, strict=False) if not str(p).endswith("A")):
        return {"basis": bs.GAAP, "layer": {}, "why": "the non-GAAP layer has no EPS forecast"}
    rows = bs.clean([r for r in street_rows if isinstance(r, dict) and not r.get("peer")])
    if not any(
        r.get("basis") == bs.NON_GAAP and r.get("metric") in ("eps", "operating_margin") for r in rows
    ):
        return {
            "basis": bs.GAAP,
            "layer": layer,
            "why": "no Street source for the company quotes non-GAAP earnings",
        }
    return {
        "basis": bs.NON_GAAP,
        "layer": layer,
        "why": "the non-GAAP layer is on and the Street quotes non-GAAP earnings",
    }
