# CLAUDE.md: instructions for Claude Code

## What this repo is

**odoo-open-file-upload**: large uploads straight from the browser into an
S3 bucket. The server signs (SigV4 presigned URLs, authorised by an upload
token); the bytes never pass through it. Used by odoo-mcp-pro (Elastic
License 2.0) and odoo-open-migrate (AGPL-3.0); both depend on this package.

Licence: MIT. This is a **public** repository.

## Rules

- **MIT, and nothing copied in.** No code from odoo-mcp-pro (its licence is
  ELv2) or any other non-MIT source. Write it fresh. Vendored third-party
  code lives only in `odoo_open_file_upload/web/vendor/`, with its licence
  file and a line in `web/VENDOR.md` (version, licence, checksum).
- **Standard library only at runtime.** `dependencies = []` in
  pyproject.toml, checked in CI. Starlette is the optional `starlette` extra
  and is imported only by `odoo_open_file_upload/starlette.py`. No boto3, no
  httpx in the package.
- **Errors are fixed words.** `BucketError.reason`, `TokenRefused.reason`,
  `SignRefused.reason` come from a short fixed list; detail goes in a second
  field. No fallbacks: when something is not as expected, refuse with a named
  reason instead of guessing.
- **The browser never gets bucket detail.** `Signer.handle` answers with the
  reason word only.
- **English** in code, docs and commit messages. No em dashes in text people
  read (README, docs, messages shown to users).
- **At most 500 lines per Python file** (CI checks it).
- **Nothing private.** No customer names, hostnames, keys or secrets in code,
  tests, docs or commits. Tests use made-up names and moto.
- `ruff format` and `ruff check` clean; tests pass on Python 3.10 and 3.12.

## Layout

| Path | What |
|---|---|
| `odoo_open_file_upload/sigv4.py` | SigV4: `presign` (query auth) and `sign_headers` (header auth) |
| `odoo_open_file_upload/_answers.py` | What a bucket answers: `BucketError`, its reasons, reading XML and errors |
| `odoo_open_file_upload/bucket.py` | `Bucket` over urllib, `BucketError`, `from_env`, `ensure_rules` |
| `odoo_open_file_upload/tokens.py` | `issue`, `verify`, `Grant`, `TokenRefused` |
| `odoo_open_file_upload/signer.py` | `Signer`: put, create, part, list, complete, abort, check, handle |
| `odoo_open_file_upload/zip_ranged.py` | `RangedFile`, `open_in_bucket`, `open_at_url`, `list_members`, `read_member`, `stream_member` |
| `odoo_open_file_upload/starlette.py` | `routes(signer)`, `static()` |
| `odoo_open_file_upload/web/` | `upload.js`, `upload.css`, vendored Uppy, `VENDOR.md` |
| `scripts/spikes/object_storage_uploads/` | The real-bucket check (boto3 as reference, spike only) |
| `tools/e2e/` | The drop zone in a real browser: `run.cjs` (scenarios), `bucket.cjs` (a strict S3 stand-in), `page.py` |
| `docs/SCENARIOS.md` | Every scenario and what covers it; one nobody ran is `✗` |
| `tests/` | SigV4 vectors, tokens, signer, routes, `upload.js` (node, two harnesses), round trip against moto |

## Tests

```bash
.venv/bin/pytest -q
```

The round trip starts `moto_server` locally. moto checks no signatures, so
expiry and signature correctness are tested at unit level (AWS's published
SigV4 examples in `tests/test_sigv4.py`). A real Hetzner bucket is not part
of the tests; write down what was measured there, and when, in the README.

`node tools/e2e/run.cjs [filter]` runs the browser scenarios (README,
"Development"). Not in CI; run it after a change to `web/` or the signer.

## Updating Uppy

See `odoo_open_file_upload/web/VENDOR.md`. Check `upload.js` against the new
`@uppy/aws-s3` (`signRequest` and the request shapes) and run
`tests/test_upload_js.py` and `tools/e2e/run.cjs`: retries, resume and the
messages lean on Uppy's events and on `file.s3Multipart`.
