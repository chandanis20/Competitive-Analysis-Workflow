"""Phase 5 — customer-owned email. Hermetic: every Google call is mocked.

Nothing here reaches the network, and no real credential is used.
"""
import warnings
warnings.filterwarnings("ignore")

import base64
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.testclient import TestClient

import app.config.config as cfg

TEST_KEY = Fernet.generate_key().decode()
CLIENT_ID = "test-client-id.apps.googleusercontent.com"
CLIENT_SECRET = "test-client-secret"
REDIRECT_URI = "http://127.0.0.1:8082/api/email/callback"


# The callback now requires X-Callback-Token (or a valid X-Signature). The test
# client sends this by default so the dozen existing callback posts keep working;
# the tests that assert a 401 build their own client without it.
CALLBACK_TOKEN = "t" * 64


@pytest.fixture(autouse=True)
def reset_settings():
    cfg.settings = None
    from app.helper import crypto
    crypto.reset_cache()
    from app.middleware.rate_limit import limiter
    if hasattr(limiter, "_storage") and hasattr(limiter._storage, "storage"):
        limiter._storage.storage.clear()
    yield
    cfg.settings = None
    crypto.reset_cache()


@pytest.fixture
def client():
    import os
    os.environ["N8N_WEBHOOK_URL"] = ""
    os.environ["N8N_CALLBACK_TOKEN"] = CALLBACK_TOKEN
    os.environ["GOOGLE_CLIENT_ID"] = CLIENT_ID
    os.environ["GOOGLE_CLIENT_SECRET"] = CLIENT_SECRET
    os.environ["GOOGLE_REDIRECT_URI"] = REDIRECT_URI
    os.environ["EMAIL_ENCRYPTION_KEY"] = TEST_KEY
    cfg.settings = None

    from app.modules.auth.auth_model import Customer, RefreshToken  # noqa: F401
    from app.modules.analysis.analysis_model import Analysis, AnalysisReport  # noqa: F401
    from app.modules.email.email_model import CustomerEmailConnection  # noqa: F401
    from app.helper.database import Base, get_db
    from app.helper import crypto
    from app.main import app

    crypto.reset_cache()

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        echo=False,
    )
    for table in Base.metadata.tables.values():
        to_remove = [
            idx for idx in table.indexes
            if idx.dialect_options.get("postgresql", {}).get("where") is not None
        ]
        for idx in to_remove:
            table.indexes.discard(idx)
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, expire_on_commit=False)

    def override_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_db
    yield TestClient(
        app,
        raise_server_exceptions=False,
        headers={"X-Callback-Token": CALLBACK_TOKEN},
    ), TestSession
    app.dependency_overrides.clear()
    for key in (
        "N8N_WEBHOOK_URL",
        "GOOGLE_CLIENT_ID",
        "GOOGLE_CLIENT_SECRET",
        "GOOGLE_REDIRECT_URI",
        "EMAIL_ENCRYPTION_KEY",
    ):
        os.environ.pop(key, None)


def _register(c, email="owner@test.com"):
    r = c.post("/api/auth/register", json={"email": email, "password": "SuperSecure1234!"})
    assert r.status_code == 201, r.text
    return r.json()["access_token"]


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _connect(c, token, sender="sender@gmail.com", refresh="refresh-token-1"):
    """Walk the real consent flow with Google's two HTTP calls mocked."""
    r = c.get("/api/email/connect", headers=_auth(token))
    assert r.status_code == 200, r.text
    state = r.json()["authorization_url"].split("state=")[1].split("&")[0]

    tokens = {"access_token": "access-token-1", "expires_at": None, "scopes": "gmail.send"}
    if refresh:
        tokens["refresh_token"] = refresh

    with patch("app.modules.email.email_oauth.exchange_code", return_value=tokens), \
         patch("app.modules.email.email_oauth.fetch_sender_email", return_value=sender):
        cb = c.get(f"/api/email/callback?code=fake-code&state={state}")
    assert cb.status_code == 200, cb.text
    return cb


# ---------------------------------------------------------------- connection


def test_connect_returns_google_consent_url(client):
    c, _ = client
    token = _register(c)
    r = c.get("/api/email/connect", headers=_auth(token))
    assert r.status_code == 200
    url = r.json()["authorization_url"]
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    # offline + consent together are what produce a refresh token.
    assert "access_type=offline" in url
    assert "prompt=consent" in url
    assert "gmail.send" in url
    # Mail access is send-only; openid+email add the address and nothing more.
    assert "openid" in url and "email" in url
    for forbidden in ("gmail.readonly", "gmail.modify", "gmail.metadata",
                      "gmail.compose", "mail.google.com"):
        assert forbidden not in url, f"{forbidden} must never be requested"


def test_connect_requires_authentication(client):
    c, _ = client
    assert c.get("/api/email/connect").status_code == 401


def test_callback_stores_encrypted_tokens(client):
    c, Session = client
    token = _register(c)
    _connect(c, token)

    from app.modules.email.email_model import CustomerEmailConnection
    db = Session()
    row = db.query(CustomerEmailConnection).one()
    # A database dump alone must not hand anyone the mailbox.
    assert row.access_token_enc != "access-token-1"
    assert "access-token-1" not in row.access_token_enc
    assert row.refresh_token_enc and "refresh-token-1" not in row.refresh_token_enc
    assert Fernet(TEST_KEY.encode()).decrypt(row.access_token_enc.encode()).decode() == "access-token-1"
    db.close()


def test_callback_rejects_forged_state(client):
    """The whole point of signing state: a forged callback attaches nothing."""
    c, Session = client
    _register(c)
    r = c.get("/api/email/callback?code=fake-code&state=bm90LXNpZ25lZA.deadbeef")
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "EMAIL_STATE_INVALID"

    from app.modules.email.email_model import CustomerEmailConnection
    db = Session()
    assert db.query(CustomerEmailConnection).count() == 0
    db.close()


def test_callback_rejects_expired_state(client):
    c, _ = client
    token = _register(c)
    r = c.get("/api/email/connect", headers=_auth(token))
    state = r.json()["authorization_url"].split("state=")[1].split("&")[0]

    # Jump past the TTL rather than sleep through it.
    import time as time_mod
    with patch("app.modules.email.email_oauth.time.time", return_value=time_mod.time() + 10_000):
        cb = c.get(f"/api/email/callback?code=fake-code&state={state}")
    assert cb.status_code == 400
    assert cb.json()["error"]["code"] == "EMAIL_STATE_INVALID"


def test_status_reports_connection_without_leaking_tokens(client):
    c, _ = client
    token = _register(c)
    _connect(c, token, sender="alice@gmail.com")

    r = c.get("/api/email/status", headers=_auth(token))
    assert r.status_code == 200
    body = r.json()
    assert body["connected"] is True
    assert body["sender_email"] == "alice@gmail.com"
    # No token field of any kind, truncated or otherwise.
    assert "access_token" not in json.dumps(body)
    assert "refresh_token" not in json.dumps(body)


def test_status_is_per_customer(client):
    """Customer B must not see — or inherit — customer A's connection."""
    c, _ = client
    token_a = _register(c, "a@test.com")
    _connect(c, token_a, sender="a-sender@gmail.com")

    token_b = _register(c, "b@test.com")
    r = c.get("/api/email/status", headers=_auth(token_b))
    assert r.json()["connected"] is False


def test_disconnect_deactivates(client):
    c, _ = client
    token = _register(c)
    _connect(c, token)
    assert c.delete("/api/email/disconnect", headers=_auth(token)).status_code == 200
    assert c.get("/api/email/status", headers=_auth(token)).json()["connected"] is False


# -------------------------------------------------------------------- send


ANALYSIS_BODY = {
    "company_name": "Acme Corp",
    "company_website": "https://acme.com",
    "competitor_1_name": "RivalX",
    "competitor_1_website": "https://rivalx.com",
    "competitor_2_name": "CompeteY",
    "competitor_2_website": "https://competey.com",
    "recipient_email": "manager@acme.com",
}


def _claim(value="stub", support="sourced", urls=None):
    return {"value": value, "support": support, "source_urls": urls or []}


def _company(name, role):
    return {
        "name": name, "role": role,
        "profile": _claim(), "target_customer": _claim(),
        "key_features": [_claim("feature one")],
        "pricing": _claim("not published", "not_found"),
        "positioning": _claim(), "go_to_market": _claim(),
        "strengths": ["fast"], "weaknesses": ["narrow"],
    }


REPORT = {
    "executive_summary": "stub", "company_overview": "stub",
    "competitor_analysis": "stub", "market_positioning": "stub",
    "key_differentiators": "stub",
    "strengths_weaknesses": "stub", "opportunities_threats": "stub",
    "recommendations": "stub",
    "comparison": [
        _company("Acme Corp", "customer"),
        _company("RivalX", "competitor"),
        _company("CompeteY", "competitor"),
    ],
}


def _completed_analysis(c, token):
    """Create an analysis and drive it to completed through the callback."""
    r = c.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token))
    analysis_id = r.json()["id"]
    cb = c.post(
        "/api/webhook/n8n-callback",
        json={
            "analysis_id": analysis_id,
            "status": "completed",
            "report": {"report_json": REPORT, "sources": [{"url": "https://acme.com"}]},
        },
    )
    assert cb.status_code == 200, cb.text
    return analysis_id


def test_send_uses_the_customers_own_connected_account(client):
    c, _ = client
    token = _register(c)
    _connect(c, token, sender="sender@gmail.com")
    analysis_id = _completed_analysis(c, token)

    with patch(
        "app.modules.email.email_provider_gmail.send_html_email", return_value="msg-123"
    ) as mock_send:
        r = c.post(f"/api/analyses/{analysis_id}/send", headers=_auth(token))

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["email_status"] == "sent"
    assert body["sender_email"] == "sender@gmail.com"
    assert body["recipient_email"] == "manager@acme.com"
    assert body["provider_message_id"] == "msg-123"

    kwargs = mock_send.call_args.kwargs
    assert kwargs["sender"] == "sender@gmail.com"
    assert kwargs["recipient"] == "manager@acme.com"
    assert kwargs["access_token"] == "access-token-1"


def test_two_customers_send_from_their_own_addresses(client):
    """Requirement 7's core claim: the From header follows the customer."""
    c, _ = client
    token_a = _register(c, "a@test.com")
    _connect(c, token_a, sender="a-sender@gmail.com")
    analysis_a = _completed_analysis(c, token_a)

    token_b = _register(c, "b@test.com")
    _connect(c, token_b, sender="b-sender@gmail.com")
    analysis_b = _completed_analysis(c, token_b)

    senders = []
    with patch(
        "app.modules.email.email_provider_gmail.send_html_email", return_value="msg"
    ) as mock_send:
        c.post(f"/api/analyses/{analysis_a}/send", headers=_auth(token_a))
        senders.append(mock_send.call_args.kwargs["sender"])
        c.post(f"/api/analyses/{analysis_b}/send", headers=_auth(token_b))
        senders.append(mock_send.call_args.kwargs["sender"])

    assert senders == ["a-sender@gmail.com", "b-sender@gmail.com"]


def test_send_requires_a_connection(client):
    c, _ = client
    token = _register(c)
    analysis_id = _completed_analysis(c, token)
    r = c.post(f"/api/analyses/{analysis_id}/send", headers=_auth(token))
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "EMAIL_NOT_CONNECTED"


def test_send_rejects_an_unfinished_analysis(client):
    c, _ = client
    token = _register(c)
    _connect(c, token)
    r = c.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token))
    analysis_id = r.json()["id"]
    out = c.post(f"/api/analyses/{analysis_id}/send", headers=_auth(token))
    assert out.status_code == 409
    assert out.json()["error"]["code"] == "ANALYSIS_NOT_COMPLETED"


def test_send_on_another_customers_analysis_is_404(client):
    """Not 403 — customer B is never told the analysis exists."""
    c, _ = client
    token_a = _register(c, "a@test.com")
    _connect(c, token_a, sender="a-sender@gmail.com")
    analysis_a = _completed_analysis(c, token_a)

    token_b = _register(c, "b@test.com")
    _connect(c, token_b, sender="b-sender@gmail.com")

    r = c.post(f"/api/analyses/{analysis_a}/send", headers=_auth(token_b))
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "ANALYSIS_NOT_FOUND"


def test_send_failure_is_recorded_without_failing_the_analysis(client):
    c, _ = client
    token = _register(c)
    _connect(c, token)
    analysis_id = _completed_analysis(c, token)

    from app.modules.email.email_provider_gmail import GmailSendError

    with patch(
        "app.modules.email.email_provider_gmail.send_html_email",
        side_effect=GmailSendError("Gmail refused the message (400): quota"),
    ):
        r = c.post(f"/api/analyses/{analysis_id}/send", headers=_auth(token))

    assert r.status_code == 502
    assert r.json()["error"]["code"] == "EMAIL_SEND_FAILED"

    # The report survives a failed send, and the reason is stored.
    report = c.get(f"/api/analyses/{analysis_id}/report", headers=_auth(token)).json()
    assert report["email_status"] == "failed"
    assert "quota" in report["email_error"]
    analysis = c.get(f"/api/analyses/{analysis_id}", headers=_auth(token)).json()
    assert analysis["status"] == "completed"


def test_rejected_token_asks_for_reconnection(client):
    c, _ = client
    token = _register(c)
    _connect(c, token)
    analysis_id = _completed_analysis(c, token)

    from app.modules.email.email_provider_gmail import GmailSendError

    with patch(
        "app.modules.email.email_provider_gmail.send_html_email",
        side_effect=GmailSendError("revoked", token_rejected=True),
    ):
        r = c.post(f"/api/analyses/{analysis_id}/send", headers=_auth(token))

    assert r.status_code == 409
    assert r.json()["error"]["code"] == "EMAIL_REAUTH_REQUIRED"


def test_expiring_token_is_refreshed_before_sending(client):
    c, Session = client
    token = _register(c)
    _connect(c, token)
    analysis_id = _completed_analysis(c, token)

    # Push the stored expiry into the past.
    from app.modules.email.email_model import CustomerEmailConnection
    db = Session()
    row = db.query(CustomerEmailConnection).one()
    row.token_expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    db.commit()
    db.close()

    refreshed = {
        "access_token": "access-token-2",
        "expires_at": datetime.now(timezone.utc) + timedelta(hours=1),
        "scopes": "gmail.send",
    }
    with patch("app.modules.email.email_oauth.refresh_access_token", return_value=refreshed) as mock_refresh, \
         patch("app.modules.email.email_provider_gmail.send_html_email", return_value="msg") as mock_send:
        r = c.post(f"/api/analyses/{analysis_id}/send", headers=_auth(token))

    assert r.status_code == 200, r.text
    mock_refresh.assert_called_once()
    assert mock_send.call_args.kwargs["access_token"] == "access-token-2"


def test_expired_token_without_refresh_token_asks_for_reconnection(client):
    """Google's Testing mode expires refresh tokens after 7 days."""
    c, Session = client
    token = _register(c)
    _connect(c, token, refresh=None)
    analysis_id = _completed_analysis(c, token)

    from app.modules.email.email_model import CustomerEmailConnection
    db = Session()
    row = db.query(CustomerEmailConnection).one()
    row.token_expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    db.commit()
    db.close()

    r = c.post(f"/api/analyses/{analysis_id}/send", headers=_auth(token))
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "EMAIL_REAUTH_REQUIRED"


def test_recipient_equal_to_sender_is_refused(client):
    """The brief wants the report delivered to a separate address."""
    c, _ = client
    token = _register(c)
    _connect(c, token, sender="manager@acme.com")  # same as ANALYSIS_BODY recipient
    analysis_id = _completed_analysis(c, token)

    r = c.post(f"/api/analyses/{analysis_id}/send", headers=_auth(token))
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "EMAIL_RECIPIENT_SAME_AS_SENDER"


def test_raw_message_carries_the_right_headers(client):
    """Unit check on the MIME builder — no HTTP at all."""
    from app.modules.email.email_provider_gmail import build_raw_message

    raw = build_raw_message(
        "sender@gmail.com", "boss@acme.com", "Competitive analysis: Acme", "<h1>Report</h1>"
    )
    decoded = base64.urlsafe_b64decode(raw).decode()
    assert "From: sender@gmail.com" in decoded
    assert "To: boss@acme.com" in decoded
    assert "Subject: Competitive analysis: Acme" in decoded
    assert "text/html" in decoded
