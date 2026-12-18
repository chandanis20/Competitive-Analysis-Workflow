from __future__ import annotations

import hashlib
import hmac

from app.config.config import get_settings


def sign(raw_body: bytes) -> str:
    secret = get_settings().N8N_CALLBACK_SECRET.get_secret_value().encode()
    return hmac.new(secret, raw_body, hashlib.sha256).hexdigest()


def verify(raw_body: bytes, provided: str | None) -> bool:
    if not provided or not provided.strip():
        return False
    try:
        expected = sign(raw_body)
    except Exception:
        return False
    return hmac.compare_digest(expected, provided.strip())


def verify_token(provided: str | None) -> bool:
    """Check the static X-Callback-Token n8n sends on the callback.

    Weaker than `verify`: it proves the caller knows the secret, not that the body
    is untouched. It exists because signing the exact bytes of an outgoing request
    from inside an n8n workflow needs a crypto module the Code node does not have,
    and a Header Auth credential does not.

    Fails closed when no token is configured. A deployment that forgets the setting
    then refuses every callback, which is noisy and recoverable; the alternative --
    treating "unset" as "allow anyone" -- is neither.
    """
    if not provided or not provided.strip():
        return False
    configured = get_settings().N8N_CALLBACK_TOKEN
    if configured is None:
        return False
    expected = configured.get_secret_value().strip()
    if not expected:
        return False
    return hmac.compare_digest(expected, provided.strip())
