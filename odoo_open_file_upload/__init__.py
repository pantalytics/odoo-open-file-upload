# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""Files into and out of an S3-compatible bucket, the server only signing.

The modules, from the bottom up:

- ``s3_sign``: SigV4 by hand (``S3Settings``, ``presign``, ``sign_headers``).
- ``object_storage``: ``S3Client`` for a server's own signed calls, and
  ``RangedObject``, an object as a seekable file read by range.
- ``zip_ranged``: a zip's directory and one member, read in place.
- ``presigned``: links someone else signed (size, ranged read, streamed
  download, streamed PUT and parts, complete, abort).
- ``upload_tokens``: HMAC tokens, the batch key layout, the caps ledger.
- ``page_signing`` + ``upload_s3_routes``: the Uppy upload page and its
  signing calls as one Starlette route, the token check the caller's.
"""

from .errors import UploadRefused
from .object_storage import ObjectStorageError, RangedObject, S3Client, StoredObject
from .page_signing import PART_BYTES, Batch, BatchSigner
from .s3_sign import S3Settings, presign, settings_from_env, sign_headers
from .upload_s3_routes import PageText, s3_upload_route
from .zip_ranged import ZipMember, ZipReadError

__version__ = "0.1.0"

__all__ = [
    "PART_BYTES",
    "Batch",
    "BatchSigner",
    "ObjectStorageError",
    "PageText",
    "RangedObject",
    "S3Client",
    "S3Settings",
    "StoredObject",
    "UploadRefused",
    "ZipMember",
    "ZipReadError",
    "presign",
    "s3_upload_route",
    "settings_from_env",
    "sign_headers",
]
