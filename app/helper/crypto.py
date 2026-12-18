"""Symmetric encryption for credentials held at rest.

Only this module ever sees a plaintext OAuth token outside the moment it is
used. Nothing here logs, and callers must not log what they pass in or get back:
a database dump alone should not hand anyone a customer's mailbox.
"""
from __future__ import annotations

from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from app.config.config import get_settings


class EncryptionUnavailable(RuntimeError):
    """EMAIL_ENCRYPTION_KEY is missing, so nothing can be stored safely."""


class DecryptionFailed(RuntimeError):
    """Ciphertext did not decrypt — usually a rotated or mismatched key."""


@lru_cache(maxsize=1)
def _fernet() -> Fernet:
    key = get_settings().EMAIL_ENCRYPTION_KEY
    if key is None or not key.get_secret_value().strip():
        raise EncryptionUnavailable(
            "EMAIL_ENCRYPTION_KEY is not set — refusing to store a credential in plaintext"
        )
    return Fernet(key.get_secret_value().strip().encode())


def encrypt(plaintext: str) -> str:
    if plaintext is None:
        raise ValueError("Cannot encrypt None")
    return _fernet().encrypt(plaintext.encode()).decode()


def decrypt(ciphertext: str) -> str:
    if not ciphertext:
        raise DecryptionFailed("No ciphertext to decrypt")
    try:
        return _fernet().decrypt(ciphertext.encode()).decode()
    except InvalidToken as exc:
        # Deliberately says nothing about the value itself.
        raise DecryptionFailed(
            "Stored credential could not be decrypted — EMAIL_ENCRYPTION_KEY may have changed"
        ) from exc


def reset_cache() -> None:
    """Drop the cached Fernet. Tests change settings between cases."""
    _fernet.cache_clear()
