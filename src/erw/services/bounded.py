"""A dict that keeps only its newest entries, for the in-memory caches of a server that runs for days.

Every memo in the app is keyed by something that grows with use (a run, a ticker, a CIK, a file), and a
plain dict keeps one entry per key for as long as the server runs: a time-to-live checked on read stops
an old value being *used*, not being *held*. SEC companyfacts for one company is tens of megabytes as
Python objects. :class:`Bounded` drops the oldest entry when a new one would exceed its limit; reading
does not reorder, so "oldest" means least recently written. A dropped entry is simply worked out again
(from the disk cache where there is one), so a limit never changes a result.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, TypeVar, cast

K = TypeVar("K")
V = TypeVar("V")


class Bounded(dict[K, V]):
    def __init__(self, limit: int) -> None:
        super().__init__()
        self.limit = max(1, int(limit))

    def __setitem__(self, key: K, value: V) -> None:
        if key in self:
            super().__delitem__(key)  # written again: newest
        super().__setitem__(key, value)
        while len(self) > self.limit:
            try:
                super().__delitem__(next(iter(self)))
            except (KeyError, StopIteration, RuntimeError):  # another thread got there first
                break

    def setdefault(self, key: K, default: V | None = None) -> V:
        if key not in self:
            self[key] = cast(V, default)
        return self[key]

    def update(self, *args: Any, **kwargs: Any) -> None:
        items: Iterable[tuple[Any, Any]]
        for source in (*args, kwargs):
            items = source.items() if isinstance(source, Mapping) else source
            for key, value in items:
                self[key] = value
