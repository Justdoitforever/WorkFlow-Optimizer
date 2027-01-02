"""The retail template's sheet in the linked-model workbook (erw.engine.retail_model), as live formulas.

The "Retail" sheet builds sales on 52-week years (comparable sales, then new stores and everything else),
adds the 53rd week in the years that have one, adds membership, credit and other income, and works out the
gross margin and the fixed-cost leverage. The income statement reads revenue, gross margin and the cost
factor from it, so changing a blue input (a segment's comparable sales, net new stores, the fixed cost
share) moves the whole model as it does in the app. What the company does not disclose has no row.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from erw.engine import retail_model as rm

SHEET = "Retail"
PCT = "0.0%"
COUNT = "#,##0"
FACTOR = "0.0000"

Ref = Callable[[str, str, str], str]


def is_retail(base: dict[str, Any]) -> bool:
    return rm.is_retail(base)


def add_retail_sheet(bk: Any, base: dict[str, Any], drivers: dict[str, Any], inp: Ref) -> None:
    """Write the sheet into ``bk`` (an erw.export.model_sheets.Book) before ``bk.finish()``."""
    b = base["retail"]
    S, mode, cal = SHEET, b["mode"], b["calendar"]
    fy0 = f"FY{b['fy_end'][:4]}"
    w0 = float(cal["extra"].get(fy0, 0.0))
    sales0, other0 = float(b["sales"][fy0]), float(b["other_income"].get(fy0, 0.0))
    under0 = sales0 / (1 + w0)
    first = bk.cols[0]
    bk.wb.create_sheet(S)
    bk.header(S, f"Retail: sales build. {rm.MODES[mode]}")

    def X(key: str, col: str) -> str:
        return str(bk.ref(key, col, S))

    def I(key: str, col: str) -> str:  # noqa: E743 - an input cell
        return inp(key, col, S)

    bk.section(S, "Existing and new stores, 52-week years")
    if mode == "segments":
        segs = b["segments"]
        keys = [s["id"] for s in segs]
        for s in segs:
            comp = f"{I(rm.COMP + s['id'], '{c}')}+" if s["comp"] else ""
            bk.line(
                S,
                f"rt_seg:{s['id']}",
                f"{s['label']}: sales = last year's x (1 + growth)",
                float(s["sales"][fy0]) / (1 + w0),
                lambda c, p, k=s["id"], comp=comp: (
                    f"={X(f'rt_seg:{k}', p)}*(1+{comp.replace('{c}', c)}{I(rm.OTHER + k, c)})"
                ),
            )
        bk.line(
            S,
            "rt_gap",
            "Rounding between the segments and net sales (held)",
            under0 - sum(float(s["sales"][fy0]) / (1 + w0) for s in segs),
            lambda c, p: f"={X('rt_gap', p)}",
        )
        with_comp = [s["id"] for s in segs if s["comp"]]
        bk.line(
            S,
            "rt_comp",
            "Comparable sales growth (weighted by last year's sales)",
            b["comp"].get(fy0),
            lambda c, p: (
                "=("
                + "+".join(f"{X(f'rt_seg:{k}', p)}*{I(rm.COMP + k, c)}" for k in with_comp)
                + ")/("
                + "+".join(X(f"rt_seg:{k}", p) for k in with_comp)
                + ")"
            ),
            PCT,
        )
        bk.line(
            S,
            "rt_under",
            "Net sales, 52 weeks",
            under0,
            lambda c, p: "=" + "+".join(X(f"rt_seg:{k}", c) for k in keys) + f"+{X('rt_gap', c)}",
            total=True,
        )
    else:
        bk.line(
            S,
            "rt_comp",
            "Comparable sales growth",
            b["comp"].get(fy0),
            lambda c, p: f"={I('comp_sales', c)}",
            PCT,
        )
        if mode == "stores":
            hist = list(b["stores"].values())
            bk.line(
                S,
                "rt_stores",
                "Stores, year end",
                hist[-1],
                lambda c, p: f"=MAX({X('rt_stores', p)}+{I('net_new_stores', c)},0)",
                COUNT,
            )
            bk.line(
                S,
                "rt_stores_avg",
                "Stores, average",
                (hist[-1] + hist[-2]) / 2,
                lambda c, p: f"=({X('rt_stores', c)}+{X('rt_stores', p)})/2",
                COUNT,
            )
            bk.line(
                S,
                "rt_add",
                "Growth from new stores (growth in average stores x productivity)",
                None,
                lambda c, p: (
                    f"=({X('rt_stores_avg', c)}/{X('rt_stores_avg', p)}-1)*{I('new_store_productivity', c)}"
                ),
                PCT,
            )
        else:
            bk.line(
                S,
                "rt_add",
                "Growth from new stores and everything else",
                None,
                lambda c, p: f"={I('noncomp_growth', c)}",
                PCT,
            )
        bk.line(
            S,
            "rt_comp_dollars",
            "+ Comparable sales",
            None,
            lambda c, p: f"={X('rt_under', p)}*{X('rt_comp', c)}",
        )
        bk.line(
            S,
            "rt_new_dollars",
            "+ New stores and everything else",
            None,
            lambda c, p: f"={X('rt_under', p)}*{X('rt_add', c)}",
        )
        bk.line(
            S,
            "rt_under",
            "Net sales, 52 weeks",
            under0,
            lambda c, p: f"={X('rt_under', p)}+{X('rt_comp_dollars', c)}+{X('rt_new_dollars', c)}",
            total=True,
        )
    bk.section(S, f"The 53rd week (fiscal year ends {cal['rule'] or 'on a calendar date'})")
    n = len(bk.cols)
    bk.line(
        S,
        "rt_week_share",
        "53rd week as a share of 52-week sales",
        w0,
        None,
        "0.00%",
        values=(list(cal["ahead_share"]) + [0.0] * n)[:n],
    )
    bk.line(
        S,
        "rt_week",
        "+ 53rd week",
        sales0 - under0,
        lambda c, p: f"={X('rt_under', c)}*{X('rt_week_share', c)}",
    )
    bk.line(
        S,
        "rt_sales",
        "Net sales",
        sales0,
        lambda c, p: f"={X('rt_under', c)}+{X('rt_week', c)}",
        total=True,
    )
    if b["streams"]:
        names = ", ".join(rm.STREAMS[k] for k in b["streams"])
        bk.line(
            S,
            "rt_other",
            f"{names} (no cost of goods)",
            other0,
            lambda c, p: f"={X('rt_other', p)}*(1+{I('other_income_growth', c)})",
        )
    bk.line(
        S,
        "rt_revenue",
        "Total revenue (to the income statement)",
        sales0 + other0,
        lambda c, p: f"={X('rt_sales', c)}" + (f"+{X('rt_other', c)}" if b["streams"] else ""),
        total=True,
    )
    bk.section(S, "Margins")
    reported = bool(b.get("first_year_reported"))
    if "gross_margin" in drivers:
        if b["streams"]:
            bk.line(
                S,
                "rt_share",
                "Other income % revenue",
                other0 / (sales0 + other0),
                lambda c, p: f"={X('rt_other', c)}/{X('rt_revenue', c)}",
                PCT,
            )
            at = first if reported else "B"
            bk.line(
                S,
                "rt_mix",
                "Gross margin from a larger share of other income",
                None,
                lambda c, p: (
                    f"=(1-{I('gross_margin', c)})*({X('rt_share', c)}-{X('rt_share', '$' + at)})"
                    f"/(1-{X('rt_share', '$' + at)})"
                ),
                "0.00%",
            )
        bk.line(
            S,
            "rt_gm",
            "Gross margin (to the income statement)",
            None,
            lambda c, p: f"={I('gross_margin', c)}" + (f"+{X('rt_mix', c)}" if b["streams"] else ""),
            PCT,
            total=True,
        )
    bk.line(
        S,
        "rt_lev",
        "Cost factor: fixed cost share x (leverage point - comparable sales), cumulative",
        1.0,
        lambda c, p: (
            f"={X('rt_lev', p)}"
            if reported and c == first
            else f"={X('rt_lev', p)}*(1+{I('fixed_cost_share', c)}"
            f"*({I('leverage_point', c)}-{X('rt_comp', c)}))"
        ),
        FACTOR,
    )
    sq = b["sqft"].get(fy0)
    if mode == "stores" and sq:
        bk.section(S, "Productivity")
        per = float(sq) / list(b["stores"].values())[-1]
        bk.constant("rt_sqft_store", "Square feet per store (millions, last year, held)", per, "0.00000")
        bk.line(
            S,
            "rt_sqft",
            f"{b['sqft_kind'].capitalize()} square feet (millions)",
            float(sq),
            lambda c, p: f"={X('rt_stores', c)}*{bk.const_ref('rt_sqft_store', S)}",
            "#,##0.0",
        )
        bk.line(
            S,
            "rt_sales_sqft",
            "Sales per square foot ($)",
            sales0 / float(sq),
            lambda c, p: f"={X('rt_sales', c)}/{X('rt_sqft', c)}",
            "#,##0",
        )
    notes = [
        f"Comparable sales {b['comp_from']}. Online orders are inside comparable sales and are not "
        "added again.",
        *([b["leases"]["text"]] if (b.get("leases") or {}).get("text") else []),
        *(f"Left out: {x['what']}: {x['why']}." for x in b["excluded"]),
    ]
    bk.section(S, "Basis and what is left out")
    for text in notes:
        r = bk.next_row[S]
        bk.ws(S).cell(row=r, column=1, value=text)
        bk.next_row[S] = r + 1


# line key in the workbook -> row of the app's ``st["retail"]`` block, for the consistency test
CHECK_MAP = {
    "rt_sales": "sales",
    "rt_other": "other_income",
    "rt_comp": "comp",
    "rt_week": "week",
    "rt_stores": "stores",
    "rt_lev": "leverage",
    "rt_sales_sqft": "sales_per_sqft",
}
