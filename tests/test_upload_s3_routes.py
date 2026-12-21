# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""/uploads/{token}: the Uppy page, its assets, its signing calls, the caller's check."""

import pytest
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.testclient import TestClient

from odoo_open_file_upload.errors import UploadRefused
from odoo_open_file_upload.fake_s3 import SETTINGS, FakeS3
from odoo_open_file_upload.object_storage import S3Client
from odoo_open_file_upload.page_signing import Batch, BatchSigner
from odoo_open_file_upload.upload_s3_routes import PageText, s3_upload_route
from odoo_open_file_upload.upload_tokens import (
    SignedBytes,
    batch_prefix,
    owner_id,
    seal,
    token_secret,
    unseal,
)

MB = 1024 * 1024
SECRET = token_secret(SETTINGS.secret_key, label=b"tests upload tokens v1")


def authorize(token):
    payload = unseal(SECRET, token, "b", 1000.0)
    return Batch(batch_prefix(payload), payload["o"], payload["e"])


def _signer(fake):
    ledger = SignedBytes(per_batch=500 * MB, per_owner=1000 * MB, total=10000 * MB)
    return BatchSigner(
        SETTINGS,
        ledger,
        client=S3Client(SETTINGS, transport=fake.transport),
        max_file_bytes=25 * MB,
        max_files=1000,
    )


def _token(owner="alice"):
    return seal(SECRET, {"k": "b", "o": owner_id(owner), "b": "batch1", "e": 2_000_000_000})


@pytest.fixture
def setup():
    fake = FakeS3()
    route = s3_upload_route(_signer(fake), authorize)
    client = TestClient(Starlette(routes=[route]))
    return fake, client, f"/uploads/{_token()}"


def test_the_page_is_uppy_from_this_package_and_may_reach_only_the_bucket(setup):
    _, client, base = setup
    page = client.get(base)
    assert page.status_code == 200
    assert "<h1>Send files</h1>" in page.text and "\u2014" not in page.text
    assert "Odoo" not in page.text and "assistant" not in page.text
    assert f'src="{base}/assets/uppy.min.js"' in page.text
    assert 'data-state="open"' in page.text and "{{" not in page.text
    assert 'data-max-file="26214400"' in page.text and 'data-large=".zip"' in page.text
    csp = page.headers["content-security-policy"]
    assert f"connect-src 'self' {SETTINGS.origin};" in csp
    assert page.headers["cache-control"] == "private, no-store"
    assert "cdn" not in page.text.lower()
    js = client.get(f"{base}/assets/uppy.min.js")
    assert js.status_code == 200 and js.headers["content-type"].startswith("text/javascript")
    assert b"Uppy" in js.content
    assert client.get(f"{base}/assets/uppy.min.css").status_code == 200
    assert client.get(f"{base}/assets/LICENSE").status_code == 404
    assert client.get(f"{base}/assets/../errors.py").status_code == 404


def test_the_words_are_the_products_and_are_escaped():
    text = PageText(
        title="Send files to <Odoo>", intro="Drop them & go.", done_hint="Back to chat."
    )
    route = s3_upload_route(_signer(FakeS3()), authorize, text=text)
    page = TestClient(Starlette(routes=[route])).get(f"/uploads/{_token()}")
    assert "<h1>Send files to &lt;Odoo&gt;</h1>" in page.text
    assert "Drop them &amp; go." in page.text and 'data-done-hint="Back to chat."' in page.text


def test_a_bad_token_shows_the_gone_page_and_signs_nothing(setup):
    _, client, _ = setup
    page = client.get("/uploads/" + "A" * 60)
    assert 'data-state="gone"' in page.text
    r = client.post("/uploads/" + "A" * 60 + "/s3/put", json={"key": "k", "size": 1})
    assert r.status_code == 404 and "expired" in r.json()["error"]


def test_signing_a_put_and_sending_it_lands_in_the_batch(setup):
    fake, client, base = setup
    r = client.post(f"{base}/s3/put", json={"key": "run/a.pdf", "name": "a.pdf", "size": 3})
    assert r.status_code == 200, r.text
    signed = r.json()
    assert signed["key"].endswith("/a.pdf") and signed["url"].startswith(SETTINGS.origin)
    assert signed["key"].startswith(f"uploads/{owner_id('alice')}/batch1/")
    assert r.headers["cache-control"] == "no-store"
    assert fake.send("PUT", signed["url"], b"abc").status_code == 200
    assert list(fake.objects.values()) == [b"abc"]


def test_the_multipart_calls_are_signed_and_refusals_are_json(setup):
    _, client, base = setup
    created = client.post(
        f"{base}/s3/create", json={"key": "r/a.zip", "name": "a.zip", "size": 9 * MB}
    ).json()
    key = created["key"]
    for action, extra in [
        ("part", {"partNumber": 2}),
        ("complete", {}),
        ("parts", {}),
        ("abort", {}),
    ]:
        r = client.post(f"{base}/s3/{action}", json={"key": key, "uploadId": "u1", **extra})
        assert r.status_code == 200, (action, r.text)
        assert "uploadId=u1" in r.json()["url"]
    r = client.post(f"{base}/s3/part", json={"key": key, "uploadId": "u1", "partNumber": 3})
    assert r.status_code == 400 and "part number" in r.json()["error"]
    big = client.post(f"{base}/s3/put", json={"key": "r/x.pdf", "name": "x.pdf", "size": 30 * MB})
    assert big.status_code == 413
    assert client.post(f"{base}/s3/nope", json={}).status_code == 404
    assert client.post(f"{base}/s3/put", content=b"not json").status_code == 400
    assert client.post(f"{base}/s3/put", content=b"[1]").status_code == 400
    assert client.post(f"{base}/s3/put", content=b"x" * 5000).status_code == 413


def test_no_bytes_through_this_process(setup):
    _, client, base = setup
    assert client.put(base, content=b"abc").status_code == 405
    assert client.get(f"{base}/elsewhere").status_code == 404


def test_the_check_may_be_async_and_may_refuse_its_own_way():
    seen = []

    async def owner_only(token):
        seen.append(token)
        if token != _token():
            raise UploadRefused("Not yours", status=403)
        return authorize(token)

    client = TestClient(Starlette(routes=[s3_upload_route(_signer(FakeS3()), owner_only)]))
    ok = client.post(f"/uploads/{_token()}/s3/put", json={"key": "a", "name": "a", "size": 1})
    assert ok.status_code == 200
    other = client.post(f"/uploads/{_token('bob')}/s3/put", json={"key": "a", "size": 1})
    assert other.status_code == 403 and other.json() == {"error": "Not yours"}
    assert len(seen) == 2


def test_an_unanswering_bucket_is_a_503():
    import httpx

    down = httpx.MockTransport(lambda request: httpx.Response(500, content=b""))
    ledger = SignedBytes(per_batch=MB, per_owner=MB, total=MB)
    client = S3Client(SETTINGS, transport=down)
    signer = BatchSigner(SETTINGS, ledger, client=client, max_file_bytes=MB, max_files=1)
    app = TestClient(Starlette(routes=[s3_upload_route(signer, authorize)]))
    r = app.post(f"/uploads/{_token()}/s3/put", json={"key": "a", "name": "a", "size": 1})
    assert r.status_code == 503 and "not answering" in r.json()["error"]


def test_a_mounted_route_links_its_assets_under_the_mount():
    route = s3_upload_route(_signer(FakeS3()), authorize, path="/in/{token}{rest:path}")
    client = TestClient(Starlette(routes=[Mount("/files", routes=[route])]))
    page = client.get(f"/files/in/{_token()}")
    assert f'src="/files/in/{_token()}/assets/uppy.min.js"' in page.text
    with pytest.raises(ValueError):
        s3_upload_route(_signer(FakeS3()), authorize, path="/uploads/{token}")
