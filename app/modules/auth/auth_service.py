from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.config.config import get_settings
from app.middleware.exceptions import AppError
from app.modules.auth.auth_password import (
    hash_password, verify_password, dummy_verify,
    validate_password_strength, check_needs_rehash,
)
from app.modules.auth.auth_jwt import encode_token, build_access_claims
from app.modules.auth.auth_token import generate_refresh_token, hash_token
from app.modules.auth import auth_repository as repo
from app.modules.auth.auth_model import Customer

logger = logging.getLogger(__name__)

_GENERIC_401 = ("AUTH_INVALID_CREDENTIALS", "Invalid email or password")


def register(
    db: Session, email: str, password: str,
    company_name: str | None = None,
    ip: str | None = None, user_agent: str | None = None,
) -> dict:
    weakness = validate_password_strength(password)
    if weakness:
        raise AppError(400, "AUTH_WEAK_PASSWORD", weakness)
    existing = repo.find_customer_by_email(db, email)
    if existing is not None:
        raise AppError(409, "AUTH_EMAIL_EXISTS", "Email already registered")
    hashed = hash_password(password)
    customer = repo.create_customer(db, email, hashed, company_name)
    tokens = _issue_token_pair(db, customer, ip, user_agent)
    db.commit()
    return tokens


def login(db: Session, email: str, password: str, ip: str | None = None, user_agent: str | None = None) -> dict:
    settings = get_settings()
    customer = repo.find_customer_by_email(db, email)

    if customer is None:
        dummy_verify(password)
        raise AppError(401, *_GENERIC_401)

    now = datetime.now(timezone.utc)
    if customer.locked_until and customer.locked_until > now:
        dummy_verify(password)
        raise AppError(401, *_GENERIC_401)

    if not verify_password(customer.password_hash, password):
        repo.increment_failed_login(db, customer)
        if customer.failed_login_count >= settings.AUTH_MAX_FAILED_LOGINS:
            lock_until = now + timedelta(minutes=settings.AUTH_LOCKOUT_MINUTES)
            repo.lock_customer(db, customer, lock_until)
            logger.warning("Account locked customer_id=%s failed_count=%d", customer.id, customer.failed_login_count)
        db.commit()
        raise AppError(401, *_GENERIC_401)

    if check_needs_rehash(customer.password_hash):
        repo.update_password(db, customer, hash_password(password))

    repo.reset_failed_login(db, customer)
    tokens = _issue_token_pair(db, customer, ip, user_agent)
    db.commit()
    return tokens


def refresh(db: Session, raw_token: str, ip: str | None = None, user_agent: str | None = None) -> dict:
    token_hash_val = hash_token(raw_token)
    rt = repo.find_refresh_token_by_hash(db, token_hash_val)

    if rt is None:
        raise AppError(401, "AUTH_TOKEN_INVALID", "Invalid refresh token")

    now = datetime.now(timezone.utc)

    if rt.used_at is not None or rt.revoked_at is not None:
        repo.revoke_family(db, str(rt.family_id), "reuse_detected")
        customer = repo.find_customer_by_id(db, str(rt.customer_id))
        if customer:
            repo.bump_token_version(db, customer)
        db.commit()
        logger.warning("Refresh token reuse detected family_id=%s customer_id=%s", rt.family_id, rt.customer_id)
        raise AppError(401, "AUTH_REFRESH_REUSE_DETECTED", "Refresh token reuse detected - all sessions revoked")

    expires_at = rt.expires_at.replace(tzinfo=timezone.utc) if rt.expires_at.tzinfo is None else rt.expires_at
    family_expires = rt.family_expires_at.replace(tzinfo=timezone.utc) if rt.family_expires_at.tzinfo is None else rt.family_expires_at
    if expires_at < now or family_expires < now:
        repo.revoke_refresh_token(db, rt, "expired")
        db.commit()
        raise AppError(401, "AUTH_TOKEN_EXPIRED", "Refresh token expired")

    customer = repo.find_customer_by_id(db, str(rt.customer_id))
    if customer is None or not customer.is_active:
        raise AppError(401, "AUTH_TOKEN_INVALID", "Invalid refresh token")

    repo.mark_refresh_token_used(db, rt)
    tokens = _issue_token_pair(
        db, customer, ip, user_agent,
        family_id=str(rt.family_id),
        family_expires_at=rt.family_expires_at,
        parent_id=str(rt.id),
    )
    db.commit()
    return tokens


def logout(db: Session, raw_token: str) -> None:
    token_hash_val = hash_token(raw_token)
    rt = repo.find_refresh_token_by_hash(db, token_hash_val)
    if rt:
        repo.revoke_family(db, str(rt.family_id), "logout")
        db.commit()


def get_me(customer: Customer) -> dict:
    return {
        "id": str(customer.id),
        "email": customer.email,
        "company_name": customer.company_name,
        "is_active": customer.is_active,
    }


def _issue_token_pair(
    db: Session, customer: Customer, ip, user_agent,
    family_id=None, family_expires_at=None, parent_id=None,
) -> dict:
    settings = get_settings()
    now = datetime.now(timezone.utc)

    if family_id is None:
        family_id = str(uuid.uuid4())
    if family_expires_at is None:
        family_expires_at = now + timedelta(seconds=settings.AUTH_REFRESH_TOKEN_TTL)

    raw_refresh = generate_refresh_token()
    refresh_hash = hash_token(raw_refresh)

    repo.create_refresh_token(
        db,
        customer_id=str(customer.id),
        token_hash=refresh_hash,
        family_id=family_id,
        expires_at=now + timedelta(seconds=settings.AUTH_REFRESH_TOKEN_TTL),
        family_expires_at=family_expires_at,
        parent_id=parent_id,
        ip=ip,
        user_agent=user_agent,
    )

    access_claims = build_access_claims(
        customer_id=str(customer.id),
        token_version=customer.token_version,
        family_id=family_id,
    )
    access_token = encode_token(access_claims)

    return {
        "access_token": access_token,
        "refresh_token": raw_refresh,
        "token_type": "bearer",
        "expires_in": settings.AUTH_ACCESS_TOKEN_TTL,
    }
