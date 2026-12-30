"""A bank's year in progress, set from its reported quarters (the bank forecast template).

The general and SaaS templates set the first forecast year from the reported quarters plus the rest of the
year (``erw.engine.quarters``). A bank's year has more than one line to set, and each is read the way bank
analysts read it:

* **net interest income**: the rest of the year at the latest quarter's run-rate. It follows the balance
  sheet and rates, so the latest quarter says more than last year's (the same for interest income and
  interest expense, which put the change on the yield or on the funding cost);
* **noninterest (fee) income and noninterest expense**: last year's quarter grown at the *median* of the
  reported quarters' growth. Both are seasonal, and one quarter with a one-off (a gain on a stake, a legal
  charge) must not be carried into the next one. That quarter is named, for the analyst to judge;
* **provision for credit losses**: the average of the reported quarters. It is lumpy, not seasonal;
* **loans and deposits**: the latest quarter-end balance, then the default growth pace for what is left of
  the year.

A line is used only when every quarter of the year so far is approved in Stage 3; one that is not is listed
in ``missing`` and its driver keeps the annual default. Nothing is estimated in its place. Accepted guidance
for a line wins over its rule.

:func:`current_year` builds the block, :func:`apply_current_year` writes the template's drivers so that the
model gives those figures: volumes first, then the yields and funding costs that give the interest, the fee
growth, the efficiency ratio and the charge-offs or credit cost.
"""

from __future__ import annotations

from typing import Any

from erw.engine import bank_model as bm
from erw.engine import calibration, driver_tree, quarters

NII, FEES = "net_interest_income", "noninterest_income"
EXPENSE, PROVISION = "noninterest_expense", "provision_credit_losses"
INTEREST_IN, INTEREST_OUT = "interest_income", "interest_expense"
# line -> (label, rule for the remaining quarters)
LINES: dict[str, tuple[str, str]] = {
    NII: ("Net interest income", quarters.RUN_RATE),
    FEES: ("Noninterest income", quarters.MEDIAN_GROWTH),
    EXPENSE: ("Noninterest expense", quarters.MEDIAN_GROWTH),
    PROVISION: ("Provision for credit losses", quarters.AVERAGE),
    INTEREST_IN: ("Interest income", quarters.RUN_RATE),
    INTEREST_OUT: ("Interest expense", quarters.RUN_RATE),
}
TIE = 0.005  # interest income less interest expense must give net interest income within this
ASSET_YIELDS = ("asset_yield", "loan_yield", "other_yield")
FUNDING_COSTS = ("deposit_cost", "funding_cost", "cost_of_funds")


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# ------------------------------------------------------------------ the block
def current_year(facts: list[dict[str, Any]], base: dict[str, Any], fy_ends: list[str]) -> dict[str, Any]:
    """``{"parts": {NII, fees}, "lines": {...}, "balances": {...}, "fee_lines": {...}, "missing": [...]}``
    for the first forecast year. ``parts`` is empty when net interest income or fees cannot be read by
    quarter: their sum is the bank's revenue, and half of it is not a year."""
    fy = int(str(base["periods"][0])[2:6])
    lines: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    for key, (label, rule) in LINES.items():
        block, why = _line(facts, key, label, rule, fy_ends, fy)
        if block is None:
            missing.append(f"{label} ({why})")
        else:
            lines[key] = block
    done = max((len(b["quarters"]) for b in lines.values()), default=0)
    for key in [k for k, b in lines.items() if len(b["quarters"]) < done]:
        missing.append(f"{LINES[key][0]} (not reported for every quarter of FY{fy} so far)")
        del lines[key]
    if INTEREST_IN in lines and INTEREST_OUT in lines and NII in lines:
        for q, v in lines[NII]["quarters"].items():
            net = lines[INTEREST_IN]["quarters"][q] - lines[INTEREST_OUT]["quarters"][q]
            if abs(net - v) > TIE * abs(v):
                missing.append(
                    f"Interest income and expense (their difference in {q}, {net:,.0f}, is not net interest "
                    f"income of {v:,.0f})"
                )
                del lines[INTEREST_IN], lines[INTEREST_OUT]
                break
    balances, no_balance = _balances(facts, fy_ends, fy, done)
    missing += no_balance
    parts = {k: lines.pop(k) for k in (NII, FEES)} if NII in lines and FEES in lines else {}
    return {
        "parts": parts,
        "lines": lines,
        "balances": balances,
        "fee_lines": _fee_lines(facts, base, fy_ends, parts.get(FEES) or {}),
        "missing": missing,
    }


def _line(
    facts: list[dict[str, Any]], key: str, label: str, rule: str, fy_ends: list[str], fy: int
) -> tuple[dict[str, Any] | None, str]:
    rows = quarters.line_facts(facts, key)
    if not rows:
        return None, "not in Stage 3"
    q = quarters.quarterly(rows, key, fy_ends)
    this = {k: v for k, v in q.items() if quarters.qkey(k)[0] == fy and quarters.qkey(k)[1] < 4}
    if not this:
        return None, f"no quarter of FY{fy} in Stage 3"
    if sorted(quarters.qkey(k)[1] for k in this) != list(range(1, len(this) + 1)):
        return None, f"FY{fy} quarters reported out of sequence: {', '.join(sorted(this))}"
    mismatch = quarters.basis_check(rows, key, fy_ends)
    if mismatch:
        return None, mismatch
    prior = {k: v for k, v in q.items() if quarters.qkey(k)[0] == fy - 1}
    return {
        "line": key,
        "label": label,
        "fy": f"FY{fy}",
        "period": f"FY{fy}E",
        "rule": rule,
        "quarters": {k: v["value"] for k, v in this.items()},
        "prior": {k: v["value"] for k, v in prior.items()},
        "older": {k: v["value"] for k, v in q.items() if quarters.qkey(k)[0] < fy - 1},
        "sources": {k: v.get("source", "") for k, v in {**this, **prior}.items()},
        "apply": True,
    }, ""


def _balances(
    facts: list[dict[str, Any]], fy_ends: list[str], fy: int, done: int
) -> tuple[dict[str, Any], list[str]]:
    """Loans (gross of the allowance), the allowance and deposits at the latest reported quarter end."""
    if not done:
        return {}, []
    label = quarters.qlabel(done, fy)
    at = {
        key: quarters.balances_at(quarters.line_facts(facts, key), key, fy_ends).get(label)
        for key in ("loans", "loan_allowance", "deposits")
    }
    out: dict[str, Any] = {"quarter": label, "done": done}
    missing = []
    if at["loans"] is not None:
        out["loans_gross"] = round(at["loans"] + (at["loan_allowance"] or 0.0), 4)
        if at["loan_allowance"] is not None:
            out["allowance"] = at["loan_allowance"]
    else:
        missing.append(f"Loans (no balance at the end of {label} in Stage 3)")
    if at["deposits"] is not None:
        out["deposits"] = at["deposits"]
    else:
        missing.append(f"Deposits (no balance at the end of {label} in Stage 3)")
    return (out if len(out) > 2 else {}), missing


def _fee_lines(
    facts: list[dict[str, Any]], base: dict[str, Any], fy_ends: list[str], fees: dict[str, Any]
) -> dict[str, dict[str, float]]:
    """The bank's own fee lines by quarter, only when every line has every quarter of the year so far."""
    out: dict[str, dict[str, float]] = {}
    for x in (base.get("bank") or {}).get("fee_lines") or []:
        line_id = str(x["line_id"])
        q = quarters.quarterly(quarters.line_facts(facts, line_id), line_id, fy_ends)
        got = {k: float(q[k]["value"]) for k in fees.get("quarters") or {} if k in q}
        if len(got) < len(fees.get("quarters") or {}):
            return {}
        out[line_id] = got
    return out


def revenue_quarters(parts: dict[str, Any], which: str) -> dict[str, float]:
    """Net interest income + fees by quarter: the template's revenue, on one basis for quarters and years."""
    a, b = (parts[k].get(which) or {} for k in (NII, FEES))
    return {q: round(a[q] + b[q], 4) for q in a if q in b}


# ------------------------------------------------------------------ the drivers
def apply_current_year(
    base: dict[str, Any],
    rows: list[dict[str, Any]],
    block: dict[str, Any],
    guidance: list[dict[str, Any]] | None = None,
    rates: dict[str, Any] | None = None,
    capital: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Assumption rows with the first forecast year of each case set so the model gives the year to date
    plus the rest of the year. The first time a row is set its later years follow, as in the other
    templates: growth glides back to the default path, and a yield, a funding cost or the reserve ratio
    keeps the level shown so far (each case at its own distance from the base). Charge-offs and the
    efficiency ratio keep their later years: one is a through-the-cycle average, the other already starts
    from the latest twelve months. After that only the first year is reset."""
    if not block.get("apply") or not block.get("parts") or not block.get("quarters"):
        return rows
    periods = list(base["periods"])
    by: dict[str, dict[str, dict[str, float]]] = {}
    for r in rows:
        by.setdefault(r["case"], {})[r["driver"]] = dict(r.get("values") or {})
    got = {
        case: _solve(base, d, block, guidance, rates or {}, capital, case)
        for case, d in by.items()
        if bm.can_project(base, d)
    }
    base_got, base_old = got.get("base") or {}, by.get("base") or {}
    out = []
    for r in rows:
        new = (got.get(r["case"]) or {}).get(r["driver"])
        if new is None:
            out.append(r)
            continue
        value, how, fee_delta = new
        r = dict(r)
        driver, vals = r["driver"], dict(r.get("values") or {})
        old = _f(vals.get(periods[0]))
        first_time = not str(r.get("method") or "").startswith(driver_tree.CURRENT_METHOD)
        vals[periods[0]] = value
        tail = ""
        if first_time and old is not None and len(periods) > 1:
            b_old = _f((base_old.get(driver) or {}).get(periods[0]))
            b_new = base_got.get(driver)
            if driver in (*ASSET_YIELDS, *FUNDING_COSTS, "nim", "reserve_ratio"):
                delta = b_new[0] - b_old if b_new and b_old is not None else value - old
                for p in periods[1:]:
                    v = _f(vals.get(p))
                    if v is not None and abs(v - old) < 1e-9:  # still at the flat default
                        vals[p] = round(max(v + delta, 0.0), 6)
                tail = " Later years keep that level."
            elif driver in ("loan_growth", "deposit_growth") or fee_delta is not None:
                if fee_delta is None:
                    delta = b_new[0] - b_old if b_new and b_old is not None else value - old
                else:  # fees: the growth without the one-offs is what later years glide from
                    delta = fee_delta
                vals = calibration.glide(vals, periods, delta)
                tail = f" Later years glide back to the default path by {periods[-1]}."
        r["values"] = vals
        r["method"] = f"{driver_tree.CURRENT_METHOD}: {how}"
        now = f"{periods[0]} is set by the quarters reported so far ({how}).{tail}"
        why = str(r.get("outlier_justification") or "").strip()
        if not why:
            r["outlier_justification"] = now
        elif first_time and now not in why:
            r["outlier_justification"] = f"{why.rstrip('.')}. {now}"
        out.append(r)
    return out


Got = dict[str, tuple[float, str, float | None]]  # driver -> (value, how, what later fee growth moves by)


def _solve(
    base: dict[str, Any],
    drivers: dict[str, dict[str, float]],
    block: dict[str, Any],
    guidance: list[dict[str, Any]] | None,
    rates: dict[str, Any],
    capital: dict[str, Any] | None,
    case: str,
) -> Got:
    est = quarters.estimate(block, guidance, case)
    parts = (est or {}).get("parts") or {}
    if not parts or any(_f((parts.get(k) or {}).get("total")) is None for k in (NII, FEES)):
        return {}
    bank_block = block.get("bank") or {}
    p, n = base["periods"][0], len(base["periods"])
    prev = bm.opening_year(base, capital)
    d = {k: dict(v) for k, v in drivers.items()}
    got: Got = {}

    def put(driver: str, value: float, how: str, fee_delta: float | None = None) -> None:
        if driver in d:
            was = _f((drivers.get(driver) or {}).get(p))
            if was is not None and abs(value - was) < 1e-7:  # set before: a recalculation changes nothing
                value = was
            d[driver][p] = value
            got[driver] = (round(value, 8), how, fee_delta)

    # costs and provisions are the same in every case: the cases differ in the revenue of what is left
    lines = {
        k: e
        for k, b in (bank_block.get("lines") or {}).items()
        if (e := quarters.estimate({**b, "apply": True}, guidance, "base")) and _f(e.get("total")) is not None
    }
    # 1. volumes
    bal = bank_block.get("balances") or {}
    left = (4 - int(bal.get("done") or 0)) / 4
    for key, driver in (("loans_gross", "loan_growth"), ("deposits", "deposit_growth")):
        level, open_ = _f(bal.get(key)), _f(prev.get(key))
        if level is None or not open_:
            continue
        pace = _pace(driver, rates, case, n)
        what = "loans" if key == "loans_gross" else "deposits"
        put(
            driver,
            level / open_ * (1 + pace) ** left - 1,
            f"{what} of {level:,.0f} at the end of {bal['quarter']} ({level / open_ - 1:+.1%} since the "
            f"fiscal year end), then {pace:+.1%} a year for the rest of the year",
        )
    if bm.credit_mode(base) == "reserve" and _f(bal.get("allowance")) is not None and bal.get("loans_gross"):
        put(
            "reserve_ratio",
            float(bal["allowance"]) / float(bal["loans_gross"]),
            f"the allowance at the end of {bal['quarter']}",
        )
    y = bm.project_year(base, d, p, prev, capital)
    # 2. net interest income: the yields and funding costs, or the margin
    nii = float(parts[NII]["total"])
    how_nii = f"net interest income {parts[NII]['method']}"
    if bm.spread_mode(base):
        paid = lines.get(INTEREST_OUT) if INTEREST_IN in lines else None
        cost = float(paid["total"]) if paid else y["interest_expense"]
        if paid and y["interest_expense"] > 0:
            for k in FUNDING_COSTS:
                if k in d:
                    put(k, d[k][p] * cost / y["interest_expense"], f"interest expense {paid['method']}")
        if y["interest_income"] > 0:
            for k in ASSET_YIELDS:
                if k in d and k in bm.yield_keys(base):
                    put(k, d[k][p] * (nii + cost) / y["interest_income"], how_nii)
    elif y["avg_earning_assets"] > 0:
        put("nim", nii / y["avg_earning_assets"], how_nii)
    # 3. fees
    fees = float(parts[FEES]["total"])
    _put_fees(base, d, p, prev, fees, parts[FEES], bank_block, put)
    # 4. costs
    if EXPENSE in lines and nii + fees > 0:
        e = lines[EXPENSE]
        put(
            "efficiency_ratio",
            float(e["total"]) / (nii + fees),
            f"noninterest expense {e['method']}, over revenue of {nii + fees:,.0f}",
        )
    # 5. credit
    if PROVISION in lines and y["avg_loans"] > 0:
        prov, how = float(lines[PROVISION]["total"]), f"provision {lines[PROVISION]['method']}"
        if bm.credit_mode(base) == "reserve":
            build = y["allowance"] - prev["allowance"]
            if prov - build >= 0:
                put("nco_rate", (prov - build) / y["avg_loans"], f"{how}, less the change in the allowance")
            else:  # a release larger than charge-offs: the allowance takes it, charge-offs are not negative
                put("nco_rate", 0.0, how)
                put("reserve_ratio", max(prov + prev["allowance"], 0.0) / y["loans_gross"], how)
        else:
            put("credit_cost", prov / y["avg_loans"], how)
    return got


def _pace(driver: str, rates: dict[str, Any], case: str, n: int) -> float:
    """The default path's first-year growth for a case, from history (not from the row, which this sets)."""
    from erw.engine import forecast as fc

    g0, _ = bm.first_growth(rates, driver)
    spread = float(fc.revenue_spread(rates)["value"])
    return bm._path(g0, n)[0] + driver_tree.case_shift(case, 0, n, spread)


def _put_fees(
    base: dict[str, Any],
    d: dict[str, dict[str, float]],
    p: str,
    prev: dict[str, float],
    total: float,
    est: dict[str, Any],
    bank_block: dict[str, Any],
    put: Any,
) -> None:
    """Fee growth that gives the year's fee income: each of the bank's lines from its own quarters, the rest
    of the year in the latest quarter's mix; one common factor when the lines are not reported by quarter."""
    how = f"noninterest income {est['method']}"
    lines = [x for x in (base.get("bank") or {}).get("fee_lines") or [] if float(x["value"])]
    keys = {str(x["line_id"]): f"{bm.FEE_PREFIX}{x['line_id']}" for x in lines}
    fees0 = _f(prev.get("fee_income")) or 0.0
    median = _f(est.get("underlying"))
    if not lines or not all(k in d for k in keys.values()):
        if fees0 > 0:
            old = _f((d.get("fee_growth") or {}).get(p))
            put("fee_growth", total / fees0 - 1, how, median - old if None not in (median, old) else None)  # type: ignore[operator]
        return
    base_sum = sum(float(x["value"]) for x in lines)
    was = sum(float(x["value"]) * (1 + d[keys[str(x["line_id"])]][p]) for x in lines)
    delta = median - (was / base_sum - 1) if median is not None and base_sum > 0 else None
    by_q = bank_block.get("fee_lines") or {}
    level: dict[str, float] = {}
    if by_q and set(by_q) >= set(keys):
        latest = max(est["reported"], key=quarters.qkey)
        ytd = {i: sum(by_q[i].values()) for i in keys}
        mix = {i: by_q[i][latest] for i in keys}
        whole = sum(mix.values())
        if whole > 0:
            rest = total - sum(ytd.values())
            level = {i: ytd[i] + rest * mix[i] / whole for i in keys}
    if not level and was > 0:
        level = {
            str(x["line_id"]): float(x["value"]) * (1 + d[keys[str(x["line_id"])]][p]) * total / was
            for x in lines
        }
    for x in lines:
        i = str(x["line_id"])
        if i in level:
            put(keys[i], level[i] / float(x["value"]) - 1, how, delta)


__all__ = ["LINES", "apply_current_year", "current_year", "revenue_quarters"]
