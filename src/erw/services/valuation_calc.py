"""Stage 5 valuation computed on the server, without the page.

The Stage 5 page computes the valuation in the browser session ("Calculate valuation") and stores it with
Save draft. A draft nobody has opened holds the accepted inputs (share price, discount rate, equity
bridge) and no result, so it cannot be approved and Run all (erw.services.run_all) could never finish
Stage 5. :func:`refresh` computes it from what the draft already holds: the approved Stage 4 forecast and
the draft's stored inputs, with the engine's defaults for the rest, exactly as the page's first
calculation does. It changes no input and makes no choice for the analyst.

Left alone: an approved or in-review version; a valuation typed by hand (methods and no engine inputs);
a draft whose stored result already matches its inputs and forecast. The peer medians and broker
multiples the page reads when it is open are not fetched here: the stored inputs are used as they are.
"""

from __future__ import annotations

from typing import Any

from erw.domain.models import StageId, Status


def refresh(wf: Any, run_id: str) -> tuple[bool, str]:
    """Compute and store the Stage 5 draft's valuation when it has none or it is out of date.
    Returns (stored something, a sentence for the analyst; "" when there was nothing to do)."""
    from erw.engine import valuation as val

    cur = wf.current(run_id, StageId.VALUATION)
    if cur is None or cur.status != Status.DRAFT:
        return False, ""
    forecast = cur.input.inherited.get(StageId.FORECAST.key) or {}
    if not forecast:
        return False, "No approved Stage 4 forecast, so no valuation was calculated."
    payload = dict(cur.payload or {})
    inputs = payload.get("inputs") or {}
    if payload.get("methods") and not inputs:
        return False, "The valuation was typed by hand (it holds no engine inputs): left as it is."
    if payload.get("methods") and payload.get("results") and val.is_fresh(payload, forecast):
        return False, ""
    try:
        out = val.compute(forecast, inputs)
    except Exception as exc:  # noqa: BLE001 - said, not hidden; the draft stays as it was
        return False, (
            f"The valuation could not be calculated from the stored inputs ({type(exc).__name__}: {exc}). "
            "Open Stage 5 and press Calculate valuation."
        )
    if not out.get("value_bridge") and payload.get("value_bridge"):
        out["value_bridge"] = payload["value_bridge"]  # the comparison with the last valuation stays
    wf.update_draft(run_id, StageId.VALUATION, {**payload, **out})
    fails = [c["name"] for c in out.get("checks") or [] if c.get("status") == "fail"]
    value = (out.get("results") or {}).get("weighted_value")
    return True, (
        "Valuation calculated from the approved forecast and the inputs the draft holds"
        + (f": probability-weighted value {value:,.2f} per share" if isinstance(value, (int, float)) else "")
        + (f"; {len(fails)} check(s) failing ({'; '.join(fails[:3])})" if fails else "; all checks pass")
        + ". Peer medians and broker multiples are read when the Stage 5 page is open."
    )
