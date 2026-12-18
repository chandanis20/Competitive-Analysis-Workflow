"""Google OAuth plumbing: signed state, consent URL, token exchange, refresh.

Nothing here touches the database, and nothing here logs a token or a code.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx

from app.config.config import get_settings

logger = logging.getLogger(__name__)

AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
# OpenID Connect, not Gmail: this reveals the signed-in address and nothing
# about the mailbox. Gmail's own users.getProfile is deliberately NOT used —
# it requires gmail.readonly/modify/metadata/compose, and adding a mail-read
# scope merely to learn an address would be a poor trade.
USERINFO_ENDPOINT = "https://openidconnect.googleapis.com/v1/userinfo"

# Mail access is send-only. `openid email` adds just the address, so a leaked
# token still cannot read a single message.
SCOPES = [
    "openid",
    "email",
    "https://www.googleapis.com/auth/gmail.send",
]


class OAuthError(RuntimeError):
    """Google refused, or answered something unusable."""


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _b64url_decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _state_secret() -> bytes:
    # Derived from the JWT secret rather than sharing it directly, so a state
    # value can never be mistaken for, or replayed as, an auth token.
    base = get_settings().AUTH_JWT_SECRET.get_secret_value().encode()
    return hashlib.sha256(b"email-oauth-state:" + base).digest()


def build_state(customer_id: str) -> str:
    """Bind the consent round trip to one customer, for a short window.

    Google calls /callback unauthenticated, so this is the only thing standing
    between a stray callback and a mailbox being attached to the wrong account.
    """
    settings = get_settings()
    exp = int(time.time()) + settings.EMAIL_OAUTH_STATE_TTL
    nonce = secrets.token_urlsafe(16)
    payload = f"{customer_id}:{nonce}:{exp}"
    sig = hmac.new(_state_secret(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{_b64url_encode(payload.encode())}.{sig}"


def parse_state(state: str | None) -> str:
    """Return the customer_id, or raise. Never trusts the payload before the MAC."""
    if not state or "." not in state:
        raise OAuthError("Missing or malformed state")

    encoded, _, provided_sig = state.partition(".")
    try:
        payload = _b64url_decode(encoded).decode()
    except Exception as exc:
        raise OAuthError("Malformed state") from exc

    expected_sig = hmac.new(_state_secret(), payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_sig, provided_sig):
        raise OAuthError("State signature does not verify")

    parts = payload.split(":")
    if len(parts) != 3:
        raise OAuthError("Malformed state payload")

    customer_id, _nonce, exp_raw = parts
    try:
        exp = int(exp_raw)
    except ValueError as exc:
        raise OAuthError("Malformed state expiry") from exc

    if exp < int(time.time()):
        raise OAuthError("State has expired — start the connection again")

    return customer_id


def build_authorization_url(customer_id: str) -> tuple[str, int]:
    settings = get_settings()
    params = {
        "client_id": settings.GOOGLE_CLIENT_ID,
        "redirect_uri": settings.GOOGLE_REDIRECT_URI,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": build_state(customer_id),
    }
    return f"{AUTH_ENDPOINT}?{urlencode(params)}", settings.EMAIL_OAUTH_STATE_TTL


def _expiry_from(expires_in) -> datetime | None:
    try:
        seconds = int(expires_in)
    except (TypeError, ValueError):
        return None
    # A minute of headroom, so a token never expires mid-send.
    return datetime.now(timezone.utc) + timedelta(seconds=max(seconds - 60, 0))


def exchange_code(code: str) -> dict:
    """Swap the one-time code for tokens. Returns plaintext — encrypt before storing."""
    settings = get_settings()
    data = {
        "code": code,
        "client_id": settings.GOOGLE_CLIENT_ID,
        "client_secret": settings.GOOGLE_CLIENT_SECRET.get_secret_value(),
        "redirect_uri": settings.GOOGLE_REDIRECT_URI,
        "grant_type": "authorization_code",
    }
    try:
        resp = httpx.post(data=data, url=TOKEN_ENDPOINT, timeout=settings.EMAIL_TIMEOUT_SECONDS)
    except httpx.HTTPError as exc:
        raise OAuthError(f"Could not reach Google's token endpoint: {exc}") from exc

    if resp.status_code != 200:
        # Google's body echoes error + error_description but never the secret.
        raise OAuthError(f"Token exchange failed ({resp.status_code}): {resp.text[:300]}")

    body = resp.json()
    if not body.get("access_token"):
        raise OAuthError("Token exchange returned no access_token")

    return {
        "access_token": body["access_token"],
        "refresh_token": body.get("refresh_token"),
        "expires_at": _expiry_from(body.get("expires_in")),
        "scopes": body.get("scope"),
    }


def refresh_access_token(refresh_token: str) -> dict:
    settings = get_settings()
    data = {
        "refresh_token": refresh_token,
        "client_id": settings.GOOGLE_CLIENT_ID,
        "client_secret": settings.GOOGLE_CLIENT_SECRET.get_secret_value(),
        "grant_type": "refresh_token",
    }
    try:
        resp = httpx.post(data=data, url=TOKEN_ENDPOINT, timeout=settings.EMAIL_TIMEOUT_SECONDS)
    except httpx.HTTPError as exc:
        raise OAuthError(f"Could not reach Google's token endpoint: {exc}") from exc

    if resp.status_code != 200:
        raise OAuthError(f"Token refresh failed ({resp.status_code}): {resp.text[:300]}")

    body = resp.json()
    if not body.get("access_token"):
        raise OAuthError("Token refresh returned no access_token")

    return {
        "access_token": body["access_token"],
        "expires_at": _expiry_from(body.get("expires_in")),
        "scopes": body.get("scope"),
    }


def fetch_sender_email(access_token: str) -> str:
    """Ask Google who this token belongs to.

    The address is read from the grant, never taken from anything the caller
    typed — otherwise a customer could claim to be sending as someone else.
    """
    settings = get_settings()
    try:
        resp = httpx.get(
            USERINFO_ENDPOINT,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=settings.EMAIL_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        raise OAuthError(f"Could not reach Google to identify the account: {exc}") from exc

    if resp.status_code != 200:
        raise OAuthError(
            f"Account lookup failed ({resp.status_code}): {resp.text[:200]} — "
            "the grant may be missing the 'openid email' scopes"
        )

    body = resp.json() or {}
    address = body.get("email")
    if not address:
        raise OAuthError("Google returned no email address for this grant")
    if body.get("email_verified") is False:
        raise OAuthError(f"Google reports {address} as unverified — refusing to send from it")
    return address
