from __future__ import annotations

import pytest

from odoo_open_file_upload import tokens
from odoo_open_file_upload.tokens import Grant, TokenRefused, issue, verify

SECRET = b"k" * 32
NOW = 1_800_000_000


def _token(**kw):
    args = {"owner": "member-1", "prefix": "batches/abc/", "max_total_bytes": 500 << 20}
    args.update(kw)
    if "expires_at" not in args:
        args.setdefault("ttl", 3600)
    return issue(SECRET, now=NOW, **args)


def test_round_trip():
    grant = verify(SECRET, _token(), now=NOW + 10)
    assert grant == Grant("member-1", "batches/abc/", NOW + 3600, 500 << 20)


def test_expires_at():
    grant = verify(SECRET, _token(expires_at=NOW + 5), now=NOW)
    assert grant.expires_at == NOW + 5


def test_expired():
    token = _token(ttl=60)
    with pytest.raises(TokenRefused) as exc:
        verify(SECRET, token, now=NOW + 60)
    assert exc.value.reason == "expired"


def test_wrong_secret():
    with pytest.raises(TokenRefused) as exc:
        verify(b"x" * 32, _token(), now=NOW)
    assert exc.value.reason == "bad_signature"


def test_tampered_payload():
    version, body, sig = _token().split(".")
    other = _token(max_total_bytes=10 << 30).split(".")[1]
    assert other != body
    with pytest.raises(TokenRefused) as exc:
        verify(SECRET, f"{version}.{other}.{sig}", now=NOW)
    assert exc.value.reason == "bad_signature"


@pytest.mark.parametrize(
    "token",
    ["", "v1", "v1.a", "v2.a.b", "v1.a.b.c", "v1.!!.abc", "v1.abc.@@", "x" * 5000, None, 42],
)
def test_malformed(token):
    with pytest.raises(TokenRefused) as exc:
        verify(SECRET, token, now=NOW)
    assert exc.value.reason in ("malformed", "bad_signature")


def test_signed_garbage_is_malformed():
    body = tokens._b64(b"not json")
    signed = f"v1.{body}"
    token = f"{signed}.{tokens._sign(SECRET, signed)}"
    with pytest.raises(TokenRefused) as exc:
        verify(SECRET, token, now=NOW)
    assert exc.value.reason == "malformed"


@pytest.mark.parametrize("prefix", ["", "a", "/a/", "a//", "a/../", "./a/", "a/./"])
def test_bad_prefix(prefix):
    with pytest.raises(ValueError):
        _token(prefix=prefix)


def test_short_secret_refused():
    with pytest.raises(ValueError):
        issue(b"short", owner="o", prefix="p/", max_total_bytes=1, ttl=1)
    with pytest.raises(ValueError):
        verify(b"short", "v1.a.b")


def test_ttl_or_expires_at_not_both():
    with pytest.raises(ValueError):
        issue(SECRET, owner="o", prefix="p/", max_total_bytes=1)
    with pytest.raises(ValueError):
        issue(SECRET, owner="o", prefix="p/", max_total_bytes=1, ttl=1, expires_at=NOW)


def test_owns():
    grant = Grant("o", "batches/abc/", NOW, 1)
    assert grant.owns("batches/abc/1f/x.pdf")
    assert not grant.owns("batches/abcd/x.pdf")
    assert not grant.owns("batches/abc/../x.pdf")
    assert not grant.owns("batches/abc//x.pdf")
    assert not grant.owns("other/x.pdf")


def test_extra_is_signed_and_returned():
    token = _token(extra={"k": "b", "f": [["1", 10, ""]]})
    grant = verify(SECRET, token, now=NOW)
    assert grant.extra == {"k": "b", "f": [["1", 10, ""]]}
    assert verify(SECRET, _token(), now=NOW).extra == {}
    body = token.split(".")[1]
    forged = token.replace(body, tokens._b64(b'{"e":1900000000,"m":1,"o":"x","p":"y/","x":{}}'))
    with pytest.raises(TokenRefused) as exc:
        verify(SECRET, forged, now=NOW)
    assert exc.value.reason == "bad_signature"


def test_extra_must_stay_small():
    with pytest.raises(ValueError, match="extra"):
        _token(extra={"big": "x" * 5000})
