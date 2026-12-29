"""The homr wrapper cleans up after itself, reports homr's log on failure, and downloads weights once."""
import os
import sys
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from reader.engines.homr_engine import HomrEngine, read_positions

MARKER = "HOMR-LOG-MARKER staff detection blew up"


def install(monkeypatch, fail):
    calls = {"weights": 0}
    main = types.ModuleType("homr.main")

    def download_weights(**kw):
        calls["weights"] += 1

    def process_image(path, config, args):
        stem = os.path.splitext(path)[0]
        xml = stem + ".musicxml"
        with open(xml, "w", encoding="utf-8") as f:
            f.write("<score-partwise/>")
        with open(stem + ".txt", "w") as f:
            f.write("0 0.5 0.75 0.8 0.1\n0 0.5 0.25 0.8 0.1\n")
        open(stem + "_teaser.png", "wb").close()
        print(MARKER)
        print("Found 2 staffs")
        if fail:
            raise ValueError("original failure")
        return xml

    main.download_weights = download_weights
    main.process_image = process_image
    main.ProcessingConfig = lambda **kw: object()
    gen = types.ModuleType("homr.music_xml_generator")
    gen.XmlGeneratorArguments = lambda: object()
    monkeypatch.setitem(sys.modules, "homr", types.ModuleType("homr"))
    monkeypatch.setitem(sys.modules, "homr.main", main)
    monkeypatch.setitem(sys.modules, "homr.music_xml_generator", gen)
    return calls


def image(tmp_path):
    p = tmp_path / "page.png"
    p.write_bytes(b"x")
    return str(p)


def test_failure_cleans_up_and_reports_log(monkeypatch, tmp_path):
    install(monkeypatch, fail=True)
    with pytest.raises(RuntimeError) as exc:
        HomrEngine().read_page(image(tmp_path))
    msg = str(exc.value)
    assert MARKER in msg
    assert msg.index(MARKER) < msg.index("original failure")
    assert [p.name for p in tmp_path.iterdir()] == ["page.png"]


def test_success_returns_result_and_cleans_up(monkeypatch, tmp_path):
    calls = install(monkeypatch, fail=False)
    engine = HomrEngine()
    first = engine.read_page(image(tmp_path))
    engine.read_page(image(tmp_path))
    assert calls["weights"] == 1
    assert first.musicxml == "<score-partwise/>"
    assert [s["top"] for s in first.systems] == [0.2, 0.7]
    assert any("Found 2 staffs" in n for n in first.notes)
    assert [p.name for p in tmp_path.iterdir()] == ["page.png"]


def test_read_positions_skips_unparseable_lines(tmp_path):
    p = tmp_path / "p.txt"
    p.write_text("0 0.5 0.75 0.8 0.1\n0 abc 0.5 0.8 0.1\n0 0.5 0.25 0.8 0.1\nshort\n")
    assert [s["top"] for s in read_positions(str(p))] == [0.2, 0.7]
