from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class ConnectResponse(BaseModel):
    """Where to send the customer to grant consent."""

    authorization_url: str
    expires_in: int


class ConnectionStatusResponse(BaseModel):
    """Deliberately carries no token, not even a truncated one."""

    connected: bool
    provider: str | None = None
    sender_email: str | None = None
    scopes: str | None = None
    token_expires_at: datetime | None = None
    connected_at: datetime | None = None
    last_error: str | None = None


class MessageResponse(BaseModel):
    message: str


class SendReportResponse(BaseModel):
    analysis_id: str
    email_status: str
    sender_email: str | None = None
    recipient_email: str | None = None
    provider_message_id: str | None = None
    email_error: str | None = None
