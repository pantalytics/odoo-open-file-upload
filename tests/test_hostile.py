"""What a stranger can send the server: tokens, bodies, and a bucket that breaks off."""

from __future__ import annotations

import pytest

from odoo_open_file_upload import (  # fmt: skip
    Bucket,
    BucketError,
    Part,
    Signer,
    SignRefused,
    TokenRefused,
    issue,
    verify,
)

from .fakes import FakeBucket
from .lying_server import answers, http

SECRET = b"h" * 32
NOW = 1_800_000_000
MiB = 1 << 20


def token(prefix="jobs/a/", total=100 * MiB, **kw):
    return issue(SECRET, owner="a", prefix=prefix, max_total_bytes=total, ttl=600, now=NOW, **kw)


@pytest.fixture
def signer():
    return Signer(FakeBucket(), SECRET, max_file_bytes=20 << 30, clock=lambda: NOW)


def _bucket(endpoint):
    return Bucket(endpoint, "fsn1", "uploads", "AK", "SK", timeout=5)


# -- a connection that breaks off ----------------------------------------------------


def test_a_stream_cut_short_is_never_a_whole_object():
    """http.client ends a sized read quietly: 100 of 1000 bytes looked like the file."""
    with answers(http("200 OK", b"x" * 100, content_length="1000")) as (url, _):
        got = []
        with pytest.raises(BucketError) as exc:
            for chunk in _bucket(url).open_stream("k", chunk_size=64):
                got.append(chunk)
    assert exc.value.reason == "unreachable"
    assert b"".join(got) == b"x" * 100  # what came is given, so a caller can go on from it


def test_an_answer_cut_short_is_unreachable():
    cut = http("206 Partial Content", b"x" * 10, content_length="1000")
    with answers(cut) as (url, _), pytest.raises(BucketError) as exc:
        _bucket(url).get_range("k", 0, 999)
    assert exc.value.reason == "unreachable"


@pytest.mark.parametrize("raw", [b"", b"garbage that is no HTTP\r\n\r\n"])
def test_no_http_answer_is_unreachable(raw):
    with answers(raw) as (url, _), pytest.raises(BucketError) as exc:
        _bucket(url).head("k")
    assert exc.value.reason == "unreachable"


# -- tokens --------------------------------------------------------------------------


def test_every_changed_character_of_a_token_is_refused():
    good = token()
    for at in range(len(good)):
        bad = good[:at] + ("A" if good[at] != "A" else "B") + good[at + 1 :]
        with pytest.raises(TokenRefused):
            verify(SECRET, bad, now=NOW)


@pytest.mark.parametrize(
    "bad",
    ["", ".", "..", "v1..", "v1.é.AAAA", "v1.AAAA.é", "v2.a.b", "a" * 5000, None, 5, "v1.🚀.x"],
)
def test_a_token_that_is_no_token_is_malformed(bad):
    with pytest.raises(TokenRefused) as exc:
        verify(SECRET, bad, now=NOW)
    assert exc.value.reason == "malformed"


def test_another_servers_token_is_refused():
    other = issue(b"o" * 32, owner="a", prefix="jobs/a/", max_total_bytes=1, ttl=60, now=NOW)
    with pytest.raises(TokenRefused) as exc:
        verify(SECRET, other, now=NOW)
    assert exc.value.reason == "bad_signature"


def test_a_token_is_no_use_for_another_persons_key(signer):
    created = signer.create(token("jobs/b/"), {"name": "b.zip", "size": 9 * MiB})
    seal = {"size": created["size"], "sizeSig": created["sizeSig"]}
    signer.bucket.uploads["U"] = [Part(1, '"a"', MiB)]
    for op in ("part", "list", "complete", "abort"):
        body = {"key": created["key"], "uploadId": "U", "partNumber": 1, **seal}
        assert signer.handle(op, token("jobs/a/"), body)[1]["error"] == "bad_key"
    assert signer.bucket.aborted == []


def test_a_seal_is_no_use_for_another_key(signer):
    t = token()
    a = signer.create(t, {"name": "a.zip", "size": 9 * MiB})
    b = signer.create(t, {"name": "b.zip", "size": 90 * MiB})
    mixed = {"key": a["key"], "uploadId": "U", "size": b["size"], "sizeSig": b["sizeSig"]}
    assert signer.handle("part", t, {**mixed, "partNumber": 9})[1]["error"] == "bad_request"


@pytest.mark.parametrize("sig", ["é", "🚀" * 10, "0" * 64, 5, None, ""])
def test_a_seal_that_is_none_is_a_bad_request(signer, sig):
    t = token()
    key = signer.create(t, {"name": "a.zip", "size": 9 * MiB})["key"]
    body = {"key": key, "uploadId": "U", "partNumber": 1, "size": 9 * MiB, "sizeSig": sig}
    assert signer.handle("part", t, body)[1]["error"] == "bad_request"


@pytest.mark.parametrize("name", ["\ud800.zip", "a" * 1025, "", None, ["x"], {"a": 1}])
def test_odd_names_never_break_the_server(signer, name):
    status, out = signer.handle("put", token(), {"name": name, "size": 1})
    assert status in (200, 400)
    if status == 200:
        assert out["key"].startswith("jobs/a/")


# -- part sizes ----------------------------------------------------------------------


def test_a_part_size_is_sealed_with_the_size(signer):
    t = token(total=20 << 30)
    out = signer.create(t, {"name": "a.zip", "size": 100 * MiB, "partSize": 40 * MiB})
    assert out["partSize"] == 40 * MiB
    seal = {k: out[k] for k in ("key", "size", "sizeSig", "partSize")}
    assert signer.handle("part", t, {**seal, "uploadId": "U", "partNumber": 3})[0] == 200
    assert signer.handle("part", t, {**seal, "uploadId": "U", "partNumber": 4})[0] == 400
    for other in (None, 8 * MiB, 50 * MiB):  # a part size create did not seal
        body = {**seal, "partSize": other, "uploadId": "U", "partNumber": 1}
        assert signer.handle("part", t, body)[1]["error"] == "bad_request"


@pytest.mark.parametrize("size", [0, -1, 5 * MiB - 1, (5 << 30) + 1, "8", True, 1.5])
def test_a_part_size_outside_s3s_limits_is_refused(signer, size):
    body = {"name": "a.zip", "size": 100 * MiB, "partSize": size}
    assert signer.handle("create", token(), body)[1]["error"] == "bad_request"


def test_without_a_part_size_nothing_changed(signer):
    out = signer.create(token(), {"name": "a.zip", "size": 9 * MiB})
    assert sorted(out) == ["headers", "key", "method", "size", "sizeSig", "url"]


# -- complete ------------------------------------------------------------------------


def _created(signer, t, size=10 * MiB):
    out = signer.create(t, {"name": "a.zip", "size": size})
    return {"key": out["key"], "uploadId": "U", "size": out["size"], "sizeSig": out["sizeSig"]}


def test_complete_with_a_part_missing_is_incomplete(signer):
    t = token()
    body = _created(signer, t)
    signer.bucket.uploads["U"] = [Part(2, '"b"', 2 * MiB)]
    with pytest.raises(SignRefused) as exc:
        signer.complete(t, body)
    assert exc.value.reason == "incomplete"
    assert signer.bucket.aborted == []  # the missing part can still come
    assert signer.handle("complete", t, body)[0] == 409
    signer.bucket.uploads["U"] = [Part(1, '"a"', 8 * MiB), Part(2, '"b"', 2 * MiB)]
    assert signer.handle("complete", t, body)[0] == 200


def test_complete_again_after_a_lost_answer_says_done(signer):
    t = token()
    body = _created(signer, t)
    assert signer.handle("complete", t, body) == (404, {"error": "not_found"})
    signer.bucket.objects[body["key"]] = 10 * MiB
    status, out = signer.handle("complete", t, body)
    assert (status, out["done"], out["key"]) == (200, True, body["key"])
    signer.bucket.objects[body["key"]] = 9 * MiB  # something else is there
    assert signer.handle("complete", t, body)[0] == 404


# -- the routes ----------------------------------------------------------------------


@pytest.fixture
def client(signer):
    pytest.importorskip("starlette")
    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from odoo_open_file_upload.starlette import routes

    return TestClient(Starlette(routes=routes(signer)))


@pytest.mark.parametrize("raw", [b"[" * 16000, b"\xff\xfe", b"null", b"[]", b'"x"', b"1" * 9999])
def test_a_body_that_is_no_object_is_a_bad_request(client, raw):
    r = client.post(f"/uploads/{token()}/s3/put", content=raw)
    assert (r.status_code, r.json()["error"]) == (400, "bad_request")


def test_a_huge_body_is_refused_before_it_is_read(client):
    read = 0

    def endless():
        nonlocal read
        for _ in range(1000):
            read += 1
            yield b"x" * 10_000

    import asyncio

    from starlette.requests import Request

    route = next(r for r in client.app.routes if r.path.endswith("/put"))
    chunks = endless()

    async def receive():
        return {"type": "http.request", "body": next(chunks), "more_body": True}

    scope = {"type": "http", "method": "POST", "path_params": {"token": "x"}, "headers": []}
    answer = asyncio.run(route.endpoint(Request(scope, receive)))
    assert answer.status_code == 413
    assert read <= 2
