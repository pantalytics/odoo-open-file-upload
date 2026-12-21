"""AWS Signature Version 4 for S3, with the standard library only.

Two ways to sign a request:

- ``presign``: query-string auth. The signature travels in the URL
  (``X-Amz-Signature``) and the URL works until ``X-Amz-Expires`` runs out.
  This is what a browser gets: a URL for one PUT, one part, one GET.
- ``sign_headers``: header auth. The signature travels in the
  ``Authorization`` header. This is what the server uses for its own small
  requests to the bucket (create a multipart upload, list parts, ...).

Reference: "Authenticating Requests (AWS Signature Version 4)" in the Amazon
S3 API reference. The tests check both against the examples published there.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

ALGORITHM = "AWS4-HMAC-SHA256"
SERVICE = "s3"
UNSIGNED_PAYLOAD = "UNSIGNED-PAYLOAD"
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
MAX_EXPIRES = 7 * 24 * 3600  # SigV4 presigned URLs live at most seven days

__all__ = [
    "EMPTY_SHA256",
    "MAX_EXPIRES",
    "UNSIGNED_PAYLOAD",
    "Credentials",
    "amz_date",
    "presign",
    "sign_headers",
    "uri_encode",
]


@dataclass(frozen=True)
class Credentials:
    """An access key pair and the region it signs for."""

    access_key: str
    secret_key: str
    region: str

    def __repr__(self) -> str:  # never print the secret
        return f"Credentials(access_key={self.access_key!r}, region={self.region!r})"


def amz_date(now: dt.datetime | None = None) -> str:
    """``YYYYMMDDTHHMMSSZ`` in UTC, the form SigV4 signs."""
    now = now or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        raise ValueError("naive_datetime")
    return now.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def uri_encode(value: str, *, keep_slash: bool = False) -> str:
    """Percent-encode everything but ``A-Za-z0-9-._~`` (and ``/`` in a path)."""
    return quote(value, safe="/~" if keep_slash else "~")


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _signing_key(secret_key: str, day: str, region: str) -> bytes:
    k_date = _hmac(("AWS4" + secret_key).encode("utf-8"), day)
    k_region = _hmac(k_date, region)
    k_service = _hmac(k_region, SERVICE)
    return _hmac(k_service, "aws4_request")


def _canonical_query(params: Mapping[str, str]) -> str:
    pairs = sorted((uri_encode(k), uri_encode(v)) for k, v in params.items())
    return "&".join(f"{k}={v}" for k, v in pairs)


def _canonical_headers(headers: Mapping[str, str]) -> tuple[str, str]:
    folded: dict[str, str] = {}
    for name, value in headers.items():
        folded[name.strip().lower()] = " ".join(str(value).split())
    names = sorted(folded)
    canonical = "".join(f"{n}:{folded[n]}\n" for n in names)
    return canonical, ";".join(names)


def _string_to_sign(timestamp: str, scope: str, canonical_request: str) -> str:
    digest = hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()
    return f"{ALGORITHM}\n{timestamp}\n{scope}\n{digest}"


def _split(url: str) -> tuple[str, str, str]:
    """Scheme+host, the raw (already encoded) path, and the host header."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("bad_url")
    if parts.query or parts.fragment:
        raise ValueError("url_has_query")
    host = parts.netloc.rsplit("@", 1)[-1]
    return f"{parts.scheme}://{host}", parts.path or "/", host


def presign(
    creds: Credentials,
    method: str,
    url: str,
    *,
    expires: int,
    query: Mapping[str, str] | None = None,
    headers: Mapping[str, str] | None = None,
    now: dt.datetime | None = None,
) -> str:
    """Return ``url`` signed with query-string auth.

    ``url`` has an encoded path and no query string; extra query parameters
    (``uploadId``, ``partNumber``) go in ``query``. ``headers`` are the headers
    the caller must send exactly as given (``host`` is always signed); a
    ``content-length`` here makes the bucket refuse any other body size.
    """
    if not 1 <= expires <= MAX_EXPIRES:
        raise ValueError("bad_expires")
    base, path, host = _split(url)
    timestamp = amz_date(now)
    day = timestamp[:8]
    scope = f"{day}/{creds.region}/{SERVICE}/aws4_request"
    signed = {"host": host, **(headers or {})}
    canonical_headers, signed_names = _canonical_headers(signed)
    params = dict(query or {})
    params.update(
        {
            "X-Amz-Algorithm": ALGORITHM,
            "X-Amz-Credential": f"{creds.access_key}/{scope}",
            "X-Amz-Date": timestamp,
            "X-Amz-Expires": str(expires),
            "X-Amz-SignedHeaders": signed_names,
        }
    )
    query_string = _canonical_query(params)
    canonical_request = "\n".join(
        [method.upper(), path, query_string, canonical_headers, signed_names, UNSIGNED_PAYLOAD]
    )
    to_sign = _string_to_sign(timestamp, scope, canonical_request)
    signature = hmac.new(
        _signing_key(creds.secret_key, day, creds.region),
        to_sign.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{base}{path}?{query_string}&X-Amz-Signature={signature}"


def sign_headers(
    creds: Credentials,
    method: str,
    url: str,
    *,
    query: Mapping[str, str] | None = None,
    headers: Mapping[str, str] | None = None,
    payload_sha256: str = EMPTY_SHA256,
    now: dt.datetime | None = None,
) -> dict[str, str]:
    """Return the headers to send, ``Authorization`` included.

    Every header in ``headers`` is signed. ``x-amz-date`` and
    ``x-amz-content-sha256`` are added unless given (the published examples
    give them).
    """
    _, path, host = _split(url)
    given = {k.lower(): v for k, v in (headers or {}).items()}
    timestamp = given.get("x-amz-date") or amz_date(now)
    day = timestamp[:8]
    out = {"host": host, **given}
    out.setdefault("x-amz-date", timestamp)
    out.setdefault("x-amz-content-sha256", payload_sha256)
    scope = f"{day}/{creds.region}/{SERVICE}/aws4_request"
    canonical_headers, signed_names = _canonical_headers(out)
    canonical_request = "\n".join(
        [
            method.upper(),
            path,
            _canonical_query(query or {}),
            canonical_headers,
            signed_names,
            out["x-amz-content-sha256"],
        ]
    )
    to_sign = _string_to_sign(timestamp, scope, canonical_request)
    signature = hmac.new(
        _signing_key(creds.secret_key, day, creds.region),
        to_sign.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    out["authorization"] = (
        f"{ALGORITHM} Credential={creds.access_key}/{scope}, "
        f"SignedHeaders={signed_names}, Signature={signature}"
    )
    del out["host"]  # urllib sets Host itself, from the URL
    return out
