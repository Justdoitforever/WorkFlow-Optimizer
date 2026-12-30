"""The app's memory stays bounded (docs/perf/memory.md).

What is held: uploads go one file at a time through a streamed route and leave the server where it was;
FinBERT runs in a child process that can be stopped; drawing the page does not import torch; caches keep
a fixed number of entries; ``/healthz`` reports memory and the live server's supervisor acts on it.
"""

from __future__ import annotations

import gc
import importlib.util
import io
import json
import subprocess
import sys
import threading
import types
from pathlib import Path
from typing import Any

import pytest

from erw import memory
from erw.services.bounded import Bounded

ROOT = Path(__file__).resolve().parents[3]


# ------------------------------------------------------------------ synthetic PDFs
def _pdf(seed: int, pages: int = 8, scanned: int = 1) -> bytes:
    """A broker-note-like PDF: ``pages`` of text and a table, then ``scanned`` pages that are only an
    image of text (no text layer), which is what makes the reader render the page and run OCR."""
    from PIL import Image, ImageDraw
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    for p in range(pages):
        c.setFont("Helvetica", 11)
        c.drawString(72, 740, f"XYZ Securities Equity Research  note {seed}  page {p + 1}")
        c.drawString(72, 722, "Widget Corp (WDGT)  12 September 2026   Rating: Overweight")
        c.drawString(72, 704, f"We raise our PT to ${120 + seed} from $110, based on 20x CY27E EPS.")
        y = 670
        for row in range(38):
            c.drawString(
                72,
                y,
                f"Segment {seed}-{p}-{row}  revenue {1000 + row * 7 + seed:,}  growth {row % 9}.{seed}%",
            )
            y -= 15
        c.showPage()
    for s in range(scanned):
        img = Image.new("RGB", (1275, 1650), "white")
        draw = ImageDraw.Draw(img)
        for row in range(30):
            draw.text(
                (90, 90 + row * 48),
                f"Scanned page {seed}-{s} line {row}: revenue 1,{row:03d} million",
                fill="black",
            )
        c.drawImage(ImageReader(img), 0, 0, width=612, height=792)
        c.showPage()
    c.save()
    return buf.getvalue()


@pytest.fixture
def client(db_url, tmp_path, monkeypatch):
    """The app on a temporary database and document folder; no run lookup, no network."""
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.components import doc_store
    from app.main import create_app
    from app.services import _factory
    from erw.services import research_docs as docs

    _factory.cache_clear()
    monkeypatch.setattr(docs, "root", lambda: tmp_path / "documents")
    monkeypatch.setattr(doc_store, "_run", lambda run_id: ("Widget Corp", "WDGT"))
    monkeypatch.setattr(doc_store, "_identity", lambda run_id: None)
    yield create_app().server.test_client()
    _factory.cache_clear()


def _post(client: Any, name: str, data: bytes, run: str = "run_mem", stage: int = 1) -> dict[str, Any]:
    from app.components.doc_store import UPLOAD_URL

    resp = client.post(
        UPLOAD_URL,
        data={"run": run, "stage": str(stage), "file": (io.BytesIO(data), name)},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    return resp.get_json()


# ------------------------------------------------------------------ the upload route
def test_several_files_are_stored_one_request_each(client, tmp_path):
    from app.components.doc_store import FINISH_URL
    from erw.services import research_docs as docs

    lines = [_post(client, f"xyz note {i}.pdf", _pdf(i, pages=2, scanned=0), stage=2) for i in range(3)]
    assert all(r["added"] for r in lines)
    assert all(r["line"].startswith(f"xyz note {i}.pdf: ") for i, r in enumerate(lines))
    recs = docs.documents("run_mem")
    assert [r["filename"] for r in recs] == [f"xyz note {i}.pdf" for i in range(3)]
    assert {r["added_stage"] for r in recs} == {2} and all(r["pages"] == 2 for r in recs)

    again = _post(client, "copy.pdf", _pdf(0, pages=2, scanned=0))
    assert not again["added"] and "already in this run; linked to it" in again["line"]
    bad = _post(client, "picture.png", b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    assert not bad["added"] and bad["line"].startswith("picture.png: ")
    assert len(docs.documents("run_mem")) == 3

    tail = client.post(FINISH_URL, data={"run": "run_mem", "added": "1"}).get_json()["tail"]
    assert tail.strip().startswith(("Run the agent", "Stages with a version"))


def test_upload_without_a_run_stores_nothing(client, tmp_path):
    from app.components.doc_store import NO_RUN

    out = _post(client, "note.pdf", _pdf(1, pages=1, scanned=0), run="")
    assert out == {"line": NO_RUN, "added": False, "no_run": True}
    assert not (tmp_path / "documents").exists()


def test_same_result_as_the_callback_path(client):
    """The streamed route and ``add_files`` (dcc.Upload contents, still used by Stage 2's own boxes)
    read a file the same way: same line, same stored record."""
    import base64

    from app.components import doc_store
    from erw.services import research_docs as docs

    data = _pdf(7, pages=3, scanned=0)
    streamed = _post(client, "xyz note.pdf", data, run="run_a")
    b64 = "data:application/pdf;base64," + base64.b64encode(data).decode()
    whole = doc_store.add_files("run_b", 1, [b64], ["xyz note.pdf"])
    assert whole.startswith(streamed["line"])
    a, b = docs.documents("run_a")[0], docs.documents("run_b")[0]
    skip = {"run_id", "added_at"}
    assert {k: v for k, v in a.items() if k not in skip} == {k: v for k, v in b.items() if k not in skip}


def test_uploads_are_read_one_at_a_time(client, monkeypatch):
    from app.components import doc_store

    running, most = [0], [0]
    real = doc_store.add_one

    def slow(*args: Any, **kwargs: Any) -> Any:
        running[0] += 1
        most[0] = max(most[0], running[0])
        try:
            return real(*args, **kwargs)
        finally:
            running[0] -= 1

    monkeypatch.setattr(doc_store, "add_one", slow)
    pdfs = [_pdf(i, pages=2, scanned=0) for i in range(4)]
    app = client.application
    threads = [
        threading.Thread(target=_post, args=(app.test_client(), f"n{i}.pdf", pdf))
        for i, pdf in enumerate(pdfs)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert most[0] == 1


def test_drop_box_sends_no_file_through_a_callback(client):
    """The box is plain HTML driven by assets/doc_upload.js: no ``dcc.Upload`` holding base64 text in the
    page, and no Dash callback that takes a file's contents."""
    from app.components import doc_store

    box = doc_store.doc_box(1)
    drop = next(c for c in box.children if getattr(c, "className", "") == "erw-drop erw-doc-drop")
    assert type(drop).__name__ == "Div" and getattr(drop, "data-url") == doc_store.UPLOAD_URL
    deps = json.loads(client.get("/_dash-dependencies").data)
    assert not [d for d in deps if any("stage-doc-upload" in i["id"] for i in d["inputs"] + d["state"])]
    assert (ROOT / "app" / "assets" / "doc_upload.js").is_file()


# ------------------------------------------------------------------ the regression test
WORDS = "Scanned appendix: revenue of 1,000 million in the quarter, as reported".split()


def _held() -> float | None:
    gc.collect()
    return memory.held_mb()


@pytest.mark.slow
def test_memory_returns_to_baseline_after_uploads(client, monkeypatch):
    """Upload a batch of PDFs (scanned pages included) and compare the process's memory before and after.

    Scanned pages are rendered for real (that is where the memory goes: 17 MB a page); only the
    recognition step is a stand-in, so the test does the same on every platform, with or without an
    OCR engine.

    The first batch warms up what loads once (the PDF library, the OCR engine, fonts); the second batch,
    of different files, must leave the process within ``ALLOWED_MB`` of where the first left it. The
    allowance is generous: the batch is about 6 MB of files and, when pages or bitmaps were kept, grew
    the process by hundreds of MB."""
    if memory.held_mb() is None:
        pytest.skip("this platform cannot report the process's memory")
    from erw.ingest import pdf_pages

    def recognise(image: Any, engine: str) -> list[pdf_pages.Word]:
        assert image.size[0] > 1500  # the page really was rendered at the OCR scale
        return [pdf_pages.Word(90.0 + 60 * i, 140.0 + 60 * i, 100.0, 30.0, w) for i, w in enumerate(WORDS)]

    monkeypatch.setattr(pdf_pages, "ocr_engine", lambda: "stand-in")
    monkeypatch.setattr(pdf_pages, "_ocr_words", recognise)
    allowed_mb = 80.0
    for i in range(3):
        assert _post(client, f"warm {i}.pdf", _pdf(100 + i))["added"]
    before = _held()
    for i in range(8):
        assert _post(client, f"note {i}.pdf", _pdf(i))["added"]
    after = _held()
    assert before is not None and after is not None
    assert after - before < allowed_mb, f"{before:.0f} MB before, {after:.0f} MB after eight uploads"


def test_pdf_reader_closes_what_it_opens(monkeypatch):
    """Every page, text page and rendered bitmap is closed by the reader itself, not left to the garbage
    collector (a rendered letter page is about 17 MB)."""
    import pypdfium2 as pdfium

    from erw.ingest import pdf_pages

    opened: dict[str, int] = {}
    closed: dict[str, int] = {}

    def track(cls: Any, name: str) -> None:
        real_close = cls.close

        def close(self: Any, *a: Any, **k: Any) -> Any:
            closed[name] = closed.get(name, 0) + 1
            return real_close(self, *a, **k)

        monkeypatch.setattr(cls, "close", close)

    for cls, name in ((pdfium.PdfPage, "page"), (pdfium.PdfTextPage, "text"), (pdfium.PdfBitmap, "bitmap")):
        track(cls, name)
    real_render = pdfium.PdfPage.render

    def render(self: Any, *a: Any, **k: Any) -> Any:
        opened["bitmap"] = opened.get("bitmap", 0) + 1
        return real_render(self, *a, **k)

    monkeypatch.setattr(pdfium.PdfPage, "render", render)
    monkeypatch.setattr(pdf_pages, "ocr_engine", lambda: "fake")
    monkeypatch.setattr(pdf_pages, "_ocr_words", lambda image, engine: [])
    read = pdf_pages.read_pdf(_pdf(1, pages=3, scanned=2))
    assert len(read.pages) == 5 and read.ocr_pages == [4, 5]
    assert closed.get("page") == 5 and closed.get("text") == 5
    assert opened.get("bitmap") == 2 and closed.get("bitmap") == 2


# ------------------------------------------------------------------ heavy models stay out of the server
def test_checking_for_finbert_does_not_import_it():
    code = (
        "import sys\n"
        "from erw.nlp import finbert\n"
        "finbert.available()\n"
        "finbert.default_backend().model_id\n"
        "loaded = [m for m in ('torch', 'transformers') if m in sys.modules]\n"
        "sys.exit(1 if loaded else 0)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT / "src", capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-400:]


def test_available_matches_what_is_installed():
    from erw.nlp import finbert

    both = all(importlib.util.find_spec(m) is not None for m in ("torch", "transformers"))
    assert finbert.available() is both


def test_page_layout_does_not_import_torch(client):
    if "torch" in sys.modules:
        pytest.skip("another test already imported torch in this process")
    assert client.get("/_dash-layout").status_code == 200
    assert "torch" not in sys.modules and "transformers" not in sys.modules


def test_default_backend_is_a_worker_process(monkeypatch):
    from erw.nlp import finbert
    from erw.nlp.finbert_worker import WorkerBackend

    finbert.default_backend.cache_clear()
    try:
        assert isinstance(finbert.default_backend(), WorkerBackend)
        finbert.default_backend.cache_clear()
        monkeypatch.setenv("ERW_FINBERT_INPROCESS", "1")
        assert isinstance(finbert.default_backend(), finbert.FinBertBackend)
    finally:
        finbert.default_backend.cache_clear()


FAKE_WORKER = """
import sys
from erw.nlp import finbert_worker

class Fake:
    def score(self, texts):
        if any('boom' in t for t in texts):
            raise ValueError('model said no')
        print('a library printing to stdout')  # must not corrupt the answers
        pos = lambda t: 0.75 if 'record' in t else 0.125
        return [{'positive': pos(t), 'negative': 0.0625, 'neutral': 0.1} for t in texts]
    def attribute(self, text, steps=24):
        return [(w, 1.0 / (i + 3)) for i, w in enumerate(text.split())]

answers = sys.stdout
sys.stdout = sys.stderr
finbert_worker.serve(Fake(), sys.stdin, answers)
"""


@pytest.fixture
def worker(monkeypatch):
    from erw.nlp.finbert_worker import WorkerBackend

    backend = WorkerBackend("fake-model")
    monkeypatch.setattr(backend, "command", lambda: [sys.executable, "-c", FAKE_WORKER])
    yield backend
    backend.unload()


def test_worker_backend_scores_in_a_child_process_and_stops_it(worker):
    assert worker._pipe is None  # nothing runs until it is used
    assert worker.score([]) == [] and worker._pipe is None
    got = worker.score(["A record quarter.", "Costs rose."])
    assert got == [
        {"positive": 0.75, "negative": 0.0625, "neutral": 0.1},
        {"positive": 0.125, "negative": 0.0625, "neutral": 0.1},
    ]
    proc = worker._pipe
    assert proc is not None and proc.pid != 0
    assert worker.attribute("strong demand") == [
        ("strong", 1.0 / 3),
        ("demand", 0.25),
    ]  # floats cross exactly
    assert worker._pipe is proc  # the same process answers until it is unloaded
    worker.unload()
    assert worker._pipe is None and proc.poll() is not None
    assert worker.score(["A record quarter."])[0]["positive"] == 0.75  # and it starts again on demand


def test_worker_backend_reports_the_models_error(worker):
    with pytest.raises(RuntimeError, match="model said no"):
        worker.score(["boom"])
    assert worker.score(["fine"])[0]["neutral"] == 0.1  # the worker is still there


def test_worker_backend_says_so_when_the_process_dies(worker, monkeypatch):
    monkeypatch.setattr(worker, "command", lambda: [sys.executable, "-c", "import sys; sys.exit(3)"])
    with pytest.raises(RuntimeError, match="FinBERT process stopped"):
        worker.score(["anything"])
    assert worker._pipe is None


def test_worker_stops_itself_when_idle(worker, monkeypatch):
    monkeypatch.setenv("ERW_FINBERT_IDLE_S", "0.2")
    worker.score(["A record quarter."])
    proc = worker._pipe
    assert proc is not None
    proc.wait(timeout=20)  # the idle timer closes its input; no sleep here
    assert worker._pipe is None


def test_worker_gives_the_same_analysis_as_the_backend_it_wraps(worker):
    """``analyze`` through the child process equals ``analyze`` with the same backend in this process."""
    from erw.nlp import finbert

    class Fake:
        model_id = "fake-model"

        def score(self, texts: Any) -> list[dict[str, float]]:
            return [
                {"positive": 0.75 if "record" in t else 0.125, "negative": 0.0625, "neutral": 0.1}
                for t in texts
            ]

        def attribute(self, text: str, steps: int = 24) -> list[tuple[str, float]]:
            return [(w, 1.0 / (i + 3)) for i, w in enumerate(text.split())]

    call = (
        "Operator\nWelcome.\nJane Doe - CEO\nWe had a record quarter. Costs rose a little. Demand is strong."
    )
    assert finbert.analyze(call, worker).model_dump() == finbert.analyze(call, Fake()).model_dump()


# ------------------------------------------------------------------ caches
def test_bounded_keeps_the_newest_entries():
    b: Bounded[str, int] = Bounded(3)
    for i, k in enumerate("abcd"):
        b[k] = i
    assert list(b) == ["b", "c", "d"]
    b["b"] = 9  # written again: newest
    b["e"] = 5
    assert list(b) == ["d", "b", "e"] and b["b"] == 9
    assert b.setdefault("d", 0) == 3 and b.setdefault("f", 6) == 6
    b.update({"g": 7}, h=8)
    assert len(b) == 3 and list(b) == ["f", "g", "h"]
    assert b.get("zzz") is None and b.pop("g") == 7
    b.clear()
    assert not b


def test_every_module_level_cache_is_bounded():
    """A dict memo at module level in the app must be a ``Bounded`` (or carry its own limit, like the
    exhibit caches): a new unbounded one grows for as long as the live server runs."""
    from app.components import delta, exhibit_view, report_quality
    from erw.exhibits import render, report
    from erw.services import peer_data, report_checks, street, verify

    for cache in (
        verify._CF_MEMO,
        peer_data._books,
        peer_data._shared,
        peer_data._memo,
        peer_data._cik_of,
        peer_data._failed,
        street._MEMO,
        exhibit_view._CTX,
        report_quality._PRIOR,
    ):
        assert isinstance(cache, Bounded)
    assert verify._CF_MEMO.limit <= 4  # one company's SEC facts is tens of MB
    assert delta.KEEP <= 48 and render._CACHE_SIZE <= 64 and report._CACHE_SIZE <= 64
    for i in range(40):
        report_checks.blocking({"n": i}, {})
    assert isinstance(report_checks._RUNS, Bounded) and len(report_checks._RUNS) <= 4


def test_remembered_lists_are_kept_compressed():
    from app.components import delta

    tree = [
        {"type": "Div", "namespace": "html", "props": {"children": f"card {i} " + "x" * 200}}
        for i in range(300)
    ]
    sig = delta.remember(tree)
    packed = delta._sent[sig]
    assert isinstance(packed, bytes) and len(packed) < len(json.dumps(tree)) / 10
    assert delta.recall(sig) == tree and delta.recall("unknown") is None
    delta.forget()


# ------------------------------------------------------------------ /healthz and the supervisor
def test_memory_usage_of_this_process():
    figures = memory.usage()
    if not figures:
        pytest.skip("this platform cannot report the process's memory")
    assert 5 < figures["rss_mb"] < 50_000
    assert memory.held_mb(figures) == max(figures["rss_mb"], figures.get("private_mb", 0.0))
    assert memory.usage(2**30 + 12345) == {} and memory.held_mb({}) is None  # no such process


def test_healthz_reports_memory(client):
    body = client.get("/healthz").get_json()
    assert body["ok"] is True and "commit" in body
    assert body["memory"] == {} or body["memory"]["rss_mb"] > 5


def _supervisor(monkeypatch, limit: int = 600) -> Any:
    spec = importlib.util.spec_from_file_location("live_server", ROOT / "scripts" / "live_server.py")
    assert spec and spec.loader
    live = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "live_server", live)
    spec.loader.exec_module(live)
    monkeypatch.setattr(live, "find_uv", lambda: "uv")
    args = types.SimpleNamespace(
        root=Path("."), home=Path("."), port=8050, interval=45, memory_limit_mb=limit
    )
    sup = live.Supervisor(args)
    monkeypatch.setattr(
        sup, "save", lambda **changes: [setattr(sup.status, k, v) for k, v in changes.items()]
    )
    sup.status.commit, sup.status.state, sup.status.app_port = "a" * 40, "serving", 8051
    return live, sup


def test_supervisor_restarts_the_app_over_the_memory_limit(monkeypatch):
    live, sup = _supervisor(monkeypatch)
    held = [250.0]
    deploys: list[tuple[str, str]] = []
    monkeypatch.setattr(sup, "app_memory", lambda: held[0])

    def deploy(sha: str, why: str = "") -> bool:
        deploys.append((sha, why))
        held[0] = 180.0  # the fresh copy
        return True

    monkeypatch.setattr(sup, "deploy", deploy)
    assert sup.check_memory() is False and not deploys and sup.status.memory_mb == 250.0
    held[0] = 766.0
    assert sup.check_memory() is True
    assert deploys == [("a" * 40, "memory restart of")]  # the same commit, a fresh process
    assert sup.status.memory_restarts == 1 and "766 MB (limit 600 MB)" in sup.status.last_memory_restart
    assert sup.status.memory_mb == 180.0
    held[0] = 900.0  # over again straight away: not restarted in a loop
    assert sup.check_memory() is False and len(deploys) == 1
    sup.last_memory_restart -= live.MEMORY_COOLDOWN_S + 1
    assert sup.check_memory() is True and len(deploys) == 2


def test_supervisor_memory_limit_can_be_off_and_unknown_memory_is_left_alone(monkeypatch):
    _live, sup = _supervisor(monkeypatch, limit=0)
    monkeypatch.setattr(sup, "deploy", lambda *a, **k: pytest.fail("restarted with the limit off"))
    monkeypatch.setattr(sup, "app_memory", lambda: 5000.0)
    assert sup.check_memory() is False
    _live, sup = _supervisor(monkeypatch)
    monkeypatch.setattr(sup, "deploy", lambda *a, **k: pytest.fail("restarted without a reading"))
    monkeypatch.setattr(sup, "app_memory", lambda: None)  # an older app, or /healthz did not answer
    assert sup.check_memory() is False


def test_supervisor_reads_memory_from_healthz(monkeypatch):
    live, sup = _supervisor(monkeypatch)
    answers = iter(
        [
            json.dumps({"ok": True, "memory": {"rss_mb": 60.0, "private_mb": 700.5, "peak_mb": 900.0}}),
            json.dumps({"ok": True, "commit": "abc"}),  # an app from before this change
        ]
    )
    monkeypatch.setattr(live, "http_get", lambda port, path: next(answers))
    assert sup.app_memory() == 700.5  # swapped out (small resident), still holding 700 MB
    assert sup.app_memory() is None


def test_supervisor_waits_for_requests_in_flight_before_stopping_the_old_app(monkeypatch):
    live, sup = _supervisor(monkeypatch)
    naps: list[float] = []

    def nap(seconds: float) -> None:
        naps.append(seconds)
        if len(naps) == 4:
            sup.flight(8051, -1)  # the request the old app was answering finishes

    monkeypatch.setattr(live.time, "sleep", nap)
    sup.flight(8051, +1)
    sup.drain(8051, timeout=60)
    assert len(naps) == 4 and sup.in_flight[8051] == 0
    sup.flight(8051, -1)
    assert sup.in_flight[8051] == 0  # never negative
