"""Upload tokens: who may upload, where, until when, and how much.

A token is ``v1.<payload>.<signature>``: the payload is compact JSON in
URL-safe base64 (no padding), the signature HMAC-SHA256 over ``v1.<payload>``
with the server's secret. It names the owner, the key prefix the uploads go
under, the expiry (Unix seconds) and the most bytes the whole batch may hold.

The state lives in the token, not in the process (ADR 0005, point 5), so a
restart or a blue-green swap loses nothing: any instance with the same secret
verifies it.

``verify`` raises ``TokenRefused`` with one of: ``malformed``,
``bad_signature``, ``expired``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

__all__ = ["Grant", "TokenRefused", "issue", "verify"]

VERSION = "v1"
MIN_SECRET_BYTES = 32
MAX_TOKEN_CHARS = 4096


class TokenRefused(Exception):
    """The token cannot be used; ``reason`` says why in one fixed word."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Grant:
    """What a verified token allows."""

    owner: str
    prefix: str
    expires_at: int
    max_total_bytes: int
    extra: Mapping[str, Any] = field(default_factory=dict, compare=True)
    """What the product put in the token for itself (``issue(extra=...)``)."""

    def owns(self, key: str) -> bool:
        """True if ``key`` lies under this grant's prefix."""
        return key.startswith(self.prefix) and _clean_key(key)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    if not text or any(c not in _ALPHABET for c in text):
        raise TokenRefused("malformed")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError):
        raise TokenRefused("malformed") from None


_ALPHABET = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


def _clean_key(key: str) -> bool:
    parts = key.split("/")
    return all(p not in ("", ".", "..") for p in parts[:-1]) and parts[-1] not in (".", "..")


def _check_secret(secret: bytes) -> None:
    if not isinstance(secret, bytes) or len(secret) < MIN_SECRET_BYTES:
        raise ValueError(f"secret must be at least {MIN_SECRET_BYTES} bytes")


def _sign(secret: bytes, signed_part: str) -> str:
    return _b64(hmac.new(secret, signed_part.encode("ascii"), hashlib.sha256).digest())


def issue(
    secret: bytes,
    *,
    owner: str,
    prefix: str,
    max_total_bytes: int,
    ttl: int | None = None,
    expires_at: int | None = None,
    now: float | None = None,
    extra: Mapping[str, Any] | None = None,
) -> str:
    """Make a token. Give ``ttl`` (seconds from now) or ``expires_at``.

    ``prefix`` must end in ``/`` and hold no empty, ``.`` or ``..`` segment,
    e.g. ``"batches/7f3a/"``. Every key signed for this token starts with it.

    ``extra`` is the product's own, JSON-serialisable and signed with the
    rest: what kind of token it is, which call it belongs to. It is readable
    by whoever holds the token (signed, not encrypted), so no secrets in it.
    The signer ignores it.
    """
    _check_secret(secret)
    if not owner:
        raise ValueError("owner is required")
    if not prefix.endswith("/") or prefix.startswith("/") or not _clean_key(prefix + "x"):
        raise ValueError("prefix must look like 'a/b/' (no leading slash, no dot segments)")
    if max_total_bytes <= 0:
        raise ValueError("max_total_bytes must be positive")
    if (ttl is None) == (expires_at is None):
        raise ValueError("give ttl or expires_at, not both")
    if expires_at is None:
        expires_at = int(now if now is not None else time.time()) + int(ttl)
    payload: dict[str, Any] = {
        "o": owner,
        "p": prefix,
        "e": int(expires_at),
        "m": int(max_total_bytes),
    }
    if extra:
        if not isinstance(extra, Mapping):
            raise ValueError("extra must be a mapping")
        payload["x"] = dict(extra)
    body = _b64(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signed_part = f"{VERSION}.{body}"
    token = f"{signed_part}.{_sign(secret, signed_part)}"
    if len(token) > MAX_TOKEN_CHARS:
        raise ValueError(f"token over {MAX_TOKEN_CHARS} characters; keep extra small")
    return token


def verify(secret: bytes, token: str, *, now: float | None = None) -> Grant:
    """Check a token and return its ``Grant``, or raise ``TokenRefused``."""
    _check_secret(secret)
    if not isinstance(token, str) or len(token) > MAX_TOKEN_CHARS or not token.isascii():
        raise TokenRefused("malformed")
    pieces = token.split(".")
    if len(pieces) != 3 or pieces[0] != VERSION:
        raise TokenRefused("malformed")
    _, body, signature = pieces
    _unb64(signature)
    expected = _sign(secret, f"{VERSION}.{body}")
    if not hmac.compare_digest(expected, signature):
        raise TokenRefused("bad_signature")
    try:
        data = json.loads(_unb64(body))
        grant = Grant(
            owner=str(data["o"]),
            prefix=str(data["p"]),
            expires_at=int(data["e"]),
            max_total_bytes=int(data["m"]),
            extra=data.get("x") or {},
        )
        if not isinstance(grant.extra, dict):
            raise TypeError("extra")
    except (ValueError, KeyError, TypeError):
        raise TokenRefused("malformed") from None
    if (now if now is not None else time.time()) >= grant.expires_at:
        raise TokenRefused("expired")
    return grant
