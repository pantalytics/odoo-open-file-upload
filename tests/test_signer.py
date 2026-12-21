from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest

from odoo_open_file_upload import Part, Signer, SignRefused, TokenRefused, issue
from odoo_open_file_upload.signer import safe_name

from .fakes import FakeBucket

SECRET = b"k" * 32
NOW = 1_800_000_000
MiB = 1 << 20


@pytest.fixture
def bucket():
    return FakeBucket()


@pytest.fixture
def signer(bucket):
    return Signer(bucket, SECRET, max_file_bytes=100 * MiB, url_expires=900, clock=lambda: NOW)


def token(total=500 * MiB, ttl=3600, prefix="batches/b1/"):
    return issue(SECRET, owner="m1", prefix=prefix, max_total_bytes=total, ttl=ttl, now=NOW)


def q(url):
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query, keep_blank_values=True).items()}


def test_put_signs_length_under_prefix(signer):
    out = signer.put(token(), {"name": "factuur 1.pdf", "type": "application/pdf", "size": 1234})
    assert out["method"] == "PUT"
    assert out["key"].startswith("batches/b1/") and out["key"].endswith("/factuur 1.pdf")
    params = q(out["url"])
    assert params["X-Amz-SignedHeaders"] == "content-length;host;x-amz-acl"
    assert out["headers"] == {"x-amz-acl": "private"}
    assert params["X-Amz-Expires"] == "900"
    assert urlsplit(out["url"]).path == "/uploads/" + out["key"].replace(" ", "%20")


def test_keys_are_unique(signer):
    body = {"name": "a.pdf", "size": 1}
    assert signer.put(token(), body)["key"] != signer.put(token(), body)["key"]


def test_put_too_large(signer):
    with pytest.raises(SignRefused) as exc:
        signer.put(token(), {"name": "a", "size": 100 * MiB + 1})
    assert exc.value.reason == "too_large"


def test_put_over_budget_counts_stored(signer, bucket):
    bucket.objects["batches/b1/x/old.zip"] = 450 * MiB
    bucket.objects["batches/other/y.zip"] = 450 * MiB  # another batch: not counted
    signer.put(token(), {"name": "a", "size": 50 * MiB})
    with pytest.raises(SignRefused) as exc:
        signer.put(token(), {"name": "a", "size": 50 * MiB + 1})
    assert exc.value.reason == "over_budget"


def test_put_over_five_gib_must_be_multipart(bucket):
    s = Signer(bucket, SECRET, max_file_bytes=20 << 30, clock=lambda: NOW)
    with pytest.raises(SignRefused) as exc:
        s.put(token(total=30 << 30), {"name": "a", "size": (5 << 30) + 1})
    assert exc.value.reason == "use_multipart"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"name": "a"},
        {"name": "a", "size": -1},
        {"name": "a", "size": "1"},
        {"name": "a", "size": True},
        {"name": "", "size": 1},
        {"name": "a", "size": 1, "type": 5},
    ],
)
def test_put_bad_request(signer, body):
    with pytest.raises(SignRefused) as exc:
        signer.put(token(), body)
    assert exc.value.reason == "bad_request"


def test_create_then_part_list_abort(signer):
    t = token()
    created = signer.create(t, {"name": "backup.zip", "type": "application/zip", "size": 90 * MiB})
    assert created["method"] == "POST" and "uploads" in q(created["url"])
    key = created["key"]
    sealed = {"size": created["size"], "sizeSig": created["sizeSig"]}
    part = signer.part(t, {"key": key, "uploadId": "U1", "partNumber": 7, **sealed})
    assert "content-length" in part["url"].lower()
    with pytest.raises(SignRefused):  # a size create did not sign
        signer.part(
            t,
            {
                "key": key,
                "uploadId": "U1",
                "partNumber": 7,
                "size": 91 * MiB,
                "sizeSig": created["sizeSig"],
            },
        )
    with pytest.raises(SignRefused):  # 90 MiB is 12 parts of 8 MiB
        signer.part(t, {"key": key, "uploadId": "U1", "partNumber": 13, **sealed})
    assert q(part["url"])["partNumber"] == "7" and q(part["url"])["uploadId"] == "U1"
    assert q(signer.list(t, {"key": key, "uploadId": "U1"})["url"])["uploadId"] == "U1"
    assert signer.abort(t, {"key": key, "uploadId": "U1"})["method"] == "DELETE"


@pytest.mark.parametrize("number", [0, 10001, "1"])
def test_part_number_range(signer, number):
    with pytest.raises(SignRefused):
        signer.part(token(), {"key": "batches/b1/k", "uploadId": "U", "partNumber": number})


@pytest.mark.parametrize("key", ["batches/b2/k", "batches/b1/../b2/k", "other", "batches/b1x"])
def test_keys_outside_prefix_refused(signer, key):
    for op in ("part", "list", "complete", "abort"):
        body = {"key": key, "uploadId": "U", "partNumber": 1}
        with pytest.raises(SignRefused) as exc:
            getattr(signer, op)(token(), body)
        assert exc.value.reason == "bad_key"


def test_complete_measures_parts(signer, bucket):
    t = token()
    bucket.uploads["U1"] = [Part(1, '"a"', 60 * MiB), Part(2, '"b"', 30 * MiB)]
    out = signer.complete(t, {"key": "batches/b1/k/f.zip", "uploadId": "U1"})
    assert out["method"] == "POST" and q(out["url"])["uploadId"] == "U1"
    assert bucket.aborted == []


def test_complete_over_file_cap_aborts(signer, bucket):
    bucket.uploads["U1"] = [Part(1, '"a"', 60 * MiB), Part(2, '"b"', 41 * MiB)]
    with pytest.raises(SignRefused) as exc:
        signer.complete(token(), {"key": "batches/b1/k/f.zip", "uploadId": "U1"})
    assert exc.value.reason == "too_large"
    assert bucket.aborted == ["U1"]


def test_complete_over_budget_aborts(signer, bucket):
    bucket.objects["batches/b1/x"] = 450 * MiB
    bucket.uploads["U1"] = [Part(1, '"a"', 60 * MiB)]
    with pytest.raises(SignRefused) as exc:
        signer.complete(token(), {"key": "batches/b1/k/f.zip", "uploadId": "U1"})
    assert exc.value.reason == "over_budget"
    assert bucket.aborted == ["U1"]


def test_expired_token_refused(signer):
    t = issue(SECRET, owner="m", prefix="p/", max_total_bytes=1, ttl=10, now=NOW - 10)
    with pytest.raises(TokenRefused) as exc:
        signer.put(t, {"name": "a", "size": 1})
    assert exc.value.reason == "expired"


def test_check(signer, bucket):
    bucket.objects["batches/b1/k/a.pdf"] = 10
    assert signer.check(token(), "batches/b1/k/a.pdf") == 10
    with pytest.raises(SignRefused):
        signer.check(token(), "batches/b2/a.pdf")
    bucket.objects["batches/b1/k/big"] = 100 * MiB + 1
    with pytest.raises(SignRefused) as exc:
        signer.check(token(), "batches/b1/k/big")
    assert exc.value.reason == "too_large"


def test_handle_statuses(signer, bucket):
    t = token()
    assert signer.handle("put", t, {"name": "a", "size": 1})[0] == 200
    assert signer.handle("nope", t, {}) == (404, {"error": "unknown_operation"})
    assert signer.handle("put", t, []) == (400, {"error": "bad_request"})
    assert signer.handle("put", "v1.x.y", {}) == (401, {"error": "malformed"})
    status, body = signer.handle("put", t, {"name": "a", "size": 200 * MiB})
    assert (status, body["error"]) == (413, "too_large")
    status, body = signer.handle("complete", t, {"key": "batches/b1/k", "uploadId": "gone"})
    assert (status, body) == (404, {"error": "not_found"})


@pytest.mark.parametrize(
    ("raw", "safe"),
    [
        ("a.pdf", "a.pdf"),
        ("../../etc/passwd", "passwd"),
        ("C:\\x\\y.png", "y.png"),
        ("..", "file"),
        ("a\x00b\nc.txt", "abc.txt"),
        ("é" * 150 + ".jpeg", "é" * 97 + ".jpeg"),
    ],
)
def test_safe_name(raw, safe):
    assert safe_name(raw) == safe
    assert len(safe_name(raw).encode()) <= 200
