# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""The server's own signed calls, against a bucket that checks every signature."""

import io

import httpx
import pytest

from odoo_open_file_upload.fake_s3 import SETTINGS, FakeS3
from odoo_open_file_upload.object_storage import (
    ObjectStorageError,
    RangedObject,
    S3Client,
    check_completed,
    complete_body,
)


def _client(fake=None):
    fake = fake or FakeS3()
    return S3Client(SETTINGS, transport=fake.transport), fake


def test_put_get_head_and_delete_an_object():
    client, fake = _client()
    client.put("a/b c.txt", b"hello world")
    assert fake.objects == {"a/b c.txt": b"hello world"}
    assert client.head("a/b c.txt") == 11
    assert client.get("a/b c.txt") == b"hello world"
    assert client.get("a/b c.txt", start=6) == b"world"
    assert client.get("a/b c.txt", start=0, end=4) == b"hello"
    client.delete("a/b c.txt")
    assert client.head("a/b c.txt") is None
    assert client.get_if_exists("a/b c.txt") is None
    client.delete("never/there")  # S3 answers 204 for that too


def test_a_refusal_names_the_method_status_and_code():
    client, _ = _client()
    with pytest.raises(ObjectStorageError, match="GET on the bucket answered 404 NoSuchKey"):
        client.get("missing")
    wrong = S3Client(
        type(SETTINGS)(SETTINGS.endpoint, SETTINGS.region, SETTINGS.bucket, "AKIDTEST", "nope"),
        transport=FakeS3().transport,
    )
    with pytest.raises(ObjectStorageError, match="403 SignatureDoesNotMatch"):
        wrong.head("k")


def test_listing_follows_every_page():
    client, fake = _client(FakeS3(page_size=2))
    for i in range(5):
        client.put(f"p/{i}", b"x" * (i + 1))
    client.put("other/x", b"y")
    listed = client.list("p/")
    assert [(o.key, o.size) for o in listed] == [(f"p/{i}", i + 1) for i in range(5)]
    assert sum(1 for r in fake.requests if r[0] == "GET") == 3


def test_a_multipart_upload_from_start_to_join():
    client, fake = _client()
    upload_id = client.create_multipart("big.bin")
    part = 5 * 1024 * 1024
    data = b"a" * part + b"b" * 10
    from odoo_open_file_upload.s3_sign import presign

    etags = []
    for n, chunk in enumerate((data[:part], data[part:]), start=1):
        url = presign(
            SETTINGS, "PUT", "big.bin", query=(("partNumber", str(n)), ("uploadId", upload_id))
        )
        etags.append((n, fake.send("PUT", url, chunk).headers["etag"]))
    assert [n for n, _ in client.list_parts("big.bin", upload_id)] == [1, 2]
    client.complete_multipart("big.bin", upload_id, etags)
    assert fake.objects["big.bin"] == data
    other = client.create_multipart("gone.bin")
    client.abort_multipart("gone.bin", other)
    assert other not in fake.uploads


def test_the_join_document_escapes_etags_and_an_error_answer_is_an_error():
    assert complete_body([(2, '"b"'), (1, "<a&>")]) == (
        b"<CompleteMultipartUpload><Part><PartNumber>1</PartNumber><ETag>&lt;a&amp;&gt;</ETag>"
        b'</Part><Part><PartNumber>2</PartNumber><ETag>"b"</ETag></Part></CompleteMultipartUpload>'
    )
    check_completed(b"<CompleteMultipartUploadResult><Key>k</Key></CompleteMultipartUploadResult>")
    with pytest.raises(ObjectStorageError, match="could not join"):
        check_completed(b"<Error><Code>InternalError</Code></Error>")
    with pytest.raises(ObjectStorageError, match="unreadable"):
        check_completed(b"not xml")


def test_a_started_multipart_without_an_id_is_refused():
    def handler(request):
        return httpx.Response(200, content=b"<InitiateMultipartUploadResult/>")

    client = S3Client(SETTINGS, transport=httpx.MockTransport(handler))
    with pytest.raises(ObjectStorageError, match="without an id"):
        client.create_multipart("k")


def test_a_ranged_object_reads_in_blocks_and_seeks_like_a_file():
    client, fake = _client()
    data = bytes(range(256)) * 40  # 10240 bytes
    client.put("obj", data)
    obj = RangedObject(client, "obj", len(data), block=4096)
    assert obj.seekable() and obj.readable() and obj.size == len(data)
    obj.seek(-10, io.SEEK_END)
    assert obj.read() == data[-10:]
    assert obj.read(5) == b""
    obj.seek(100)
    assert obj.read(10) == data[100:110]
    assert obj.read(10) == data[110:120]
    assert obj.requests == 2  # the end, then one block from 100 on
    buf = bytearray(3)
    obj.seek(0)
    assert obj.readinto(buf) == 3 and bytes(buf) == data[:3]


def test_a_ranged_object_over_any_fetch_and_a_short_answer_is_an_error():
    data = b"0123456789"
    calls = []

    def fetch(start, end):
        calls.append((start, end))
        return data[start : end + 1]

    obj = RangedObject.over(fetch, len(data), block=4)
    obj.seek(2)
    assert obj.read(3) == b"234"
    assert calls == [(2, 5)]
    short = RangedObject.over(lambda s, e: b"x", 10, block=4)
    with pytest.raises(ObjectStorageError, match="fewer bytes"):
        short.read(4)
