# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""A zip in the bucket: its directory and one member, by range, never the whole."""

import io
import os
import zipfile

import pytest

from odoo_open_file_upload.fake_s3 import SETTINGS, FakeS3
from odoo_open_file_upload.object_storage import S3Client
from odoo_open_file_upload.zip_ranged import (
    ZipMember,
    ZipReadError,
    list_members,
    member_info,
    open_object,
    read_member,
    stream_member,
)


def _zip(members, method=zipfile.ZIP_DEFLATED):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as z:
        for name, data in members.items():
            z.writestr(name, data)
        z.writestr("__MACOSX/._a.jpg", b"junk")
        z.writestr("photos/.DS_Store", b"junk")
        z.writestr("photos/", b"")
    return buf.getvalue()


def _stored(data, key="set.zip"):
    fake = FakeS3()
    client = S3Client(SETTINGS, transport=fake.transport)
    client.put(key, data)
    fake.requests.clear()
    return client, fake


def _reads(fake, key="set.zip"):
    return [r for r in fake.requests if r[0] == "GET" and r[1] == key]


def test_the_directory_is_read_by_range_and_noise_is_left_out():
    photos = {f"photos/SKU-{i}.jpg": bytes([i]) * (1000 + i) for i in range(3)}
    client, fake = _stored(_zip(photos))
    size = len(fake.objects["set.zip"])
    with open_object(client, "set.zip", size) as archive:
        members = list_members(archive)
        everything = list_members(archive, skip_noise=False)
    assert [m.name for m in members] == list(photos)
    assert members[1] == ZipMember("photos/SKU-1.jpg", 1001, members[1].compressed_size, False)
    assert len(everything) == len(photos) + 3
    reads = _reads(fake)
    assert reads and all(r[3] for r in reads)  # every GET carried a Range


def test_one_member_of_a_large_archive_costs_a_few_ranged_gets():
    big = {"big.bin": os.urandom(9 * 1024 * 1024), "small.txt": b"hello"}
    client, fake = _stored(_zip(big, zipfile.ZIP_STORED))
    size = len(fake.objects["set.zip"])
    with open_object(client, "set.zip", size) as archive:
        assert read_member(archive, "small.txt", max_bytes=100) == b"hello"
        assert member_info(archive, "big.bin").size == 9 * 1024 * 1024
        assert member_info(archive, "nope") is None
    reads = _reads(fake)
    assert 1 <= len(reads) <= 4 and all(r[3] for r in reads)


def test_a_large_member_streams_in_pieces():
    data = os.urandom(600 * 1024)
    client, fake = _stored(_zip({"dump.sql": data}))
    with open_object(client, "set.zip", len(fake.objects["set.zip"])) as archive:
        with stream_member(archive, "dump.sql") as member:
            pieces = iter(lambda: member.read(64 * 1024), b"")
            assert b"".join(pieces) == data


def test_a_member_over_the_cap_is_refused_whatever_its_entry_says():
    client, fake = _stored(_zip({"a.txt": b"x" * 500}))
    with open_object(client, "set.zip", len(fake.objects["set.zip"])) as archive:
        with pytest.raises(ZipReadError, match="larger than 100"):
            read_member(archive, "a.txt", max_bytes=100)
        with pytest.raises(ZipReadError, match="No member"):
            read_member(archive, "b.txt", max_bytes=100)


def test_not_a_zip_and_an_encrypted_member_say_so():
    client, fake = _stored(b"PK this is not a zip at all" * 10)
    with pytest.raises(ZipReadError, match="Not a readable zip"):
        open_object(client, "set.zip", len(fake.objects["set.zip"]))
    raw = bytearray(_zip({"secret.txt": b"s" * 50}, zipfile.ZIP_STORED))
    # Set the encryption bit in the local header and the directory entry.
    for sig in (b"PK\x03\x04", b"PK\x01\x02"):
        at = raw.index(sig)
        flag_at = at + (6 if sig == b"PK\x03\x04" else 8)
        raw[flag_at] |= 0x1
    client, fake = _stored(bytes(raw))
    with open_object(client, "set.zip", len(raw)) as archive:
        assert list_members(archive)[0].encrypted
        with pytest.raises(ZipReadError, match="cannot be read"):
            read_member(archive, "secret.txt", max_bytes=100)
