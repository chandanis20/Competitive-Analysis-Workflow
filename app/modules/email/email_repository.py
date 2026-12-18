from __future__ import annotations

import uuid as uuid_mod
from datetime import datetime

from sqlalchemy.orm import Session

from app.modules.email.email_model import CustomerEmailConnection


def _to_uuid(val) -> uuid_mod.UUID:
    if isinstance(val, uuid_mod.UUID):
        return val
    return uuid_mod.UUID(str(val))


def find_active_by_customer(db: Session, customer_id) -> CustomerEmailConnection | None:
    """The caller's own connection. Every read goes through customer_id."""
    return (
        db.query(CustomerEmailConnection)
        .filter(
            CustomerEmailConnection.customer_id == _to_uuid(customer_id),
            CustomerEmailConnection.is_active.is_(True),
        )
        .order_by(CustomerEmailConnection.updated_at.desc())
        .first()
    )


def find_by_customer_and_sender(
    db: Session, customer_id, sender_email: str
) -> CustomerEmailConnection | None:
    return (
        db.query(CustomerEmailConnection)
        .filter(
            CustomerEmailConnection.customer_id == _to_uuid(customer_id),
            CustomerEmailConnection.sender_email == sender_email,
        )
        .first()
    )


def upsert_connection(
    db: Session,
    customer_id,
    provider: str,
    sender_email: str,
    access_token_enc: str,
    refresh_token_enc: str | None,
    token_expires_at: datetime | None,
    scopes: str | None,
) -> CustomerEmailConnection:
    existing = find_by_customer_and_sender(db, customer_id, sender_email)
    if existing is not None:
        existing.provider = provider
        existing.access_token_enc = access_token_enc
        # Google omits refresh_token on a re-consent it considers redundant.
        # Keeping the stored one beats overwriting it with None.
        if refresh_token_enc:
            existing.refresh_token_enc = refresh_token_enc
        existing.token_expires_at = token_expires_at
        existing.scopes = scopes
        existing.is_active = True
        existing.last_error = None
        db.flush()
        return existing

    conn = CustomerEmailConnection(
        customer_id=_to_uuid(customer_id),
        provider=provider,
        sender_email=sender_email,
        access_token_enc=access_token_enc,
        refresh_token_enc=refresh_token_enc,
        token_expires_at=token_expires_at,
        scopes=scopes,
        is_active=True,
    )
    db.add(conn)
    db.flush()
    return conn


def update_access_token(
    db: Session,
    connection_id,
    access_token_enc: str,
    token_expires_at: datetime | None,
) -> None:
    conn = (
        db.query(CustomerEmailConnection)
        .filter(CustomerEmailConnection.id == _to_uuid(connection_id))
        .first()
    )
    if conn:
        conn.access_token_enc = access_token_enc
        conn.token_expires_at = token_expires_at
        db.flush()


def set_last_error(db: Session, connection_id, error: str | None) -> None:
    conn = (
        db.query(CustomerEmailConnection)
        .filter(CustomerEmailConnection.id == _to_uuid(connection_id))
        .first()
    )
    if conn:
        conn.last_error = error
        db.flush()


def deactivate_for_customer(db: Session, customer_id) -> int:
    rows = (
        db.query(CustomerEmailConnection)
        .filter(
            CustomerEmailConnection.customer_id == _to_uuid(customer_id),
            CustomerEmailConnection.is_active.is_(True),
        )
        .all()
    )
    for conn in rows:
        conn.is_active = False
    db.flush()
    return len(rows)
