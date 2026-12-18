from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Request
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.helper.database import get_db
from app.middleware.exceptions import AppError
from app.middleware.rate_limit import limiter
from app.modules.analysis import analysis_service as service
from app.modules.analysis.analysis_schema import N8nCallbackRequest
from app.modules.analysis.analysis_signature import verify, verify_token

router = APIRouter()


@router.post("/n8n-callback")
@limiter.limit("60/minute")
async def n8n_callback(
    request: Request,
    db: Session = Depends(get_db),
):
    raw_body = await request.body()
    signature = request.headers.get("X-Signature")
    token = request.headers.get("X-Callback-Token")
    if not (verify_token(token) or verify(raw_body, signature)):
        raise AppError(
            401,
            "CALLBACK_SIGNATURE_INVALID",
            "Callback requires a valid X-Callback-Token or X-Signature",
        )

    try:
        data = json.loads(raw_body)
    except (json.JSONDecodeError, ValueError):
        raise AppError(400, "INVALID_PAYLOAD", "Request body is not valid JSON")

    if not isinstance(data, dict):
        raise AppError(400, "INVALID_PAYLOAD", "Request body must be a JSON object")

    try:
        payload = N8nCallbackRequest(**data)
    except ValidationError:
        raise AppError(400, "INVALID_PAYLOAD", "Callback payload does not match the expected schema")

    result = service.handle_callback(db, raw_body, signature, payload, token=token)
    return result


@router.post("/expire-stale")
@limiter.limit("10/minute")
async def expire_stale(
    request: Request,
    db: Session = Depends(get_db),
):
    raw_body = await request.body()
    signature = request.headers.get("X-Signature")
    if not verify(raw_body, signature):
        raise AppError(401, "CALLBACK_SIGNATURE_INVALID", "Invalid callback signature")

    count = service.expire_stale_runs(db)
    return {"expired": count}
