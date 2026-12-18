from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.helper.database import get_db
from app.helper.dependencies import get_current_customer
from app.middleware.exceptions import AppError
from app.middleware.rate_limit import limiter
from app.modules.email import email_service as service
from app.modules.email.email_schema import (
    ConnectionStatusResponse,
    ConnectResponse,
    MessageResponse,
)

router = APIRouter()


@router.get("/connect", response_model=ConnectResponse)
def start_connect(customer=Depends(get_current_customer)):
    """Hand back the Google consent URL for this customer."""
    url, expires_in = service.start_connection(customer.id)
    return ConnectResponse(authorization_url=url, expires_in=expires_in)


@router.get("/callback", response_class=HTMLResponse)
@limiter.limit("20/minute")
def oauth_callback(
    request: Request,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    """Google's redirect target.

    No Authorization header reaches this route — the browser follows a redirect
    — so the customer is identified only by the HMAC-signed `state`.
    """
    if error:
        # The customer pressed Cancel, or Google refused the grant.
        return HTMLResponse(
            _page("Connection cancelled", f"Google reported: {error}"),
            status_code=400,
        )

    if not code:
        raise AppError(400, "EMAIL_CODE_MISSING", "Google did not return an authorization code")

    conn = service.complete_connection(db, code=code, state=state)
    return HTMLResponse(
        _page(
            "Email account connected",
            f"Reports will be sent from {conn.sender_email}. You can close this tab.",
        )
    )


@router.get("/status", response_model=ConnectionStatusResponse)
def connection_status(
    customer=Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    return ConnectionStatusResponse(**service.get_status(db, customer.id))


@router.delete("/disconnect", response_model=MessageResponse)
def disconnect(
    customer=Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    count = service.disconnect(db, customer.id)
    if count == 0:
        return MessageResponse(message="No email account was connected")
    return MessageResponse(message="Email account disconnected")


def _page(title: str, detail: str) -> str:
    """A minimal page for the browser that followed Google's redirect.

    Both values are produced here or read from the Google grant, never from
    free-form request input, and both are escaped regardless.
    """
    import html as html_mod

    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{html_mod.escape(title)}</title></head>"
        "<body style=\"font-family:system-ui,sans-serif;max-width:32rem;margin:4rem auto\">"
        f"<h1 style='font-size:1.25rem'>{html_mod.escape(title)}</h1>"
        f"<p style='color:#444'>{html_mod.escape(detail)}</p>"
        "</body></html>"
    )
