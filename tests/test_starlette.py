from __future__ import annotations

import pytest

pytest.importorskip("starlette")

from starlette.applications import Starlette
from starlette.testclient import TestClient

from odoo_open_file_upload import Signer, issue
from odoo_open_file_upload.starlette import routes, static

from .fakes import FakeBucket

SECRET = b"k" * 32
NOW = 1_800_000_000


@pytest.fixture
def client():
    signer = Signer(FakeBucket(), SECRET, max_file_bytes=1000, clock=lambda: NOW)
    app = Starlette(routes=[*routes(signer), static()])
    return TestClient(app)


def tok():
    return issue(SECRET, owner="m", prefix="p/", max_total_bytes=5000, ttl=60, now=NOW)


def test_routes(client):
    t = tok()
    r = client.post(f"/uploads/{t}/s3/put", json={"name": "a.pdf", "size": 10})
    assert r.status_code == 200 and r.json()["key"].startswith("p/")
    assert r.headers["cache-control"] == "no-store"
    r = client.post(f"/uploads/{t}/s3/create", json={"name": "a.zip", "size": 10})
    created = r.json()
    key = created["key"]
    sealed = {"size": created["size"], "sizeSig": created["sizeSig"]}
    r = client.post(
        f"/uploads/{t}/s3/part", json={"key": key, "uploadId": "U", "partNumber": 1, **sealed}
    )
    assert r.status_code == 200 and "partNumber=1" in r.json()["url"]
    for op in ("list", "abort"):
        assert client.post(f"/uploads/{t}/s3/{op}", json={"key": key, "uploadId": "U"}).is_success


def test_errors(client):
    t = tok()
    assert client.post(f"/uploads/{t}/s3/put", content=b"{bad").status_code == 400
    assert client.post(f"/uploads/{t}/s3/put", content=b"x" * 20000).status_code == 413
    assert client.post("/uploads/v1.a.b/s3/put", json={}).json() == {"error": "malformed"}
    r = client.post(f"/uploads/{t}/s3/put", json={"name": "a", "size": 1001})
    assert (r.status_code, r.json()["error"]) == (413, "too_large")
    assert client.get(f"/uploads/{t}/s3/put").status_code == 405
    assert client.post(f"/uploads/{t}/s3/other", json={}).status_code == 404


def test_static_assets(client):
    assert "FileUpload" in client.get("/uploads/assets/upload.js").text
    assert client.get("/uploads/assets/vendor/uppy/uppy.min.js").status_code == 200
    assert "--file-upload-accent" in client.get("/uploads/assets/upload.css").text


def test_base_needs_token():
    with pytest.raises(ValueError):
        routes(Signer(FakeBucket(), SECRET, max_file_bytes=1), base="/uploads/s3")
