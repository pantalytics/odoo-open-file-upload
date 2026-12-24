"""A zip read in place: the directory and one member by range, never the whole."""

from __future__ import annotations

import io
import os
import zipfile

import pytest

from odoo_open_file_upload import BucketError, zip_ranged
from odoo_open_file_upload.zip_ranged import (
    RangedFile,
    ZipMember,
    ZipReadError,
    list_members,
    member_info,
    open_at_url,
    open_in_bucket,
    open_zip,
    read_member,
    stream_member,
)

MiB = 1 << 20


def _zip(members, method=zipfile.ZIP_DEFLATED):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as z:
        for name, data in members.items():
            z.writestr(name, data)
        z.writestr("__MACOSX/._a.jpg", b"junk")
        z.writestr("photos/.DS_Store", b"junk")
        z.writestr("photos/", b"")
    return buf.getvalue()


class Counting:
    """A fetch over bytes in memory that remembers every range asked for."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.ranges: list[tuple[int, int]] = []

    def __call__(self, start: int, end: int) -> bytes:
        self.ranges.append((start, end))
        return self.data[start : end + 1]


def _open(data: bytes, block: int = 64 * 1024):
    fetch = Counting(data)
    return open_zip(RangedFile(fetch, len(data), block=block)), fetch


def test_the_directory_and_noise():
    photos = {f"photos/SKU-{i}.jpg": bytes([i]) * (1000 + i) for i in range(3)}
    archive, _ = _open(_zip(photos))
    with archive:
        members = list_members(archive)
        everything = list_members(archive, skip_noise=False)
    assert [m.name for m in members] == list(photos)
    assert members[1] == ZipMember("photos/SKU-1.jpg", 1001, members[1].compressed_size, False)
    assert len(everything) == len(photos) + 3


def test_the_directory_of_a_small_listing_is_one_request():
    data = _zip({f"p/{i}.jpg": os.urandom(50_000) for i in range(40)}, zipfile.ZIP_STORED)
    archive, fetch = _open(data, block=64 * 1024)
    with archive:
        assert len(list_members(archive)) == 40
    assert len(fetch.ranges) == 1 and fetch.ranges[0][1] == len(data) - 1


def test_one_small_member_of_a_large_archive_costs_a_few_ranges():
    data = _zip({"big.bin": os.urandom(9 * MiB), "small.txt": b"hello"}, zipfile.ZIP_STORED)
    archive, fetch = _open(data)
    with archive:
        assert read_member(archive, "small.txt", max_bytes=100) == b"hello"
        assert member_info(archive, "big.bin").size == 9 * MiB
        assert member_info(archive, "nope") is None
    assert 1 <= len(fetch.ranges) <= 4
    assert sum(e - s + 1 for s, e in fetch.ranges) < MiB  # nowhere near the 9 MiB


def test_a_large_member_streams_in_pieces():
    data = os.urandom(600 * 1024)
    archive, _ = _open(_zip({"dump.sql": data}))
    with archive, stream_member(archive, "dump.sql") as member:
        assert b"".join(iter(lambda: member.read(64 * 1024), b"")) == data


def test_refusals_are_fixed_words():
    archive, _ = _open(_zip({"a.txt": b"x" * 500}))
    with archive:
        with pytest.raises(ZipReadError) as exc:
            read_member(archive, "a.txt", max_bytes=100)
        assert exc.value.reason == "too_large"
        with pytest.raises(ZipReadError) as exc:
            read_member(archive, "b.txt", max_bytes=100)
        assert exc.value.reason == "no_member"
    with pytest.raises(ZipReadError) as exc:
        _open(b"PK this is not a zip at all" * 10)
    assert exc.value.reason == "not_a_zip"
    with pytest.raises(ZipReadError) as exc:
        _open(b"")
    assert exc.value.reason == "not_a_zip"


def test_an_encrypted_member_is_refused():
    raw = bytearray(_zip({"secret.txt": b"s" * 50}, zipfile.ZIP_STORED))
    for sig, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):  # the flag bits
        raw[raw.index(sig) + offset] |= 0x1
    archive, _ = _open(bytes(raw))
    with archive:
        assert list_members(archive)[0].encrypted
        with pytest.raises(ZipReadError) as exc:
            read_member(archive, "secret.txt", max_bytes=100)
    assert exc.value.reason == "encrypted"


def test_a_corrupt_member_is_unreadable():
    raw = bytearray(_zip({"a.txt": b"abcdefgh" * 64}, zipfile.ZIP_STORED))
    at = raw.index(b"abcdefgh")
    raw[at] ^= 0xFF  # the CRC no longer matches
    archive, _ = _open(bytes(raw))
    with archive, pytest.raises(ZipReadError) as exc:
        read_member(archive, "a.txt", max_bytes=10_000)
    assert exc.value.reason == "unreadable"


def test_a_short_answer_is_a_bad_response():
    data = _zip({"a.txt": b"hello"})
    ranged = RangedFile(lambda s, e: data[s:e], len(data))  # one byte short each time
    with pytest.raises(BucketError) as exc:
        ranged.read(10)
    assert exc.value.reason == "bad_response"


def test_seek_and_read_like_a_file():
    data = bytes(range(256)) * 100
    ranged = RangedFile(Counting(data), len(data), block=1000)
    assert ranged.seek(-10, io.SEEK_END) == len(data) - 10
    assert ranged.read() == data[-10:]
    assert ranged.read(5) == b""
    ranged.seek(100)
    assert ranged.read(3) == data[100:103]
    assert ranged.seek(2, io.SEEK_CUR) == 105
    buf = bytearray(4)
    assert ranged.readinto(buf) == 4 and bytes(buf) == data[105:109]


# -- against a real local S3 (moto) ---------------------------------------------


def _put(bucket, key, data):
    bucket.put(key, data, "application/zip")
    return len(data)


def test_in_a_bucket(bucket):
    photos = {f"photos/SKU-{i}.jpg": os.urandom(300 * 1024) for i in range(4)}
    size = _put(bucket, "batch/set.zip", _zip(photos, zipfile.ZIP_STORED))
    with open_in_bucket(bucket, "batch/set.zip", size) as archive:
        names = [m.name for m in list_members(archive)]
        one = read_member(archive, "photos/SKU-2.jpg", max_bytes=MiB)
    assert names == list(photos) and one == photos["photos/SKU-2.jpg"]
    with open_in_bucket(bucket, "batch/set.zip") as archive:  # size from a HEAD
        assert len(list_members(archive)) == 4


def test_over_a_presigned_get_only(bucket):
    data = os.urandom(2 * MiB)
    _put(bucket, "jobs/7/backup.zip", _zip({"dump.sql": b"-- sql", "filestore/x": data}))
    url = bucket.presign_get("jobs/7/backup.zip", 600)
    with open_at_url(url) as archive:
        assert read_member(archive, "dump.sql", max_bytes=100) == b"-- sql"
        with stream_member(archive, "filestore/x") as member:
            assert member.read() == data


def test_a_missing_object_is_a_bucket_error(bucket):
    with pytest.raises(BucketError) as exc:
        open_at_url(bucket.presign_get("nothing/here.zip", 600))
    assert exc.value.reason in ("not_found", "refused")


def _breaking(data: bytes, *errors: BucketError):
    """A fetch that fails with each of ``errors`` first, from its third request on."""
    left, calls = list(errors), []

    def fetch(start, end):
        calls.append(start)
        if left and len(calls) > 2:
            raise left.pop(0)
        return data[start : end + 1]

    return fetch, calls


@pytest.mark.parametrize(
    "error",
    [
        BucketError("unreachable", "reset"),
        BucketError("bad_response", "503 SlowDown"),
        BucketError("refused", "429 TooManyRequests"),
    ],
    ids=str,
)
def test_a_break_half_way_a_large_member_is_tried_again(monkeypatch, error):
    monkeypatch.setattr(zip_ranged, "RETRY_DELAYS", (0, 0, 0))
    big = os.urandom(1 << 20)
    data = _zip({"dump.sql": big}, zipfile.ZIP_STORED)
    fetch, _ = _breaking(data, error, error, error)
    archive = open_zip(RangedFile(fetch, len(data), block=64 * 1024))
    with stream_member(archive, "dump.sql") as member:
        assert b"".join(iter(lambda: member.read(100_000), b"")) == big


def test_a_break_that_lasts_and_a_refusal_are_raised(monkeypatch):
    monkeypatch.setattr(zip_ranged, "RETRY_DELAYS", (0, 0, 0))
    for error, tries in [
        (BucketError("unreachable", "reset"), 4),
        (BucketError("denied", "403 AccessDenied"), 1),
    ]:
        fetch, calls = _breaking(bytes(5000), *[error] * 9)
        ranged = RangedFile(fetch, 5000, block=1000)
        ranged.read(1000), ranged.read(1000)
        with pytest.raises(BucketError) as exc:
            ranged.read(1000)
        assert (exc.value.reason, len(calls)) == (error.reason, 2 + tries)


def test_an_empty_file_behind_a_link_is_not_a_zip(bucket):
    _put(bucket, "jobs/x/empty.zip", b"")
    with pytest.raises(ZipReadError) as exc:
        open_at_url(bucket.presign_get("jobs/x/empty.zip", 60))
    assert exc.value.reason == "not_a_zip"
    with pytest.raises(ZipReadError) as exc:
        open_in_bucket(bucket, "jobs/x/empty.zip")
    assert exc.value.reason == "not_a_zip"
