"""Send the browser only what changed in a long list of components.

Accepting one suggestion used to resend the whole list it sat in (the agent panel's proposal cards, the
Stage 2 sections: 100 to 600 KB) and the browser redrew all of it. ``changes`` compares the list the
server sent last time with the new one and returns a ``dash.Patch`` holding only the difference (one card
removed, one row moved, a count changed), which the browser applies in place.

How the server knows what the browser shows: every answer carries a short signature of the list it sent,
kept by the browser in a ``dcc.Store`` next to the list and sent back with the next request. The server
keeps the last lists it sent in memory, by signature. When the signature is unknown (the server restarted,
the list was sent long ago, or the store is empty) the whole list is sent, as before. So a patch is only
ever applied to exactly the list it was computed against.

    children, sig = delta.changes(sent_sig, new_children)   # Output(list, "children"), Output(store, "data")

Every callback that writes the list must write the store too.
"""

from __future__ import annotations

import hashlib
import json
import zlib
from collections import OrderedDict
from difflib import SequenceMatcher
from threading import Lock
from typing import Any

from dash import Patch, no_update
from plotly.utils import PlotlyJSONEncoder

KEEP = 48  # lists remembered (a few per open stage and browser tab); the oldest are dropped first
MAX_OPS = 60  # more changes than this: sending the whole list is as cheap, and simpler for the browser
_sent: OrderedDict[str, bytes] = OrderedDict()
_lock = Lock()


def plain(children: Any) -> Any:
    """Components as the plain lists and dicts the browser receives."""
    return json.loads(json.dumps(children, cls=PlotlyJSONEncoder))


def _text(node: Any) -> str:
    return json.dumps(node, sort_keys=True, separators=(",", ":"))


def signature(tree: Any) -> str:
    return hashlib.sha1(_text(tree).encode()).hexdigest()[:20]


def remember(tree: Any) -> str:
    """Keep ``tree`` (plain form) as a list the browser now shows; returns its signature.

    It is kept as compressed JSON, not as Python objects: a 600 KB list is about 4 MB of dicts and
    strings but 30 to 50 KB compressed, and up to ``KEEP`` of them are held (docs/perf/memory.md).
    Reading one back costs a few milliseconds, once per answer that is sent as differences."""
    text = _text(tree)
    sig = hashlib.sha1(text.encode()).hexdigest()[:20]
    packed = zlib.compress(text.encode(), 1)
    with _lock:
        _sent[sig] = packed
        _sent.move_to_end(sig)
        while len(_sent) > KEEP:
            _sent.popitem(last=False)
    return sig


def recall(sig: Any) -> Any:
    with _lock:
        packed = _sent.get(sig) if isinstance(sig, str) else None
    return None if packed is None else json.loads(zlib.decompress(packed))


def forget() -> None:
    with _lock:
        _sent.clear()


class _TooMany(Exception):
    pass


class _Ops:
    """Counts the changes written into a Patch, and gives up past MAX_OPS."""

    def __init__(self) -> None:
        self.n = 0

    def add(self) -> None:
        self.n += 1
        if self.n > MAX_OPS:
            raise _TooMany


def _is_component(node: Any) -> bool:
    return isinstance(node, dict) and "props" in node and "type" in node and "namespace" in node


def _same_shape(old: Any, new: Any) -> bool:
    """Same kind of component with the same set of properties: its properties can be patched one by one."""
    return (
        _is_component(old)
        and _is_component(new)
        and old["type"] == new["type"]
        and old["namespace"] == new["namespace"]
        and set(old["props"]) == set(new["props"])
        and old["props"].get("id") == new["props"].get("id")
    )


def _diff_component(at: Any, old: dict[str, Any], new: dict[str, Any], ops: _Ops) -> None:
    for key, value in new["props"].items():
        before = old["props"][key]
        if before == value:
            continue
        if key == "children":
            _diff_children(at["props"], "children", before, value, ops)
        else:
            ops.add()
            at["props"][key] = value


def _diff_children(parent: Any, key: Any, old: Any, new: Any, ops: _Ops) -> None:
    """Write into ``parent[key]`` (a Patch location) what turns ``old`` into ``new``."""
    if old == new:
        return
    if _same_shape(old, new):
        _diff_component(parent[key], old, new, ops)
        return
    if not (isinstance(old, list) and isinstance(new, list)):
        ops.add()
        parent[key] = new
        return
    _diff_list(parent[key], old, new, ops)


def _diff_list(at: Any, old: list[Any], new: list[Any], ops: _Ops) -> None:
    matcher = SequenceMatcher(None, [_text(x) for x in old], [_text(x) for x in new], autojunk=False)
    # Back to front, so the positions of earlier items are still the old ones when their turn comes.
    for tag, i1, i2, j1, j2 in reversed(matcher.get_opcodes()):
        if tag == "equal":
            continue
        if tag == "replace" and i2 - i1 == j2 - j1:
            for k in reversed(range(i2 - i1)):
                _diff_children(at, i1 + k, old[i1 + k], new[j1 + k], ops)
            continue
        for i in reversed(range(i1, i2)):
            ops.add()
            del at[i]
        for item in reversed(new[j1:j2]):
            ops.add()
            at.insert(i1, item)


def patch_between(old: Any, new: Any) -> Patch | None:
    """A Patch turning the list ``old`` into ``new`` (both plain), or None when they differ too much.
    Equal lists give a Patch with nothing in it."""
    if not (isinstance(old, list) and isinstance(new, list)):
        return None
    root = Patch()
    try:
        _diff_list(root, old, new, _Ops())
    except _TooMany:
        return None
    return root


def changes(sent_sig: Any, children: Any) -> tuple[Any, str]:
    """(what to send for the list, the signature to store): a Patch when the browser's list is known,
    else the whole list. An unchanged list sends ``dash.no_update``: even an empty Patch makes the browser
    walk the whole list again. Whatever must follow the list (the pending count on the Agent button)
    listens to the signature store, which is written every time, not to the list."""
    new = plain(children)
    old = recall(sent_sig)
    sig = remember(new)
    if old is None:
        return children, sig
    if old == new:
        return no_update, sig
    patch = patch_between(old, new)
    return (children if patch is None else patch), sig


def apply(old: Any, patch: Patch) -> Any:
    """What the browser ends up with after applying ``patch`` to ``old``: for tests, mirroring Dash's
    own handling of Assign, Delete and Insert (dash-renderer ``patch.ts``)."""
    out = json.loads(json.dumps(old))
    for op in plain(patch)["operations"]:
        kind, where = op["operation"], list(op["location"])
        if kind == "Insert":  # addressed at the list itself
            node = out
            for key in where:
                node = node[key]
            node.insert(op["params"]["index"], op["params"]["value"])
            continue
        node = out
        for key in where[:-1]:
            node = node[key]
        if kind == "Assign":
            node[where[-1]] = op["params"]["value"]
        elif kind == "Delete":
            del node[where[-1]]
        else:  # pragma: no cover - this module writes only the three above
            raise ValueError(kind)
    return out
