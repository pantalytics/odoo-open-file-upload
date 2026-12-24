"""A zip in a bucket, read in place: its directory and one member at a time.

``zipfile`` needs a seekable file. ``RangedFile`` is one whose reads are
ranged GETs: opening an archive costs a request or two at its end (the
directory), and a member costs the requests its own bytes take. The archive
is never fetched or unpacked whole, which is how a server lists a 500 MB zip
of photos, or reads an Odoo backup's ``dump.sql`` next to its filestore,
without holding it.

Two ways in:

- ``open_in_bucket(bucket, key)``: through a ``Bucket`` (the server's own
  credentials, ``Bucket.get_range``).
- ``open_at_url(url)``: through a presigned GET someone else signed, with no
  credentials at all (a worker handed one link). A presigned URL is signed for
  one method, so its size is read with a one byte ranged GET, not a HEAD.

Bucket and HTTP failures raise ``BucketError`` as they are; what is wrong
with the archive raises ``ZipReadError`` with ``reason`` one of
``not_a_zip``, ``no_member``, ``encrypted``, ``unreadable`` (a CRC, damaged
data, overlapping members or a compression method zipfile cannot undo),
``too_large`` (a member over the caller's cap, or a directory over
``MAX_DIRECTORY`` or ``MAX_MEMBERS``).

An archive is a stranger's: member names are as they stand in it (``../x`` and
``/etc/x`` included, so never use one as a path), and a size in the directory is
a claim until the member has been read.

Everything here is synchronous, as ``zipfile`` is; async callers run it in a
thread.
"""

from __future__ import annotations

import bz2
import copy
import io
import lzma
import re
import struct
import time
import urllib.error
import urllib.request
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import IO

from ._answers import LOST, BucketError, NoRedirect, error_body, error_detail, reason_for
from .bucket import Bucket

__all__ = [
    "RangedFile",
    "ZipMember",
    "ZipReadError",
    "is_noise",
    "list_members",
    "member_info",
    "open_at_url",
    "open_in_bucket",
    "open_zip",
    "read_member",
    "stream_member",
]

REASONS = ("not_a_zip", "no_member", "encrypted", "unreadable", "too_large")
BLOCK = 256 * 1024
MAX_DIRECTORY = 40 << 20
"""The most bytes of an archive's directory read."""
MAX_MEMBERS = 500_000
"""The most entries in it. An entry of 47 bytes costs ten times that in memory, so
bytes alone are no limit. A file of an Odoo filestore takes 99 to 111 bytes."""
RETRY_DELAYS = (0.5, 2.0, 5.0)
"""Seconds before a ranged GET that broke, or met a busy bucket, is sent again."""
PIECE = 1 << 20  # what _Unpacked unpacks at once
_DAMAGED = (
    zipfile.BadZipFile,
    zlib.error,
    lzma.LZMAError,
    struct.error,
    EOFError,
    NotImplementedError,
    RuntimeError,
    ValueError,
)
NOISE_FOLDERS = ("__MACOSX/",)
NOISE_NAMES = (".DS_Store", "Thumbs.db", "desktop.ini")
_CONTENT_RANGE = re.compile(r"^bytes \d+-\d+/(\d+)$")

Fetch = Callable[[int, int], bytes]
"""Bytes ``start`` to ``end`` of one object, both inclusive."""


class ZipReadError(Exception):
    """The archive or one member cannot be read; ``reason`` is a fixed word."""

    def __init__(self, reason: str, detail: str = "") -> None:
        if reason not in REASONS:
            raise ValueError(f"unknown reason {reason!r}")
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


class _Unreadable(ZipReadError, zipfile.BadZipFile):
    """Also a ``BadZipFile``, which ``stream_member`` promised its callers."""


class RangedFile(io.RawIOBase):
    """A remote object as a read-only, seekable file.

    Reads are served from a buffer of at least ``block`` bytes, so the many
    small reads zipfile makes cost one request, not hundreds. Near the end of
    the object a whole block ending there is taken at once: the end record, a
    zip64 locator and usually the directory come back together. ``requests``
    counts the fetches made.
    """

    def __init__(self, fetch: Fetch, size: int, *, block: int = BLOCK) -> None:
        if size < 0:
            raise ValueError("size must not be negative")
        if block < 1:
            raise ValueError("block must be positive")
        self._fetch = fetch
        self._size = size
        self._block = block
        self._pos = 0
        self._buf_start = 0
        self._buf = b""
        self._max_read: int | None = None
        self._max_members = 0
        self.requests = 0

    @classmethod
    def in_bucket(
        cls, bucket: Bucket, key: str, size: int | None = None, *, block: int = BLOCK
    ) -> RangedFile:
        """The object ``key``; its size from a HEAD unless given (from a listing)."""
        total = bucket.head(key) if size is None else size
        return cls(lambda start, end: bucket.get_range(key, start, end), total, block=block)

    @classmethod
    def at_url(
        cls, url: str, size: int | None = None, *, block: int = BLOCK, timeout: float = 60.0
    ) -> RangedFile:
        """The object behind the presigned GET ``url``.

        Only http and https, and no redirect is followed: a link that points
        elsewhere is refused, not fetched. The host itself is not judged, so
        give this a URL your own bucket signed, not one a person typed.
        """
        if not url.lower().startswith(("https://", "http://")):
            raise BucketError("refused", "not an http or https URL")
        opener = urllib.request.build_opener(NoRedirect)

        def fetch(start: int, end: int) -> bytes:
            body, _ = _ranged_get(opener, url, start, end, timeout)
            return body

        total = _size_at(opener, url, timeout) if size is None else size
        return cls(fetch, total, block=block)

    @property
    def size(self) -> int:
        return self._size

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            base = 0
        elif whence == io.SEEK_CUR:
            base = self._pos
        elif whence == io.SEEK_END:
            base = self._size
        else:
            raise ValueError("bad whence")
        self._pos = max(0, base + offset)
        return self._pos

    def read(self, size: int | None = -1) -> bytes:
        if size is None or size < 0:
            size = self._size - self._pos
        size = min(size, self._size - self._pos)
        if size <= 0:
            return b""
        if self._max_read is not None and size > self._max_read:
            raise ZipReadError("too_large", f"a directory of {size} bytes")
        at = self._pos - self._buf_start
        if not (at >= 0 and at + size <= len(self._buf)):
            start = self._pos
            end = min(self._size, start + max(size, self._block))
            if end == self._size:
                # Near the end, take a whole block that ends there: the end
                # record, a zip64 locator and usually the directory come back
                # in one request.
                start = max(0, min(start, self._size - self._block))
            data = self._fetched(start, end - 1)
            self.requests += 1
            if len(data) != end - start:
                raise BucketError("bad_response", f"asked {end - start} bytes, got {len(data)}")
            self._buf_start, self._buf = start, data
            at = self._pos - start
        self._pos += size
        data = self._buf[at : at + size]
        # Every entry starts with these bytes, whatever the end record counts.
        if self._max_read is not None and data.count(b"PK\x01\x02") > self._max_members:
            raise ZipReadError("too_large", f"over {self._max_members} entries")
        return data

    def _fetched(self, start: int, end: int) -> bytes:
        """One ranged GET, tried again when it broke: a member of 10 GB takes 40,000."""
        for wait in RETRY_DELAYS:
            try:
                return self._fetch(start, end)
            except BucketError as exc:
                busy = exc.detail[:3] in ("429", "500", "502", "503", "504")
                if exc.reason != "unreachable" and not busy:
                    raise
            time.sleep(wait)
        return self._fetch(start, end)

    def readinto(self, buffer) -> int:  # type: ignore[override]
        data = self.read(len(buffer))
        buffer[: len(data)] = data
        return len(data)


def _ranged_get(opener, url: str, start: int, end: int, timeout: float) -> tuple[bytes, int]:
    """One ranged GET on a presigned URL: (body, the object's total size)."""
    req = urllib.request.Request(url, headers={"range": f"bytes={start}-{end}"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            if resp.status != 206:  # a server that ignores Range sends the whole object
                raise BucketError("bad_response", f"status {resp.status} to a ranged GET")
            body, headers = resp.read(end - start + 2), resp.headers
    except urllib.error.HTTPError as exc:
        raise BucketError(reason_for(exc.code), error_detail(exc.code, error_body(exc))) from None
    except LOST as exc:
        raise BucketError("unreachable", str(getattr(exc, "reason", exc))) from None
    match = _CONTENT_RANGE.match(headers.get("content-range", ""))
    if not match:
        raise BucketError("bad_response", "a range without its total")
    return body, int(match.group(1))


def _size_at(opener, url: str, timeout: float) -> int:
    """The object's size, by its first byte; an empty object has none (HTTP 416)."""
    try:
        return _ranged_get(opener, url, 0, 0, timeout)[1]
    except BucketError as exc:
        if exc.detail[:3] == "416":
            return 0
        raise


@dataclass(frozen=True)
class ZipMember:
    """One file in an archive, as its directory describes it."""

    name: str
    size: int
    compressed_size: int
    encrypted: bool

    @classmethod
    def from_info(cls, info: zipfile.ZipInfo) -> ZipMember:
        return cls(info.filename, info.file_size, info.compress_size, bool(info.flag_bits & 0x1))


def is_noise(info: zipfile.ZipInfo) -> bool:
    """A folder entry, or what a desktop adds that nobody meant to send."""
    name = info.filename
    if info.is_dir() or name.startswith(NOISE_FOLDERS):
        return True
    return name.rsplit("/", 1)[-1] in NOISE_NAMES


def open_zip(
    source: IO[bytes], *, max_directory: int = MAX_DIRECTORY, max_members: int = MAX_MEMBERS
) -> zipfile.ZipFile:
    """The archive in ``source`` (a ``RangedFile`` or any seekable file).

    In a ``RangedFile``, a directory over ``max_directory`` bytes is refused as
    ``too_large`` before it is fetched, one of more than ``max_members`` entries
    before they are unpacked.
    """
    ranged = source if isinstance(source, RangedFile) else None
    if ranged is not None:
        ranged._max_read, ranged._max_members = max_directory, max_members
    try:
        return zipfile.ZipFile(source)
    except _DAMAGED as exc:
        raise ZipReadError("not_a_zip", str(exc)) from None
    finally:
        if ranged is not None:
            ranged._max_read = None


def open_in_bucket(
    bucket: Bucket,
    key: str,
    size: int | None = None,
    *,
    max_directory: int = MAX_DIRECTORY,
    max_members: int = MAX_MEMBERS,
) -> zipfile.ZipFile:
    """The archive stored under ``key``; give ``size`` when a listing has it."""
    source: IO[bytes] = RangedFile.in_bucket(bucket, key, size)  # type: ignore[assignment]
    return open_zip(source, max_directory=max_directory, max_members=max_members)


def open_at_url(
    url: str,
    size: int | None = None,
    *,
    max_directory: int = MAX_DIRECTORY,
    max_members: int = MAX_MEMBERS,
) -> zipfile.ZipFile:
    """The archive behind a presigned GET (see ``RangedFile.at_url``)."""
    source: IO[bytes] = RangedFile.at_url(url, size)  # type: ignore[assignment]
    return open_zip(source, max_directory=max_directory, max_members=max_members)


def list_members(archive: zipfile.ZipFile, *, skip_noise: bool = True) -> list[ZipMember]:
    """The archive's files in directory order; folders and noise left out."""
    return [
        ZipMember.from_info(info)
        for info in archive.infolist()
        if not (skip_noise and is_noise(info))
    ]


def member_info(archive: zipfile.ZipFile, name: str) -> ZipMember | None:
    """The directory entry for ``name``, or None when there is none."""
    try:
        return ZipMember.from_info(archive.getinfo(name))
    except KeyError:
        return None


class _Unpacked:
    """A bzip2 or lzma member, unpacked at most ``PIECE`` bytes at a time.

    Older ``zipfile`` unpacks all it reads at once, and 45 bytes of bzip2 can hold
    45 MB, so a small bomb filled the memory whatever its reader asked for.
    """

    def __init__(self, archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> None:
        packed = copy.copy(info)
        packed.compress_type, packed.file_size = zipfile.ZIP_STORED, info.compress_size
        del packed.CRC  # that one is of the unpacked bytes, checked below
        self._packed = archive.open(packed)
        self.name, self.mode = info.filename, "r"
        self._info, self._crc, self._at = info, 0, 0
        if info.compress_type == zipfile.ZIP_BZIP2:
            self._unpack = bz2.BZ2Decompressor()
        else:
            self._unpack = self._lzma()

    def _lzma(self) -> lzma.LZMADecompressor:
        _, size = struct.unpack("<HH", self._packed.read(4))
        props, dict_size = struct.unpack("<BL", self._packed.read(size))
        dict_size = min(dict_size, max(4096, self._info.file_size))  # a claim, and allocated
        rest, lc = divmod(props, 9)
        pb, lp = divmod(rest, 5)
        spec = {"id": lzma.FILTER_LZMA1, "dict_size": dict_size, "lc": lc, "lp": lp, "pb": pb}
        return lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[spec])

    def _next(self, most: int) -> bytes:
        while not self._unpack.eof:
            fed = self._packed.read(4096) if self._unpack.needs_input else b""
            ended = self._unpack.needs_input and not fed
            try:
                data = b"" if ended else self._unpack.decompress(fed, most)
            except OSError as exc:  # what bz2 calls damaged data
                raise zipfile.BadZipFile(str(exc)) from None
            if data:
                self._crc, self._at = zlib.crc32(data, self._crc), self._at + len(data)
                if self._at > self._info.file_size:
                    raise zipfile.BadZipFile("more bytes than its size")
                return data
            if ended:
                break
        if self._crc != self._info.CRC:
            raise zipfile.BadZipFile("bad CRC-32")
        return b""

    def read1(self, size: int = -1) -> bytes:
        return b"" if size == 0 else self._next(PIECE if size < 0 else min(size, PIECE))

    def read(self, size: int | None = -1) -> bytes:
        out = bytearray()
        while size is None or size < 0 or len(out) < size:
            data = self._next(PIECE if size is None or size < 0 else min(PIECE, size - len(out)))
            if not data:
                break
            out += data
        return bytes(out)

    def seekable(self) -> bool:
        return False

    def tell(self) -> int:
        return self._at

    def close(self) -> None:
        self._packed.close()


class _Member(io.BufferedIOBase):
    """A member being read, whose damage is always ``unreadable``.

    Not whatever zlib, lzma or struct raise, which no caller expects.
    """

    def __init__(self, member: IO[bytes] | _Unpacked) -> None:
        self._member = member

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        value = getattr(self._member, name)
        if callable(value):  # `peek` too, which reading by line goes through
            return lambda *args: self._try(value, *args)
        return value

    def _try(self, do, *args):
        try:
            return do(*args)
        except _DAMAGED as exc:
            raise _Unreadable("unreadable", f"{self.name}: {exc}") from None

    def read(self, size: int | None = -1) -> bytes:
        return self._try(self._member.read, size)

    def read1(self, size: int = -1) -> bytes:
        return self._try(self._member.read1, size)

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return self._member.seekable()

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if not self.seekable():
            raise io.UnsupportedOperation("seek")
        return self._try(self._member.seek, offset, whence)

    def tell(self) -> int:
        return self._member.tell()

    def close(self) -> None:
        self._member.close()
        super().close()


def stream_member(archive: zipfile.ZipFile, name: str) -> IO[bytes]:
    """One member as a file to read in pieces, for one too large to hold.

    Reading it raises ``ZipReadError("unreadable")`` on damaged data or a CRC
    mismatch at its end; that error is a ``zipfile.BadZipFile`` too.
    """
    try:
        info = archive.getinfo(name)
    except KeyError:
        raise ZipReadError("no_member", name) from None
    if info.flag_bits & 0x1:
        raise ZipReadError("encrypted", name)
    try:
        packed = info.compress_type in (zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA)
        return _Member(_Unpacked(archive, info) if packed else archive.open(info))
    except _DAMAGED as exc:
        raise ZipReadError("unreadable", f"{name}: {exc}") from None


def read_member(archive: zipfile.ZipFile, name: str, *, max_bytes: int) -> bytes:
    """One member's bytes, at most ``max_bytes``.

    Refused as ``too_large`` once one byte more has been read, whatever the
    directory says, so a forged size cannot make this hold more.
    """
    with stream_member(archive, name) as member:
        data = member.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ZipReadError("too_large", f"{name} is over {max_bytes} bytes")
    return data
