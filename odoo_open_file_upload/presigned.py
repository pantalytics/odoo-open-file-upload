# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""Working with links someone else signed: no keys, only URLs.

For a process that is handed a presigned GET to read from and presigned PUT
or part URLs to write to, and talks to nothing else (odoo-open-migrate's
shape). Everything streams: a file of any size passes through in
``chunk_bytes`` pieces and is never held whole.

- ``object_size`` / ``open_url``: the size behind a presigned GET, and the
  object as a seekable file read by range, which ``zip_ranged`` opens in place.
- ``download``: the whole object into a writable file.
- ``put``: one presigned PUT, or one part, from a readable file of known length.
- ``put_parts``: a file across presigned part URLs; ``complete`` and ``abort``
  finish or drop the multipart upload on their own presigned URLs.

A presigned URL is signed for one method, so the size is read with a one
byte ranged GET, not a HEAD.
"""

from __future__ import annotations

import re
from typing import IO, Iterator, List, Optional, Sequence, Tuple

import httpx

from .object_storage import ObjectStorageError, RangedObject, check_completed, complete_body

CHUNK_BYTES = 1024 * 1024
_CONTENT_RANGE = re.compile(r"^bytes \d+-\d+/(\d+)$")


def _refused(what: str, response: httpx.Response) -> ObjectStorageError:
    return ObjectStorageError(f"{what} on the presigned link answered {response.status_code}")


def object_size(url: str, *, http: httpx.Client) -> int:
    """How many bytes the presigned GET ``url`` serves."""
    with http.stream("GET", url, headers={"range": "bytes=0-0"}) as response:
        if response.status_code == 206:
            match = _CONTENT_RANGE.match(response.headers.get("content-range", ""))
            if match:
                return int(match.group(1))
            raise ObjectStorageError("The presigned link answered a range without its total")
        if response.status_code == 200 and "content-length" in response.headers:
            return int(response.headers["content-length"])
        raise _refused("GET", response)


def fetch_range(url: str, start: int, end: int, *, http: httpx.Client) -> bytes:
    """Bytes ``start``..``end`` (inclusive) of the object behind a presigned GET."""
    response = http.get(url, headers={"range": f"bytes={start}-{end}"})
    if response.status_code != 206:
        raise _refused("Ranged GET", response)
    return response.content


def open_url(
    url: str, *, http: httpx.Client, size: Optional[int] = None, block: int = 256 * 1024
) -> RangedObject:
    """The object behind a presigned GET as a seekable file, read by range."""
    total = object_size(url, http=http) if size is None else size
    return RangedObject.over(lambda s, e: fetch_range(url, s, e, http=http), total, block=block)


def download(url: str, sink: IO[bytes], *, http: httpx.Client) -> int:
    """The whole object into ``sink``; the number of bytes written."""
    written = 0
    with http.stream("GET", url) as response:
        if response.status_code != 200:
            raise _refused("GET", response)
        for chunk in response.iter_bytes(CHUNK_BYTES):
            sink.write(chunk)
            written += len(chunk)
    expected = response.headers.get("content-length")
    if expected is not None and int(expected) != written:
        raise ObjectStorageError(f"The download stopped at {written} of {expected} bytes")
    return written


def _chunks(source: IO[bytes], length: int) -> Iterator[bytes]:
    left = length
    while left > 0:
        chunk = source.read(min(CHUNK_BYTES, left))
        if not chunk:
            raise ObjectStorageError(f"The file ended {left} bytes short of {length}")
        left -= len(chunk)
        yield chunk


def put(
    url: str,
    source: IO[bytes],
    length: int,
    *,
    http: httpx.Client,
    headers: Optional[dict] = None,
) -> str:
    """Send ``length`` bytes of ``source`` to a presigned PUT; the ETag S3 answers.

    The length goes out as ``content-length``, which is what a link signed for
    a size (``presign(..., headers={"content-length": ...})``) demands.
    """
    if length <= 0:
        raise ValueError("length must be at least one byte")
    sent = {**(headers or {}), "content-length": str(length)}
    response = http.put(url, content=_chunks(source, length), headers=sent)
    if response.status_code != 200:
        raise _refused("PUT", response)
    return response.headers.get("etag", "")


def put_parts(
    urls: Sequence[str], source: IO[bytes], size: int, part_bytes: int, *, http: httpx.Client
) -> List[Tuple[int, str]]:
    """``size`` bytes of ``source`` across part URLs 1..n; (part number, ETag) pairs.

    Every part is ``part_bytes`` long but the last, which is what the URLs
    were signed for; one URL per part, in order.
    """
    count = -(-size // part_bytes)
    if size <= 0 or len(urls) != count:
        raise ValueError(f"{size} bytes in parts of {part_bytes} need {count} URLs")
    parts = []
    for number, url in enumerate(urls, start=1):
        length = min(part_bytes, size - (number - 1) * part_bytes)
        parts.append((number, put(url, source, length, http=http)))
    return parts


def complete(url: str, parts: Sequence[Tuple[int, str]], *, http: httpx.Client) -> None:
    """Join the parts on a presigned CompleteMultipartUpload POST."""
    response = http.post(
        url, content=complete_body(parts), headers={"content-type": "application/xml"}
    )
    if response.status_code != 200:
        raise _refused("Complete", response)
    check_completed(response.content)


def abort(url: str, *, http: httpx.Client) -> None:
    """Drop a multipart upload on its presigned AbortMultipartUpload DELETE."""
    response = http.delete(url)
    if response.status_code not in (200, 204, 404):
        raise _refused("Abort", response)
