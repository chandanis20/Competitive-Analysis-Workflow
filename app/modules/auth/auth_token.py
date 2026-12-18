from __future__ import annotations

import hashlib
import secrets

from app.helper.compression import gzip_compress


def generate_refresh_token() -> str:
    raw = secrets.token_urlsafe(32)
    return gzip_compress(raw)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
