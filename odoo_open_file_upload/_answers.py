"""What a bucket answers: its XML, its errors and its bytes, read with care.

Shared by ``bucket`` and ``zip_ranged``; ``BucketError`` is public as
``odoo_open_file_upload.BucketError``.
"""

from __future__ import annotations

import http.client
import urllib.request
import xml.etree.ElementTree as ET

REASONS = ("not_found", "denied", "refused", "unreachable", "bad_response", "misconfigured")
NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"

LOST = (OSError, http.client.HTTPException)
"""A connection that failed: ``IncompleteRead`` and ``BadStatusLine`` are no OSError."""


class BucketError(Exception):
    """A bucket request failed; ``reason`` is one of ``REASONS``."""

    def __init__(self, reason: str, detail: str = "") -> None:
        if reason not in REASONS:
            raise ValueError(f"unknown reason {reason!r}")
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # a signed request must not wander
        return None


def strip(tag: str) -> str:
    return tag[len(NS) :] if tag.startswith(NS) else tag


def find(node: ET.Element, name: str) -> ET.Element | None:
    for child in node:
        if strip(child.tag) == name:
            return child
    return None


def text(node: ET.Element, name: str) -> str:
    child = find(node, name)
    if child is None or child.text is None:
        raise BucketError("bad_response", f"missing <{name}>")
    return child.text


def xml(body: bytes) -> ET.Element:
    try:
        return ET.fromstring(body)
    except ET.ParseError as exc:
        raise BucketError("bad_response", f"xml: {exc}") from None


def error_detail(status: int, body: bytes) -> str:
    try:
        root = ET.fromstring(body)
        code = find(root, "Code")
        if code is not None and code.text:
            return f"{status} {code.text}"
    except ET.ParseError:
        pass
    return str(status)


def reason_for(status: int) -> str:
    if status == 404:
        return "not_found"
    if status in (401, 403):
        return "denied"
    if 400 <= status < 500:
        return "refused"
    return "bad_response"


def error_body(exc) -> bytes:
    """The body of an ``HTTPError``, or nothing when the connection broke in it."""
    try:
        return exc.read(64 * 1024)
    except LOST:
        return b""
    finally:
        exc.close()
