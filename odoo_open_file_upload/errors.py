# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""The one refusal this package raises, with the HTTP status it means."""

from __future__ import annotations


class UploadRefused(Exception):
    """An upload call that cannot be done, said in words a person can act on.

    ``status`` is what the signing routes answer with: 404 for a token that
    is expired or unknown, 413 for a cap, 400 for anything else.
    """

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status
