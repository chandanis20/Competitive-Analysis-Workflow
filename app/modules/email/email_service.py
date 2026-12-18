"""Email connection and delivery, scoped to one customer at a time.

Every function here takes the authenticated customer's id and reads only rows
that belong to it. Nothing accepts a customer id from a request body: that is
what keeps one customer from sending as another.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.config.config import get_settings
from app.helper.crypto import DecryptionFailed, EncryptionUnavailable, decrypt, encrypt
from app.middleware.exceptions import AppError
from app.modules.email import email_oauth, email_repository
from app.modules.email import email_provider_gmail
from app.modules.email.email_model import CustomerEmailConnection
from app.modules.email.email_provider_gmail import GmailSendError

logger = logging.getLogger(__name__)

PROVIDER_GMAIL = "gmail_oauth"


def _require_email_enabled() -> None:
    if not get_settings().email_enabled():
        raise AppError(
            503,
            "EMAIL_NOT_CONFIGURED",
            "Email delivery is not configured on this server",
        )


def start_connection(customer_id) -> tuple[str, int]:
    """Return the Google consent URL and how long its state stays valid."""
    _require_email_enabled()
    return email_oauth.build_authorization_url(str(customer_id))


def complete_connection(db: Session, code: str, state: str) -> CustomerEmailConnection:
    """Finish the consent round trip.

    The customer is taken from the signed state, never from a query parameter,
    so a forged callback cannot attach a Google account to someone else.
    """
    _require_email_enabled()

    try:
        customer_id = email_oauth.parse_state(state)
    except email_oauth.OAuthError as exc:
        raise AppError(400, "EMAIL_STATE_INVALID", str(exc)) from exc

    try:
        tokens = email_oauth.exchange_code(code)
        # Who the token actually belongs to, read from the grant itself.
        sender_email = email_oauth.fetch_sender_email(tokens["access_token"])
    except email_oauth.OAuthError as exc:
        raise AppError(502, "EMAIL_OAUTH_FAILED", str(exc)) from exc

    try:
        access_enc = encrypt(tokens["access_token"])
        refresh_enc = encrypt(tokens["refresh_token"]) if tokens.get("refresh_token") else None
    except EncryptionUnavailable as exc:
        raise AppError(503, "EMAIL_NOT_CONFIGURED", str(exc)) from exc

    conn = email_repository.upsert_connection(
        db,
        customer_id=customer_id,
        provider=PROVIDER_GMAIL,
        sender_email=sender_email,
        access_token_enc=access_enc,
        refresh_token_enc=refresh_enc,
        token_expires_at=tokens.get("expires_at"),
        scopes=tokens.get("scopes"),
    )
    db.commit()
    logger.info(
        "email_connected customer_id=%s sender=%s has_refresh=%s",
        customer_id,
        sender_email,
        bool(refresh_enc),
    )
    return conn


def get_status(db: Session, customer_id) -> dict:
    conn = email_repository.find_active_by_customer(db, customer_id)
    if conn is None:
        return {"connected": False}
    return {
        "connected": True,
        "provider": conn.provider,
        "sender_email": conn.sender_email,
        "scopes": conn.scopes,
        "token_expires_at": conn.token_expires_at,
        "connected_at": conn.created_at,
        "last_error": conn.last_error,
    }


def disconnect(db: Session, customer_id) -> int:
    count = email_repository.deactivate_for_customer(db, customer_id)
    db.commit()
    logger.info("email_disconnected customer_id=%s rows=%s", customer_id, count)
    return count


def _needs_refresh(conn: CustomerEmailConnection) -> bool:
    if conn.token_expires_at is None:
        return False
    expires = conn.token_expires_at
    if expires.tzinfo is None:
        # Postgres timestamptz always returns aware, so this is defensive rather
        # than required: it keeps the comparison correct for the in-memory SQLite
        # the tests use, and for any value written before the Postgres move.
        expires = expires.replace(tzinfo=timezone.utc)
    return expires <= datetime.now(timezone.utc) + timedelta(seconds=60)


def ensure_fresh_token(db: Session, conn: CustomerEmailConnection) -> str:
    """Return a usable access token, refreshing first when it is about to expire."""
    try:
        if not _needs_refresh(conn):
            return decrypt(conn.access_token_enc)
    except DecryptionFailed as exc:
        raise AppError(500, "EMAIL_CREDENTIAL_UNREADABLE", str(exc)) from exc

    if not conn.refresh_token_enc:
        raise AppError(
            409,
            "EMAIL_REAUTH_REQUIRED",
            "The stored access token has expired and there is no refresh token — reconnect the account",
        )

    try:
        refresh_token = decrypt(conn.refresh_token_enc)
    except DecryptionFailed as exc:
        raise AppError(500, "EMAIL_CREDENTIAL_UNREADABLE", str(exc)) from exc

    try:
        refreshed = email_oauth.refresh_access_token(refresh_token)
    except email_oauth.OAuthError as exc:
        # A refused refresh usually means the grant was revoked, or — in Google's
        # Testing mode — that the 7-day refresh token simply expired.
        email_repository.set_last_error(db, conn.id, str(exc))
        db.commit()
        raise AppError(
            409,
            "EMAIL_REAUTH_REQUIRED",
            f"Google would not refresh the credential — reconnect the account ({exc})",
        ) from exc

    access_token = refreshed["access_token"]
    email_repository.update_access_token(
        db,
        connection_id=conn.id,
        access_token_enc=encrypt(access_token),
        token_expires_at=refreshed.get("expires_at"),
    )
    db.commit()
    logger.info("email_token_refreshed connection_id=%s", conn.id)
    return access_token


def get_active_connection(db: Session, customer_id) -> CustomerEmailConnection:
    _require_email_enabled()
    conn = email_repository.find_active_by_customer(db, customer_id)
    if conn is None:
        raise AppError(
            409,
            "EMAIL_NOT_CONNECTED",
            "Connect an email account before sending a report",
        )
    return conn


def send_html(
    db: Session,
    *,
    customer_id,
    recipient_email: str,
    subject: str,
    html_body: str,
    attachment: tuple[bytes, str] | None = None,
) -> tuple[str, str]:
    """Send as the caller's own connected account. Returns (sender, message_id)."""
    conn = get_active_connection(db, customer_id)

    if recipient_email.strip().lower() == conn.sender_email.strip().lower():
        raise AppError(
            422,
            "EMAIL_RECIPIENT_SAME_AS_SENDER",
            "The report must go to a different address than the sending account",
        )

    access_token = ensure_fresh_token(db, conn)

    try:
        message_id = email_provider_gmail.send_html_email(
            access_token=access_token,
            sender=conn.sender_email,
            recipient=recipient_email,
            subject=subject,
            html_body=html_body,
            attachment=attachment,
        )
    except GmailSendError as exc:
        email_repository.set_last_error(db, conn.id, str(exc))
        db.commit()
        if exc.token_rejected:
            raise AppError(409, "EMAIL_REAUTH_REQUIRED", str(exc)) from exc
        raise AppError(502, "EMAIL_SEND_FAILED", str(exc)) from exc

    email_repository.set_last_error(db, conn.id, None)
    db.commit()
    return conn.sender_email, message_id
