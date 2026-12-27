"""Top-level tabs. Each tab is a module in app/pages exposing ``layout()`` and
``register_callbacks(app)``. Prefix component ids with the tab id to avoid collisions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.pages import coverage, mna, research, site_lab


@dataclass(frozen=True)
class TabSpec:
    id: str
    label: str
    layout: Callable[[], Any]
    register_callbacks: Callable[[Any], None]
    icon: str = "bi-circle"  # Bootstrap Icons class shown in the header nav


TABS: list[TabSpec] = [
    TabSpec("research", "Research", research.layout, research.register_callbacks, "bi-search"),
    TabSpec("coverage", "Coverage", coverage.layout, coverage.register_callbacks, "bi-collection"),
    TabSpec("mna", "M&A", mna.layout, mna.register_callbacks, "bi-arrow-left-right"),
    TabSpec("site_lab", "Site Lab", site_lab.layout, site_lab.register_callbacks, "bi-tools"),
]
