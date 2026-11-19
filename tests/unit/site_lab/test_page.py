from __future__ import annotations

from dash import Dash


def _ids(component, found):
    if getattr(component, "id", None):
        found.add(component.id)
    children = getattr(component, "children", None)
    for child in children if isinstance(children, list | tuple) else [children]:
        if hasattr(child, "to_plotly_json"):
            _ids(child, found)
    return found


def test_site_lab_page_builds_and_wires(db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.pages import site_lab
    from app.services import _factory

    _factory.cache_clear()
    app = Dash(__name__, suppress_callback_exceptions=True)
    app.layout = site_lab.layout()
    site_lab.register_callbacks(app)
    ids = _ids(app.layout, set())
    assert len(app.callback_map) >= 5
    for cb in app.callback_map.values():
        for dep in cb["inputs"] + cb["state"]:
            assert dep["id"] in ids, dep
    assert site_lab.service().list_methodology()  # seeded on startup
    _factory.cache_clear()
