"""The SaaS template's sheet in the linked-model workbook (erw.engine.saas_model), as live formulas.

The "SaaS" sheet holds the revenue build the app uses for this company (an ARR bridge, net revenue
retention, current RPO coverage, customers x revenue per customer or subscription growth), the
subscription / services mix and its gross profit, capitalised software, billings and deferred revenue,
and free cash flow less stock compensation with the Rule of 40. The income statement's revenue and gross
profit read it, so changing a blue input on the Inputs sheet (NRR, new-logo ARR, conversion, ...) moves
the whole model as it does in the app. A measure the company does not report has no row.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from erw.engine import model3

SHEET = "SaaS"
PCT = "0.0%"
COUNT = "#,##0"
RATIO = "0.00"

Ref = Callable[[str, str, str], str]


def is_saas(base: dict[str, Any]) -> bool:
    return base.get("template") == "saas" and bool(base.get("saas"))


def revenue_built(base: dict[str, Any]) -> bool:
    """Revenue comes from the SaaS build (not the general revenue-growth line)."""
    return is_saas(base) and (base.get("saas") or {}).get("revenue_mode") != "total"


def gross_profit_built(base: dict[str, Any], drivers: dict[str, Any]) -> bool:
    return is_saas(base) and "subscription_gm" in drivers and bool((base.get("saas") or {}).get("mix"))


def add_saas_sheet(
    bk: Any, base: dict[str, Any], st: dict[str, Any], drivers: dict[str, Any], inp: Ref
) -> None:
    """Write the SaaS sheet into ``bk`` (an erw.export.model_sheets.Book whose IS / BS / CF / Schedules
    rows are registered or will be before ``bk.finish()``)."""
    s = base["saas"]
    mode, line_kind = s["revenue_mode"], s["revenue_line"]
    rev0 = float(base.get("revenue") or 0.0)
    mix = s.get("mix") or {}
    sub0 = float(mix.get("subscription") or 0.0) if mix else 0.0
    svc0 = float(mix.get("services") or 0.0) if mix else 0.0
    share = sub0 / rev0 if mix and rev0 else 1.0
    line0 = sub0 if line_kind == "sub" else rev0
    S = SHEET
    bk.wb.create_sheet(S)
    bk.header(S, f"SaaS: revenue build ({s.get('mode_label') or mode}), mix, billings and cash")

    def X(key: str, col: str) -> str:
        return str(bk.ref(key, col, S))

    def I(key: str, col: str) -> str:  # noqa: E743 - an input cell
        return inp(key, col, S)

    labels = mix.get("labels") or {}
    bk.section(S, f"Revenue build: {s.get('mode_label') or mode}")
    line_label = (
        f"Recurring revenue ({labels.get('sub')})" if line_kind == "sub" and labels.get("sub") else "Revenue"
    )
    arr = s.get("arr") or {}
    if mode == "arr" and arr.get("base") is not None:
        bk.line(S, "saas_arr_beg", "Beginning ARR", None, lambda c, p: f"={X('saas_arr_end', p)}")
        if "arr_nrr" in drivers:
            bk.line(
                S,
                "saas_arr_new",
                "+ New-logo ARR (beginning x new-logo %)",
                None,
                lambda c, p: f"={X('saas_arr_beg', c)}*{I('new_logo_pct', c)}",
            )
            if "arr_grr" in drivers:
                bk.line(
                    S,
                    "saas_arr_exp",
                    "+ Expansion (beginning x (NRR - GRR))",
                    None,
                    lambda c, p: f"={X('saas_arr_beg', c)}*({I('arr_nrr', c)}-{I('arr_grr', c)})",
                )
                bk.line(
                    S,
                    "saas_arr_churn",
                    "- Churn (beginning x (1 - GRR))",
                    None,
                    lambda c, p: f"={X('saas_arr_beg', c)}*(1-{I('arr_grr', c)})",
                )
            else:
                bk.line(
                    S,
                    "saas_arr_exp",
                    "+ Expansion, net of churn (beginning x (NRR - 1))",
                    None,
                    lambda c, p: f"={X('saas_arr_beg', c)}*({I('arr_nrr', c)}-1)",
                )
            end: Callable[[str, str], str] = lambda c, p: (  # noqa: E731
                f"={X('saas_arr_beg', c)}*{I('arr_nrr', c)}+{X('saas_arr_new', c)}"
            )
        else:
            end = lambda c, p: f"={X('saas_arr_beg', c)}*(1+{I('arr_growth', c)})"  # noqa: E731
        bk.line(S, "saas_arr_end", "Ending ARR", float(arr["base"]), end, total=True)
        bk.line(
            S,
            "saas_arr_net",
            "Net new ARR",
            None,
            lambda c, p: f"={X('saas_arr_end', c)}-{X('saas_arr_beg', c)}",
        )
        bk.line(
            S,
            "saas_line",
            f"{line_label} = average ARR x conversion",
            line0,
            lambda c, p: f"={I('arr_conversion', c)}*({X('saas_arr_beg', c)}+{X('saas_arr_end', c)})/2",
            total=True,
        )
    elif mode == "retention":
        bk.line(
            S,
            "saas_line",
            f"{line_label} = last year's x (NRR + new customers %)",
            line0,
            lambda c, p: f"={X('saas_line', p)}*({I('rev_nrr', c)}+{I('new_customer_pct', c)})",
            total=True,
        )
    elif mode == "crpo":
        crpo0 = float((s.get("crpo") or {}).get("base") or 0.0)
        bk.line(
            S,
            "saas_crpo",
            "Current RPO (year end)",
            crpo0,
            lambda c, p: f"={X('saas_crpo', p)}*(1+{I('crpo_growth', c)})",
        )
        bk.line(
            S,
            "saas_line",
            f"{line_label} = opening current RPO / coverage",
            line0,
            lambda c, p: (
                f"=IF({I('crpo_coverage', c)}>0,{X('saas_crpo', p)}/{I('crpo_coverage', c)},"
                f"{X('saas_line', p)})"
            ),
            total=True,
        )
    elif mode == "customers":
        cust = s.get("customers") or {}
        c0, c_prior = float(cust.get("base") or 0.0), cust.get("prior")
        avg0 = (c0 + float(c_prior)) / 2 if c_prior else c0
        bk.line(
            S,
            "saas_customers",
            "Customers (year end)",
            c0,
            lambda c, p: f"={X('saas_customers', p)}*(1+{I('customer_growth', c)})",
            COUNT,
        )
        bk.line(
            S,
            "saas_arpu",
            "Revenue per average customer ($M)",
            line0 / avg0 if avg0 else None,
            lambda c, p: f"={X('saas_arpu', p)}*(1+{I('arpu_growth', c)})",
            "#,##0.0000",
        )
        bk.line(
            S,
            "saas_line",
            f"{line_label} = average customers x revenue per customer",
            line0,
            lambda c, p: f"={X('saas_arpu', c)}*({X('saas_customers', p)}+{X('saas_customers', c)})/2",
            total=True,
        )
    elif mode == "subscription":
        bk.line(
            S,
            "saas_line",
            f"{line_label} = last year's x (1 + growth)",
            line0,
            lambda c, p: f"={X('saas_line', p)}*(1+{I('subscription_growth', c)})",
            total=True,
        )
    # the mix
    bk.section(S, "Revenue mix")
    built = mode != "total" and "saas_line" in bk.rows
    if built and line_kind == "sub":
        bk.line(
            S, "saas_sub", labels.get("sub") or "Subscription", sub0, lambda c, p: f"={X('saas_line', c)}"
        )
        bk.line(
            S,
            "saas_svc",
            labels.get("svc") or "Services and other",
            svc0,
            lambda c, p: f"={X('saas_svc', p)}*(1+{I('services_growth', c)})",
        )
        bk.line(
            S,
            "saas_revenue",
            "Total revenue (to the income statement)",
            rev0,
            lambda c, p: f"={X('saas_sub', c)}+{X('saas_svc', c)}",
            total=True,
        )
    else:
        src = "saas_line" if built else "revenue"  # total mode: the income statement's revenue line
        bk.line(S, "saas_revenue", "Total revenue", rev0, lambda c, p: f"={X(src, c)}", total=True)
        if mix:
            bk.constant("saas_sub_share", "Subscription share of revenue (base year)", share, PCT)
            sh = bk.const_ref("saas_sub_share", S)
            bk.line(
                S,
                "saas_sub",
                labels.get("sub") or "Subscription",
                sub0,
                lambda c, p: f"={X('saas_revenue', c)}*{sh}",
            )
            bk.line(
                S,
                "saas_svc",
                labels.get("svc") or "Services and other",
                svc0,
                lambda c, p: f"={X('saas_revenue', c)}*(1-{sh})",
            )
    bk.line(
        S,
        "saas_rev_growth",
        "Revenue growth",
        None,
        lambda c, p: f"={X('saas_revenue', c)}/{X('saas_revenue', p)}-1",
        PCT,
    )
    if gross_profit_built(base, drivers):
        bk.section(S, "Gross profit by type")
        bk.line(
            S,
            "saas_gp_sub",
            "Subscription gross profit",
            None,
            lambda c, p: f"={X('saas_sub', c)}*{I('subscription_gm', c)}",
        )
        bk.line(
            S,
            "saas_gp_svc",
            "Services gross profit",
            None,
            lambda c, p: f"={X('saas_svc', c)}*{I('services_gm', c)}",
        )
        bk.line(
            S,
            "saas_gross_profit",
            "Gross profit (to the income statement)",
            None,
            lambda c, p: f"={X('saas_gp_sub', c)}+{X('saas_gp_svc', c)}",
            total=True,
        )
    if "cap_software_pct" in drivers:
        bk.section(S, "Capitalised software (inside capex)")
        cap0 = (s.get("cap_software") or {}).get("base")
        bk.line(
            S,
            "saas_cap_software",
            "Capitalised software development",
            cap0,
            lambda c, p: f"={X('revenue', c)}*{I('cap_software_pct', c)}",
        )
    if model3.deferred_line(base):
        bk.section(S, "Billings and deferred revenue")
        bk.line(
            S,
            "saas_change_deferred",
            "Increase in current deferred revenue",
            None,
            lambda c, p: f"={X('deferred_revenue', c)}-{X('deferred_revenue', p)}",
        )
        bk.line(
            S,
            "saas_billings",
            "Billings (revenue + increase in deferred revenue)",
            None,
            lambda c, p: f"={X('revenue', c)}+{X('saas_change_deferred', c)}",
            total=True,
        )
    bk.section(S, "Free cash flow, stock compensation and the Rule of 40")
    bk.line(
        S,
        "saas_fcf",
        "Free cash flow (cash from operations - capex)",
        None,
        lambda c, p: f"={X('cash_from_operations', c)}+{X('cf_capex', c)}",
    )
    bk.line(
        S, "saas_fcf_margin", "FCF margin", None, lambda c, p: f"={X('saas_fcf', c)}/{X('revenue', c)}", PCT
    )
    bk.line(
        S,
        "saas_fcf_less_sbc",
        "FCF less stock-based compensation",
        None,
        lambda c, p: f"={X('saas_fcf', c)}-{X('sbc', c)}",
        total=True,
    )
    bk.line(
        S,
        "saas_rule_of_40",
        "Rule of 40 (revenue growth + FCF margin)",
        None,
        lambda c, p: f"={X('saas_rev_growth', c)}+{X('saas_fcf_margin', c)}",
        PCT,
    )
    bk.line(
        S,
        "saas_dilution",
        "Shares issued for SBC (SBC / share price, millions)",
        None,
        lambda c, p: f"={X('sh_issued', c)}" if "sh_issued" in bk.rows else "=0",
        "#,##0.0",
    )
    missing = s.get("not_reported") or []
    if missing:
        bk.section(S, "Not reported by the company, so not modelled or estimated")
        ws = bk.ws(S)
        for m in missing:
            r = bk.next_row[S]
            ws.cell(row=r, column=1, value=f"{m['item']}: {m['why']}")
            bk.next_row[S] = r + 1


# line key in the workbook -> SaaS block path in the app's statements (st["saas"]), for the consistency test
CHECK_MAP: dict[str, tuple[str, str]] = {
    "saas_arr_end": ("arr", "ending"),
    "saas_arr_beg": ("arr", "beginning"),
    "saas_arr_new": ("arr", "new"),
    "saas_arr_exp": ("arr", "expansion"),
    "saas_arr_churn": ("arr", "churn"),
    "saas_sub": ("revenue", "subscription"),
    "saas_svc": ("revenue", "services"),
    "saas_revenue": ("revenue", "total"),
    "saas_billings": ("billings", "billings"),
    "saas_fcf": ("cash", "fcf"),
    "saas_fcf_less_sbc": ("cash", "fcf_less_sbc"),
    "saas_rule_of_40": ("cash", "rule_of_40"),
}
