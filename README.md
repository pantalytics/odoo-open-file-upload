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
   `{key, name, size, relativePath}`, and the product's backend reads the file from the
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

### When something goes wrong on the way

- **Connection lost, bucket or server busy**: the upload goes on by itself, for
  about four minutes without a single part arriving (`retryDelays`), at once when
  the browser is back online. URLs that ran out during a laptop's sleep are signed
  again. After that Uppy's Retry goes on with the parts that are there. A page that
  does not show the drop zone meanwhile listens to `file-upload:waiting`.
- **Page reloaded, or the token ran out**: the person chooses the same file again
  and a multipart upload goes on where it was, provided the new token has the same
  key prefix and the server the same secret. "The same" is name, size, date and a
  SHA-256 of the first, middle and last MB; a copy that differs only elsewhere is
  taken for the same file. localStorage holds that, the key and the upload id, for a
  week at most, readable by whoever uses that browser; never the token.
  `resume: false` switches it off. Two tabs never go on with the same upload.
  It needs `navigator.locks` and `crypto.subtle`, so https (or localhost): on plain
  http nothing is remembered and a reload starts over.
- **File changed or deleted during the upload**: it stops with `file_changed`.
- **The bucket is full** (its disk or its quota): it stops at once with `storage_full`.
  `over_budget` is about the token's own total.
- **A part missing at the end**: `complete` refuses with `incomplete`.
- **Leaving the page** while uploading: the browser asks first.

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

A stream the connection cut short raises `BucketError("unreachable")`; it never
looks like the end of the file.

### A zip from a stranger

`zip_ranged` refuses with `ZipReadError`: damaged data is `unreadable`, a member
over `max_bytes` is `too_large`, and so is a directory over `max_directory` (40 MiB) or
of more than `max_members` entries (500,000). An entry of an Odoo filestore takes 99 to
111 bytes, so about 375,000 files fit. Opening a backup with 300,000 took 190 MB of
memory; the costliest directory tried, names with emoji and a NUL, up to 435 MB, per
open archive (measured 2026-12-23, Python 3.12). For a bigger backup raise
`max_directory`, and `max_members` past 500,000.

A ranged GET that breaks, or meets a busy bucket, is sent again three times, so one
lost request does not end the reading of a large member. An empty file is `not_a_zip`.

- `ZipMember.size` is the zip's own claim. Count the bytes while streaming.
- `ZipMember.name` is given as it stands, `../` included. Never use it as a path.

`open_at_url` takes only http and https and follows no redirect, but does not judge
the host. A link that came from a user is checked by the product first.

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
person reads instead of the built-in English; `retrying` while it tries again),
`retryDelays` (seconds between tries, `[]` for none), `resume` (default `true`),
`locale`, `uppy` (extra core options), `dashboard` (extra Dashboard options, e.g.
`{theme: "auto"}`). Nothing is loaded from a CDN.

`file-upload:waiting` comes with `{name, waiting, message}`: `true` when a file starts
to wait for the connection or a busy server, `false` when it goes on, stops or is
removed. `file-upload:error` comes once per file, after the last try, with
`{name, reason, message}`. `message` is the sentence for people (`null` when the
waiting ends). `done` and `error` come once Uppy has let go of the file, so a
handler may call `destroy()`; the parts of a failed upload stay for the next try.
All are sent on the element given to `mount`, on the page or not; once
it is off the page they no longer bubble to `document`.
`reason` is a word of the signer (below) or `unreachable`, `denied`, `refused`,
`bad_response`, `not_found`, `file_changed`, `storage_full`, `failed`. What went wrong also stands
in a line under the drop zone, class `file-upload-message`. Use these events, not
Uppy's `complete`: that one also comes, with the file under `failed`, each time an
upload stops and is then tried again by itself.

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
| `{base}/create` | `{name, type, size, partSize?}` | `{url, key, headers, size, sizeSig, partSize?}` | `createMultipartUpload` |
| `{base}/part` | `{key, uploadId, partNumber, size, sizeSig, partSize?}` | `{url}` | `signPart` |
| `{base}/list` | `{key, uploadId}` | `{url}` | `listParts` |
| `{base}/complete` | `{key, uploadId, size?, sizeSig?, partSize?}` | `{url}` or `{url, key, done}` | `completeMultipartUpload` |
| `{base}/abort` | `{key, uploadId}` | `{url}` | `abortMultipartUpload` |

`partSize` (5 MiB to 5 GiB, default 8 MiB) is for files over 7.8 GiB: one ListParts
answers 1000 parts and a resume must see them all, so `upload.js` asks for bigger
parts. `size` and `sizeSig` at `complete` make the signer check that every part is
there; `done` says the object is already whole, because the answer to an earlier
`complete` was lost. A client that sends none of these gets what 0.1.2 gave.

Uppy 6 asks one `signRequest` callback for every S3 request; `upload.js` maps
each to its route, and the browser then sends that request to the bucket.
`headers` (from `put` and `create`) is `{"x-amz-acl": "private"}`, signed
into the URL: Uppy sends it with the request, and a client that leaves it
out or sends another value fails the signature. Parts, list, complete and
abort take no ACL in S3, so they carry no headers.
Errors answer `{"error": <reason>}`: `expired`, `bad_signature`, `malformed`
(401); `bad_request`, `use_multipart` (400); `bad_key` (403); `too_large`,
`over_budget` (413); `not_found` (404); `incomplete` (409); the bucket's `denied`, `refused`,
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
- Limits that matter here ([its docs](https://docs.hetzner.com/storage/object-storage/overview)):
  5 GB per PUT or part, 10,000 parts, 750 requests a second per bucket and per
  source IP. A bucket that says SlowDown is asked again later.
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

In a real browser (Chromium, desktop and 390 px), against a local bucket that checks
signatures, expiry, clocks, lengths and parts, and stores nothing:

```bash
.venv/bin/pip install -e ".[e2e]" && npm install --no-save playwright && npx playwright install chromium
node tools/e2e/run.cjs            # all, about five minutes; or a filter: 'B2|B40'
```

[docs/SCENARIOS.md](docs/SCENARIOS.md) lists every scenario and what covers it.

The round-trip tests start `moto_server` on a free local port. The `upload.js`
test needs `node`. No test reaches beyond localhost.

## Releasing

Raise `version` in `pyproject.toml` and `__version__`, and merge to main. `release.yml` then tags
`v<version>`, makes the GitHub release with the built files, and publishes
the same build to PyPI through trusted publishing (no token in the repo).

## Open source and community

Open File Upload is open source (LGPL-3). Discuss, report issues and contribute on GitHub: [repository](https://github.com/pantalytics/odoo-open-file-upload), [issues](https://github.com/pantalytics/odoo-open-file-upload/issues), [discussions](https://github.com/pantalytics/odoo-open-file-upload/discussions), [pull requests](https://github.com/pantalytics/odoo-open-file-upload/pulls), [CONTRIBUTING.md](https://github.com/pantalytics/odoo-open-file-upload/blob/main/CONTRIBUTING.md). This repository has no Odoo addon module, so the Community page lives on GitHub only.
