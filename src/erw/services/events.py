"""In-process pub/sub for review decisions, so the core never imports UI or Site Lab code.

    from erw.services import events
    unsubscribe = events.subscribe(lambda evt: ...)   # evt: erw.domain.models.ReviewEvent

Listener errors are logged and swallowed: a broken listener never blocks a review.
Events publish after the database transaction commits.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from erw.domain.models import ReviewEvent

log = logging.getLogger(__name__)
Listener = Callable[[ReviewEvent], None]
_listeners: list[Listener] = []


def subscribe(listener: Listener) -> Callable[[], None]:
    if listener not in _listeners:
        _listeners.append(listener)

    def unsubscribe() -> None:
        if listener in _listeners:
            _listeners.remove(listener)

    return unsubscribe


def publish(event: ReviewEvent) -> None:
    for listener in list(_listeners):
        try:
            listener(event)
        except Exception:
            log.exception("review event listener failed")


def clear() -> None:
    _listeners.clear()
