# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""A zip in a bucket, read in place: its directory and one member by range.

``zipfile`` reads the central directory through a ``RangedObject`` (a few
ranged GETs at the end of the archive), and a member is read the same way,
one at a time. The archive is never fetched or unpacked whole, which is what
lets a server list a 500 MB zip of a thousand photos, or an Odoo backup's
``dump.sql`` next to its filestore, without holding it.

Everything here is synchronous (``zipfile`` is); async callers run it in a
thread.
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass
from typing import IO, List, Optional

from .object_storage import ObjectStorageError, RangedObject, S3Client

SKIPPED_MEMBERS = ("__MACOSX/",)
"""Folders an archiver adds that hold nobody's files."""

SKIPPED_NAMES = (".DS_Store", "Thumbs.db", "desktop.ini")
"""Files a desktop leaves behind in every folder it opens."""


class ZipReadError(Exception):
    """The archive, or one member of it, cannot be read."""


@dataclass(frozen=True)
class ZipMember:
    """One file in an archive, as its central directory describes it."""

    name: str
    size: int
    compressed_size: int
    encrypted: bool

    @classmethod
    def from_info(cls, info: zipfile.ZipInfo) -> "ZipMember":
        return cls(info.filename, info.file_size, info.compress_size, bool(info.flag_bits & 0x1))


def is_noise(info: zipfile.ZipInfo) -> bool:
    """A folder entry, or something a desktop added that nobody meant to send."""
    name = info.filename
    if info.is_dir() or name.startswith(SKIPPED_MEMBERS):
        return True
    return name.rsplit("/", 1)[-1] in SKIPPED_NAMES


def open_zip(source: RangedObject) -> zipfile.ZipFile:
    """The archive behind ``source``; raises ``ZipReadError`` when it is not one."""
    try:
        return zipfile.ZipFile(source)  # type: ignore[arg-type]
    except (zipfile.BadZipFile, ObjectStorageError, ValueError, EOFError) as e:
        raise ZipReadError(f"Not a readable zip: {e}") from e


def open_object(client: S3Client, key: str, size: int) -> zipfile.ZipFile:
    """The archive stored under ``key`` (``size`` bytes, from a listing)."""
    return open_zip(RangedObject(client, key, size))


def list_members(archive: zipfile.ZipFile, *, skip_noise: bool = True) -> List[ZipMember]:
    """The files in ``archive``, in directory order, folders and noise left out."""
    return [ZipMember.from_info(i) for i in archive.infolist() if not (skip_noise and is_noise(i))]


def read_member(archive: zipfile.ZipFile, name: str, *, max_bytes: int) -> bytes:
    """One member's bytes, at most ``max_bytes`` of them.

    A member larger than ``max_bytes`` is refused once that many bytes have
    been read, whatever its directory entry claims, so a forged size cannot
    make this hold more.
    """
    with stream_member(archive, name) as member:
        try:
            data = member.read(max_bytes + 1)
        except (zipfile.BadZipFile, ObjectStorageError, EOFError) as e:  # CRC, short read
            raise ZipReadError(f"{name} cannot be read from the zip: {e}") from e
    if len(data) > max_bytes:
        raise ZipReadError(f"{name} is larger than {max_bytes} bytes")
    return data


def stream_member(archive: zipfile.ZipFile, name: str) -> IO[bytes]:
    """One member as a file to read in pieces, for a member too large to hold."""
    try:
        return archive.open(name)
    except KeyError as e:
        raise ZipReadError(f"No member named {name!r} in the zip") from e
    except RuntimeError as e:  # encrypted
        raise ZipReadError(f"{name} cannot be read: {e}") from e
    except (zipfile.BadZipFile, NotImplementedError, ObjectStorageError) as e:
        raise ZipReadError(f"{name} cannot be read from the zip: {e}") from e


def member_info(archive: zipfile.ZipFile, name: str) -> Optional[ZipMember]:
    """The directory entry for ``name``, or None when the archive has none."""
    try:
        return ZipMember.from_info(archive.getinfo(name))
    except KeyError:
        return None
