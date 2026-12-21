"""SigV4 against the examples in AWS's S3 docs ("Authenticating Requests: Using
the Authorization Header" and "Using Query Parameters")."""

from __future__ import annotations

import datetime as dt
import hashlib

import pytest

from odoo_open_file_upload.sigv4 import Credentials, presign, sign_headers, uri_encode

CREDS = Credentials("AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "us-east-1")
WHEN = dt.datetime(2013, 5, 24, tzinfo=dt.timezone.utc)
HOST = "https://examplebucket.s3.amazonaws.com"


def _signature(headers: dict[str, str]) -> str:
    return headers["authorization"].rsplit("Signature=", 1)[1]


def test_presigned_get_example():
    url = presign(CREDS, "GET", f"{HOST}/test.txt", expires=86400, now=WHEN)
    assert url == (
        "https://examplebucket.s3.amazonaws.com/test.txt"
        "?X-Amz-Algorithm=AWS4-HMAC-SHA256"
        "&X-Amz-Credential=AKIAIOSFODNN7EXAMPLE%2F20130524%2Fus-east-1%2Fs3%2Faws4_request"
        "&X-Amz-Date=20130524T000000Z&X-Amz-Expires=86400&X-Amz-SignedHeaders=host"
        "&X-Amz-Signature=aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404"
    )


def test_header_get_object_with_range():
    h = sign_headers(
        CREDS,
        "GET",
        f"{HOST}/test.txt",
        headers={"Range": "bytes=0-9", "x-amz-date": "20130524T000000Z"},
    )
    assert "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date" in h["authorization"]
    assert _signature(h) == "f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"


def test_header_put_object():
    body = b"Welcome to Amazon S3."
    h = sign_headers(
        CREDS,
        "PUT",
        f"{HOST}/test%24file.text",
        headers={
            "Date": "Fri, 24 May 2013 00:00:00 GMT",
            "x-amz-storage-class": "REDUCED_REDUNDANCY",
            "x-amz-date": "20130524T000000Z",
        },
        payload_sha256=hashlib.sha256(body).hexdigest(),
    )
    assert _signature(h) == "98ad721746da40c64f1a55b78f14c238d841ea1380cd77a1b5971af0ece108bd"


def test_header_get_bucket_lifecycle():
    h = sign_headers(
        CREDS,
        "GET",
        f"{HOST}/",
        query={"lifecycle": ""},
        headers={"x-amz-date": "20130524T000000Z"},
    )
    assert _signature(h) == "fea454ca298b7da1c68078a5d1bdbfbbe0d65c699e0f91ac7a200a0136783543"


def test_header_list_objects():
    h = sign_headers(
        CREDS,
        "GET",
        f"{HOST}/",
        query={"max-keys": "2", "prefix": "J"},
        headers={"x-amz-date": "20130524T000000Z"},
    )
    assert _signature(h) == "34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7"


def test_presign_signs_extra_headers_and_query():
    url = presign(
        CREDS,
        "PUT",
        f"{HOST}/a/b.zip",
        expires=900,
        query={"uploadId": "u/1", "partNumber": "3"},
        headers={"content-length": "5"},
        now=WHEN,
    )
    assert "partNumber=3&uploadId=u%2F1" in url
    assert "X-Amz-SignedHeaders=content-length%3Bhost" in url
    assert "X-Amz-Expires=900" in url


def test_presign_changes_with_any_input():
    base = presign(CREDS, "PUT", f"{HOST}/k", expires=60, now=WHEN)
    assert presign(CREDS, "GET", f"{HOST}/k", expires=60, now=WHEN) != base
    assert presign(CREDS, "PUT", f"{HOST}/k2", expires=60, now=WHEN) != base
    assert presign(CREDS, "PUT", f"{HOST}/k", expires=61, now=WHEN) != base
    later = WHEN + dt.timedelta(seconds=1)
    assert presign(CREDS, "PUT", f"{HOST}/k", expires=60, now=later) != base


@pytest.mark.parametrize("expires", [0, -1, 7 * 24 * 3600 + 1])
def test_presign_refuses_bad_expiry(expires):
    with pytest.raises(ValueError, match="bad_expires"):
        presign(CREDS, "GET", f"{HOST}/k", expires=expires, now=WHEN)


def test_presign_refuses_url_with_query():
    with pytest.raises(ValueError, match="url_has_query"):
        presign(CREDS, "GET", f"{HOST}/k?x=1", expires=60, now=WHEN)


def test_uri_encode():
    assert uri_encode("a b/c~d.e_f-g", keep_slash=True) == "a%20b/c~d.e_f-g"
    assert uri_encode("a/b+c=") == "a%2Fb%2Bc%3D"
    assert uri_encode("café") == "caf%C3%A9"


def test_credentials_repr_hides_secret():
    assert "wJalr" not in repr(CREDS)


def test_naive_datetime_refused():
    with pytest.raises(ValueError, match="naive_datetime"):
        presign(CREDS, "GET", f"{HOST}/k", expires=60, now=dt.datetime(2013, 5, 24))


def test_presign_signs_every_given_header():
    """``x-amz-acl`` given is listed in X-Amz-SignedHeaders, and its value is signed."""
    url = f"{HOST}/test.txt"
    private = presign(CREDS, "PUT", url, expires=60, headers={"x-amz-acl": "private"}, now=WHEN)
    public = presign(CREDS, "PUT", url, expires=60, headers={"x-amz-acl": "public-read"}, now=WHEN)
    assert "X-Amz-SignedHeaders=host%3Bx-amz-acl" in private
    assert private.rsplit("X-Amz-Signature=", 1)[1] != public.rsplit("X-Amz-Signature=", 1)[1]
