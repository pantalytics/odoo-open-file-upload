# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""The page's signing calls: inside its own batch, bound to sizes, counted."""

from urllib.parse import parse_qs, urlsplit

import pytest

from odoo_open_file_upload.errors import UploadRefused
from odoo_open_file_upload.fake_s3 import SETTINGS, FakeS3
from odoo_open_file_upload.object_storage import S3Client
from odoo_open_file_upload.page_signing import PART_BYTES, Batch, BatchSigner
from odoo_open_file_upload.upload_tokens import SignedBytes, batch_prefix, owner_id

MB = 1024 * 1024
FAR = 2_000_000_000


def _signer(fake=None, *, per_batch=500 * MB, clock=lambda: 1000.0, **kw):
    fake = fake or FakeS3(clock=clock)
    ledger = SignedBytes(per_batch=per_batch, per_owner=2 * per_batch, total=20 * per_batch)
    limits = {"max_file_bytes": 25 * MB, "max_files": 1000, **kw}
    client = S3Client(SETTINGS, transport=fake.transport)
    signer = BatchSigner(SETTINGS, ledger, client=client, clock=clock, **limits)
    return signer, fake


def _batch(owner="alice", name="b1", expires_at=FAR):
    o = owner_id(owner)
    return Batch(batch_prefix({"o": o, "b": name}), o, expires_at)


def drop(signer, fake, batch, name, data, ref=None):
    """What the upload page does for one file: sign, then send to the bucket."""
    signer.seed(batch)
    body = {"key": ref or f"run-1/{name}", "name": name, "size": len(data)}
    if len(data) <= signer.part_bytes:
        signed = signer.sign(batch, "put", body)
        assert fake.send("PUT", signed["url"], data).status_code == 200
        return signed["key"]
    created = signer.sign(batch, "create", body)
    upload_id = fake.send("POST", created["url"]).text.split("<UploadId>")[1].split("<")[0]
    key = created["key"]
    parts = []
    for n, start in enumerate(range(0, len(data), signer.part_bytes), start=1):
        signed = signer.sign(batch, "part", {"key": key, "uploadId": upload_id, "partNumber": n})
        chunk = data[start : start + signer.part_bytes]
        assert fake.send("PUT", signed["url"], chunk).status_code == 200
        parts.append(n)
    done = signer.sign(batch, "complete", {"key": key, "uploadId": upload_id})
    xml = "".join(f"<Part><PartNumber>{n}</PartNumber><ETag>e</ETag></Part>" for n in parts)
    body = f"<CompleteMultipartUpload>{xml}</CompleteMultipartUpload>".encode()
    assert fake.send("POST", done["url"], body).status_code == 200
    return key


def test_a_put_lands_under_the_batch_and_only_at_its_signed_size():
    signer, fake = _signer()
    batch = _batch()
    signed = signer.sign(batch, "put", {"key": "r/a.pdf", "name": "a.pdf", "size": 3})
    assert signed["key"].startswith(batch.prefix) and signed["key"].endswith(".3/a.pdf")
    assert fake.send("PUT", signed["url"], b"abcd").status_code == 403
    assert fake.send("PUT", signed["url"], b"abc").status_code == 200


def test_a_large_zip_goes_up_in_parts():
    signer, fake = _signer()
    data = b"z" * (PART_BYTES + 1000)
    key = drop(signer, fake, _batch(), "set.zip", data)
    assert fake.objects[key] == data
    assert sum(1 for r in fake.requests if r[2]) == 2  # two parts


def test_the_page_signs_only_inside_its_own_batch():
    signer, _ = _signer()
    batch, other = _batch(), _batch("bob", "b2")
    key = signer.sign(batch, "put", {"key": "r/a.pdf", "name": "a.pdf", "size": 10})["key"]
    foreign = signer.sign(other, "put", {"key": "r/b", "name": "b", "size": 1})
    with pytest.raises(UploadRefused, match="not part of this upload"):
        signer.sign(batch, "part", {"key": foreign["key"], "uploadId": "u", "partNumber": 1})
    with pytest.raises(UploadRefused, match="not part"):
        signer.sign(batch, "complete", {"key": "uploads/x/y/z.1/a", "uploadId": "u"})
    with pytest.raises(UploadRefused, match="part number"):
        signer.sign(batch, "part", {"key": key, "uploadId": "u", "partNumber": 2})
    with pytest.raises(UploadRefused, match="Unknown") as e:
        signer.sign(batch, "rename", {"key": key, "uploadId": "u"})
    assert e.value.status == 404
    with pytest.raises(UploadRefused, match="size"):
        signer.sign(batch, "put", {"key": "r/c", "name": "c"})
    with pytest.raises(UploadRefused, match="size"):
        signer.sign(batch, "put", {"key": "r/c", "name": "c", "size": True})
    with pytest.raises(UploadRefused, match="multipart upload's id"):
        signer.sign(batch, "complete", {"key": key})


def test_part_urls_carry_each_parts_own_length():
    signer, _ = _signer()
    batch = _batch()
    size = 2 * PART_BYTES + 7
    key = signer.sign(batch, "create", {"key": "r/x.zip", "name": "x.zip", "size": size})["key"]

    def signed(n):
        url = signer.sign(batch, "part", {"key": key, "uploadId": "u", "partNumber": n})["url"]
        return parse_qs(urlsplit(url).query)["X-Amz-SignedHeaders"][0]

    assert signed(1) == signed(3) == "content-length;host"
    with pytest.raises(UploadRefused):
        signer.sign(batch, "part", {"key": key, "uploadId": "u", "partNumber": 4})


def test_sizes_are_capped_per_file_and_per_batch():
    signer, _ = _signer(per_batch=60 * MB)
    batch = _batch()
    with pytest.raises(UploadRefused, match="only a .zip") as e:
        signer.sign(batch, "put", {"key": "r/a.pdf", "name": "a.pdf", "size": 26 * MB})
    assert e.value.status == 413
    signer.sign(batch, "create", {"key": "r/a.zip", "name": "a.zip", "size": 40 * MB})
    with pytest.raises(UploadRefused, match="over its"):
        signer.sign(batch, "create", {"key": "r/b.zip", "name": "b.zip", "size": 30 * MB})
    with pytest.raises(UploadRefused, match="over 60 MB"):
        signer.sign(batch, "create", {"key": "r/c.zip", "name": "c.zip", "size": 61 * MB})


def test_the_large_suffixes_are_the_products_choice():
    signer, _ = _signer(large_suffixes=(".tar", ".ZIP"))
    batch = _batch()
    signer.sign(batch, "create", {"key": "r/a.tar", "name": "a.tar", "size": 30 * MB})
    signer.sign(batch, "create", {"key": "r/a.zip", "name": "a.zip", "size": 30 * MB})
    strict, _ = _signer(large_suffixes=())
    with pytest.raises(UploadRefused) as e:
        strict.sign(batch, "create", {"key": "r/a.zip", "name": "a.zip", "size": 30 * MB})
    assert str(e.value) == "That file is over 25 MB"


def test_aborting_or_deleting_gives_the_bytes_back():
    signer, _ = _signer(per_batch=30 * MB)
    batch = _batch()
    key = signer.sign(batch, "create", {"key": "r/a.zip", "name": "a.zip", "size": 20 * MB})["key"]
    signer.sign(batch, "abort", {"key": key, "uploadId": "u"})
    key = signer.sign(batch, "create", {"key": "r/b.zip", "name": "b.zip", "size": 20 * MB})["key"]
    signer.sign(batch, "delete", {"key": key})
    signer.sign(batch, "create", {"key": "r/c.zip", "name": "c.zip", "size": 20 * MB})


def test_urls_never_outlive_the_batch():
    signer, _ = _signer(clock=lambda: 1000.0)
    batch = _batch(expires_at=1060)
    url = signer.sign(batch, "put", {"key": "r/a", "name": "a", "size": 1})["url"]
    assert parse_qs(urlsplit(url).query)["X-Amz-Expires"] == ["60"]


def test_a_restart_counts_the_batch_again_from_the_bucket():
    signer, fake = _signer(per_batch=30 * MB)
    batch = _batch()
    drop(signer, fake, batch, "a.zip", b"z" * (20 * MB))
    again, _ = _signer(fake, per_batch=30 * MB)
    again.seed(batch)
    with pytest.raises(UploadRefused, match="over its"):
        again.sign(batch, "create", {"key": "r/b.zip", "name": "b.zip", "size": 20 * MB})


@pytest.mark.parametrize(
    "kw",
    [{"max_file_bytes": 0}, {"part_bytes": MB}, {"url_ttl_seconds": 0}],
)
def test_limits_that_cannot_work_are_refused_at_construction(kw):
    with pytest.raises(ValueError):
        _signer(**kw)
