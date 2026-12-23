"""Archives and links made to hurt the reader."""

from __future__ import annotations

import io
import os
import struct
import tracemalloc
import zipfile

import pytest

from odoo_open_file_upload import BucketError
from odoo_open_file_upload.zip_ranged import (
    MAX_DIRECTORY,
    MAX_MEMBERS,
    RangedFile,
    ZipReadError,
    list_members,
    open_at_url,
    open_zip,
    read_member,
    stream_member,
)

from .lying_server import answers, http

MiB = 1 << 20


def _zip(members, method=zipfile.ZIP_DEFLATED, **kw):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as z:
        for name, data in members.items():
            with z.open(zipfile.ZipInfo(name), "w", **kw) as f:
                f.write(data)
    return bytearray(buf.getvalue())


def _packed(members, method):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as z:
        for name, data in members.items():
            z.writestr(name, data)
    return bytearray(buf.getvalue())


def _open(data, **kw):
    data = bytes(data)
    return open_zip(RangedFile(lambda s, e: data[s : e + 1], len(data), block=64 * 1024), **kw)


def _reason(fn, *args, **kw):
    with pytest.raises(ZipReadError) as exc:
        fn(*args, **kw)
    return exc.value.reason


# -- bombs ---------------------------------------------------------------------------


@pytest.mark.parametrize("method", [zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_a_bomb_costs_no_more_than_the_cap(method):
    """bzip2 and lzma were unpacked whole, whatever max_bytes said."""
    archive = _open(_packed({"bomb": bytes(300 * MiB)}, method))
    tracemalloc.start()
    assert _reason(read_member, archive, "bomb", max_bytes=2 * MiB) == "too_large"
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 40 * MiB


def test_bzip2_and_lzma_still_read_whole():
    data = os.urandom(300_000) + bytes(300_000)
    for method in (zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
        archive = _open(_packed({"a": data}, method))
        assert read_member(archive, "a", max_bytes=MiB) == data
        with stream_member(archive, "a") as member:
            assert member.read(10) == data[:10]
            assert member.read() == data[10:]
            assert member.read() == b""


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_damaged_bzip2_and_lzma_give_a_reason(method):
    data = b"some text, " * 40
    raw = _packed({"a": data}, method)
    for at in range(len(raw)):
        bad = bytearray(raw)
        bad[at] ^= 0xFF
        try:
            archive = _open(bad)
            assert all(read_member(archive, n, max_bytes=MiB) == data for n in archive.namelist())
        except ZipReadError:
            pass


def test_a_directory_over_the_cap_is_refused_before_it_is_fetched():
    data = _zip({f"f{i}": b"" for i in range(2000)})
    asked = []

    def fetch(start, end):
        asked.append(end - start + 1)
        return bytes(data[start : end + 1])

    ranged = RangedFile(fetch, len(data), block=1024)
    assert _reason(open_zip, ranged, max_directory=50_000) == "too_large"
    assert sum(asked) < 80_000
    assert len(list_members(_open(data))) == 2000


def test_a_directory_of_too_many_entries_is_refused_before_it_is_unpacked():
    """47 bytes an entry, some 450 in memory: bytes alone were no limit."""
    data = _zip({f"f{i}": b"" for i in range(2000)})
    assert _reason(_open, data, max_members=1999) == "too_large"
    assert len(_open(data, max_members=2000).infolist()) == 2000


def test_a_big_filestore_fits():
    """300,000 files over 4 GB: 53 bytes of name and a zip64 offset each."""
    entry = 46 + len("filestore/ab/" + "0" * 40) + 12
    assert MAX_MEMBERS >= 300_000
    assert MAX_MEMBERS * entry <= MAX_DIRECTORY


# -- lies ----------------------------------------------------------------------------


def _directory(raw):
    return raw.index(b"PK\x01\x02")


def test_a_size_below_the_real_one_is_unreadable():
    raw = _zip({"a": b"q" * 5000})
    struct.pack_into("<L", raw, _directory(raw) + 24, 1)
    archive = _open(raw)
    assert list_members(archive)[0].size == 1
    assert _reason(read_member, archive, "a", max_bytes=MiB) == "unreadable"


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_more_bytes_than_its_size_is_unreadable(method):
    raw = _packed({"a": b"q" * 5000}, method)
    struct.pack_into("<L", raw, _directory(raw) + 24, 4999)
    assert _reason(read_member, _open(raw), "a", max_bytes=MiB) == "unreadable"


def test_an_lzma_dictionary_is_no_larger_than_the_member():
    """Its size is a claim of the member's own, and taken from memory at once."""
    raw = _packed({"a": b"q" * 5000}, zipfile.ZIP_LZMA)
    at = 30 + 1 + 4 + 1  # local header, name, lzma version and length, properties
    assert struct.unpack_from("<L", raw, at)[0] >= 1 << 16
    struct.pack_into("<L", raw, at, 1 << 30)
    archive = _open(raw)
    tracemalloc.start()
    assert read_member(archive, "a", max_bytes=MiB) == b"q" * 5000
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 4 * MiB


@pytest.mark.parametrize("claim", [10 * MiB, 0xFFFFFFFE])
def test_a_size_above_the_real_one_costs_nothing(claim):
    raw = _zip({"a": b"q" * 5000})
    struct.pack_into("<L", raw, _directory(raw) + 24, claim)
    archive = _open(raw)
    assert list_members(archive)[0].size == claim
    assert read_member(archive, "a", max_bytes=MiB) == b"q" * 5000  # its CRC holds


def test_overlapping_members_are_unreadable():
    raw = _zip({"a": b"A" * 100, "b": b"B" * 100}, zipfile.ZIP_STORED)
    second = raw.index(b"PK\x01\x02", _directory(raw) + 4)
    struct.pack_into("<L", raw, second + 42, 0)  # b points at a's data
    assert _reason(read_member, _open(raw), "b", max_bytes=1000) == "unreadable"


def test_zip64_is_read():
    raw = _zip({"a": b"hello"}, force_zip64=True)
    assert read_member(_open(raw), "a", max_bytes=100) == b"hello"


def test_a_zip64_size_beyond_the_file():
    raw = _zip({"a": b"x" * 100}, zipfile.ZIP_STORED)
    at = _directory(raw)
    struct.pack_into("<LL", raw, at + 20, 0xFFFFFFFF, 0xFFFFFFFF)
    extra = struct.pack("<HHQQ", 1, 16, 1 << 62, 1 << 62)
    struct.pack_into("<H", raw, at + 30, len(extra))
    raw[at + 47 : at + 47] = extra
    end = raw.index(b"PK\x05\x06")
    struct.pack_into("<L", raw, end + 12, end - at)
    archive = _open(raw)
    assert list_members(archive)[0].size == 1 << 62
    assert _reason(read_member, archive, "a", max_bytes=MiB) == "unreadable"


def test_every_truncation_has_a_reason():
    raw = _zip({"a": os.urandom(300), "b": b"b" * 3000})
    for cut in range(0, len(raw), 7):
        assert _reason(_open, raw[:cut]) == "not_a_zip"


def test_every_damaged_byte_gives_the_data_or_a_reason():
    """zlib.error and struct.error came out as they were, past callers' except clauses."""
    data = {"a": b"some text, " * 40, "b": os.urandom(64)}
    raw = _zip(data)
    for at in range(len(raw)):
        for flip in (0xFF, 0x01):
            bad = bytearray(raw)
            bad[at] ^= flip
            try:
                archive = _open(bad)
                for member in list_members(archive):
                    got = read_member(archive, member.name, max_bytes=MiB)
                    assert got in (*data.values(), b"")
            except ZipReadError:
                pass


def test_damaged_data_is_a_bad_zip_file_too():
    raw = _zip({"a": b"some text, " * 4000})
    raw[60:90] = bytes(30)
    member = stream_member(_open(raw), "a")
    with pytest.raises(zipfile.BadZipFile) as exc:
        member.read()
    assert isinstance(exc.value, ZipReadError) and exc.value.reason == "unreadable"


def test_names_are_given_as_they_stand():
    names = ["../../etc/passwd", "/abs", "C:\\x", "a/../../b", "é🚀"]
    archive = _open(_zip({n: b"x" for n in names}))
    assert [m.name for m in list_members(archive)] == names
    assert all(read_member(archive, n, max_bytes=1) == b"x" for n in names)


def test_a_streamed_member_is_a_file():
    archive = _open(_zip({"a.csv": b"x;y\n1;2\n"}))
    with stream_member(archive, "a.csv") as member:
        assert (member.name, member.readable(), member.seekable()) == ("a.csv", True, True)
        assert list(io.TextIOWrapper(member)) == ["x;y\n", "1;2\n"]
    with stream_member(archive, "a.csv") as member:
        member.seek(4)
        assert (member.tell(), member.read(1), member.read1(1)) == (4, b"1", b";")
        buf = bytearray(2)
        assert member.readinto(buf) == 2 and bytes(buf) == b"2\n"


# -- links ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    ["file:///etc/hostname", "ftp://127.0.0.1/x", "data:,x", "/etc/hostname", "", " http://x"],
)
def test_only_http_links(url):
    with pytest.raises(BucketError) as exc:
        open_at_url(url)
    assert exc.value.reason == "refused"


def test_a_link_that_redirects_is_not_followed():
    with answers(http("206 Partial Content", b"P", content_range="bytes 0-0/1")) as (inner, hit):
        moved = http("302 Found", location=inner + "/latest/meta-data")
        with answers(moved) as (url, _), pytest.raises(BucketError) as exc:
            open_at_url(url + "/a.zip")
        assert exc.value.reason == "bad_response"
        assert hit == []


def test_a_server_that_ignores_range_is_not_read_to_the_end():
    big = http("200 OK", bytes(50 * MiB))
    with answers(big) as (url, sent), pytest.raises(BucketError) as exc:
        open_at_url(url + "/a.zip")
    assert exc.value.reason == "bad_response"
    assert not sent or sent[0] < 20 * MiB


def test_a_range_longer_than_asked_is_refused():
    more = http("206 Partial Content", bytes(MiB), content_range="bytes 0-9/100")
    with answers(more) as (url, _), pytest.raises(BucketError) as exc:
        RangedFile.at_url(url, 100, block=10).read(10)
    assert exc.value.reason == "bad_response"


def test_a_whole_answer_is_no_range_even_if_it_says_so():
    whole = http("200 OK", b"P", content_range="bytes 0-0/1")
    with answers(whole) as (url, _), pytest.raises(BucketError) as exc:
        open_at_url(url)
    assert exc.value.reason == "bad_response"
    assert "status 200" in exc.value.detail


@pytest.mark.parametrize("method", [zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_a_damaged_member_read_by_line_is_unreadable(method):
    data = b"".join(b"line %d %s\n" % (i, os.urandom(8).hex().encode()) for i in range(20_000))
    raw = _packed({"a": data}, method)
    with stream_member(_open(raw), "a") as member:
        assert b"".join(member) == data
    raw[len(raw) // 2 : len(raw) // 2 + 64] = bytes(64)
    member = stream_member(_open(raw), "a")
    with pytest.raises(ZipReadError) as exc:
        for _ in member:
            pass
    assert exc.value.reason == "unreadable"
