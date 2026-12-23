"""Starlette (and FastAPI) routes for the signer. Needs the ``starlette`` extra.

    from odoo_open_file_upload.starlette import routes, static
    app = Starlette(routes=[*routes(signer), static()])

``routes`` gives one ``POST`` route per operation under ``base``:
``{base}/put``, ``/create``, ``/part``, ``/list``, ``/complete``, ``/abort``.
The token is the ``{token}`` path parameter. Each route takes and returns
JSON; see ``signer.py`` for the bodies.
"""

from __future__ import annotations

import json

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import web
from .signer import OPERATIONS, Signer

__all__ = ["routes", "static"]

MAX_BODY = 16 * 1024  # the bodies are a few short fields


def routes(signer: Signer, base: str = "/uploads/{token}/s3") -> list[Route]:
    """One route per signing operation; ``base`` must contain ``{token}``."""
    if "{token}" not in base:
        raise ValueError("base must contain {token}")
    base = base.rstrip("/")

    def endpoint_for(operation: str):
        async def endpoint(request: Request) -> JSONResponse:
            raw = b""
            async for chunk in request.stream():
                raw += chunk
                if len(raw) > MAX_BODY:  # before the rest of it is in memory
                    return JSONResponse({"error": "bad_request"}, status_code=413)
            try:
                body = json.loads(raw or b"{}")
            except (ValueError, RecursionError):
                return JSONResponse({"error": "bad_request"}, status_code=400)
            token = request.path_params["token"]
            # complete, put and create ask the bucket first: keep the loop free
            status, data = await run_in_threadpool(signer.handle, operation, token, body)
            return JSONResponse(data, status_code=status, headers={"cache-control": "no-store"})

        return endpoint

    return [
        Route(f"{base}/{op}", endpoint_for(op), methods=["POST"], name=f"file_upload_{op}")
        for op in OPERATIONS
    ]


def static(path: str = "/uploads/assets") -> Mount:
    """Serve ``web/`` (Uppy, ``upload.js``, ``upload.css``) under ``path``."""
    return Mount(path, app=StaticFiles(directory=str(web.path())), name="file_upload_assets")
