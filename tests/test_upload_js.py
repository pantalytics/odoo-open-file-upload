"""upload.js sends each kind of Uppy request to the right signer operation."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from odoo_open_file_upload import web

HARNESS = Path(__file__).with_name("upload_js_harness.js")
PRIVATE = {"x-amz-acl": "private"}


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_dispatch():
    out = subprocess.run(
        ["node", str(HARNESS), str(web.path() / "upload.js")],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    result = json.loads(out.stdout)
    ops = [c["url"].rsplit("/", 1)[1] for c in result["calls"]]
    assert ops == ["put", "create", "part", "list", "complete", "abort"]
    assert all(c["url"].startswith("/uploads/T/s3/") for c in result["calls"])
    assert result["calls"][0]["body"] == {"name": "a.pdf", "type": "application/pdf", "size": 5}
    assert result["calls"][2]["body"] == {
        "key": "p/k",
        "uploadId": "U",
        "partNumber": 2,
        "size": 9,
        "sizeSig": "S",
    }
    assert result["refused"] is True
    assert result["events"] == [
        {
            "type": "file-upload:done",
            "detail": {"key": "p/k", "name": "a.pdf", "size": 5, "relativePath": None},
        }
    ]
    # The reason stays the fixed word; what a person reads is a sentence, the product's if given.
    assert result["said"] == [
        ["too_large", "The file is too large."],
        ["too_large", "That file is too big."],
    ]
    assert (result["multipartSmall"], result["multipartBig"]) == (False, True)
    # The signer's headers come back to Uppy untouched, for put and create.
    assert result["headers"] == {"put": PRIVATE, "create": PRIVATE, "part": {}}


def test_uppy_sends_the_signed_headers():
    """Pin the vendored @uppy/aws-s3: its request carries signRequest's headers.

    ``send`` takes ``headers`` from what ``signRequest`` returned and ``xhr``
    spreads them over the request's own. Read from the bundle, so an Uppy
    update that changes this fails here (see web/VENDOR.md).
    """
    bundle = (web.path() / "vendor" / "uppy" / "uppy.min.js").read_text(encoding="utf-8")
    assert "async send(e,{url:t,key:i,headers:o,fields:n}" in bundle
    assert "contentType:p,headers:o})" in bundle
    assert 'headers:{...a?{"Content-Type":a}:{},...u}' in bundle
