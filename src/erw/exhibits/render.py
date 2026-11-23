"""Static exhibit images for the PDF (and the Markdown export), via kaleido.

kaleido (MIT, free) drives a headless Chrome/Chromium to turn a Plotly figure into PNG or SVG, so the
PDF shows exactly the figure the app shows. kaleido 1.x uses the Chrome or Edge already installed on the
machine (``kaleido.get_chrome_sync()`` downloads one if there is none). Starting the browser takes a few
seconds, so a whole report renders in one session. If rendering fails (no browser, no kaleido), this
returns no images and the PDF prints each chart's data as a table instead, never an empty box.

Sizes: a column exhibit is drawn 400 px wide and printed 3.4 in wide, so 12 px text prints at about
7.5 pt; scale 3 gives about 350 dpi.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
from collections import OrderedDict
from typing import Any

import plotly.graph_objects as go

PRINT_WIDTH = {"column": 400, "wide": 400, "front": 330}
SCALE = 3
_CACHE: OrderedDict[str, bytes] = OrderedDict()
_CACHE_SIZE = 48  # PNGs at 3x are 0.1 to 0.4 MB each: about four reports' worth (docs/perf/memory.md)
LAST_ERROR = ""


def print_figure(fig: go.Figure, size: str = "column") -> go.Figure:
    """Copy of an exhibit figure sized and tightened for print."""
    f = copy.deepcopy(fig)
    h = f.layout.height or 330
    f.update_layout(width=PRINT_WIDTH.get(size, 400), height=int(h * 0.8), font={"size": 11})
    f.update_layout(legend={"font": {"size": 10}})
    f.update_xaxes(tickangle=0, tickfont={"size": 9})
    return f


def _key(fig: go.Figure) -> str:
    return hashlib.sha1(fig.to_json().encode("utf-8")).hexdigest()


def pngs(figs: dict[str, go.Figure]) -> dict[str, bytes]:
    """PNG bytes per id for already print-sized figures (empty dict if kaleido cannot run)."""
    global LAST_ERROR
    out: dict[str, bytes] = {}
    todo: dict[str, tuple[str, go.Figure]] = {}
    for eid, fig in figs.items():
        k = _key(fig)
        if k in _CACHE:
            out[eid] = _CACHE[k]
        else:
            todo[eid] = (k, fig)
    if not todo:
        return out
    try:
        import kaleido

        async def run() -> list[bytes]:
            async with kaleido.Kaleido(n=1) as k:
                res = []
                for _, fig in todo.values():
                    res.append(await k.calc_fig(fig, opts={"format": "png", "scale": SCALE}))
                return res

        results = _run(run())
    except Exception as e:  # noqa: BLE001 - no browser / no kaleido: the PDF falls back to tables
        LAST_ERROR = f"{type(e).__name__}: {e}"
        return out
    for (eid, (k, _)), png in zip(todo.items(), results, strict=False):
        if isinstance(png, (bytes, bytearray)):
            out[eid] = bytes(png)
            _CACHE[k] = bytes(png)
    while len(_CACHE) > _CACHE_SIZE:
        _CACHE.popitem(last=False)
    return out


def _run(coro: Any) -> Any:
    """Run a coroutine from sync code, also from a thread that already has an event loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def figure_table(fig: go.Figure, max_rows: int = 12) -> list[list[str]]:
    """The data behind a figure as a small table (fallback when no image can be rendered)."""
    rows: list[list[str]] = []
    traces = [t for t in fig.data if getattr(t, "x", None) is not None and getattr(t, "y", None) is not None]
    if not traces:
        return rows
    xs = list(traces[0].x)[-max_rows:]
    rows.append(["", *[str(t.name or "") for t in traces]])
    for i, x in enumerate(xs):
        cells = [str(x)[:10]]
        for t in traces:
            ys = list(t.y)[-max_rows:]
            v = ys[i] if i < len(ys) else None
            cells.append(f"{v:,.2f}" if isinstance(v, (int, float)) else "")
        rows.append(cells)
    return rows
