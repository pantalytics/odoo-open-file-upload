# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""The names odoo-mcp-pro and odoo-open-migrate import from this package.

A rename here breaks them the day their pin moves, and nothing in this
repository would notice. This file is that notice: change a line here only
together with them (docs/adoption.md says which name goes where).
"""

import importlib
import inspect

import pytest

PUBLIC = [
    ("odoo_open_file_upload.s3_sign", "S3Settings"),
    ("odoo_open_file_upload.s3_sign", "presign"),
    ("odoo_open_file_upload.s3_sign", "sign_headers"),
    ("odoo_open_file_upload.s3_sign", "settings_from_env"),
    ("odoo_open_file_upload.s3_sign", "MAX_PRESIGN_SECONDS"),
    ("odoo_open_file_upload.object_storage", "S3Client"),
    ("odoo_open_file_upload.object_storage", "ObjectStorageError"),
    ("odoo_open_file_upload.object_storage", "StoredObject"),
    ("odoo_open_file_upload.object_storage", "RangedObject"),
    ("odoo_open_file_upload.zip_ranged", "open_object"),
    ("odoo_open_file_upload.zip_ranged", "open_zip"),
    ("odoo_open_file_upload.zip_ranged", "list_members"),
    ("odoo_open_file_upload.zip_ranged", "read_member"),
    ("odoo_open_file_upload.zip_ranged", "stream_member"),
    ("odoo_open_file_upload.zip_ranged", "is_noise"),
    ("odoo_open_file_upload.zip_ranged", "ZipReadError"),
    ("odoo_open_file_upload.presigned", "object_size"),
    ("odoo_open_file_upload.presigned", "open_url"),
    ("odoo_open_file_upload.presigned", "download"),
    ("odoo_open_file_upload.presigned", "put"),
    ("odoo_open_file_upload.presigned", "put_parts"),
    ("odoo_open_file_upload.presigned", "complete"),
    ("odoo_open_file_upload.presigned", "abort"),
    ("odoo_open_file_upload.upload_tokens", "seal"),
    ("odoo_open_file_upload.upload_tokens", "unseal"),
    ("odoo_open_file_upload.upload_tokens", "token_secret"),
    ("odoo_open_file_upload.upload_tokens", "owner_id"),
    ("odoo_open_file_upload.upload_tokens", "batch_prefix"),
    ("odoo_open_file_upload.upload_tokens", "file_key"),
    ("odoo_open_file_upload.upload_tokens", "parse_file_key"),
    ("odoo_open_file_upload.upload_tokens", "used_marker"),
    ("odoo_open_file_upload.upload_tokens", "USED_DIR"),
    ("odoo_open_file_upload.upload_tokens", "SignedBytes"),
    ("odoo_open_file_upload.page_signing", "Batch"),
    ("odoo_open_file_upload.page_signing", "BatchSigner"),
    ("odoo_open_file_upload.page_signing", "PART_BYTES"),
    ("odoo_open_file_upload.upload_s3_routes", "s3_upload_route"),
    ("odoo_open_file_upload.upload_s3_routes", "PageText"),
    ("odoo_open_file_upload.upload_s3_routes", "ROUTE_PATH"),
    ("odoo_open_file_upload.errors", "UploadRefused"),
    ("odoo_open_file_upload.fake_s3", "FakeS3"),
]


@pytest.mark.parametrize("module,name", PUBLIC)
def test_public_name_exists(module, name):
    assert hasattr(importlib.import_module(module), name), f"{module}.{name} is gone"


def test_the_route_factory_takes_a_signer_and_a_check():
    from odoo_open_file_upload.upload_s3_routes import s3_upload_route

    params = inspect.signature(s3_upload_route).parameters
    assert list(params)[:2] == ["signer", "authorize"]
    for kw in ("text", "path", "name"):
        assert params[kw].kind is inspect.Parameter.KEYWORD_ONLY


def test_the_page_and_uppy_ship_inside_the_package():
    from odoo_open_file_upload import upload_s3_routes as r

    assert r.PAGE.is_file()
    for name in ("uppy.min.js", "uppy.min.css", "LICENSE", "THIRD_PARTY_NOTICES.txt"):
        assert (r.ASSETS / name).is_file(), name
