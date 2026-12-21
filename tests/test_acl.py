"""Every object made through this package is private, and the client cannot ask otherwise.

Measured 2026-12-21 on Hetzner Object Storage (README, "Hetzner Object
Storage"): a presigned PUT that signed only host and content-length took an
extra, unsigned ``x-amz-acl: public-read`` and the object became readable to
anyone. Now ``x-amz-acl: private`` is signed into every request that makes an
object, so another value, or none, fails the signature. moto checks no
signatures; these tests check what is signed.
"""

from __future__ import annotations

import datetime as dt
from urllib.parse import parse_qs, urlsplit

import pytest

from odoo_open_file_upload import Signer, issue
from odoo_open_file_upload.bucket import PRIVATE

from .fakes import FakeBucket

SECRET = b"k" * 32
NOW = 1_800_000_000
WHEN = dt.datetime(2027, 1, 15, 12, tzinfo=dt.timezone.utc)


def q(url):
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query, keep_blank_values=True).items()}


def signed_headers(url):
    return q(url)["X-Amz-SignedHeaders"].split(";")


@pytest.fixture
def bucket():
    return FakeBucket()


def test_private_is_the_one_value():
    assert PRIVATE == {"x-amz-acl": "private"}


def test_presign_put_signs_the_acl(bucket):
    assert signed_headers(bucket.presign_put("a/b", 600)) == ["host", "x-amz-acl"]
    url = bucket.presign_put("a/b", 600, content_length=10)
    assert signed_headers(url) == ["content-length", "host", "x-amz-acl"]


def test_presign_create_signs_the_acl(bucket):
    url = bucket.presign_create("a/b", 600)
    assert signed_headers(url) == ["host", "x-amz-acl"]
    assert "uploads" in q(url) and urlsplit(url).path == "/uploads/a/b"


def test_another_acl_is_another_signature(bucket):
    """What the bucket recomputes from a request with ``public-read`` does not match."""
    ours = q(bucket.presign_put("a/b", 600, content_length=10, now=WHEN))["X-Amz-Signature"]
    theirs = bucket.presign(
        "PUT",
        "a/b",
        600,
        headers={"x-amz-acl": "public-read", "content-length": "10"},
        now=WHEN,
    )
    assert q(theirs)["X-Amz-Signature"] != ours
    assert q(bucket.presign_put("a/b", 600, content_length=10, now=WHEN))["X-Amz-Signature"] == ours


def test_parts_list_complete_abort_take_no_acl(bucket):
    """S3 sets a multipart object's ACL at create; the other requests take none."""
    assert "x-amz-acl" not in signed_headers(bucket.sign_part("a/b", "U", 1, 600))
    for method in ("GET", "POST", "DELETE"):
        url = bucket.presign(method, "a/b", 600, query={"uploadId": "U"})
        assert "x-amz-acl" not in signed_headers(url)


def test_signer_answers_carry_the_header(bucket):
    signer = Signer(bucket, SECRET, max_file_bytes=1 << 30, clock=lambda: NOW)
    t = issue(SECRET, owner="m", prefix="b/", max_total_bytes=1 << 30, ttl=60, now=NOW)
    put = signer.put(t, {"name": "a.pdf", "size": 5})
    create = signer.create(t, {"name": "a.zip", "size": 200 << 20})
    for answer in (put, create):
        assert answer["headers"] == PRIVATE
        assert "x-amz-acl" in signed_headers(answer["url"])
    assert signer.handle("create", t, {"name": "a.zip", "size": 9})[1]["headers"] == PRIVATE


def test_server_side_writes_are_private(bucket, monkeypatch):
    sent = []

    def call(method, key="", **kw):
        sent.append((method, kw.get("headers") or {}))
        body = (
            b"<InitiateMultipartUploadResult><UploadId>U</UploadId></InitiateMultipartUploadResult>"
        )
        return body, {}

    monkeypatch.setattr(bucket, "_call", call)
    bucket.put("a/b", b"x")
    bucket.create_multipart("a/c", "application/zip")
    assert [h.get("x-amz-acl") for _, h in sent] == ["private", "private"]
