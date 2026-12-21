# Adoption plan

How the two users switch to this package. Plan only: nothing here has been
done in either repo. Pin a tag (`v0.1.0`, to be created on `main` once this
branch is merged), never a branch.

## odoo-mcp-pro

Source of the extraction: v4.11.0. Goal: the same behaviour, the same tokens
(an open batch survives the deploy that switches), its own copies gone.

### 1. Dependency

`pyproject.toml`, `[project] dependencies`:

```toml
"odoo-open-file-upload @ git+https://github.com/pantalytics/odoo-open-file-upload@v0.1.0",
```

starlette and httpx are already there through `mcp`. No package data is
needed for the page any more: the HTML and `static/uppy/` ship inside this
package's wheel.

### 2. Files that go

| odoo-mcp-pro file | Replaced by |
|---|---|
| `mcp_server_odoo/s3_sign.py` | `odoo_open_file_upload.s3_sign` |
| `mcp_server_odoo/object_storage.py` | `odoo_open_file_upload.object_storage` |
| `mcp_server_odoo/upload_tokens.py` | `odoo_open_file_upload.upload_tokens` |
| `mcp_server_odoo/upload_s3_routes.py` | `odoo_open_file_upload.upload_s3_routes` (+ `page_signing`) |
| `mcp_server_odoo/upload_batch_page.html` | packaged page, words via `PageText` |
| `mcp_server_odoo/static/uppy/` (4 files) | packaged `static/uppy/` |
| `scripts/vendor_uppy.sh` | this repo's `scripts/vendor_uppy.sh` |
| `scripts/spikes/object_storage_uploads/` | this repo's `scripts/spikes/object_storage_uploads/` |
| `tests/test_s3_sign.py`, `tests/test_upload_tokens.py` | this repo's tests |
| `tests/helpers/fake_s3.py` | `odoo_open_file_upload.fake_s3` (same `SETTINGS`, `FakeS3`) |

Stays in odoo-mcp-pro, because it is about MCP and Odoo: `uploads.py`,
`upload_s3.py` (`S3UploadStore`: `ask`, `ask_page`, `take`, `take_received`,
the batch calls), `upload_batch_files.py` (`BatchFile`, `list_batch`, `find`,
`read_file`, `consume`, the used markers), `tools/upload_batch.py`, the
`downloads` token redaction, `scripts/e2e_upload_page/`, and the tests of
those. Remove the deleted files from `NOTICE` if listed there.

### 3. Imports and code that change

- `uploads.py`: `UploadRefused` becomes the package's, re-exported:
  `from odoo_open_file_upload.errors import UploadRefused`. It gains an
  optional `status` (default 400); every existing `raise UploadRefused("...")`
  works unchanged, and every `except UploadRefused` now also catches what the
  package raises.
- `uploads.upload_route(store)`: for a bucket store, return
  `s3_upload_route(store.signer, store.page_batch, text=ODOO_PAGE_TEXT)` and
  keep calling `redact_download_tokens("uvicorn.access")` there (the package
  does not touch loggers). `ODOO_PAGE_TEXT` restores today's words:

  ```python
  ODOO_PAGE_TEXT = PageText(
      title="Send files to Odoo",
      intro="Your AI assistant asked for these files. Drop them here, many at once or one "
      "zip, and they go straight into your Odoo. They do not pass through the chat.",
      gone_hint="Ask your AI assistant for a new one.",
      done_hint="Go back to the chat and tell your assistant they are there.",
      failed_hint="Retry them above, or tell your assistant which ones are missing.",
  )
  ```

  One wording change to accept: the done line no longer switches between
  "it is" and "they are" for one file; the hint is one sentence.
- `config.py`: `from odoo_open_file_upload.s3_sign import S3Settings, settings_from_env`;
  `load_upload_s3_settings(env)` keeps its name and signature (admin imports
  it) and becomes `return settings_from_env("ODOO_MCP_UPLOAD_S3_", os.environ if env is None else env)`.
  The messages change: "The bucket needs all of ODOO_MCP_UPLOAD_S3_*; missing:
  ...", and an invalid value reads "ODOO_MCP_UPLOAD_S3_*: The S3 bucket must be
  ...". Check `tests/test_config*.py` for matches on the old text.
- `upload_s3.py`:
  - imports from `odoo_open_file_upload.{object_storage, s3_sign, upload_tokens, page_signing}`;
    `PART_BYTES` comes from `page_signing` (same 8 MiB).
  - `self._secret = token_secret(settings.secret_key, label=b"odoo-mcp-pro upload tokens v1")`.
    The label must be exactly this, or every open batch ends at the deploy.
  - build the signer once in `__init__`:
    `self.signer = BatchSigner(settings, self.ledger, client=self.client, max_file_bytes=MAX_UPLOAD_BYTES, max_files=MAX_BATCH_FILES, url_ttl_seconds=UPLOAD_TTL_SECONDS, clock=clock)`.
  - add `page_batch(token) -> Batch`: `p = self.page_payload(token)`, then
    `Batch(batch_prefix(p), p["o"], p["e"])`. That is the route's `authorize`.
  - keep `seed(payload)` and `sign(payload, action, body)` as two-line
    wrappers over `self.signer` (tests and `scripts/e2e_upload_page/` call
    them with a payload); the 90 lines of signing logic go.
  - `unseal` now says "This upload has expired or does not exist" (status
    404) without "; call the tool again". Where a tool shows it, append the
    hint there; tests matching `"expired"` still pass.
  - `SignedBytes` per-owner refusal now reads "You have too many uploads
    waiting to be used" (was "...; let your assistant use them first"); tests
    match `"too many uploads"` and still pass.
- `upload_batch_files.py`:
  - `from odoo_open_file_upload.object_storage import ObjectStorageError, S3Client`
    and `from odoo_open_file_upload.upload_tokens import USED_DIR, parse_file_key, used_marker`.
  - `_open_zip` becomes `zip_ranged.open_object`, `_skip_member` becomes
    `zip_ranged.is_noise` (drop `_SKIPPED_MEMBERS` / `_SKIPPED_NAMES`).
    `open_object` raises `ZipReadError` for a bad archive, so `list_batch`
    catches `ZipReadError` where it caught `BadZipFile, ObjectStorageError, ValueError, EOFError`.
  - `read_file`'s member branch becomes
    `read_member(archive, file.member, max_bytes=MAX_UPLOAD_BYTES)`, with
    `except ZipReadError as e: raise UploadRefused(f"{file.name} cannot be read: {e}")`.
- `tools/upload_batch.py`: `from odoo_open_file_upload.object_storage import ObjectStorageError`.
- `tests/test_upload_s3_routes.py`, `tests/test_upload_s3_store.py`,
  `tests/test_file_batch_tools.py`, `scripts/e2e_upload_page/driver.py`:
  `S3Client` / `S3Settings` from the package, `SETTINGS, FakeS3` from
  `odoo_open_file_upload.fake_s3`. The page test's `"Send files to Odoo"`
  assertion keeps passing through `ODOO_PAGE_TEXT`. The store tests that only
  exercise signing (`signs_only_inside_its_own_batch`, `part_urls_carry...`,
  `sizes_are_capped...`) are covered here now and may go or stay.

### 4. The admin contract

`tests/test_admin_contract.py` pins `("mcp_server_odoo.s3_sign", "S3Settings")`.
With `s3_sign.py` gone, change that line to
`("odoo_open_file_upload.s3_sign", "S3Settings")` and, in the same release
that bumps the admin repo's pin, change admin's import to match. Every other
upload entry (`uploads.UploadStore`, `uploads.upload_route`,
`upload_s3.S3UploadStore`, `upload_s3.upload_store`,
`config.load_upload_s3_settings`) keeps its module and name, and
`test_upload_store_takes_the_settings_admin_passes` is unchanged.

In `CLAUDE.md`'s seam list ("Admin imports from public"), replace
`s3_sign.S3Settings` with `odoo_open_file_upload.s3_sign.S3Settings (a
dependency, not this repo's)`, and in the key-files table point the
`s3_sign.py` / `object_storage.py` / `upload_tokens.py` /
`upload_s3_routes.py` / `static/uppy/` row at this package. Add a line to
ADR 0005's "What was built": moved to odoo-open-file-upload at v0.1.0.

### 5. Check

`pytest` (all of it), `ruff`, then `scripts/e2e_upload_page/` once in
Chromium: the PDF, the 21 MB zip in three parts and the refused 26 MB video
must behave as on v4.11.0.

## odoo-open-migrate

It is handed links and talks to nothing else, so it needs no keys, no
`S3Settings`, no `S3Client`, no route and no tokens: only `presigned` and
`zip_ranged`. Dependency as above (MIT is fine inside an AGPL-3.0 project);
starlette is installed but never imported on this path.

| Step | Function |
|---|---|
| How large the backup is | `presigned.object_size(get_url, http=http)` (a 1-byte ranged GET; a presigned GET may not HEAD) |
| Look inside the backup zip without downloading it (`manifest.json` for the version, `dump.sql`'s size) | `zip_ranged.open_zip(presigned.open_url(get_url, http=http))`, then `list_members`, `member_info`, `read_member(archive, "manifest.json", max_bytes=...)` |
| Stream `dump.sql` or a filestore file straight out of the remote zip | `zip_ranged.stream_member(archive, name)` |
| Fetch the whole zip to local disk when restoring needs it | `presigned.download(get_url, file, http=http)` |
| Send the result, up to 5 GB, to one presigned PUT | `presigned.put(put_url, file, size, http=http)` |
| Send a larger result to presigned part URLs | `presigned.put_parts(part_urls, file, size, part_bytes, http=http)`, then `presigned.complete(complete_url, parts, http=http)`, or `presigned.abort(abort_url, http=http)` on failure |
| Errors | `ObjectStorageError` (the link refused or answered short), `ZipReadError` (not a zip, a bad member) |

Part URLs must be signed for the same `part_bytes` the job uses (every part
that length but the last); whoever hands out the links decides it and says
so. Use one `httpx.Client(timeout=..., follow_redirects=False)` for the job.
Tests can use `odoo_open_file_upload.fake_s3.FakeS3` with `presign` to make
real-looking links.
