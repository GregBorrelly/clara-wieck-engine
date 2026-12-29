"""Clara Wieck reader: a sheet-music reading service built on homr. Images and PDFs in, MusicXML out.

POST /read   multipart field "file" (image or PDF), optional "engine"
             or JSON {"data": "<base64 or data URL>", "engine": "homr"}
GET  /health engines available and whether a request is running

Pages are read one at a time: the engines are CPU-heavy, and running two at once on a
small server only makes both slower.
"""
from __future__ import annotations

import base64
import os
import tempfile
import threading

from fastapi import FastAPI, HTTPException, Request, UploadFile
from starlette.concurrency import run_in_threadpool

from .engines.base import Engine
from .engines.homr_engine import HomrEngine
from .pages import BadUpload, is_pdf, save_pages
from .prepare import Prepared, prepare
from .chords import find as find_chords, staff_count
from .words import find as find_words, heading

ENGINES: dict[str, Engine] = {e.name: e for e in (HomrEngine(),) if e.available()}
DEFAULT = os.environ.get("READER_ENGINE", "homr")
MAX_BYTES = int(os.environ.get("READER_MAX_BYTES", 40 * 1024 * 1024))
WORDS = os.environ.get("READER_WORDS", "1") != "0"      # read the words on the page (title, tempo, "Fine"); "0" switches it off
PREPARE = os.environ.get("READER_PREPARE", "1") != "0"  # straighten and crop photographs before reading; "0" switches it off
CHORDS = os.environ.get("READER_CHORDS", "1") != "0"    # read chord symbols over the music ("Am7", "G/B"); "0" switches it off
TOKEN = os.environ.get("READER_TOKEN")  # optional shared secret with the app

app = FastAPI(title="Clara Wieck reader")
_lock = threading.Lock()


def _check_token(request: Request) -> None:
    if TOKEN and request.headers.get("authorization") != f"Bearer {TOKEN}":
        raise HTTPException(401, "missing or wrong token")


@app.get("/health")
def health():
    return {"ok": True, "name": "Clara Wieck reader", "engines": list(ENGINES), "default": DEFAULT if DEFAULT in ENGINES else None, "busy": _lock.locked()}


@app.post("/read")
async def read(request: Request):
    _check_token(request)
    engine_name = DEFAULT
    want_chords = True
    ctype = request.headers.get("content-type", "")
    if ctype.startswith("multipart/"):
        form = await request.form()
        upload = form.get("file")
        if not isinstance(upload, UploadFile) and not hasattr(upload, "read"):
            raise HTTPException(400, "send the image or PDF in a field named 'file'")
        data = await upload.read()
        engine_name = str(form.get("engine") or engine_name)
    else:
        try:
            body = await request.json()
        except ValueError:  # JSONDecodeError and UnicodeDecodeError
            raise HTTPException(400, "the body must be valid JSON") from None
        if not isinstance(body, dict):
            raise HTTPException(400, "the body must be a JSON object")
        raw = body.get("data")
        if not isinstance(raw, str):
            raise HTTPException(400, "data must be a base64 string")
        try:
            data = base64.b64decode(raw.split(",", 1)[-1], validate=False)
        except ValueError:  # binascii.Error is a ValueError
            raise HTTPException(400, "data must be base64") from None
        if "engine" in body and body["engine"] is not None and not isinstance(body["engine"], str):
            raise HTTPException(400, "engine must be a string")
        engine_name = body.get("engine") or engine_name
        want_chords = body.get("chords", True) is not False   # a second reading of the same page can do without
    if not data:
        raise HTTPException(400, "the file is empty")
    if len(data) > MAX_BYTES:
        raise HTTPException(413, f"the file is larger than {MAX_BYTES // (1024 * 1024)} MB")
    engine = ENGINES.get(engine_name)
    if engine is None:
        raise HTTPException(400, f"unknown engine '{engine_name}'; available: {', '.join(ENGINES) or 'none'}")

    try:
        out = await run_in_threadpool(_read_all, data, engine, want_chords)
    except BadUpload as e:
        raise HTTPException(400, str(e)) from None
    return {"engine": engine.name, "pages": out}


def _read_all(data: bytes, engine: Engine, want_chords: bool) -> list:
    """All the blocking work of one /read, run in a worker thread so the event loop (and /health) stays free.
    The lock is taken here, never on the loop; the temp dir lives until the last page is read."""
    with tempfile.TemporaryDirectory() as work:
        from_pdf = is_pdf(data)
        pages = save_pages(data, work)
        out = []
        with _lock:
            for i, path in enumerate(pages):
                try:
                    # A photograph is straightened and cut down to its page first; a PDF's pages are already flat.
                    ready = Prepared() if from_pdf or not PREPARE else prepare(path)
                    text = find_words(path) if WORDS else []   # before the engine runs: it may tidy the picture away
                    try:
                        staves, music_top = staff_count(path, with_top=True)   # a melody has one staff per line
                    except Exception:
                        staves, music_top = None, None
                    if WORDS and music_top:
                        # The heading read again on its own: it replaces what the page-wide reading made of that strip.
                        head = heading(path, music_top)
                        if head:
                            text = [w for w in text if w["bottom"] > music_top] + head
                    kept = os.path.join(work, f"page-{i}-as-read.png")
                    if CHORDS and want_chords:
                        import shutil
                        shutil.copyfile(path, kept)
                    r = engine.read_page(path)
                    # Chord symbols are found over each line of music, so after the engine has said where the lines are.
                    # Their "px" is across the page as read, in pixels, as the engine gives each note's position.
                    chords, layout = [], {}
                    if CHORDS and want_chords and os.path.exists(kept):
                        import cv2
                        w = cv2.imread(kept, cv2.IMREAD_GRAYSCALE).shape[1]
                        chords = [{**c, **ready.back(c), "x": c["x"], "y": c["y"], "px": round(c["left"] * w), "px_right": round(c["right"] * w)}
                                  for c in find_chords(kept, r.systems, layout=layout)]
                    out.append({"page": i + 1, "musicxml": r.musicxml, "systems": [ready.back(b) for b in r.systems],
                                "seconds": round(r.seconds, 2), "notes": ready.notes + r.notes, "prepared": ready.changed,
                                # Each line of text: where it is on the photo as sent, and (x, y) on the page as read,
                                # which is what "seen" gives the lines of music in, so the two can be set side by side.
                                "words": [{**w, **ready.back(w), "x": round((w["left"] + w["right"]) / 2, 4), "y": round((w["top"] + w["bottom"]) / 2, 4)} for w in text],
                                "seen": r.systems, "chords": chords, "staves": staves, "barlines": layout.get("barlines") or []})
                except Exception as e:  # one bad page shouldn't lose the others
                    out.append({"page": i + 1, "error": f"{type(e).__name__}: {e}"[:300]})
    return out
