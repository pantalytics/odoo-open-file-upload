"""The product's side of the browser tests: the real package behind Starlette.

    python tools/e2e/page.py PORT BUCKET_PORT

``/?o=<json>`` mounts the drop zone. The JSON may hold ``ttl``, ``total``,
``prefix`` (the token's), ``urlExpires``, ``maxFile`` (the signer's), and
``options`` (for ``FileUpload.mount``).
"""

from __future__ import annotations

import json
import os
import sys

import uvicorn
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from odoo_open_file_upload import Bucket, Signer, issue
from odoo_open_file_upload.starlette import routes, static

os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1"
PORT, BUCKET_PORT = int(sys.argv[1]), int(sys.argv[2])
SECRET = b"e2e-secret-e2e-secret-e2e-secret"
bucket = Bucket(f"http://127.0.0.1:{BUCKET_PORT}", "fsn1", "uploads", "AKTEST", "SKTEST")
signer = Signer(bucket, SECRET, max_file_bytes=20 << 30)

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Upload</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/uploads/assets/vendor/uppy/uppy.min.css">
<link rel="stylesheet" href="/uploads/assets/upload.css"></head>
<body><main><h1>Upload</h1><div id="drop"></div></main>
<script src="/uploads/assets/vendor/uppy/uppy.min.js"></script>
<script src="/uploads/assets/upload.js"></script>
<script>
window.events = [];
["done", "error"].forEach((n) => document.addEventListener("file-upload:" + n,
  (e) => events.push({ type: n, ...e.detail })));
window.endpoint = "%s";
window.up = FileUpload.mount("#drop", Object.assign({ endpoint }, %s));
</script></body></html>"""


async def page(request):
    o = json.loads(request.query_params.get("o", "{}"))
    signer.url_expires = o.get("urlExpires", 3600)
    signer.max_file_bytes = o.get("maxFile", 20 << 30)
    token = issue(
        SECRET,
        owner="tester",
        prefix=o.get("prefix", "jobs/tester/"),
        max_total_bytes=o.get("total", 40 << 30),
        ttl=o.get("ttl", 3600),
    )
    return HTMLResponse(PAGE % (f"/uploads/{token}/s3", json.dumps(o.get("options", {}))))


async def check(request):
    """What a product does with the done event: is this key really there?"""
    body = await request.json()
    token = issue(SECRET, owner="t", prefix="jobs/tester/", max_total_bytes=1 << 50, ttl=60)
    try:
        return JSONResponse({"size": signer.check(token, body["key"])})
    except Exception as exc:
        return JSONResponse({"error": str(exc)})


app = Starlette(
    routes=[
        Route("/", page),
        Route("/check", check, methods=["POST"]),
        *routes(signer),
        static(),
    ]
)
uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="error")
