"""/health stays responsive while a read is running; reads still go one at a time."""
import base64
import io
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient
from PIL import Image

from reader import app as service
from reader.engines.base import Engine, PageResult

SHAPE = {"page", "musicxml", "systems", "seconds", "notes", "prepared", "words", "seen", "chords", "staves", "barlines"}


class Fake(Engine):
    name = "fake"

    def __init__(self, entered=None, release=None, pause=0.0):
        self.entered, self.release, self.pause = entered, release, pause
        self.current = self.max = 0
        self.guard = threading.Lock()

    def read_page(self, path):
        with self.guard:
            self.current += 1
            self.max = max(self.max, self.current)
        try:
            if self.entered:
                self.entered.set()
            if self.release:
                assert self.release.wait(10)
            time.sleep(self.pause)
        finally:
            with self.guard:
                self.current -= 1
        return PageResult(musicxml="<score-partwise/>", seconds=0.1, engine="fake", systems=[{"left": 0.1, "top": 0.2, "right": 0.9, "bottom": 0.3}])


def body():
    b = io.BytesIO()
    Image.new("RGB", (800, 1000), "white").save(b, "PNG")
    return {"data": base64.b64encode(b.getvalue()).decode()}


def install(monkeypatch, fake):
    monkeypatch.setattr(service, "ENGINES", {"fake": fake})
    monkeypatch.setattr(service, "DEFAULT", "fake")
    return TestClient(service.app)


def post_in_thread(c, results):
    t = threading.Thread(target=lambda: results.append(c.post("/read", json=body())))
    t.start()
    return t


def test_health_answers_while_reading(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    c = install(monkeypatch, Fake(entered, release))
    results = []
    t = post_in_thread(c, results)
    try:
        assert entered.wait(10)
        h = c.get("/health")
        assert h.status_code == 200 and h.json()["busy"] is True
    finally:
        release.set()
        t.join(20)
    r = results[0]
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["engine"] == "fake"
    assert SHAPE <= set(out["pages"][0])
    assert c.get("/health").json()["busy"] is False


def test_health_answers_with_a_second_read_queued(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    c = install(monkeypatch, Fake(entered, release))
    results = []
    t1 = post_in_thread(c, results)
    t2 = None
    try:
        assert entered.wait(10)
        t2 = post_in_thread(c, results)
        time.sleep(0.5)  # let the second request reach the lock
        h = c.get("/health")
        assert h.status_code == 200 and h.json()["busy"] is True
    finally:
        release.set()
        t1.join(20)
        if t2:
            t2.join(20)
    assert [r.status_code for r in results] == [200, 200]


def test_reads_do_not_overlap(monkeypatch):
    fake = Fake(pause=0.2)
    c = install(monkeypatch, fake)
    results = []
    ts = [post_in_thread(c, results) for _ in range(2)]
    for t in ts:
        t.join(20)
    assert [r.status_code for r in results] == [200, 200]
    assert fake.max == 1


def test_bad_upload_is_still_400(monkeypatch):
    c = install(monkeypatch, Fake())
    r = c.post("/read", json={"data": base64.b64encode(b"hello").decode()})
    assert r.status_code == 400
