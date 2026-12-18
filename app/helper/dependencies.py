from __future__ import annotations

import logging
import uuid as uuid_mod

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.helper.database import get_db
from app.middleware.exceptions import AppError

logger = logging.getLogger(__name__)


def _extract_bearer(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise AppError(401, "AUTH_TOKEN_INVALID", "Missing or invalid authorization header")
    return auth[7:]


def get_current_customer(
    request: Request,
    db: Session = Depends(get_db),
):
    from app.modules.auth.auth_model import Customer
    from app.modules.auth.auth_jwt import decode_token, validate_access_claims

    token_str = _extract_bearer(request)

    try:
        claims = decode_token(token_str)
    except Exception:
        logger.debug("Token decrypt failed", exc_info=True)
        raise AppError(401, "AUTH_TOKEN_INVALID", "Invalid token")

    try:
        claims = validate_access_claims(claims)
    except ValueError:
        logger.debug("Token claims validation failed", exc_info=True)
        raise AppError(401, "AUTH_TOKEN_INVALID", "Invalid token")

    customer = db.query(Customer).filter(Customer.id == uuid_mod.UUID(claims["sub"])).first()
    if customer is None:
        raise AppError(401, "AUTH_TOKEN_INVALID", "Invalid token")

    if not customer.is_active:
        raise AppError(401, "AUTH_TOKEN_INVALID", "Invalid token")

    if claims["tv"] != customer.token_version:
        raise AppError(401, "AUTH_TOKEN_REVOKED", "Token has been revoked")

    request.state.customer = customer
    request.state.claims = claims
    return customer
