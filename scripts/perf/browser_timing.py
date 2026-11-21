"""Time what the analyst does, in a real headless Chrome, against a running copy of the app.

Start the app from a worktree on a spare port with a copy of the database (never on 8050, AGENTS.md):

    uv run python scripts/copy_db.py
    $env:ERW_PORT = "8061"; $env:ERW_DEBUG = "0"; uv run python -m app

then, from any folder (Playwright is not a project dependency; it drives the installed Chrome):

    uv run --no-project --with playwright python scripts/perf/browser_timing.py http://127.0.0.1:8061/

Each line is one action: seconds until the page is idle again, how many callbacks ran, and how long the
browser's main thread was blocked (which is what the analyst feels as a frozen page). The server answers
each callback in milliseconds, so server logs alone miss a slow page: measure in the browser.
Add a run's ticker as a second argument to also time opening that run.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from typing import Any

from playwright.sync_api import Page, sync_playwright

LONG_TASKS = """
window.__lt = [];
new PerformanceObserver(list => {
  for (const e of list.getEntries()) window.__lt.push(Math.round(e.duration));
}).observe({type: 'longtask', buffered: true});
"""
STATE = {"in_flight": 0, "callbacks": 0}


def _request(req: Any) -> None:
    if "_dash-" in req.url:
        STATE["in_flight"] += 1


def _done(req: Any) -> None:
    if "_dash-" in req.url:
        STATE["in_flight"] -= 1
        STATE["callbacks"] += "_dash-update-component" in req.url


def idle(page: Page, quiet: float = 1.2, timeout: float = 300.0) -> float:
    """Seconds until Dash has been idle (no 'Updating...' title, no request in flight) for ``quiet`` s."""
    start = last_busy = time.perf_counter()
    while time.perf_counter() - start < timeout:
        busy = page.evaluate("document.title === 'Updating...' || !document.querySelector('#app-tabs')")
        now = time.perf_counter()
        if busy or STATE["in_flight"] > 0:
            last_busy = now
        elif now - last_busy >= quiet:
            return last_busy - start
        time.sleep(0.05)
    return -1.0


def measure(page: Page, name: str, action: Callable[[], Any]) -> None:
    STATE["callbacks"] = 0
    page.evaluate("window.__lt = []")
    action()
    seconds = idle(page)
    tasks = page.evaluate("window.__lt")
    print(
        f"{name:<40} {seconds:7.2f} s   callbacks {STATE['callbacks']:3d}   "
        f"browser blocked {sum(tasks):6d} ms   longest {max(tasks, default=0):6d} ms",
        flush=True,
    )


def stage_id(kind: str, stage: int) -> str:
    return "[id='" + json.dumps({"stage": stage, "type": f"stage-{kind}"}, separators=(",", ":")) + "']"


def main() -> None:
    base = sys.argv[1]
    other_run = sys.argv[2] if len(sys.argv) > 2 else ""
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        page.add_init_script(LONG_TASKS)
        page.on("request", _request)
        page.on("requestfinished", _done)
        page.on("requestfailed", _done)
        page.on("console", lambda m: m.type == "error" and print("BROWSER ERROR", m.text[:300], flush=True))

        measure(
            page, "first page load", lambda: page.goto(base, wait_until="domcontentloaded", timeout=120000)
        )
        steps = page.locator("#research-stage-tabs .erw-step")
        for i in (1, 2, 3):
            measure(page, f"stage tab {i + 1}", lambda i=i: steps.nth(i).click())
        slider = page.locator("[role=slider]:visible").first
        measure(page, "stage 4 slider: one step", lambda: (slider.focus(), page.keyboard.press("ArrowRight")))
        measure(page, "stage 4 slider: step back", lambda: (slider.focus(), page.keyboard.press("ArrowLeft")))
        measure(page, "stage tab 5", lambda: steps.nth(4).click())
        slider = page.locator("[role=slider]:visible").first
        measure(page, "stage 5 slider: one step", lambda: (slider.focus(), page.keyboard.press("ArrowRight")))
        measure(page, "stage 5 slider: step back", lambda: (slider.focus(), page.keyboard.press("ArrowLeft")))
        measure(page, "stage tab 6 (report)", lambda: steps.nth(5).click())
        measure(page, "stage tab 2", lambda: steps.nth(1).click())
        measure(page, "open agent panel", lambda: page.click(stage_id("agent-toggle", 2)))
        measure(page, "close agent panel", lambda: page.click(stage_id("agent-toggle", 2)))
        measure(
            page,
            "stage tab 3, then 2 again",
            lambda: (steps.nth(2).click(), idle(page), steps.nth(1).click()),
        )
        if other_run:

            def pick() -> None:
                page.click("#research-find")
                option = page.get_by_role("option").filter(has_text=other_run)
                (
                    option.first
                    if option.count()
                    else page.locator(f"text=/{other_run}/ >> visible=true").last
                ).click()

            measure(page, f"open another run ({other_run})", pick)
        measure(page, "stage tab 1", lambda: steps.nth(0).click())
        measure(page, "header: Coverage", lambda: page.click("#nav-coverage"))
        measure(page, "header: Site Lab", lambda: page.click("#nav-site_lab"))
        measure(page, "header: Research", lambda: page.click("#nav-research"))
        browser.close()


if __name__ == "__main__":
    main()
