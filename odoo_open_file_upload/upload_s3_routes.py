# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""``/uploads/{token}``: the upload page and its signing calls, as one route.

- ``GET /uploads/{token}``: the upload page (Uppy, vendored in
  ``static/uppy``), for many files or a zip.
- ``GET /uploads/{token}/assets/<file>``: Uppy's script and stylesheet,
  from this package, no CDN.
- ``POST /uploads/{token}/s3/<action>``: the page's signing calls
  (``page_signing.ACTIONS``). Each answers ``{"url": ...}`` (plus ``key`` for
  a new file), and the browser makes the call on the bucket itself.

The bytes never reach this process; ``PUT /uploads/{token}`` is refused.

Whose token it is stays the caller's business: ``authorize(token)`` returns
the ``Batch`` the token opens, or raises ``UploadRefused`` (sync or async).
It runs on every call, the page included. The token is in the path, so keep
it out of the access log (a logging filter on ``uvicorn.access``); that is
the caller's logger, not this package's.
"""

from __future__ import annotations

import asyncio
import html
import inspect
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable, Dict, Optional, Union

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from .errors import UploadRefused
from .object_storage import ObjectStorageError
from .page_signing import ACTIONS, Batch, BatchSigner

ROUTE_PATH = "/uploads/{token}{rest:path}"
MAX_SIGN_BODY = 4096

PAGE = Path(__file__).with_name("upload_batch_page.html")
ASSETS = Path(__file__).with_name("static") / "uppy"
ASSET_TYPES = {"uppy.min.js": "text/javascript", "uppy.min.css": "text/css"}

Authorize = Callable[[str], Union[Batch, Awaitable[Batch]]]


@dataclass(frozen=True)
class PageText:
    """The page's words, the one part a product changes. Plain text, escaped here."""

    title: str = "Send files"
    intro: str = (
        "Drop your files here, many at once or one zip. They go straight to storage, "
        "not through this server."
    )
    gone: str = "This upload link has expired or does not exist."
    gone_hint: str = "Ask for a new link."
    done_hint: str = "You can close this page."
    failed_hint: str = "Retry them above."


def page_headers(bucket_origin: str) -> Dict[str, str]:
    """No caching, no framing, and the page may talk to us and the bucket only."""
    return {
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
            f"connect-src 'self' {bucket_origin}; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'none'"
        ),
    }


def _error(message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": message}, status, headers={"Cache-Control": "no-store"})


def render_page(signer: BatchSigner, text: PageText, *, base: str, state: str) -> str:
    """The page with its placeholders filled; every value is HTML-escaped."""
    values = {
        "{{STATE}}": state,
        "{{BASE}}": base,
        "{{TITLE}}": text.title,
        "{{INTRO}}": text.intro,
        "{{GONE}}": text.gone,
        "{{GONE_HINT}}": text.gone_hint,
        "{{DONE_HINT}}": text.done_hint,
        "{{FAILED_HINT}}": text.failed_hint,
        "{{MAX_BATCH}}": str(signer.max_batch_bytes),
        "{{MAX_FILE}}": str(signer.max_file_bytes),
        "{{MAX_FILES}}": str(signer.max_files),
        "{{PART}}": str(signer.part_bytes),
        "{{LARGE}}": " ".join(signer.large_suffixes),
    }
    body = PAGE.read_text(encoding="utf-8")
    for name, value in values.items():
        body = body.replace(name, html.escape(value, quote=True))
    return body


def s3_upload_route(
    signer: BatchSigner,
    authorize: Authorize,
    *,
    text: Optional[PageText] = None,
    path: str = ROUTE_PATH,
    name: str = "upload",
) -> Route:
    """The one route the bucket-backed upload page needs, signing included.

    ``path`` must end in ``{token}{rest:path}``.
    """
    if not path.endswith("{token}{rest:path}"):
        raise ValueError("path must end in {token}{rest:path}")
    stem = path[: -len("{token}{rest:path}")]
    words = text or PageText()
    assets = {n: (ASSETS / n).read_bytes() for n in ASSET_TYPES}

    async def check(token: str) -> Batch:
        batch = authorize(token)
        if inspect.isawaitable(batch):
            batch = await batch
        return batch  # type: ignore[return-value]

    async def handle(request: Request) -> Response:
        token = request.path_params["token"]
        rest = request.path_params.get("rest") or ""
        if rest.startswith("/assets/") and request.method == "GET":
            asset = rest[len("/assets/") :]
            if asset not in ASSET_TYPES:
                return Response("Not found.", 404)
            return Response(
                assets[asset],
                media_type=ASSET_TYPES[asset],
                headers={
                    "Cache-Control": "public, max-age=86400",
                    "X-Content-Type-Options": "nosniff",
                },
            )
        if rest in ("", "/") and request.method == "GET":
            try:
                await check(token)
                state = "open"
            except UploadRefused:
                state = "gone"
            base = request.scope.get("root_path", "") + stem + token
            body = render_page(signer, words, base=base, state=state)
            return HTMLResponse(body, headers=page_headers(signer.settings.origin))
        if rest.startswith("/s3/") and request.method == "POST":
            action = rest[len("/s3/") :]
            if action not in ACTIONS:
                return _error("Unknown signing call.", 404)
            raw = await request.body()
            if len(raw) > MAX_SIGN_BODY:
                return _error("Request too large.", 413)
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return _error("Send JSON.", 400)
            if not isinstance(body, dict):
                return _error("Send a JSON object.", 400)
            try:
                batch = await check(token)
                if action in ("put", "create"):
                    await asyncio.to_thread(signer.seed, batch)
                signed = signer.sign(batch, action, body)
            except UploadRefused as e:
                return _error(str(e), e.status)
            except ObjectStorageError:
                return _error("The upload storage is not answering; try again.", 503)
            return JSONResponse(signed, headers={"Cache-Control": "no-store"})
        if request.method == "PUT" and rest in ("", "/"):
            return Response("This server takes files on its upload page, not here.", 405)
        return Response("Not found.", 404)

    return Route(path, handle, methods=["GET", "PUT", "POST"], name=name)
