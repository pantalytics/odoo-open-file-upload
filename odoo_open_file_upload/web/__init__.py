"""The drop zone's static files: Uppy (vendored, MIT), ``upload.js``, ``upload.css``."""

from __future__ import annotations

from pathlib import Path

__all__ = ["path"]


def path() -> Path:
    """The directory to serve, e.g. under ``/uploads/assets``."""
    return Path(__file__).resolve().parent
