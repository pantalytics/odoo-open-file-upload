"""The signing side of Uppy's AwsS3 plugin, framework-neutral.

Uppy 6's ``@uppy/aws-s3`` asks its ``signRequest`` callback for one presigned
URL per S3 request and then talks to the bucket itself. ``web/upload.js``
routes each kind of request to one operation here:

=============  ===================================  ===========================
operation      Uppy request                         S3 request signed
=============  ===================================  ===========================
``put``        ``{method: PUT, key}``                PutObject (single file)
``create``     ``{method: POST, key}``               CreateMultipartUpload
``part``       ``{method: PUT, key, uploadId,        UploadPart
               partNumber}``
``list``       ``{method: GET, key, uploadId}``      ListParts (resume)
``complete``   ``{method: POST, key, uploadId}``     CompleteMultipartUpload
``abort``      ``{method: DELETE, key, uploadId}``   AbortMultipartUpload
=============  ===================================  ===========================

In Uppy 4 and 5 these were the callbacks ``getUploadParameters``,
``createMultipartUpload``, ``signPart``, ``listParts``,
``completeMultipartUpload`` and ``abortMultipartUpload``.

Every operation takes the upload token and a JSON body and returns a JSON
body; the server only signs, the bytes go from the browser to the bucket.

Caps:

- per file (``max_file_bytes``, the product's choice): a single PUT has its
  ``Content-Length`` signed, so the bucket itself refuses a larger body; a
  multipart upload is measured (``ListParts``) before ``complete`` is signed
  and aborted when it is over.
- per token (``max_total_bytes`` in the token): what is already stored under
  the prefix plus the new file, checked at ``put``, ``create`` and
  ``complete``. Uploads running side by side are each checked against what is
  stored, so together they can pass the cap by what is still in flight; call
  ``check`` before using a file.

The answers of ``put`` and ``create`` carry ``headers``: ``x-amz-acl:
private``, signed into the URL. Uppy sends them as given; a client that drops
the header or asks for ``public-read`` fails the signature, so nobody holding a
token can make an uploaded object readable to the world (measured on Hetzner,
see the README).

Refusals raise ``SignRefused`` with one of: ``bad_request``, ``bad_key``,
``too_large``, ``over_budget``, ``use_multipart``, ``unknown_operation``,
``incomplete``.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import unicodedata
from collections.abc import Callable, Mapping
from typing import Any

from . import tokens
from .bucket import PRIVATE, Bucket, BucketError

__all__ = ["OPERATIONS", "SignRefused", "Signer", "safe_name"]

OPERATIONS = ("put", "create", "part", "list", "complete", "abort")
MAX_SINGLE_PUT = 5 << 30  # S3's limit for one PutObject
MAX_PARTS = 10000
PART_SIZE = 8 << 20
"""Every part but the last is exactly this long, unless ``create`` was asked for
another ``partSize``; each part URL signs its length."""
MIN_PART_SIZE = 5 << 20  # S3's limits for one part
MAX_PART_SIZE = 5 << 30

_STATUS = {
    "bad_request": 400,
    "bad_key": 403,
    "too_large": 413,
    "over_budget": 413,
    "use_multipart": 400,
    "unknown_operation": 404,
    "incomplete": 409,
}


class SignRefused(Exception):
    """The request cannot be signed; ``reason`` is a fixed word."""

    def __init__(self, reason: str, detail: str = "") -> None:
        if reason not in _STATUS:
            raise ValueError(f"unknown reason {reason!r}")
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


def safe_name(name: str) -> str:
    """A file name fit for the last segment of a key."""
    name = unicodedata.normalize("NFC", str(name)).replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name if unicodedata.category(c)[0] != "C").strip()
    if name in ("", ".", ".."):
        name = "file"
    if len(name.encode("utf-8")) > 200:
        stem, dot, ext = name.rpartition(".")
        ext = ext if dot and len(ext) <= 16 else ""
        keep = (stem if ext else name).encode("utf-8")[: 200 - len(ext) - 1]
        name = keep.decode("utf-8", "ignore") + ("." + ext if ext else "")
    return name


def _int(body: Mapping[str, Any], field: str, low: int, high: int | None = None) -> int:
    value = body.get(field)
    if isinstance(value, bool) or not isinstance(value, int):
        raise SignRefused("bad_request", f"{field} must be an integer")
    if value < low or (high is not None and value > high):
        raise SignRefused("bad_request", f"{field} out of range")
    return value


def _str(body: Mapping[str, Any], field: str, limit: int = 1024) -> str:
    value = body.get(field)
    if not isinstance(value, str) or not value or len(value) > limit:
        raise SignRefused("bad_request", f"{field} must be a non-empty string")
    return value


class Signer:
    """Signs uploads for holders of a valid token.

    ``max_file_bytes`` is the product's per-file cap (odoo-open-migrate:
    20 GiB for a backup; odoo-mcp-pro: what one Odoo record can take).
    ``url_expires`` is how long each presigned URL lives; a part URL is asked
    for right before its part is sent, so this need not cover a whole upload.
    """

    def __init__(
        self,
        bucket: Bucket,
        secret: bytes,
        *,
        max_file_bytes: int,
        url_expires: int = 3600,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if max_file_bytes <= 0:
            raise ValueError("max_file_bytes must be positive")
        tokens._check_secret(secret)
        self.bucket = bucket
        self.max_file_bytes = max_file_bytes
        self.url_expires = url_expires
        self._secret = secret
        self._clock = clock

    # -- helpers ------------------------------------------------------------

    def grant(self, token: str) -> tokens.Grant:
        """Verify the token; raises ``TokenRefused``."""
        now = self._clock() if self._clock else None
        return tokens.verify(self._secret, token, now=now)

    def stored_bytes(self, grant: tokens.Grant) -> int:
        """Bytes already stored under the grant's prefix."""
        return sum(size for _, size in self.bucket.list_objects(grant.prefix))

    def _new_key(self, grant: tokens.Grant, body: Mapping[str, Any]) -> str:
        return f"{grant.prefix}{secrets.token_hex(8)}/{safe_name(_str(body, 'name', 1024))}"

    def _size_sig(self, key: str, size: int, part_size: int = PART_SIZE) -> str:
        # The declared size of a multipart upload travels with the browser,
        # sealed, so each part URL can sign its exact length without state here.
        msg = f"part-size\n{key}\n{size}"
        if part_size != PART_SIZE:
            msg += f"\n{part_size}"
        return hmac.new(self._secret, msg.encode(), hashlib.sha256).hexdigest()

    def _declared_size(self, key: str, body: Mapping[str, Any]) -> tuple[int, int]:
        """The size and part size ``create`` sealed."""
        size = _int(body, "size", 1)
        part_size = self._part_size(body)
        sig = _str(body, "sizeSig", 128)
        if not hmac.compare_digest(sig.encode(), self._size_sig(key, size, part_size).encode()):
            raise SignRefused("bad_request", "size is not the one create signed")
        return size, part_size

    def _part_size(self, body: Mapping[str, Any]) -> int:
        if body.get("partSize") is None:
            return PART_SIZE
        return _int(body, "partSize", MIN_PART_SIZE, MAX_PART_SIZE)

    def _key(self, grant: tokens.Grant, body: Mapping[str, Any]) -> str:
        key = _str(body, "key")
        if not grant.owns(key):
            raise SignRefused("bad_key", "key is not under this token's prefix")
        return key

    def _fits(self, grant: tokens.Grant, size: int) -> None:
        if size > self.max_file_bytes:
            raise SignRefused("too_large", f"file over {self.max_file_bytes} bytes")
        if self.stored_bytes(grant) + size > grant.max_total_bytes:
            raise SignRefused("over_budget", f"batch over {grant.max_total_bytes} bytes")

    def _content_type(self, body: Mapping[str, Any]) -> str:
        value = body.get("type") or "application/octet-stream"
        if not isinstance(value, str) or len(value) > 255 or not value.isascii():
            raise SignRefused("bad_request", "type must be a short ASCII string")
        return value

    # -- the six operations ---------------------------------------------------

    def put(self, token: str, body: Mapping[str, Any]) -> dict[str, Any]:
        """Sign one PutObject; ``body``: ``{name, type, size}``."""
        grant = self.grant(token)
        size = _int(body, "size", 0)
        if size > MAX_SINGLE_PUT:
            raise SignRefused("use_multipart", "a single PUT holds at most 5 GiB")
        self._content_type(body)
        self._fits(grant, size)
        key = self._new_key(grant, body)
        url = self.bucket.presign_put(key, self.url_expires, content_length=size)
        return {"method": "PUT", "url": url, "key": key, "headers": dict(PRIVATE)}

    def create(self, token: str, body: Mapping[str, Any]) -> dict[str, Any]:
        """Sign CreateMultipartUpload; ``body``: ``{name, type, size}``.

        An optional ``partSize`` (5 MiB to 5 GiB, 8 MiB without) keeps a big
        file under the 1000 parts one ListParts answers, so it can resume.
        """
        grant = self.grant(token)
        self._content_type(body)
        size = _int(body, "size", 1)
        part_size = self._part_size(body)
        self._fits(grant, size)
        if -(-size // part_size) > MAX_PARTS:
            raise SignRefused("too_large", f"over {MAX_PARTS} parts of {part_size} bytes")
        key = self._new_key(grant, body)
        url = self.bucket.presign_create(key, self.url_expires)
        # `size` and `sizeSig` come back with every part request (upload.js).
        sig = self._size_sig(key, size, part_size)
        out = {"method": "POST", "url": url, "key": key, "headers": dict(PRIVATE)}
        if part_size != PART_SIZE:
            out["partSize"] = part_size
        return {**out, "size": size, "sizeSig": sig}

    def part(self, token: str, body: Mapping[str, Any]) -> dict[str, Any]:
        """Sign one UploadPart bound to its length.

        ``body``: ``{key, uploadId, partNumber, size, sizeSig}``, the last two
        (and ``partSize``, if it is there) as ``create`` answered them.
        """
        grant = self.grant(token)
        key = self._key(grant, body)
        size, part_size = self._declared_size(key, body)
        parts = -(-size // part_size)
        number = _int(body, "partNumber", 1, parts)
        length = part_size if number < parts else size - (parts - 1) * part_size
        url = self.bucket.sign_part(
            key,
            _str(body, "uploadId"),
            number,
            self.url_expires,
            headers={"content-length": str(length)},
        )
        return {"method": "PUT", "url": url}

    def list(self, token: str, body: Mapping[str, Any]) -> dict[str, Any]:
        """Sign ListParts, which Uppy uses to resume; ``body``: ``{key, uploadId}``."""
        grant = self.grant(token)
        key = self._key(grant, body)
        query = {"uploadId": _str(body, "uploadId")}
        return {"method": "GET", "url": self.bucket.presign("GET", key, self.url_expires, query)}

    def complete(self, token: str, body: Mapping[str, Any]) -> dict[str, Any]:
        """Measure the parts, then sign CompleteMultipartUpload.

        ``body``: ``{key, uploadId}``. An upload over a cap is aborted here.
        With ``size`` and ``sizeSig`` too, as ``create`` answered them, parts
        that do not add up to the size are refused as ``incomplete``, and an
        upload that is already joined (the answer to an earlier complete got
        lost) is answered with ``done: true``.
        """
        grant = self.grant(token)
        key = self._key(grant, body)
        upload_id = _str(body, "uploadId")
        sealed = body.get("sizeSig") is not None
        declared = self._declared_size(key, body)[0] if sealed else None
        query = {"uploadId": upload_id}
        out = {"method": "POST", "url": self.bucket.presign("POST", key, self.url_expires, query)}
        try:
            size = sum(p.size for p in self.bucket.list_parts(key, upload_id))
        except BucketError as exc:
            if exc.reason == "not_found" and sealed and self.bucket.head(key) == declared:
                return {**out, "key": key, "done": True}
            raise
        try:
            self._fits(grant, size)
        except SignRefused:
            self.bucket.abort(key, upload_id)
            raise
        if sealed and size != declared:
            raise SignRefused("incomplete", f"{size} of {declared} bytes are there")
        return out

    def abort(self, token: str, body: Mapping[str, Any]) -> dict[str, Any]:
        """Sign AbortMultipartUpload; ``body``: ``{key, uploadId}``."""
        grant = self.grant(token)
        key = self._key(grant, body)
        query = {"uploadId": _str(body, "uploadId")}
        url = self.bucket.presign("DELETE", key, self.url_expires, query)
        return {"method": "DELETE", "url": url}

    # -- for the product ------------------------------------------------------

    def check(self, token: str, key: str) -> int:
        """Before using an uploaded file: its size, if it is the token's and fits.

        Raises ``TokenRefused``, ``SignRefused`` (``bad_key``, ``too_large``,
        ``over_budget``) or ``BucketError`` (``not_found``, ...).
        """
        grant = self.grant(token)
        if not grant.owns(key):
            raise SignRefused("bad_key", "key is not under this token's prefix")
        size = self.bucket.head(key)
        if size > self.max_file_bytes:
            raise SignRefused("too_large", f"file over {self.max_file_bytes} bytes")
        if self.stored_bytes(grant) > grant.max_total_bytes:
            raise SignRefused("over_budget", f"batch over {grant.max_total_bytes} bytes")
        return size

    def handle(self, operation: str, token: str, body: Any) -> tuple[int, dict[str, Any]]:
        """Run one operation for any web framework: ``(status, json_body)``.

        Errors come back as ``{"error": <reason>}`` with a fitting status;
        bucket detail is not passed to the browser.
        """
        if operation not in OPERATIONS:
            return 404, {"error": "unknown_operation"}
        if not isinstance(body, Mapping):
            return 400, {"error": "bad_request"}
        try:
            return 200, getattr(self, operation)(token, body)
        except tokens.TokenRefused as exc:
            return 401, {"error": exc.reason}
        except SignRefused as exc:
            return _STATUS[exc.reason], {"error": exc.reason, "detail": exc.detail}
        except BucketError as exc:
            return (404 if exc.reason == "not_found" else 502), {"error": exc.reason}
        except ValueError:
            return 400, {"error": "bad_request"}
