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
``not_a_zip``, ``no_member``, ``encrypted``, ``unreadable`` (a CRC or a
compression method zipfile cannot undo), ``too_large``.

Everything here is synchronous, as ``zipfile`` is; async callers run it in a
thread.
"""

from __future__ import annotations

import io
import re
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from typing import IO

from .bucket import Bucket, BucketError, _error_detail, _reason_for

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
        """The object behind the presigned GET ``url``."""
        opener = urllib.request.build_opener()

        def fetch(start: int, end: int) -> bytes:
            body, _ = _ranged_get(opener, url, start, end, timeout)
            return body

        if size is None:
            _, total = _ranged_get(opener, url, 0, 0, timeout)
        else:
            total = size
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
        at = self._pos - self._buf_start
        if not (at >= 0 and at + size <= len(self._buf)):
            start = self._pos
            end = min(self._size, start + max(size, self._block))
            if end == self._size:
                # Near the end, take a whole block that ends there: the end
                # record, a zip64 locator and usually the directory come back
                # in one request.
                start = max(0, min(start, self._size - self._block))
            data = self._fetch(start, end - 1)
            self.requests += 1
            if len(data) != end - start:
                raise BucketError("bad_response", f"asked {end - start} bytes, got {len(data)}")
            self._buf_start, self._buf = start, data
            at = self._pos - start
        self._pos += size
        return self._buf[at : at + size]

    def readinto(self, buffer) -> int:  # type: ignore[override]
        data = self.read(len(buffer))
        buffer[: len(data)] = data
        return len(data)


def _ranged_get(opener, url: str, start: int, end: int, timeout: float) -> tuple[bytes, int]:
    """One ranged GET on a presigned URL: (body, the object's total size)."""
    req = urllib.request.Request(url, headers={"range": f"bytes={start}-{end}"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            status, body, headers = resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as exc:
        data = exc.read()
        exc.close()
        raise BucketError(_reason_for(exc.code), _error_detail(exc.code, data)) from None
    except OSError as exc:
        raise BucketError("unreachable", str(getattr(exc, "reason", exc))) from None
    if status != 206:  # a server that ignores Range would send the whole object
        raise BucketError("bad_response", f"status {status} to a ranged GET")
    match = _CONTENT_RANGE.match(headers.get("content-range", ""))
    if not match:
        raise BucketError("bad_response", "a range without its total")
    return body, int(match.group(1))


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


def open_zip(source: IO[bytes]) -> zipfile.ZipFile:
    """The archive in ``source`` (a ``RangedFile`` or any seekable file)."""
    try:
        return zipfile.ZipFile(source)
    except (zipfile.BadZipFile, EOFError, ValueError) as exc:
        raise ZipReadError("not_a_zip", str(exc)) from None


def open_in_bucket(bucket: Bucket, key: str, size: int | None = None) -> zipfile.ZipFile:
    """The archive stored under ``key``; give ``size`` when a listing has it."""
    return open_zip(RangedFile.in_bucket(bucket, key, size))  # type: ignore[arg-type]


def open_at_url(url: str, size: int | None = None) -> zipfile.ZipFile:
    """The archive behind a presigned GET."""
    return open_zip(RangedFile.at_url(url, size))  # type: ignore[arg-type]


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


def stream_member(archive: zipfile.ZipFile, name: str) -> IO[bytes]:
    """One member as a file to read in pieces, for one too large to hold.

    Reading it can still raise ``zipfile.BadZipFile`` on a CRC mismatch at
    its end; ``read_member`` turns that into ``unreadable``.
    """
    try:
        info = archive.getinfo(name)
    except KeyError:
        raise ZipReadError("no_member", name) from None
    if info.flag_bits & 0x1:
        raise ZipReadError("encrypted", name)
    try:
        return archive.open(info)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError) as exc:
        raise ZipReadError("unreadable", f"{name}: {exc}") from None


def read_member(archive: zipfile.ZipFile, name: str, *, max_bytes: int) -> bytes:
    """One member's bytes, at most ``max_bytes``.

    Refused as ``too_large`` once one byte more has been read, whatever the
    directory says, so a forged size cannot make this hold more.
    """
    with stream_member(archive, name) as member:
        try:
            data = member.read(max_bytes + 1)
        except (zipfile.BadZipFile, EOFError, NotImplementedError) as exc:
            raise ZipReadError("unreadable", f"{name}: {exc}") from None
    if len(data) > max_bytes:
        raise ZipReadError("too_large", f"{name} is over {max_bytes} bytes")
    return data
