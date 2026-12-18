from __future__ import annotations

import uuid

from starlette.requests import Request
from starlette.responses import Response


async def request_id_middleware(request: Request, call_next):
    request_id = uuid.uuid4().hex
    request.state.request_id = request_id
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    return response


async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    if request.url.path.startswith("/api/auth"):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
    return response


MAX_BODY_BYTES = 4_194_304


async def body_size_limit_middleware(request: Request, call_next):
    content_length = request.headers.get("content-length")
    if content_length and int(content_length) > MAX_BODY_BYTES:
        return Response(
            status_code=413,
            content='{"error":{"code":"PAYLOAD_TOO_LARGE","message":"Request body too large"}}',
            media_type="application/json",
        )
    return await call_next(request)
