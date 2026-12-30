"""Enterprise value -> equity value bridge items and diluted shares from SEC XBRL company facts (free).

Each item carries the XBRL tag, the balance-sheet date, the form, the accession number and the filing
date, so the page can say exactly where it came from. Cash and debt are not repeated here: they come from
the Stage 4 linked model (``statements[case].valuation``), which already reads them from the filings.

Items (latest 10-K or 10-Q balance sheet):

* finance leases (subtracted: debt-like);
* operating leases (listed, not subtracted by default: US GAAP EBITDA is after operating lease cost, so
  subtracting the liability as well double-counts unless the lease cost is added back);
* noncontrolling (minority) interests, subtracted;
* equity-method and other non-operating equity investments, added;
* unfunded pension and post-retirement obligations, subtracted (pre-tax, as reported);
* preferred stock, subtracted.

Dilution by the treasury-stock method: basic shares (cover page) + unvested RSUs/PSUs + in-the-money
options x (1 - strike / price). Stock-based compensation as a share of market value gives the yearly
dilution SBC adds if it is not bought back.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from erw.ingest import share_splits as ss
from erw.ingest.sec import ARCHIVE_URL

BS_FORMS = ("10-K", "10-Q", "10-K/A", "10-Q/A", "20-F", "40-F")
M = 1e6
SBA = "ShareBasedCompensationArrangementByShareBasedPaymentAward"


@dataclass(frozen=True)
class Spec:
    key: str
    label: str
    tags: tuple[str, ...]
    sign: str  # + adds to equity, - subtracts
    include: bool = True
    note: str = ""


SPECS: tuple[Spec, ...] = (
    Spec(
        "finance_leases",
        "Finance lease liabilities",
        ("FinanceLeaseLiability",),
        "-",
        note="Debt-like: subtracted.",
    ),
    Spec(
        "operating_leases",
        "Operating lease liabilities",
        ("OperatingLeaseLiability",),
        "-",
        include=False,
        note="Not subtracted by default: US GAAP EBITDA is after operating lease cost. Include it only "
        "if you add lease cost back to EBITDA.",
    ),
    Spec(
        "minorities",
        "Noncontrolling (minority) interests",
        ("MinorityInterest", "RedeemableNoncontrollingInterestEquityCarryingAmount"),
        "-",
        note="The share of consolidated value that belongs to others.",
    ),
    Spec(
        "equity_investments",
        "Equity-method and non-marketable equity investments",
        (
            "EquityMethodInvestments",
            "EquitySecuritiesWithoutReadilyDeterminableFairValueAmount",
            "LongTermInvestments",
        ),
        "+",
        note="Non-operating assets whose income is not in EBITDA: added.",
    ),
    Spec(
        "pension",
        "Unfunded pension and post-retirement obligations",
        (
            "DefinedBenefitPlanAmountsRecognizedInBalanceSheet",
            "PensionAndOtherPostretirementDefinedBenefitPlansLiabilitiesNoncurrent",
            "DefinedBenefitPensionPlanLiabilitiesNoncurrent",
        ),
        "-",
        note="Pre-tax as reported; some brokers tax-effect it.",
    ),
    Spec(
        "preferred",
        "Preferred stock",
        (
            "PreferredStockValue",
            "PreferredStockValueOutstanding",
            "PreferredStockIncludingAdditionalPaidInCapital",
        ),
        "-",
        note="Senior to common equity.",
    ),
)


def _facts(cf: dict[str, Any], tag: str, unit: str = "USD") -> list[dict[str, Any]]:
    for ns in ("us-gaap", "dei"):
        node = (cf.get("facts") or {}).get(ns, {}).get(tag)
        if node:
            return [dict(r, _tag=f"{ns}:{tag}") for r in (node.get("units") or {}).get(unit) or []]
    return []


MAX_AGE_DAYS = 400  # a balance older than this vs the latest balance sheet is stale (tag no longer used)


def balance_date(cf: dict[str, Any]) -> str:
    """The latest balance-sheet date the company reported (total assets)."""
    ends = [r.get("end", "") for r in _facts(cf, "Assets") if r.get("form") in BS_FORMS]
    return max(ends) if ends else ""


def _fresh(end: str, ref: str) -> bool:
    if not ref or not end:
        return True
    try:
        return (date.fromisoformat(ref[:10]) - date.fromisoformat(end[:10])).days <= MAX_AGE_DAYS
    except ValueError:
        return True


def latest(cf: dict[str, Any], tags: tuple[str, ...], unit: str = "USD") -> dict[str, Any] | None:
    """The newest balance-sheet (instant) value across ``tags`` from a 10-K/10-Q, ignoring tags the
    company stopped using (older than ``MAX_AGE_DAYS`` before its latest balance sheet); the first tag
    wins on a tie, so list the most specific tag first."""
    best: dict[str, Any] | None = None
    ref = balance_date(cf)
    for rank, tag in enumerate(tags):
        for r in _facts(cf, tag, unit):
            if r.get("form") not in BS_FORMS or "start" in r or r.get("val") is None:
                continue
            if not _fresh(str(r.get("end", "")), ref):
                continue
            key = (r.get("end", ""), r.get("filed", ""), -rank)
            if best is None or key > (best.get("end", ""), best.get("filed", ""), best["_rank"]):
                best = dict(r, _rank=-rank)
    return best


def _source(r: dict[str, Any], cik: str) -> dict[str, Any]:
    accn = str(r.get("accn") or "")
    return {
        "source": f"SEC XBRL {r.get('_tag')}, {r.get('form')} filed {r.get('filed')}",
        "period": r.get("end", ""),
        "form": r.get("form", ""),
        "accn": accn,
        "url": ARCHIVE_URL.format(cik_int=int(cik), accn_nodash=accn.replace("-", ""), doc="")
        if cik and accn
        else "",
    }


def leases_in_debt(cf: dict[str, Any]) -> bool:
    """The company's debt is read from a line that includes finance leases (it files no debt line without
    them at its latest balance sheet), so the lease liability must not be subtracted again."""
    from erw.ingest.xbrl import LEASED_DEBT

    ref = balance_date(cf)
    plain = latest(cf, ("LongTermDebt", "LongTermDebtNoncurrent"))
    leased = latest(cf, (LEASED_DEBT,))
    return bool(
        leased
        and _fresh(str(leased.get("end", "")), ref)
        and (plain is None or str(plain.get("end", "")) < str(leased.get("end", "")))
    )


def bridge_items(cf: dict[str, Any], cik: str = "") -> list[dict[str, Any]]:
    """Bridge items found in the filings ($ millions), each with its source; items the company does not
    report are left out (not shown as zero)."""
    cik = cik or str(cf.get("cik") or "")
    out = []
    for s in SPECS:
        r = latest(cf, s.tags)
        if r is None or not r.get("val"):
            continue
        v, sign, label = float(r["val"]) / M, s.sign, s.label
        include, note = s.include, s.note
        if s.key == "finance_leases" and leases_in_debt(cf):
            include, note = False, "Not subtracted: the filed long-term debt line already includes them."
        if str(r.get("_tag", "")).endswith("AmountsRecognizedInBalanceSheet"):
            # net funded status: negative = deficit (subtract), positive = surplus (add)
            sign, label = ("-", s.label) if v < 0 else ("+", "Pension surplus")
            v = abs(v)
        out.append(
            {
                "key": s.key,
                "label": label,
                "value": round(v, 3),
                "sign": sign,
                "include": include,
                "note": note,
                **_source(r, cik),
            }
        )
    return out


def dilution(cf: dict[str, Any], price: float | None, cik: str = "") -> dict[str, Any]:
    """Treasury-stock-method diluted shares (millions) with each input's source."""
    cik = cik or str(cf.get("cik") or "")
    basic = latest(cf, ("EntityCommonStockSharesOutstanding",), "shares")
    if basic is None:
        basic = latest(cf, ("CommonStockSharesOutstanding",), "shares")
    rsu = latest(
        cf,
        (SBA + "EquityInstrumentsOtherThanOptionsNonvestedNumber",),
        "shares",
    )
    opts = latest(cf, (SBA + "OptionsOutstandingNumber",), "shares")
    strike = latest(
        cf,
        (SBA + "OptionsOutstandingWeightedAverageExercisePrice",),
        "USD/shares",
    )
    out: dict[str, Any] = {"method": "treasury stock", "items": []}
    if basic is None:
        out["note"] = "No share count in the filings."
        return out
    # Each count is on the share basis of the filing it came from: the cover page of the latest 10-Q is
    # after a recent split, the RSU and option counts of the last 10-K may be before it.
    splits = ss.detect(cf).splits

    def on_today(r: dict[str, Any], per_share: bool = False) -> tuple[float, str]:
        k = ss.factor_at(splits, str(r.get("filed") or ""))
        v = float(r["val"])
        if k == 1:
            return v, ""
        return (v / k if per_share else v * k), f" (filed before the split: restated x {k:.6g})"

    def held(restated: str) -> dict[str, Any]:
        return {"restated_for_split": True} if restated else {}

    raw, why = on_today(basic)
    b = raw / M
    out["items"].append(
        {
            "key": "basic",
            "label": "Basic shares outstanding (cover page)" + why,
            "value": b,
            **held(why),
            **_source(basic, cik),
        }
    )
    total = b
    if rsu is not None and rsu.get("val"):
        raw, why = on_today(rsu)
        r = raw / M
        total += r
        out["items"].append(
            {
                "key": "rsus",
                "label": "Unvested RSUs / PSUs (all assumed to vest)" + why,
                "value": r,
                **held(why),
                **_source(rsu, cik),
            }
        )
    if opts is not None and opts.get("val"):
        raw, why = on_today(opts)
        n = raw / M
        k = on_today(strike, per_share=True)[0] if strike and strike.get("val") is not None else None
        if price and k is not None:
            net = n * max(0.0, 1 - k / price)
            label = f"Options {n:,.2f}M at ${k:,.2f} average strike, net of buyback at ${price:,.2f}"
        else:
            net = n
            label = "Options outstanding (no strike or price: counted in full)"
        total += net
        out["items"].append(
            {"key": "options", "label": label + why, "value": net, **held(why), **_source(opts, cik)}
        )
    if splits:
        out["share_basis"] = ss.note({"splits": [x.as_dict() for x in splits]})
    if len(out["items"]) == 1:
        gap = dilutive_gap(cf, cik)
        if gap:
            total += gap["value"]
            out["items"].append(gap)
    out["diluted"] = total
    return out


def dilutive_gap(cf: dict[str, Any], cik: str = "") -> dict[str, Any] | None:
    """Dilutive securities as the filing counts them (weighted diluted - basic shares, latest period),
    for companies that do not tag their RSU and option counts."""
    best = None
    for r in _facts(cf, "WeightedAverageNumberOfDilutedSharesOutstanding", "shares"):
        if r.get("form") in BS_FORMS and r.get("val") is not None:
            if best is None or (r.get("end", ""), r.get("filed", "")) > (
                best.get("end", ""),
                best.get("filed", ""),
            ):
                best = r
    if best is None:
        return None
    basic = next(
        (
            b
            for b in _facts(cf, "WeightedAverageNumberOfSharesOutstandingBasic", "shares")
            if b.get("end") == best.get("end")
            and b.get("start") == best.get("start")
            and b.get("val") is not None
        ),
        None,
    )
    if basic is None or float(best["val"]) <= float(basic["val"]):
        return None
    k = ss.factor_at(ss.detect(cf).splits, str(best.get("filed") or ""))
    return {
        "key": "dilutive_gap",
        "label": "Dilutive securities per the filing (weighted diluted - basic; RSUs, options untagged)"
        + (f" (filed before the split: restated x {k:.6g})" if k != 1 else ""),
        "value": (float(best["val"]) - float(basic["val"])) * k / M,
        **_source(best, cik),
    }


def sbc_dilution(sbc_musd: float | None, price: float | None, diluted_shares: float | None) -> float | None:
    """Stock-based compensation as a share of market value: the yearly dilution if not bought back."""
    if not sbc_musd or not price or not diluted_shares:
        return None
    return sbc_musd / (price * diluted_shares)


# the Stage 3 balance-sheet lines the bridge starts from, with the same tags in the same order
BALANCE_KEYS = ("cash", "securities", "debt")


def latest_balances(cf: dict[str, Any], cik: str = "", after: str = "") -> dict[str, dict[str, Any]]:
    """Cash, marketable securities and debt ($M) at the company's latest balance sheet (10-K or 10-Q),
    each with its source, when that balance sheet is later than ``after`` (the Stage 4 base year end).
    Empty when the base year is still the latest balance sheet. Only values dated at that balance sheet
    are returned, so an old tag never stands in for a missing new one."""
    from erw.ingest import xbrl

    ref = balance_date(cf)
    if not ref or (after and ref[:10] <= after[:10]):
        return {}
    cik = cik or str(cf.get("cik") or "")
    gaap = (cf.get("facts") or {}).get("us-gaap") or {}
    tags = {c[0]: tuple(xbrl.line_concepts(c[0], c[2], gaap)) for c in xbrl.LINE_ITEMS}
    out: dict[str, dict[str, Any]] = {}
    for key in BALANCE_KEYS:
        r = latest(cf, tags.get(key, ()))
        if r is None or str(r.get("end", ""))[:10] != ref[:10]:
            continue
        out[key] = {"value": float(r["val"]) / 1e6, **_source(r, cik)}
    if "debt" not in out:  # no total filed: its parts, as in the Stage 3 statements
        parts = [
            r
            for k in ("current_debt", "long_term_debt")
            if (r := latest(cf, tags[k])) is not None and str(r.get("end", ""))[:10] == ref[:10]
        ]
        if parts:
            src = _source(parts[-1], cik)
            src["source"] += "".join(f" + {p.get('_tag')}" for p in parts[:-1])
            out["debt"] = {"value": sum(float(p["val"]) for p in parts) / 1e6, **src}
    return out
