from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean, Column, DateTime, ForeignKey, Index, String, Text, Uuid,
)
from sqlalchemy.orm import relationship

from app.helper.database import Base


def _utcnow():
    return datetime.now(timezone.utc)


class CustomerEmailConnection(Base):
    """One customer's own sending account.

    The tokens are stored as ciphertext and never as plaintext, and the row is
    always reached through customer_id, so the sender for an analysis can only
    ever be the account belonging to the authenticated caller.
    """

    __tablename__ = "email_connections"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    customer_id = Column(
        Uuid, ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True
    )

    provider = Column(String(30), nullable=False, default="gmail_oauth")
    sender_email = Column(String(320), nullable=False)

    # Ciphertext only. See app/helper/crypto.py — nothing else decrypts these.
    access_token_enc = Column(Text, nullable=False)
    refresh_token_enc = Column(Text, nullable=True)
    token_expires_at = Column(DateTime(timezone=True), nullable=True)
    scopes = Column(String(500), nullable=True)

    is_active = Column(Boolean, nullable=False, default=True)
    last_error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)

    customer = relationship("Customer", backref="email_connections")

    __table_args__ = (
        # Reconnecting the same mailbox updates the row rather than piling up copies.
        Index("ux_email_connections_customer_sender", "customer_id", "sender_email", unique=True),
    )
