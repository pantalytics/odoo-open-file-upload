# CLAUDE.md

## What this is

`odoo-open-file-upload` (import name `odoo_open_file_upload`): the file-upload
code shared by two Pantalytics repos, MIT licensed. It came out of
odoo-mcp-pro v4.11.0 (ADR 0005, "Large uploads and batches go through object
storage", in that repo). Users:

- **odoo-mcp-pro** (the MCP server): the upload page, its signing routes, the
  signed tokens, the zip reader behind `file_batch_list`.
- **odoo-open-migrate** (AGPL-3.0): talks to nothing but the links it is given,
  so it uses `presigned` and `zip_ranged` only.

A rename of a public name breaks both the day their pin moves:
`tests/test_public_names.py` lists the names, `docs/adoption.md` says who
imports which. Change them together.

## Conventions

- **Generic only.** Nothing about MCP, Odoo calls, AI tools or a request's
  subject. A product passes its own words (`PageText`), limits (`BatchSigner`)
  and token check (`authorize`). If code needs to know which product it runs
  in, it belongs in that product.
- **No fallbacks: explicit config or a clear error.** Partial bucket settings
  are an error naming what is missing; a limit that cannot work is refused at
  construction; there is no guessed endpoint, region or default limit.
- **Max 500 lines per Python file.** Split by concern (signer, storage client,
  zip reader, presigned links, tokens, page signing, route).
- **No em dashes in user-facing text**: the page, error messages, README.
  Use a colon, a comma or two sentences.
- **Dependencies: httpx and starlette, nothing else.** No boto3: SigV4 is in
  `s3_sign.py`, pinned by AWS's published vectors in `tests/test_s3_sign.py`.
  The spike (`scripts/spikes/`) may use boto3 because it is a script.
- **Bytes never pass through the server.** The server signs; a browser or a
  client sends to the bucket. What the server reads back it reads by range.
- Every Python, HTML and shell file starts with
  `SPDX-License-Identifier: MIT` and `SPDX-FileCopyrightText: 2025-2026
  Pantalytics B.V.`. `static/uppy/` is Transloadit's MIT build: keep its
  LICENSE and `THIRD_PARTY_NOTICES.txt` next to it, rebuild only with
  `scripts/vendor_uppy.sh`.
- Sync httpx throughout (`zipfile` reads synchronously); async callers run
  calls in a thread. The route itself is async and does exactly that.

## Develop

```bash
uv venv -p 3.11 .venv && uv pip install -p .venv -e ".[dev]"
.venv/bin/ruff format --check . && .venv/bin/ruff check . && .venv/bin/pytest
```

Tests run against `odoo_open_file_upload/fake_s3.py` (shipped, so users test with it too), a bucket in a dict that
recomputes every SigV4 signature (query string or header) and answers 403 on
a wrong or expired one. CI is ruff + pytest on 3.10, 3.11 and 3.12, no
network. The real-bucket check is the spike, run by hand.
