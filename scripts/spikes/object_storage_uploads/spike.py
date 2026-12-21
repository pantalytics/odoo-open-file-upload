"""Does a real bucket do what the upload design leans on?

Every claim checked against a real S3-compatible bucket, with this package's
own ``Bucket`` doing the signing and boto3 as the independent reference that
reads back what happened. Exits non-zero on the first claim that fails.
Imported by nothing; boto3 is needed here only, never by the package.

    pip install -e . boto3
    S3_ENDPOINT=https://fsn1.your-objectstorage.com S3_REGION=fsn1 \\
    S3_BUCKET=... S3_ACCESS_KEY=... S3_SECRET_KEY=... \\
    S3_ORIGIN=https://mcp.example.com python scripts/spikes/object_storage_uploads/spike.py [--moto]

``S3_PATH_STYLE=false`` addresses the bucket as ``https://<bucket>.<host>/``.
Writes only under ``spike/<random>/`` and removes what it wrote. Sets the
bucket's CORS and lifecycle rules (``Bucket.ensure_rules``), so point it at a
bucket made for uploads.
"""

from __future__ import annotations

import hashlib
import io
import os
import secrets
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

# From a checkout, measure the package beside it; run on its own (as the ops
# workflows do), measure the installed one.
_REPO = Path(__file__).resolve().parents
if len(_REPO) > 3 and (_REPO[3] / "odoo_open_file_upload").is_dir():
    sys.path.insert(0, str(_REPO[3]))

import boto3  # noqa: E402
from botocore.config import Config  # noqa: E402

from odoo_open_file_upload import Bucket  # noqa: E402
from odoo_open_file_upload.bucket import PRIVATE  # noqa: E402
from odoo_open_file_upload.zip_ranged import list_members, open_at_url  # noqa: E402

PART = 8 * 1024 * 1024  # the signer's PART_SIZE; S3's smallest is 5 MiB
OPENER = urllib.request.build_opener()


# moto checks no signatures: ``--moto`` reports the claims that rest on
# them as SKIP instead of failing, which proves the script, not a provider.
MOTO = "--moto" in sys.argv[1:]


def check(claim, ok, detail="", signature=False):
    if MOTO and signature:
        print(f"SKIP  {claim}  (moto checks no signatures)")
        return
    print(f"{'PASS' if ok else 'FAIL'}  {claim}" + (f"  ({detail})" if detail else ""))
    if not ok:
        sys.exit(1)


def http(method, url, data=None, headers=None):
    """What a browser does with a presigned URL: a plain request, no credentials."""
    headers = dict(headers or {})
    if data is not None:
        headers.setdefault("content-type", "application/octet-stream")
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with OPENER.open(req, timeout=120) as resp:
            return resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as exc:
        body = exc.read()
        exc.close()
        return exc.code, body, exc.headers


def main():
    # The origin the upload page is served from: the CORS rule allows it alone.
    origin = os.environ.get("S3_ORIGIN", "").strip().rstrip("/")
    if not origin:
        sys.exit("Set S3_ORIGIN, e.g. https://mcp.example.com.")
    bucket = Bucket.from_env("S3")
    if bucket is None:
        sys.exit("Set S3_ENDPOINT, S3_REGION, S3_BUCKET, S3_ACCESS_KEY, S3_SECRET_KEY.")
    style = "path" if bucket.path_style else "virtual"
    ref = boto3.client(
        "s3",
        endpoint_url=os.environ["S3_ENDPOINT"].strip(),
        region_name=bucket.region,
        aws_access_key_id=os.environ["S3_ACCESS_KEY"].strip(),
        aws_secret_access_key=os.environ["S3_SECRET_KEY"].strip(),
        config=Config(signature_version="s3v4", s3={"addressing_style": style}),
    )
    name = bucket.bucket
    prefix = f"spike/{secrets.token_hex(6)}/"
    written = []
    try:
        # 1. One presigned PUT, its size signed, sent by a plain client.
        key = prefix + "one.pdf"
        body = b"%PDF-1.4 " + os.urandom(1024)
        url = bucket.presign_put(key, 3600, content_length=len(body))
        status, _, _ = http("PUT", url, body + b"x", PRIVATE)
        check(
            "a size-bound PUT is refused at the wrong size",
            status in (400, 403),
            status,
            signature=True,
        )
        # 7. The ACL is signed: public-read, or no header, fails the signature.
        for acl in ({"x-amz-acl": "public-read"}, {}):
            status, _, _ = http("PUT", url, body, acl)
            check(f"a PUT with {acl or 'no ACL header'} is refused", status == 403, status, True)
        status, _, _ = http("PUT", url, body, PRIVATE)
        written.append(key)
        check("presigned PUT from a plain client", status == 200, status)
        status, _, _ = http("GET", bucket.url(key))
        check("the stored object is private (anonymous GET refused)", status == 403, status)
        got = ref.get_object(Bucket=name, Key=key)["Body"].read()
        check("the object holds exactly what was sent (boto3 reads it)", got == body)
        check("our HEAD", bucket.head(key) == len(body))
        check("our ranged GET", bucket.get_range(key, 0, 3) == body[:4])

        # 2. Multipart: create, every part through its own presigned URL, complete.
        key = prefix + "big.zip"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
            for i in range(3):
                z.writestr(f"photo_{i}.jpg", os.urandom(4 * 1024 * 1024))
        blob = buf.getvalue()
        status, _, _ = http(
            "POST", bucket.presign_create(key, 3600), b"", {"x-amz-acl": "public-read"}
        )
        check("CreateMultipartUpload with public-read is refused", status == 403, status, True)
        upload_id = bucket.create_multipart(key, "application/zip")
        for n, start in enumerate(range(0, len(blob), PART), start=1):
            chunk = blob[start : start + PART]
            # Each part URL signs its length, as Signer.part does.
            url = bucket.sign_part(
                key, upload_id, n, 3600, headers={"content-length": str(len(chunk))}
            )
            if n == 1:
                status, _, _ = http("PUT", url, chunk + b"x")
                check(
                    "a size-bound part is refused at the wrong size",
                    status == 403,
                    status,
                    signature=True,
                )
            status, _, headers = http("PUT", url, chunk)
            check(f"presigned part {n} accepted", status == 200 and headers.get("etag"), status)
        parts = bucket.list_parts(key, upload_id)
        check("ListParts measures what arrived", sum(p.size for p in parts) == len(blob))
        bucket.complete(key, upload_id, parts)
        written.append(key)
        got = ref.get_object(Bucket=name, Key=key)["Body"].read()
        check(
            "multipart object matches, byte for byte (boto3 reads it)",
            hashlib.sha256(got).digest() == hashlib.sha256(blob).digest(),
            f"{len(parts)} parts, {len(blob)} bytes",
        )
        listed = sorted(
            o["Key"] for o in ref.list_objects_v2(Bucket=name, Prefix=prefix)["Contents"]
        )
        check(
            "our listing agrees with boto3's", [k for k, _ in bucket.list_objects(prefix)] == listed
        )

        # 3. A ranged GET on a presigned link: what reading a zip in place needs.
        get = bucket.presign_get(key, 600)
        status, tail, _ = http("GET", get, headers={"Range": "bytes=-22"})
        check(
            "ranged GET answers 206 with the zip's tail",
            status == 206 and tail[:4] == b"PK\x05\x06",
            status,
        )
        with open_at_url(get) as archive:
            check(
                "the zip's directory read by range",
                [m.name for m in list_members(archive)] == [f"photo_{i}.jpg" for i in range(3)],
            )

        # 4. An expired link is refused.
        short = bucket.presign_get(key, 1)
        time.sleep(3)
        status, _, _ = http("GET", short)
        check("an expired link is refused", status == 403, status, signature=True)

        # 5 and 6. The bucket's rules, set by the package.
        bucket.ensure_rules([origin])
        status, _, headers = http(
            "OPTIONS",
            url,
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "PUT",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        allowed = headers.get("access-control-allow-origin")
        check("CORS preflight allows our origin", allowed in (origin, "*"), f"{status} {allowed}")
        exposed = (headers.get("access-control-expose-headers") or "").lower()
        if "etag" not in exposed:  # some servers expose on the real response only
            _, _, real = http("GET", get, headers={"Origin": origin, "Range": "bytes=0-0"})
            exposed = (real.get("access-control-expose-headers") or "").lower()
        check("ETag exposed to our origin (Uppy reads it per part)", "etag" in exposed, exposed)
        rules = ref.get_bucket_lifecycle_configuration(Bucket=name)["Rules"]
        rule = next((r for r in rules if r.get("ID") == "odoo-open-file-upload"), {})
        check(
            "lifecycle rule stored (expire and abort after a day)",
            rule.get("Expiration", {}).get("Days") == 1
            and rule.get("AbortIncompleteMultipartUpload", {}).get("DaysAfterInitiation") == 1,
        )
    finally:
        for key in written:
            bucket.delete(key)
        print(f"cleaned up {len(written)} objects under {prefix}")


if __name__ == "__main__":
    main()
