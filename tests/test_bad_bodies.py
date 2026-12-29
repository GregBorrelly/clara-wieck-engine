"""Malformed or wrongly-typed JSON bodies get a 400, and the token is checked first."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from reader import app as service
from tests.test_concurrency import Fake, body, install

JSON = {"content-type": "application/json"}


def post(c, raw, headers=JSON):
    return c.post("/read", content=raw, headers=headers)


@pytest.mark.parametrize("raw", ["not json", "[1,2]", "null", '"str"', "{}", '{"data": 5}', '{"data": [1]}', '{"data": null}', '{"data": "abc"}'])
def test_bad_bodies_are_400(monkeypatch, raw):
    c = install(monkeypatch, Fake())
    r = post(c, raw)
    assert r.status_code == 400, r.text


def test_engine_must_be_a_string(monkeypatch):
    c = install(monkeypatch, Fake())
    r = c.post("/read", json={**body(), "engine": 3})
    assert r.status_code == 400


def test_invalid_utf8_is_400(monkeypatch):
    c = install(monkeypatch, Fake())
    assert post(c, b"\xff\xfe").status_code == 400


def test_token_is_checked_before_the_body(monkeypatch):
    c = install(monkeypatch, Fake())
    monkeypatch.setattr(service, "TOKEN", "secret")
    assert post(c, "not json").status_code == 401
    assert post(c, "not json", {**JSON, "authorization": "Bearer secret"}).status_code == 400


def test_valid_request_still_reads(monkeypatch):
    c = install(monkeypatch, Fake())
    r = c.post("/read", json=body())
    assert r.status_code == 200, r.text
    assert len(r.json()["pages"]) == 1
