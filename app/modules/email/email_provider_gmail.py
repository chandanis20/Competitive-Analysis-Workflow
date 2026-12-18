"""Send one message through the Gmail API, as the customer who granted consent.

The access token arrives already decrypted and refreshed; this module does not
touch storage and does not log the token or the message body.
"""
from __future__ import annotations

import base64
import logging
from email.message import EmailMessage

import httpx

from app.config.config import get_settings

logger = logging.getLogger(__name__)

SEND_ENDPOINT = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"


class GmailSendError(RuntimeError):
    """Gmail refused the message. Carries a reason fit to store and show."""

    def __init__(self, message: str, *, token_rejected: bool = False) -> None:
        super().__init__(message)
        # Lets the caller tell "re-consent needed" apart from "try again later".
        self.token_rejected = token_rejected


def build_raw_message(
    sender: str,
    recipient: str,
    subject: str,
    html_body: str,
    attachment: tuple[bytes, str] | None = None,
) -> str:
    """Build an RFC 5322 message and base64url it the way Gmail wants.

    A plain-text alternative goes first so clients that refuse HTML still show
    something, and the HTML is attached as the richer alternative. An optional
    `(data, filename)` PDF is added last; EmailMessage then restructures the
    whole thing into multipart/mixed by itself, so no MIME is assembled here.
    """
    message = EmailMessage()
    message["To"] = recipient
    message["From"] = sender
    message["Subject"] = subject
    message.set_content(
        "This report is formatted as HTML. "
        "If you are reading this line, your mail client did not render it."
    )
    message.add_alternative(html_body, subtype="html")

    if attachment is not None:
        data, filename = attachment
        message.add_attachment(
            data, maintype="application", subtype="pdf", filename=filename
        )

    return base64.urlsafe_b64encode(message.as_bytes()).decode()


def send_html_email(
    *,
    access_token: str,
    sender: str,
    recipient: str,
    subject: str,
    html_body: str,
    attachment: tuple[bytes, str] | None = None,
) -> str:
    """Send, and return Gmail's message id."""
    settings = get_settings()
    raw = build_raw_message(sender, recipient, subject, html_body, attachment)

    try:
        resp = httpx.post(
            SEND_ENDPOINT,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
            },
            json={"raw": raw},
            timeout=settings.EMAIL_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        raise GmailSendError(f"Could not reach Gmail: {exc}") from exc

    if resp.status_code in (401, 403):
        raise GmailSendError(
            f"Gmail rejected the credential ({resp.status_code}) — "
            "the customer needs to reconnect their account",
            token_rejected=True,
        )

    if resp.status_code != 200:
        raise GmailSendError(f"Gmail refused the message ({resp.status_code}): {resp.text[:300]}")

    message_id = (resp.json() or {}).get("id")
    if not message_id:
        raise GmailSendError("Gmail accepted the request but returned no message id")

    logger.info("gmail_send_ok message_id=%s", message_id)
    return message_id
