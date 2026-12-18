from __future__ import annotations

import logging
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from sqlalchemy.exc import SQLAlchemyError

logger = logging.getLogger(__name__)


class AppError(Exception):
    def __init__(self, status: int, code: str, message: str, details=None):
        self.status = status
        self.code = code
        self.message = message
        self.details = details
        super().__init__(message)


def _envelope(status: int, code: str, message: str, request_id: str, details=None):
    return JSONResponse(
        status_code=status,
        content={
            "error": {
                "code": code,
                "message": message,
                "request_id": request_id,
                "details": details,
            }
        },
    )


def _get_request_id(request: Request) -> str:
    return getattr(request.state, "request_id", uuid.uuid4().hex)


async def app_error_handler(request: Request, exc: AppError):
    rid = _get_request_id(request)
    logger.warning("AppError %s %s request_id=%s", exc.status, exc.code, rid)
    return _envelope(exc.status, exc.code, exc.message, rid, exc.details)


async def validation_error_handler(request: Request, exc: RequestValidationError):
    rid = _get_request_id(request)
    details = [
        {"field": ".".join(str(l) for l in e["loc"]), "message": e["msg"]}
        for e in exc.errors()
    ]
    return _envelope(422, "VALIDATION_ERROR", "Request validation failed", rid, details)


async def http_error_handler(request: Request, exc: StarletteHTTPException):
    rid = _get_request_id(request)
    code = {
        404: "NOT_FOUND",
        405: "METHOD_NOT_ALLOWED",
        413: "PAYLOAD_TOO_LARGE",
        429: "RATE_LIMITED",
    }.get(exc.status_code, "HTTP_ERROR")
    message = exc.detail if isinstance(exc.detail, str) else "Request error"
    return _envelope(exc.status_code, code, message, rid)


async def sqlalchemy_error_handler(request: Request, exc: SQLAlchemyError):
    rid = _get_request_id(request)
    logger.exception("Database error request_id=%s", rid)
    return _envelope(500, "INTERNAL_ERROR", "An internal error occurred", rid)


async def generic_error_handler(request: Request, exc: Exception):
    rid = _get_request_id(request)
    logger.exception("Unhandled exception request_id=%s", rid)
    return _envelope(500, "INTERNAL_ERROR", "An internal error occurred", rid)


def register_exception_handlers(app: FastAPI):
    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_error_handler)
    app.add_exception_handler(SQLAlchemyError, sqlalchemy_error_handler)
    app.add_exception_handler(Exception, generic_error_handler)
