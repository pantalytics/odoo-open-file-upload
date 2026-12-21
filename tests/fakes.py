"""A Bucket whose network calls are in memory; presigning stays real."""

from __future__ import annotations

from odoo_open_file_upload import Bucket, BucketError, Part


class FakeBucket(Bucket):
    def __init__(self) -> None:
        super().__init__("https://fsn1.your-objectstorage.com", "fsn1", "uploads", "AK", "SK")
        self.objects: dict[str, int] = {}
        self.uploads: dict[str, list[Part]] = {}
        self.aborted: list[str] = []

    def list_objects(self, prefix):
        return [(k, s) for k, s in sorted(self.objects.items()) if k.startswith(prefix)]

    def list_parts(self, key, upload_id):
        if upload_id not in self.uploads:
            raise BucketError("not_found", "404 NoSuchUpload")
        return list(self.uploads[upload_id])

    def abort(self, key, upload_id):
        self.aborted.append(upload_id)
        self.uploads.pop(upload_id, None)

    def head(self, key):
        if key not in self.objects:
            raise BucketError("not_found", "404")
        return self.objects[key]
