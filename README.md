# odoo-open-file-upload

Large files into and out of an S3-compatible bucket, with the server only signing.
A browser or a client sends its bytes straight to the bucket on a presigned URL; nothing passes through your process.
SigV4 is done by hand in stdlib `hmac`, so the only dependencies are httpx and starlette (no boto3).
A zip in the bucket is read in place: its central directory and one member by ranged GETs, never the whole archive.
The upload page is Uppy (MIT, Transloadit), vendored with no CDN, uploading many files or one large zip in 8 MiB parts.
Its signing calls are one Starlette route; who may use a token is a callable you pass in.
Measured against Hetzner Object Storage on 2026-12-21 (`scripts/spikes/object_storage_uploads/`).

Who uses it:

- [odoo-mcp-pro](https://github.com/pantalytics/odoo-mcp-pro): the AI asks for files, the user drops them on the page, the AI puts each one into Odoo.
- [odoo-open-migrate](https://github.com/pantalytics/odoo-open-migrate): reads Odoo's backup zip from a presigned GET and streams the result to presigned PUT or part URLs.

MIT licensed, Copyright (c) 2026 Pantalytics B.V. Python 3.10 or newer.

## Sign a link

```python
from odoo_open_file_upload import S3Settings, presign

bucket = S3Settings(
    endpoint="https://fsn1.your-objectstorage.com",  # endpoint only, no path
    region="fsn1",
    bucket="my-uploads",  # no dots: the bucket is virtual-hosted
    access_key="...",
    secret_key="...",
)
get_url = presign(bucket, "GET", "backups/db.zip", expires=3600)
put_url = presign(bucket, "PUT", "in/a.pdf", headers={"content-length": "1234"})  # this size only
```

`settings_from_env("MY_S3_", os.environ)` reads `MY_S3_ENDPOINT`, `_REGION`, `_BUCKET`, `_ACCESS_KEY` and `_SECRET_KEY`: all five, none (`None`), or an error naming the missing ones.

## The rest

- `S3Client(settings)`: a server's own signed calls (ranged GET, HEAD, PUT, DELETE, list, multipart).
- `zip_ranged.open_object(client, key, size)`, `list_members`, `read_member`, `stream_member`.
- `presigned.open_url`, `download`, `put`, `put_parts`, `complete`, `abort`: links someone else signed.
- `BatchSigner` + `s3_upload_route(signer, authorize)`: the upload page at `/uploads/{token}`.

## Develop

```bash
uv venv -p 3.11 .venv && uv pip install -p .venv -e ".[dev]"
.venv/bin/ruff format --check . && .venv/bin/ruff check . && .venv/bin/pytest
```
