"""Large uploads straight from the browser into an S3 bucket.

The server signs; the bytes never pass through it. Standard library only
(the Starlette routes need the ``starlette`` extra).
"""

from __future__ import annotations

from .bucket import Bucket, BucketError, Part
from .signer import Signer, SignRefused
from .tokens import Grant, TokenRefused, issue, verify

__version__ = "0.1.2"

__all__ = [
    "Bucket",
    "BucketError",
    "Grant",
    "Part",
    "SignRefused",
    "Signer",
    "TokenRefused",
    "issue",
    "verify",
]
