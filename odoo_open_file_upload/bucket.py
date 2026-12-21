"""One S3-compatible bucket, spoken to with urllib and SigV4.

The server never carries upload bytes: it hands out presigned URLs
(``presign_put``, ``sign_part``, ``presign_get``) and makes only small requests
itself (create, list, complete, abort, head, delete, rules). Reading a stored
file back (``get_range``, ``open_stream``) is the one place bytes pass through
the caller, one file at a time and in chunks.

Every failure is a ``BucketError`` with a fixed reason word:

- ``not_found``: no such key or upload (HTTP 404).
- ``denied``: the bucket refused the credentials (HTTP 401, 403).
- ``refused``: the bucket refused the request (another 4xx).
- ``unreachable``: no answer (DNS, TCP, TLS, timeout).
- ``bad_response``: an answer we cannot use (5xx, unexpected status or XML).
- ``misconfigured``: ``from_env`` found some settings but not all.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import os
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from . import sigv4

__all__ = ["PRIVATE", "Bucket", "BucketError", "Part"]

PRIVATE = {"x-amz-acl": "private"}
"""Signed into every request that makes an object; the client sends it as is."""

REASONS = ("not_found", "denied", "refused", "unreachable", "bad_response", "misconfigured")
_NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"
_ENV_FIELDS = ("ENDPOINT", "REGION", "BUCKET", "ACCESS_KEY", "SECRET_KEY")


class BucketError(Exception):
    """A bucket request failed; ``reason`` is one of ``REASONS``."""

    def __init__(self, reason: str, detail: str = "") -> None:
        if reason not in REASONS:
            raise ValueError(f"unknown reason {reason!r}")
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class Part:
    """One uploaded part of a multipart upload."""

    number: int
    etag: str
    size: int


def _strip(tag: str) -> str:
    return tag[len(_NS) :] if tag.startswith(_NS) else tag


def _find(node: ET.Element, name: str) -> ET.Element | None:
    for child in node:
        if _strip(child.tag) == name:
            return child
    return None


def _text(node: ET.Element, name: str) -> str:
    child = _find(node, name)
    if child is None or child.text is None:
        raise BucketError("bad_response", f"missing <{name}>")
    return child.text


def _xml(body: bytes) -> ET.Element:
    try:
        return ET.fromstring(body)
    except ET.ParseError as exc:
        raise BucketError("bad_response", f"xml: {exc}") from None


def _error_detail(status: int, body: bytes) -> str:
    try:
        root = ET.fromstring(body)
        code = _find(root, "Code")
        if code is not None and code.text:
            return f"{status} {code.text}"
    except ET.ParseError:
        pass
    return str(status)


def _reason_for(status: int) -> str:
    if status == 404:
        return "not_found"
    if status in (401, 403):
        return "denied"
    if 400 <= status < 500:
        return "refused"
    return "bad_response"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # a signed request must not wander
        return None


class Bucket:
    """A bucket on an S3-compatible endpoint (Hetzner, AWS, MinIO, moto, ...)."""

    def __init__(
        self,
        endpoint: str,
        region: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        path_style: bool = True,
        timeout: float = 60.0,
    ) -> None:
        parts = urlsplit(endpoint.rstrip("/"))
        if parts.scheme not in ("http", "https") or not parts.netloc or parts.path:
            raise ValueError("endpoint must be scheme://host[:port] with no path")
        if not bucket or "/" in bucket:
            raise ValueError("bad bucket name")
        self.endpoint = f"{parts.scheme}://{parts.netloc}"
        self.bucket = bucket
        self.path_style = path_style
        self.timeout = timeout
        self._creds = sigv4.Credentials(access_key, secret_key, region)
        self._opener = urllib.request.build_opener(_NoRedirect)

    def __repr__(self) -> str:
        return f"Bucket({self.endpoint!r}, bucket={self.bucket!r})"

    @property
    def region(self) -> str:
        return self._creds.region

    @classmethod
    def from_env(cls, prefix: str, environ: Mapping[str, str] | None = None) -> Bucket | None:
        """Read ``<PREFIX>_ENDPOINT, _REGION, _BUCKET, _ACCESS_KEY, _SECRET_KEY``.

        Returns None when none is set (the product keeps its default path).
        ``<PREFIX>_PATH_STYLE`` is optional: ``true`` (default) or ``false``.
        """
        env = os.environ if environ is None else environ
        values = {f: env.get(f"{prefix}_{f}", "").strip() for f in _ENV_FIELDS}
        if not any(values.values()):
            return None
        missing = [f"{prefix}_{f}" for f, v in values.items() if not v]
        if missing:
            raise BucketError("misconfigured", "missing " + ", ".join(missing))
        style = env.get(f"{prefix}_PATH_STYLE", "true").strip().lower()
        if style not in ("true", "false"):
            raise BucketError("misconfigured", f"{prefix}_PATH_STYLE must be true or false")
        return cls(
            values["ENDPOINT"],
            values["REGION"],
            values["BUCKET"],
            values["ACCESS_KEY"],
            values["SECRET_KEY"],
            path_style=style == "true",
        )

    # -- addressing ---------------------------------------------------------

    def url(self, key: str = "") -> str:
        """The object's URL (no signature), path-style or virtual-host-style."""
        path = sigv4.uri_encode(key, keep_slash=True)
        if self.path_style:
            return f"{self.endpoint}/{self.bucket}/{path}"
        scheme, host = self.endpoint.split("://", 1)
        return f"{scheme}://{self.bucket}.{host}/{path}"

    # -- presigned URLs (for the browser or any plain client) ---------------

    def presign(
        self,
        method: str,
        key: str,
        expires: int,
        query: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        now: dt.datetime | None = None,
    ) -> str:
        _check_key(key)
        return sigv4.presign(
            self._creds,
            method,
            self.url(key),
            expires=expires,
            query=query,
            headers=headers,
            now=now,
        )

    def presign_put(self, key: str, expires: int, content_length: int | None = None, **kw) -> str:
        """A URL for one PUT of the whole object; the client sends ``PRIVATE``.

        The ACL is signed (any other, or none, fails the signature), and so is
        ``content_length`` when given: the bucket refuses another body size.
        """
        length = {} if content_length is None else {"content-length": str(content_length)}
        return self.presign("PUT", key, expires, headers={**PRIVATE, **length}, **kw)

    def presign_create(self, key: str, expires: int, **kw) -> str:
        """CreateMultipartUpload, ACL signed: parts and complete take none."""
        return self.presign("POST", key, expires, query={"uploads": ""}, headers=PRIVATE, **kw)

    def presign_get(self, key: str, expires: int, **kw) -> str:
        """A URL to read the object; the client may add its own ``Range``."""
        return self.presign("GET", key, expires, **kw)

    def sign_part(self, key: str, upload_id: str, part_number: int, expires: int, **kw) -> str:
        """A URL for one UploadPart."""
        if not 1 <= part_number <= 10000:
            raise ValueError("bad part number")
        query = {"partNumber": str(part_number), "uploadId": upload_id}
        return self.presign("PUT", key, expires, query=query, **kw)

    # -- the server's own requests -----------------------------------------

    def _request(
        self,
        method: str,
        key: str,
        *,
        query: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        body: bytes = b"",
        expect: Iterable[int] = (200,),
    ):
        url = self.url(key)
        if body and not any(k.lower() == "content-type" for k in headers or {}):
            # urllib would add a form content type to any body
            headers = {**(headers or {}), "content-type": "application/octet-stream"}
        signed = sigv4.sign_headers(
            self._creds,
            method,
            url,
            query=query,
            headers=headers,
            payload_sha256=hashlib.sha256(body).hexdigest(),
        )
        if query:
            url += "?" + "&".join(
                f"{sigv4.uri_encode(k)}={sigv4.uri_encode(v)}" if v else sigv4.uri_encode(k)
                for k, v in sorted(query.items())
            )
        req = urllib.request.Request(url, data=body or None, method=method, headers=signed)
        if method in ("PUT", "POST") and not body:
            req.add_header("content-length", "0")
        try:
            resp = self._opener.open(req, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            status = exc.code
            data = exc.read() if method != "HEAD" else b""
            exc.close()
            if status in tuple(expect):
                return _Kept(status, data, exc.headers)
            raise BucketError(_reason_for(status), _error_detail(status, data)) from None
        except OSError as exc:  # URLError, timeouts, resets
            reason = getattr(exc, "reason", exc)
            raise BucketError("unreachable", str(reason)) from None
        if resp.status not in tuple(expect):
            resp.close()
            raise BucketError("bad_response", f"status {resp.status}")
        return resp

    def _call(self, method: str, key: str = "", **kw) -> tuple[bytes, Mapping[str, str]]:
        resp = self._request(method, key, **kw)
        try:
            return resp.read(), resp.headers
        except OSError as exc:
            raise BucketError("unreachable", str(exc)) from None
        finally:
            resp.close()

    def create_multipart(self, key: str, content_type: str = "application/octet-stream") -> str:
        """Start a multipart upload; returns its upload id."""
        _check_key(key)
        body, _ = self._call(
            "POST", key, query={"uploads": ""}, headers={"content-type": content_type, **PRIVATE}
        )
        return _text(_xml(body), "UploadId")

    def list_parts(self, key: str, upload_id: str) -> list[Part]:
        """Every part uploaded so far, in part-number order."""
        _check_key(key)
        parts: list[Part] = []
        marker = ""
        while True:
            query = {"uploadId": upload_id, "max-parts": "1000"}
            if marker:
                query["part-number-marker"] = marker
            root = _xml(self._call("GET", key, query=query)[0])
            for node in root:
                if _strip(node.tag) == "Part":
                    parts.append(
                        Part(
                            int(_text(node, "PartNumber")),
                            _text(node, "ETag"),
                            int(_text(node, "Size")),
                        )
                    )
            if _find(root, "IsTruncated") is None or _text(root, "IsTruncated") != "true":
                return parts
            marker = _text(root, "NextPartNumberMarker")

    def complete(self, key: str, upload_id: str, parts: Iterable[Part | tuple[int, str]]) -> str:
        """Join the parts into the object; returns its ETag."""
        _check_key(key)
        root = ET.Element("CompleteMultipartUpload")
        for part in sorted(
            (p.number, p.etag) if isinstance(p, Part) else (int(p[0]), p[1]) for p in parts
        ):
            node = ET.SubElement(root, "Part")
            ET.SubElement(node, "PartNumber").text = str(part[0])
            ET.SubElement(node, "ETag").text = part[1]
        body, _ = self._call(
            "POST",
            key,
            query={"uploadId": upload_id},
            headers={"content-type": "application/xml"},
            body=ET.tostring(root, encoding="utf-8"),
        )
        result = _xml(body)  # S3 can answer 200 with an <Error> body here
        if _strip(result.tag) == "Error":
            raise BucketError("refused", _error_detail(200, body))
        return _text(result, "ETag")

    def abort(self, key: str, upload_id: str) -> None:
        """Abort a multipart upload; its parts are dropped."""
        _check_key(key)
        self._call("DELETE", key, query={"uploadId": upload_id}, expect=(200, 204))

    def head(self, key: str) -> int:
        """The object's size in bytes."""
        _check_key(key)
        _, headers = self._call("HEAD", key)
        try:
            return int(headers["content-length"])
        except (KeyError, TypeError, ValueError):
            raise BucketError("bad_response", "no content-length") from None

    def get_range(self, key: str, start: int, end: int) -> bytes:
        """Bytes ``start`` to ``end``, both inclusive (HTTP ``Range`` semantics)."""
        _check_key(key)
        if start < 0 or end < start:
            raise ValueError("bad range")
        body, _ = self._call("GET", key, headers={"range": f"bytes={start}-{end}"}, expect=(206,))
        return body

    def open_stream(self, key: str, chunk_size: int = 8 << 20, start: int = 0) -> Iterator[bytes]:
        """Yield the object in chunks with one GET, never all of it at once.

        ``start`` resumes from a byte offset (a ranged GET), so a caller that
        lost the connection halfway through a 20 GiB file can go on from
        where it was.
        """
        _check_key(key)
        headers = {"range": f"bytes={start}-"} if start else None
        resp = self._request("GET", key, headers=headers, expect=(206,) if start else (200,))

        def chunks() -> Iterator[bytes]:
            try:
                while True:
                    try:
                        data = resp.read(chunk_size)
                    except OSError as exc:
                        raise BucketError("unreachable", str(exc)) from None
                    if not data:
                        return
                    yield data
            finally:
                resp.close()

        return chunks()

    def put(self, key: str, body: bytes, content_type: str = "application/octet-stream") -> None:
        """Store a small object the server writes itself (a marker, a note).

        The body is held in memory and hashed into the signature; anything a
        person uploads goes through a presigned URL instead.
        """
        _check_key(key)
        self._call("PUT", key, headers={"content-type": content_type, **PRIVATE}, body=body)

    def delete(self, key: str) -> None:
        """Delete the object (S3 answers 204 whether or not it existed)."""
        _check_key(key)
        self._call("DELETE", key, expect=(200, 204))

    def list_objects(self, prefix: str) -> list[tuple[str, int]]:
        """``(key, size)`` of every object under ``prefix``."""
        out: list[tuple[str, int]] = []
        token = ""
        while True:
            query = {"list-type": "2", "prefix": prefix}
            if token:
                query["continuation-token"] = token
            root = _xml(self._call("GET", query=query)[0])
            for node in root:
                if _strip(node.tag) == "Contents":
                    out.append((_text(node, "Key"), int(_text(node, "Size"))))
            if _find(root, "IsTruncated") is None or _text(root, "IsTruncated") != "true":
                return out
            token = _text(root, "NextContinuationToken")

    # -- bucket rules (ADR point 6) ----------------------------------------

    def ensure_rules(
        self,
        origins: Iterable[str],
        expire_days: int = 1,
        abort_days: int = 1,
        prefix: str = "",
    ) -> None:
        """Set the bucket's CORS rule and its lifecycle rule.

        CORS lets only ``origins`` PUT, POST, GET, HEAD and DELETE from a
        browser and exposes ``ETag`` (Uppy needs it for each part). The
        lifecycle rule expires objects under ``prefix`` after ``expire_days``
        and aborts unfinished multipart uploads after ``abort_days``. A day is
        the smallest unit S3 lifecycle rules have, Hetzner's included.
        """
        allowed = [o.rstrip("/") for o in origins]
        if not allowed or any(not o.startswith(("https://", "http://")) for o in allowed):
            raise ValueError("origins must be full origins like https://example.com")
        if expire_days < 1 or abort_days < 1:
            raise ValueError("lifecycle days must be at least 1")
        cors = ET.Element("CORSConfiguration")
        rule = ET.SubElement(cors, "CORSRule")
        for origin in allowed:
            ET.SubElement(rule, "AllowedOrigin").text = origin
        for method in ("PUT", "POST", "GET", "HEAD", "DELETE"):
            ET.SubElement(rule, "AllowedMethod").text = method
        ET.SubElement(rule, "AllowedHeader").text = "*"
        ET.SubElement(rule, "ExposeHeader").text = "ETag"
        ET.SubElement(rule, "MaxAgeSeconds").text = "3600"
        self._put_config("cors", cors)

        life = ET.Element("LifecycleConfiguration")
        rule = ET.SubElement(life, "Rule")
        ET.SubElement(rule, "ID").text = "odoo-open-file-upload"
        ET.SubElement(ET.SubElement(rule, "Filter"), "Prefix").text = prefix
        ET.SubElement(rule, "Status").text = "Enabled"
        ET.SubElement(ET.SubElement(rule, "Expiration"), "Days").text = str(expire_days)
        abort = ET.SubElement(rule, "AbortIncompleteMultipartUpload")
        ET.SubElement(abort, "DaysAfterInitiation").text = str(abort_days)
        self._put_config("lifecycle", life)

    def _put_config(self, name: str, root: ET.Element) -> None:
        body = ET.tostring(root, encoding="utf-8")
        md5 = base64.b64encode(hashlib.md5(body).digest()).decode()  # required by S3
        self._call(
            "PUT",
            query={name: ""},
            headers={"content-md5": md5, "content-type": "application/xml"},
            body=body,
        )

    def get_config(self, name: str) -> bytes:
        """The raw XML of a bucket sub-resource (``cors``, ``lifecycle``)."""
        if name not in ("cors", "lifecycle"):
            raise ValueError("name must be cors or lifecycle")
        return self._call("GET", query={name: ""})[0]


class _Kept:
    """An HTTPError status the caller expected, read like a response."""

    def __init__(self, status: int, data: bytes, headers) -> None:
        self.status = status
        self.headers = headers
        self._data = data

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            data, self._data = self._data, b""
        else:
            data, self._data = self._data[:size], self._data[size:]
        return data

    def close(self) -> None:
        self._data = b""


def _check_key(key: str) -> None:
    if not key or key.startswith("/") or len(key.encode("utf-8")) > 1024:
        raise ValueError("bad key")
