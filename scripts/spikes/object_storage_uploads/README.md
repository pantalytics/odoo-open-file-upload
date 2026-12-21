# Spike: uploads straight into object storage

Does a real bucket do what this package leans on? `spike.py` checks each
claim against an S3-compatible bucket, with the package's own `Bucket` doing
all the signing and boto3 as the independent reference that reads back what
happened. It exits non-zero on the first claim that fails. Imported by
nothing; boto3 is needed for the spike only.

Claims:

1. A presigned PUT from a plain client (no credentials) is stored, byte for
   byte; the same URL with a body of the wrong size is refused, because
   `presign_put(..., content_length=n)` signs the length.
2. Multipart: create, three parts through their own presigned URLs (each
   answering an ETag), ListParts measuring what arrived, complete; the
   object matches byte for byte.
3. A ranged GET on a presigned link answers 206 with the zip's tail, and
   `zip_ranged.open_at_url` reads the archive's directory by range.
4. An expired presigned link is refused (403).
5. `Bucket.ensure_rules([S3_ORIGIN])` sets CORS: the preflight allows the
   origin, and `ETag` is exposed to it (Uppy reads it per part).
6. The same call stores the lifecycle rule: expire after a day, abort
   unfinished multipart uploads after a day.
7. Uploads stay private. `presign_put` and `presign_create` sign
   `x-amz-acl: private`: the same PUT URL sent with `x-amz-acl: public-read`,
   or with no ACL header, is refused (403); a CreateMultipartUpload URL sent
   with `public-read` is refused (403); the stored object answers an
   anonymous GET with 403.

```bash
pip install -e . boto3
S3_ENDPOINT=https://fsn1.your-objectstorage.com S3_REGION=fsn1 \
S3_BUCKET=<bucket> S3_ORIGIN=https://<the product's origin> \
S3_ACCESS_KEY=<key> S3_SECRET_KEY=<secret> \
python scripts/spikes/object_storage_uploads/spike.py
```

`S3_PATH_STYLE=false` switches to virtual-hosted addressing
(`https://<bucket>.<host>/`). Use a bucket made for uploads: the script sets
its CORS and lifecycle rules. It writes only under `spike/<random>/` and
removes what it wrote. `--moto` reports the two claims that rest on
signatures (1, wrong size; 4; 7, the refused ACLs) as SKIP, since moto
checks none.

Measured:

- 2026-12-21, moto 5 (local, `--moto`): every claim passes, the
  signature claims skipped (claim 7 included: the private object's
  anonymous GET is refused, the refused ACLs are skipped). Proves the script, not a provider.
- 2026-12-21, Hetzner Object Storage, Falkenstein (fsn1), with the earlier
  version of this spike (its own client instead of `Bucket`, boto3 setting
  the rules): every claim passed, from a CI runner. This version, with
  `Bucket` and `ensure_rules`, has not yet been run against Hetzner.
- 2026-12-21, Hetzner Object Storage, Nuremberg (nbg1), by hand, before
  claim 7 existed: a `presign_put` URL that signed only `host` and
  `content-length`, sent with an extra unsigned `x-amz-acl: public-read`,
  answered 200, and an anonymous GET of the object then answered 200.
  Without that header the anonymous GET answered 403, and an anonymous LIST
  of the bucket 403. Version 0.1.2 signs `x-amz-acl: private`; claim 7 has
  not yet been run against Hetzner.
