# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""Links someone else signed: read by range, stream down, stream up in parts."""

import io
import os
import zipfile

import httpx
import pytest

from odoo_open_file_upload import presigned
from odoo_open_file_upload.fake_s3 import SETTINGS, FakeS3
from odoo_open_file_upload.object_storage import ObjectStorageError
from odoo_open_file_upload.s3_sign import presign
from odoo_open_file_upload.zip_ranged import open_zip, read_member

PART = 5 * 1024 * 1024


@pytest.fixture
def bucket():
    fake = FakeS3()
    with httpx.Client(transport=fake.transport) as http:
        yield fake, http


def test_size_and_ranged_reads_through_a_presigned_get(bucket):
    fake, http = bucket
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("dump.sql", b"CREATE TABLE x;")
        z.writestr("filestore/ab/abcdef", os.urandom(300_000))
    fake.objects["backup.zip"] = buf.getvalue()
    url = presign(SETTINGS, "GET", "backup.zip")
    assert presigned.object_size(url, http=http) == len(buf.getvalue())
    fake.requests.clear()
    with open_zip(presigned.open_url(url, http=http)) as archive:
        assert read_member(archive, "dump.sql", max_bytes=1000) == b"CREATE TABLE x;"
    assert all(r[3] for r in fake.requests)  # never the whole archive


def test_a_download_streams_into_a_file(bucket):
    fake, http = bucket
    fake.objects["a.bin"] = os.urandom(3 * 1024 * 1024 + 7)
    sink = io.BytesIO()
    assert presigned.download(presign(SETTINGS, "GET", "a.bin"), sink, http=http) == len(
        fake.objects["a.bin"]
    )
    assert sink.getvalue() == fake.objects["a.bin"]
    with pytest.raises(ObjectStorageError, match="404"):
        presigned.download(presign(SETTINGS, "GET", "missing"), io.BytesIO(), http=http)


def test_a_put_bound_to_its_size_takes_exactly_that_size(bucket):
    fake, http = bucket
    data = b"x" * 1000
    url = presign(SETTINGS, "PUT", "one.bin", headers={"content-length": "1000"})
    presigned.put(url, io.BytesIO(data), 1000, http=http)
    assert fake.objects["one.bin"] == data
    with pytest.raises(ObjectStorageError, match="short"):
        presigned.put(url, io.BytesIO(data[:10]), 1000, http=http)
    wrong = presign(SETTINGS, "PUT", "two.bin", headers={"content-length": "999"})
    with pytest.raises(ObjectStorageError, match="403"):
        presigned.put(wrong, io.BytesIO(data), 1000, http=http)


def test_a_large_file_goes_up_in_parts_and_is_joined(bucket):
    fake, http = bucket
    data = os.urandom(2 * PART + 123)
    create = presign(SETTINGS, "POST", "big.zip", query=(("uploads", ""),))
    upload_id = http.post(create).text.split("<UploadId>")[1].split("<")[0]
    q = (("uploadId", upload_id),)
    urls = []
    for n in (1, 2, 3):
        length = min(PART, len(data) - (n - 1) * PART)
        urls.append(
            presign(
                SETTINGS,
                "PUT",
                "big.zip",
                query=(("partNumber", str(n)),) + q,
                headers={"content-length": str(length)},
            )
        )
    with pytest.raises(ValueError, match="need 3 URLs"):
        presigned.put_parts(urls[:2], io.BytesIO(data), len(data), PART, http=http)
    parts = presigned.put_parts(urls, io.BytesIO(data), len(data), PART, http=http)
    assert [n for n, _ in parts] == [1, 2, 3]
    presigned.complete(presign(SETTINGS, "POST", "big.zip", query=q), parts, http=http)
    assert fake.objects["big.zip"] == data
    second = http.post(create).text.split("<UploadId>")[1].split("<")[0]
    presigned.abort(
        presign(SETTINGS, "DELETE", "big.zip", query=(("uploadId", second),)), http=http
    )
    assert second not in fake.uploads


def test_an_expired_link_is_refused(bucket):
    fake, http = bucket
    fake.objects["a"] = b"abc"
    url = presign(SETTINGS, "GET", "a", expires=1, now=1_000_000)
    with pytest.raises(ObjectStorageError, match="403"):
        presigned.object_size(url, http=http)
