# odoo-open-file-upload

Large uploads straight from the browser into an S3 bucket. The server only
signs; the bytes go from the browser to the bucket and never through the
server's memory.

One shared implementation for two Pantalytics products:

- **odoo-mcp-pro**: a member drops many files, or one zip of hundreds of
  megabytes, and their AI puts each file where it belongs in Odoo.
- **odoo-open-migrate**: a customer uploads an Odoo backup of up to 20 GiB to
  be migrated.

What is in the box:

| Module | What |
|---|---|
| `sigv4` | AWS Signature V4 with stdlib `hmac`: presigned URLs and signed headers, checked against AWS's published examples |
| `bucket` | `Bucket`: presign PUT, GET and parts; create, list, complete and abort multipart uploads; head, ranged GET, streaming GET, delete, list; CORS and lifecycle rules. urllib only |
| `tokens` | Upload tokens signed with the server's secret: owner, key prefix, expiry, max bytes |
| `signer` | `Signer`: the six signing operations Uppy's AwsS3 plugin needs, authorised by the token, with size caps |
| `zip_ranged` | A zip read in place by ranged GETs, through a `Bucket` or a bare presigned GET: its directory, one member, a member streamed |
| `starlette` | `routes(signer)` and `static()` for Starlette or FastAPI (optional extra) |
| `web/` | The drop zone: Uppy 6.0.9 vendored (MIT), `upload.js`, `upload.css` |

Python 3.10 or newer. No runtime dependencies; `pip install
"odoo-open-file-upload[starlette]"` adds the routes. MIT licence.

## How an upload goes

1. The product issues a token for a person: who, which key prefix, until
   when, how many bytes in total.
2. The page mounts the drop zone with the signer's URL, token included.
3. For each S3 request Uppy needs (one PUT for a small file; create, parts,
   complete for a big one), `upload.js` asks the product's server for a
   presigned URL, and Uppy sends the request to the bucket itself.
4. When a file is done the page gets a `file-upload:done` event with
   `{key, name, size}`, and the product's backend reads the file from the
   bucket when it needs it (`get_range`, `open_stream`), then deletes it.

Every object is private: `x-amz-acl: private` is signed into every request
that makes one (a single PUT, CreateMultipartUpload, and the server's own
`put` and `create_multipart`), so nobody holding a token can make their
upload readable to the world.

Caps: the product sets a per-file maximum (`max_file_bytes`), the token
carries the batch's total. A single PUT has its `Content-Length` signed, so
the bucket refuses a bigger body. A multipart upload is measured before
`complete` is signed and aborted when it is over. Uploads running side by
side are each checked against what is already stored, so call
`signer.check(token, key)` before using a file.

## Settings

`Bucket.from_env(PREFIX)` reads:

| Variable | Example |
|---|---|
| `<PREFIX>_ENDPOINT` | `https://fsn1.your-objectstorage.com` |
| `<PREFIX>_REGION` | `fsn1` |
| `<PREFIX>_BUCKET` | `uploads-production` |
| `<PREFIX>_ACCESS_KEY` | (from the secret store) |
| `<PREFIX>_SECRET_KEY` | (from the secret store) |
| `<PREFIX>_PATH_STYLE` | `true` (default) or `false` for `https://<bucket>.<host>/` |

With none set it returns `None`: the product keeps its own default path (for
odoo-mcp-pro, the in-memory store). With some but not all set it raises
`BucketError("misconfigured", ...)` naming what is missing.

## Quick start: odoo-mcp-pro

```python
import os, secrets
from odoo_open_file_upload import Bucket, Signer, issue
from odoo_open_file_upload.starlette import routes, static

bucket = Bucket.from_env("ODOO_MCP_UPLOAD_S3")
if bucket is not None:
    secret = os.environb[b"ODOO_MCP_UPLOAD_SECRET"]  # 32 bytes or more
    signer = Signer(bucket, secret, max_file_bytes=25 * 2**20)
    app.routes.extend([*routes(signer), static("/uploads/assets")])

    # per batch, for one member
    token = issue(
        secret,
        owner=member_id,
        prefix=f"batches/{secrets.token_hex(8)}/",
        max_total_bytes=500 * 2**20,
        ttl=3600,
    )
```

Then, per file the AI uses: `signer.check(token, key)`, read it with
`bucket.open_stream(key)` (or `zip_ranged.open_in_bucket` for a zip's members), write it to
Odoo, `bucket.delete(key)`.

## Quick start: odoo-open-migrate

```python
bucket = Bucket.from_env("MIGRATE_UPLOAD_S3")  # the prefix is the product's choice
signer = Signer(bucket, secret, max_file_bytes=20 * 2**30)  # one backup, 20 GiB
token = issue(
    secret, owner=job_id, prefix=f"jobs/{job_id}/", max_total_bytes=20 * 2**30, ttl=24 * 3600
)
```

A 20 GiB file goes multipart (Uppy keeps it under 10,000 parts by itself).
The worker reads it with `bucket.open_stream(key)`; after a dropped connection
`open_stream(key, start=offset)` goes on from where it was. A worker that
must fetch the file itself can be given `bucket.presign_get(key, expires)`,
and `zip_ranged.open_at_url(url)` opens the backup zip over that link alone,
reading `dump.sql` without the filestore around it.

Tokens can carry the product's own fields: `issue(..., extra={"kind": "batch"})`
signs them with the rest and `verify` hands them back as `grant.extra`
(readable by the holder, so no secrets there).

## The web snippet

Serve `web/` (the `static()` route does) and put this in the page:

```html
<link rel="stylesheet" href="/uploads/assets/vendor/uppy/uppy.min.css">
<link rel="stylesheet" href="/uploads/assets/upload.css">
<script src="/uploads/assets/vendor/uppy/uppy.min.js"></script>
<script src="/uploads/assets/upload.js"></script>

<div id="drop"></div>
<script>
  FileUpload.mount("#drop", {
    endpoint: "/uploads/" + TOKEN + "/s3",   // the product renders TOKEN
    maxFileSize: 20 * 1024 ** 3,             // optional, checked in the browser too
    note: "Your Odoo backup zip",            // optional
  });
  document.addEventListener("file-upload:done", (e) => {
    const { key, name, size } = e.detail;
  });
</script>
```

Options: `mode` (`"dashboard"` or `"dragdrop"`), `multipartFrom` (bytes,
default 100 MB), `maxFileSize`, `maxTotalFileSize`, `maxNumberOfFiles`,
`allowedFileTypes`, `note`, `height`, `messages` (`{reason: text}`, what a
person reads when the signer refuses), `locale`, `uppy` (extra core options),
`dashboard` (extra Dashboard options, e.g. `{theme: "auto"}`).
Failures emit `file-upload:error` with `{name, reason}`. Nothing is loaded
from a CDN.

To restyle, set the CSS variables from `upload.css` on any ancestor:
`--file-upload-accent`, `--file-upload-accent-hover`, `--file-upload-danger`,
`--file-upload-font`, `--file-upload-bg`, `--file-upload-border`,
`--file-upload-radius`. Uppy's own classes remain available for more.

## The signing routes

`routes(signer, base="/uploads/{token}/s3")` gives six `POST` routes, JSON in
and out:

| Route | Body | Answer | Uppy 4/5 name |
|---|---|---|---|
| `{base}/put` | `{name, type, size}` | `{url, key, headers}` | `getUploadParameters` |
| `{base}/create` | `{name, type, size}` | `{url, key, headers, size, sizeSig}` | `createMultipartUpload` |
| `{base}/part` | `{key, uploadId, partNumber, size, sizeSig}` | `{url}` | `signPart` |
| `{base}/list` | `{key, uploadId}` | `{url}` | `listParts` |
| `{base}/complete` | `{key, uploadId}` | `{url}` | `completeMultipartUpload` |
| `{base}/abort` | `{key, uploadId}` | `{url}` | `abortMultipartUpload` |

Uppy 6 asks one `signRequest` callback for every S3 request; `upload.js` maps
each to its route, and the browser then sends that request to the bucket.
`headers` (from `put` and `create`) is `{"x-amz-acl": "private"}`, signed
into the URL: Uppy sends it with the request, and a client that leaves it
out or sends another value fails the signature. Parts, list, complete and
abort take no ACL in S3, so they carry no headers.
Errors answer `{"error": <reason>}`: `expired`, `bad_signature`, `malformed`
(401); `bad_request`, `use_multipart` (400); `bad_key` (403); `too_large`,
`over_budget` (413); `not_found` (404); the bucket's `denied`, `refused`,
`unreachable`, `bad_response` (502).

Another framework can call `signer.handle(operation, token, body)`, which
returns `(status, json_body)`.

## Bucket rules

```python
bucket.ensure_rules(["https://mcp.example.com"])
```

sets the bucket's CORS rule (only these origins may PUT, POST, GET, HEAD and
DELETE from a browser; `ETag` is exposed, which Uppy needs per part) and a
lifecycle rule: objects expire after one day, unfinished multipart uploads are
aborted after one day. Products delete what they used; the rule is the net
behind it. A day is the smallest unit lifecycle rules have, Hetzner's
included, so "one hour" cannot be expressed.

## Hetzner Object Storage

- Endpoints are per location, e.g. `https://fsn1.your-objectstorage.com`;
  the region is the location (`fsn1`).
- Both addressing styles exist; the default here is path-style.
- One bucket per environment, private, CORS for the product's own origin.
- **Uploaded objects could be made public before 0.1.2.** Measured
  2026-12-21 on a real bucket in Nuremberg (nbg1): a presigned PUT from
  `presign_put` (signing only `host` and `content-length`), sent with an
  extra unsigned header `x-amz-acl: public-read`, answered 200, and an
  anonymous GET of the object then answered 200. Without the header the
  anonymous GET answered 403, as did an anonymous LIST of the bucket. The
  same goes for a multipart upload, whose ACL is set at
  CreateMultipartUpload. Since 0.1.2 `x-amz-acl: private` is signed into
  both, so any other value, or none, fails the signature. The spike's
  claim 7 checks this; it has not yet been run against Hetzner.
- `scripts/spikes/object_storage_uploads/` checks every claim against a real
  bucket: presigned PUT and parts from a plain client, a signed
  `Content-Length` enforced, a signed private ACL enforced, a ranged GET, an expired URL refused, CORS
  preflight with `ETag` exposed, the lifecycle rule stored. Its README says
  what was measured where and when. The tests run against moto, which checks
  no signatures; the signatures are checked against AWS's published examples.

## Development

```bash
python -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/ruff format --check . && .venv/bin/ruff check . && .venv/bin/pytest -q
```

The round-trip tests start `moto_server` on a free local port. The `upload.js`
test needs `node`. No test reaches beyond localhost.

## Releasing

Raise `version` in `pyproject.toml` and merge to main. `release.yml` then tags
`v<version>`, makes the GitHub release with the built files, and publishes
the same build to PyPI through trusted publishing (no token in the repo).
