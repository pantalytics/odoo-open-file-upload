# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""What the upload page may do on the bucket, one presigned URL at a time.

The page (Uppy's S3 plugin) makes every bucket call itself, on a URL this
signs: ``put`` (one presigned PUT), ``create``, ``part``, ``complete``,
``abort`` and ``parts`` (a multipart upload), ``delete`` (a file removed
again). Three rules make that safe without state:

- every key it signs for sits under the batch's own prefix, and a key it did
  not make (``upload_tokens.file_key``) is refused;
- every PUT and every part URL signs its own ``content-length``: the size is
  in the key and the part size is fixed, so each part's length is known;
- a new file is counted against the caps (``SignedBytes``) before anything is
  signed, and released again when it is aborted or deleted.

Who may sign into which batch is the caller's decision: it hands a ``Batch``
to ``sign`` once it has checked the token (``upload_s3_routes``).
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Sequence, Tuple

from .errors import UploadRefused
from .object_storage import S3Client
from .s3_sign import MAX_PRESIGN_SECONDS, S3Settings, presign
from .upload_tokens import SignedBytes, file_key, parse_file_key

PART_BYTES = 8 * 1024 * 1024
"""A multipart upload's part; the page uses the same size, so each part's
length is known here and signed into its URL."""

MIN_PART_BYTES = 5 * 1024 * 1024
"""S3's smallest part, the last one excepted."""

MAX_PARTS = 10000
"""S3's most parts in one upload."""

URL_TTL_SECONDS = 3600
"""How long one signed URL works, at most; never past the batch's own end."""

ACTIONS = ("put", "create", "part", "complete", "abort", "parts", "delete")


@dataclass(frozen=True)
class Batch:
    """The one batch a page token opens: where its keys live, whose, until when."""

    prefix: str
    owner: str
    expires_at: float


class BatchSigner:
    """Presigned URLs for the upload page's calls, inside one batch at a time.

    The limits have no defaults because they are the product's decision:
    ``max_file_bytes`` for one file, a larger file allowed only when its name
    ends in one of ``large_suffixes`` (a zip, to be read in place), and the
    batch's own cap is ``ledger.per_batch``.
    """

    def __init__(
        self,
        settings: S3Settings,
        ledger: SignedBytes,
        *,
        max_file_bytes: int,
        max_files: int,
        client: S3Client | None = None,
        large_suffixes: Sequence[str] = (".zip",),
        part_bytes: int = PART_BYTES,
        url_ttl_seconds: int = URL_TTL_SECONDS,
        clock: Callable[[], float] = time.time,
    ):
        if max_file_bytes <= 0 or max_files <= 0:
            raise ValueError("max_file_bytes and max_files must be positive")
        if part_bytes < MIN_PART_BYTES:
            raise ValueError(f"part_bytes must be at least {MIN_PART_BYTES} (S3's minimum)")
        if not 1 <= url_ttl_seconds <= MAX_PRESIGN_SECONDS:
            raise ValueError("url_ttl_seconds must be between 1 second and 7 days")
        self.settings = settings
        self.ledger = ledger
        self.client = client or S3Client(settings)
        self.max_file_bytes = max_file_bytes
        self.max_files = max_files
        self.large_suffixes = tuple(s.lower() for s in large_suffixes)
        self.part_bytes = part_bytes
        self.url_ttl_seconds = url_ttl_seconds
        self._clock = clock

    @property
    def max_batch_bytes(self) -> int:
        return self.ledger.per_batch

    def _expiry(self, batch: Batch) -> int:
        return max(1, min(self.url_ttl_seconds, int(batch.expires_at - self._clock())))

    def _refuse_size(self, name: str, size: Any) -> None:
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            raise UploadRefused("Send the file's size")
        mb = 1024 * 1024
        if size > self.max_batch_bytes:
            raise UploadRefused(f"That file is over {self.max_batch_bytes // mb} MB", 413)
        if size > self.max_file_bytes and not name.lower().endswith(self.large_suffixes):
            only = " or ".join(self.large_suffixes)
            raise UploadRefused(
                f"That file is over {self.max_file_bytes // mb} MB"
                + (f"; only a {only} may be larger" if only else ""),
                413,
            )
        if math.ceil(size / self.part_bytes) > MAX_PARTS:
            raise UploadRefused(f"That file needs more than {MAX_PARTS} parts", 413)

    def seed(self, batch: Batch) -> None:
        """Count a batch's objects once per process (after a restart)."""
        if not self.ledger.seen(batch.prefix):
            objects = [(o.key, o.size) for o in self.client.list(batch.prefix)]
            self.ledger.seed(batch.owner, batch.prefix, objects, batch.expires_at)

    def sign(self, batch: Batch, action: str, body: Dict[str, Any]) -> Dict[str, Any]:
        """A presigned URL for one call the page makes on the bucket.

        Answers ``{"url": ...}``, plus ``key`` for a new file. Raises
        ``UploadRefused`` with the status the route should answer.
        """
        prefix = batch.prefix
        expires = self._expiry(batch)
        now = self._clock()
        if action in ("put", "create"):
            name = str(body.get("name") or body.get("key") or "")
            size = body.get("size")
            self._refuse_size(name, size)
            key = file_key(prefix, str(body.get("key") or name), size, name)
            refused = self.ledger.reserve(key, batch.owner, prefix, size, batch.expires_at)
            if refused:
                raise UploadRefused(refused[0].upper() + refused[1:], 413)
            if action == "put":
                headers = {"content-length": str(size)}
                url = presign(self.settings, "PUT", key, headers=headers, expires=expires, now=now)
            else:
                url = presign(
                    self.settings, "POST", key, query=(("uploads", ""),), expires=expires, now=now
                )
            return {"url": url, "key": key}
        key = str(body.get("key") or "")
        parsed = parse_file_key(prefix, key)
        if parsed is None:
            raise UploadRefused("That key is not part of this upload")
        size = parsed[0]
        upload_id = str(body.get("uploadId") or "")
        if action == "delete":
            self.ledger.release(key)
            return {"url": presign(self.settings, "DELETE", key, expires=expires, now=now)}
        if not upload_id:
            raise UploadRefused("Send the multipart upload's id")
        query: Tuple[Tuple[str, str], ...] = (("uploadId", upload_id),)
        if action == "part":
            number = body.get("partNumber")
            parts = math.ceil(size / self.part_bytes)
            if not isinstance(number, int) or not 1 <= number <= parts:
                raise UploadRefused(f"A part number from 1 to {parts}")
            length = min(self.part_bytes, size - (number - 1) * self.part_bytes)
            url = presign(
                self.settings,
                "PUT",
                key,
                query=(("partNumber", str(number)),) + query,
                headers={"content-length": str(length)},
                expires=expires,
                now=now,
            )
        elif action == "complete":
            url = presign(self.settings, "POST", key, query=query, expires=expires, now=now)
        elif action == "parts":
            url = presign(self.settings, "GET", key, query=query, expires=expires, now=now)
        elif action == "abort":
            self.ledger.release(key)
            url = presign(self.settings, "DELETE", key, query=query, expires=expires, now=now)
        else:
            raise UploadRefused(f"Unknown action {action!r}", 404)
        return {"url": url}
