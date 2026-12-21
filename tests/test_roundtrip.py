"""Real HTTP against a local S3 server (moto, started by conftest.py).

moto does not check signatures or expiry, so this proves that the requests
are well formed and that the whole flow works; that a provider accepts our
signatures is shown by the AWS examples in test_sigv4.py, and expiry by the
unit tests. A real Hetzner bucket was not part of these tests.
"""

from __future__ import annotations

import hashlib
import os
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

import pytest

from odoo_open_file_upload import Bucket, BucketError, Signer, SignRefused, issue
from odoo_open_file_upload.bucket import PRIVATE
from odoo_open_file_upload.signer import PART_SIZE

MiB = 1 << 20
SECRET = b"r" * 32
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http(method, url, data=None, headers=None):
    """What a browser does with a presigned URL: a plain request, no auth of its own."""
    headers = dict(headers or {})
    if data is not None:  # urllib would send a form content type, which moto then parses
        headers.setdefault("content-type", "application/octet-stream")
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with OPENER.open(req, timeout=30) as resp:
        return resp.status, resp.read(), resp.headers


def test_presigned_put_get_range_stream_delete(bucket):
    data = os.urandom(3 * MiB + 17)
    url = bucket.presign_put("a/b c.bin", 600, content_length=len(data))
    status, _, _ = http("PUT", url, data, {"content-type": "application/octet-stream", **PRIVATE})
    assert status == 200
    assert bucket.head("a/b c.bin") == len(data)
    assert bucket.get_range("a/b c.bin", 10, 19) == data[10:20]
    status, body, _ = http(
        "GET", bucket.presign_get("a/b c.bin", 600), headers={"range": "bytes=5-9"}
    )
    assert (status, body) == (206, data[5:10])
    chunks = list(bucket.open_stream("a/b c.bin", chunk_size=MiB))
    assert b"".join(chunks) == data and len(chunks) >= 4
    assert b"".join(bucket.open_stream("a/b c.bin", start=MiB)) == data[MiB:]
    assert bucket.list_objects("a/") == [("a/b c.bin", len(data))]
    bucket.delete("a/b c.bin")
    with pytest.raises(BucketError) as exc:
        bucket.head("a/b c.bin")
    assert exc.value.reason == "not_found"


def test_server_side_multipart(bucket):
    data = os.urandom(11 * MiB)
    upload_id = bucket.create_multipart("big/backup.zip", "application/zip")
    etags = []
    for n, start in enumerate(range(0, len(data), 5 * MiB), start=1):
        url = bucket.sign_part("big/backup.zip", upload_id, n, 600)
        _, _, headers = http("PUT", url, data[start : start + 5 * MiB])
        etags.append((n, headers["ETag"]))
    parts = bucket.list_parts("big/backup.zip", upload_id)
    assert [(p.number, p.size) for p in parts] == [(1, 5 * MiB), (2, 5 * MiB), (3, MiB)]
    assert [(p.number, p.etag) for p in parts] == etags
    assert bucket.complete("big/backup.zip", upload_id, parts)
    got = hashlib.sha256(b"".join(bucket.open_stream("big/backup.zip"))).digest()
    assert got == hashlib.sha256(data).digest()


def test_abort(bucket):
    upload_id = bucket.create_multipart("x/y")
    http("PUT", bucket.sign_part("x/y", upload_id, 1, 600), b"z" * 10)
    bucket.abort("x/y", upload_id)
    with pytest.raises(BucketError) as exc:
        bucket.list_parts("x/y", upload_id)
    assert exc.value.reason == "not_found"


def test_signer_flow_like_uppy(bucket):
    """Every S3 request goes from the 'browser' to the bucket with a URL the signer made."""
    signer = Signer(bucket, SECRET, max_file_bytes=20 * MiB)
    token = issue(SECRET, owner="m1", prefix="batches/t1/", max_total_bytes=20 * MiB, ttl=600)

    # single file: put
    small = b"%PDF-1.4 hello"
    out = signer.put(token, {"name": "a.pdf", "type": "application/pdf", "size": len(small)})
    # The browser sends the signer's headers (x-amz-acl: private), as Uppy does.
    http("PUT", out["url"], small, {"content-type": "application/pdf", **out["headers"]})
    assert signer.check(token, out["key"]) == len(small)

    # multipart: create, parts, list, complete, all through presigned URLs
    data = os.urandom(12 * MiB)
    created = signer.create(
        token, {"name": "backup.zip", "type": "application/zip", "size": len(data)}
    )
    key = created["key"]
    sealed = {"size": created["size"], "sizeSig": created["sizeSig"]}
    _, body, _ = http(
        "POST", created["url"], b"", {"content-type": "application/zip", **created["headers"]}
    )
    upload_id = re.search(rb"<UploadId>([^<]+)</UploadId>", body).group(1).decode()
    etags = []
    for n, start in enumerate(range(0, len(data), PART_SIZE), start=1):
        url = signer.part(token, {"key": key, "uploadId": upload_id, "partNumber": n, **sealed})[
            "url"
        ]
        etags.append(http("PUT", url, data[start : start + PART_SIZE])[2]["ETag"])
    listed = signer.list(token, {"key": key, "uploadId": upload_id})["url"]
    assert http("GET", listed)[1].count(b"<Part>") == 2
    done = signer.complete(token, {"key": key, "uploadId": upload_id})["url"]
    xml = "".join(
        f"<Part><PartNumber>{n}</PartNumber><ETag>{e}</ETag></Part>" for n, e in enumerate(etags, 1)
    )
    status, body, _ = http(
        "POST", done, f"<CompleteMultipartUpload>{xml}</CompleteMultipartUpload>".encode()
    )
    assert status == 200 and b"CompleteMultipartUploadResult" in body
    assert signer.check(token, key) == len(data)
    assert bucket.get_range(key, 0, 99) == data[:100]

    # the batch now holds 12 MiB and a bit of its 20: another 12 MiB is over budget
    with pytest.raises(SignRefused) as exc:
        signer.create(token, {"name": "again.zip", "size": len(data)})
    assert exc.value.reason == "over_budget"


def test_parts_are_bound_to_the_declared_size(bucket):
    """A client that declared 6 MiB gets one part URL, signed for 6 MiB, and no more."""
    signer = Signer(bucket, SECRET, max_file_bytes=6 * MiB)
    token = issue(SECRET, owner="m1", prefix="batches/t2/", max_total_bytes=100 * MiB, ttl=600)
    created = signer.create(token, {"name": "x.bin", "size": 6 * MiB})
    upload_id = bucket.create_multipart(created["key"])
    sealed = {"size": created["size"], "sizeSig": created["sizeSig"]}
    body = {"key": created["key"], "uploadId": upload_id, **sealed}
    url = signer.part(token, {**body, "partNumber": 1})
    assert "content-length" in url["url"].lower()  # signed, so a real bucket refuses other sizes
    with pytest.raises(SignRefused) as exc:
        signer.part(token, {**body, "partNumber": 2})
    assert exc.value.reason == "bad_request"


def test_complete_over_cap_aborts_in_bucket(bucket):
    """The measure at complete stays as a second line: parts that slipped past are refused."""
    signer = Signer(bucket, SECRET, max_file_bytes=6 * MiB)
    token = issue(SECRET, owner="m1", prefix="batches/t2/", max_total_bytes=100 * MiB, ttl=600)
    created = signer.create(token, {"name": "x.bin", "size": 6 * MiB})
    upload_id = bucket.create_multipart(created["key"])
    for n in (1, 2):  # uploaded around the signer, straight with the bucket's own keys
        http("PUT", bucket.sign_part(created["key"], upload_id, n, 600), b"0" * (5 * MiB))
    with pytest.raises(SignRefused) as exc:
        signer.complete(token, {"key": created["key"], "uploadId": upload_id})
    assert exc.value.reason == "too_large"
    with pytest.raises(BucketError):
        bucket.list_parts(created["key"], upload_id)


def test_ensure_rules(bucket):
    bucket.ensure_rules(["https://mcp.example.com"])
    ns = "{http://s3.amazonaws.com/doc/2006-03-01/}"
    cors = ET.fromstring(bucket.get_config("cors"))
    text = ET.tostring(cors, encoding="unicode").replace(ns, "")
    assert "https://mcp.example.com" in text and "ETag" in text and "PUT" in text
    life = ET.fromstring(bucket.get_config("lifecycle"))
    found = {el.tag.replace(ns, ""): el.text for el in life.iter()}
    assert found["Days"] == "1" and found["DaysAfterInitiation"] == "1"
    assert found["Status"] == "Enabled"
    with pytest.raises(ValueError):
        bucket.ensure_rules(["mcp.example.com"])
    with pytest.raises(ValueError):
        bucket.ensure_rules(["https://a"], expire_days=0)


def test_virtual_host_style_url():
    b = Bucket("https://fsn1.your-objectstorage.com", "fsn1", "uploads", "a", "s", path_style=False)
    assert b.url("x/y z") == "https://uploads.fsn1.your-objectstorage.com/x/y%20z"
    p = Bucket("https://fsn1.your-objectstorage.com", "fsn1", "uploads", "a", "s")
    assert p.url("x") == "https://fsn1.your-objectstorage.com/uploads/x"


def test_unreachable():
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    b = Bucket(f"http://127.0.0.1:{port}", "fsn1", "nope", "a", "s", timeout=2)
    with pytest.raises(BucketError) as exc:
        b.head("k")
    assert exc.value.reason == "unreachable"


def test_missing_bucket_is_not_found(moto_endpoint):
    b = Bucket(moto_endpoint, "fsn1", "does-not-exist", "a", "s")
    with pytest.raises(BucketError) as exc:
        b.create_multipart("k")
    assert exc.value.reason == "not_found"


def test_from_env():
    assert Bucket.from_env("UP", {}) is None
    env = {
        "UP_ENDPOINT": "https://fsn1.your-objectstorage.com",
        "UP_REGION": "fsn1",
        "UP_BUCKET": "uploads",
        "UP_ACCESS_KEY": "a",
        "UP_SECRET_KEY": "s",
    }
    b = Bucket.from_env("UP", env)
    assert (b.endpoint, b.region, b.bucket, b.path_style) == (
        env["UP_ENDPOINT"],
        "fsn1",
        "uploads",
        True,
    )
    assert Bucket.from_env("UP", {**env, "UP_PATH_STYLE": "false"}).path_style is False
    with pytest.raises(BucketError) as exc:
        Bucket.from_env("UP", {**env, "UP_SECRET_KEY": ""})
    assert exc.value.reason == "misconfigured" and "UP_SECRET_KEY" in exc.value.detail
    with pytest.raises(BucketError):
        Bucket.from_env("UP", {**env, "UP_PATH_STYLE": "maybe"})
    secret = Bucket.from_env("UP", {**env, "UP_SECRET_KEY": "very-secret-value"})
    assert "very-secret-value" not in repr(secret) + repr(secret._creds)


def test_server_side_put_of_a_small_object(bucket):
    bucket.put("batch/_used/abc", b"")
    bucket.put("batch/note.txt", b"hello", "text/plain")
    assert bucket.list_objects("batch/") == [("batch/_used/abc", 0), ("batch/note.txt", 5)]
    assert bucket.get_range("batch/note.txt", 1, 3) == b"ell"


def test_uploads_are_private(bucket):
    """What the browser sends is stored private: an anonymous GET is refused.

    moto checks no signatures, so this shows the header is well formed and
    lands as the object's ACL, not that a bad one is refused (test_acl.py).
    """
    signer = Signer(bucket, SECRET, max_file_bytes=MiB)
    token = issue(SECRET, owner="m1", prefix="batches/t3/", max_total_bytes=MiB, ttl=600)
    out = signer.put(token, {"name": "a.pdf", "size": 3})
    http("PUT", out["url"], b"abc", {"content-type": "application/pdf", **out["headers"]})
    req = urllib.request.Request(bucket.url(out["key"]), method="GET")
    with pytest.raises(urllib.error.HTTPError) as exc:
        OPENER.open(req, timeout=30)
    assert exc.value.code == 403
