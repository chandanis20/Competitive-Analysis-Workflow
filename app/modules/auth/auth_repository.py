from __future__ import annotations

import uuid as uuid_mod
from datetime import datetime, timezone

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.modules.auth.auth_model import Customer, RefreshToken


def _to_uuid(val) -> uuid_mod.UUID:
    if isinstance(val, uuid_mod.UUID):
        return val
    return uuid_mod.UUID(str(val))


# --- Customer queries ---

def find_customer_by_email(db: Session, email: str) -> Customer | None:
    return db.query(Customer).filter(Customer.email == email).first()


def find_customer_by_id(db: Session, customer_id) -> Customer | None:
    return db.query(Customer).filter(Customer.id == _to_uuid(customer_id)).first()


def create_customer(db: Session, email: str, password_hash: str, company_name: str | None = None) -> Customer:
    customer = Customer(email=email, password_hash=password_hash, company_name=company_name)
    db.add(customer)
    db.flush()
    return customer


def increment_failed_login(db: Session, customer: Customer) -> None:
    customer.failed_login_count += 1
    customer.last_failed_login_at = datetime.now(timezone.utc)
    db.flush()


def reset_failed_login(db: Session, customer: Customer) -> None:
    customer.failed_login_count = 0
    customer.last_failed_login_at = None
    customer.locked_until = None
    db.flush()


def lock_customer(db: Session, customer: Customer, locked_until: datetime) -> None:
    customer.locked_until = locked_until
    db.flush()


def update_password(db: Session, customer: Customer, new_hash: str) -> None:
    customer.password_hash = new_hash
    customer.updated_at = datetime.now(timezone.utc)
    db.flush()


def bump_token_version(db: Session, customer: Customer) -> int:
    customer.token_version += 1
    db.flush()
    return customer.token_version


# --- Refresh token queries ---

def find_refresh_token_by_hash(db: Session, token_hash: str) -> RefreshToken | None:
    return (
        db.query(RefreshToken)
        .filter(RefreshToken.token_hash == token_hash)
        .with_for_update()
        .first()
    )


def create_refresh_token(
    db: Session, customer_id, token_hash: str, family_id,
    expires_at: datetime, family_expires_at: datetime,
    parent_id=None, ip: str | None = None, user_agent: str | None = None,
) -> RefreshToken:
    rt = RefreshToken(
        customer_id=_to_uuid(customer_id),
        token_hash=token_hash,
        family_id=_to_uuid(family_id),
        parent_id=_to_uuid(parent_id) if parent_id else None,
        expires_at=expires_at,
        family_expires_at=family_expires_at,
        created_ip=ip,
        created_user_agent=user_agent,
    )
    db.add(rt)
    db.flush()
    return rt


def mark_refresh_token_used(db: Session, rt: RefreshToken) -> None:
    rt.used_at = datetime.now(timezone.utc)
    db.flush()


def revoke_refresh_token(db: Session, rt: RefreshToken, reason: str) -> None:
    rt.revoked_at = datetime.now(timezone.utc)
    rt.revoked_reason = reason
    db.flush()


def revoke_family(db: Session, family_id, reason: str) -> int:
    now = datetime.now(timezone.utc)
    result = db.execute(
        update(RefreshToken)
        .where(RefreshToken.family_id == _to_uuid(family_id), RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now, revoked_reason=reason)
    )
    db.flush()
    return result.rowcount


