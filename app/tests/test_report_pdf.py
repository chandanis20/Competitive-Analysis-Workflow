"""JSON -> HTML -> PDF.

Hermetic: no network, no Gmail, no filesystem beyond the vendored fonts.
"""

import warnings
warnings.filterwarnings("ignore")

from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.testclient import TestClient

import app.config.config as cfg
from app.modules.analysis.analysis_report_html import (
    render_report_document,
    render_report_html,
)
from app.modules.analysis.analysis_report_pdf import render_report_pdf

# A rupee sign, an en dash and a right single quote: none of the three live in
# the Latin-1 fonts reportlab ships, and all three occur in the stored reports.
UNICODE_TEXT = "Swiggy One is \u20b9199 \u2013 Zomato\u2019s is \u20b9149"


# The callback now requires X-Callback-Token (or a valid X-Signature). The test
# client sends this by default so the dozen existing callback posts keep working;
# the tests that assert a 401 build their own client without it.
CALLBACK_TOKEN = "t" * 64


@pytest.fixture(autouse=True)
def reset_settings():
    cfg.settings = None
    from app.middleware.rate_limit import limiter
    if hasattr(limiter, "_storage") and hasattr(limiter._storage, "storage"):
        limiter._storage.storage.clear()
    yield
    cfg.settings = None


@pytest.fixture
def client():
    import os
    os.environ["N8N_WEBHOOK_URL"] = ""
    os.environ["N8N_CALLBACK_TOKEN"] = CALLBACK_TOKEN

    from app.modules.auth.auth_model import Customer, RefreshToken  # noqa: F401
    from app.modules.analysis.analysis_model import Analysis, AnalysisReport  # noqa: F401
    from app.modules.email.email_model import CustomerEmailConnection  # noqa: F401
    from app.helper.database import Base, get_db
    from app.main import app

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
    os.environ.pop("N8N_WEBHOOK_URL", None)
    os.environ.pop("N8N_CALLBACK_TOKEN", None)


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


def _company(name, role, pricing=None):
    return {
        "name": name,
        "role": role,
        "profile": _claim(),
        "target_customer": _claim(),
        "key_features": [_claim("feature one")],
        "pricing": pricing or _claim("not published", "not_found"),
        "positioning": _claim(),
        "go_to_market": _claim(),
        "strengths": ["fast"],
        "weaknesses": ["narrow"],
    }


def _report(**overrides):
    base = {
        "executive_summary": "summary",
        "company_overview": "overview",
        "competitor_analysis": "competitors",
        "market_positioning": "positioning",
        "key_differentiators": "what sets it apart",
        "strengths_weaknesses": "swot",
        "opportunities_threats": "ot",
        "recommendations": "recs",
        "comparison": [
            _company("Acme Corp", "customer"),
            _company("RivalX", "competitor"),
            _company("CompeteY", "competitor"),
        ],
    }
    base.update(overrides)
    return base


SOURCES = [
    {"url": "https://acme.com", "title": "Acme", "retrieved_at": "2026-12-17T00:00:00Z"},
    {"url": "https://rivalx.com", "title": "RivalX"},
]


def _register(c, email="pdf@test.com"):
    r = c.post("/api/auth/register", json={"email": email, "password": "SuperSecure1234!"})
    return r.json()["access_token"]


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _create(c, token, body=None):
    return c.post("/api/analyses", json=body or ANALYSIS_BODY, headers=_auth(token)).json()["id"]


def _complete(c, sf, token, body=None, report=None):
    aid = _create(c, token, body)
    db = sf()
    from app.modules.analysis import analysis_repository as repo
    repo.update_analysis_status(db, aid, "running")
    db.commit()
    db.close()
    c.post("/api/webhook/n8n-callback", json={
        "analysis_id": aid,
        "status": "completed",
        "report": {"report_json": report or _report(), "sources": SOURCES},
    })
    return aid


# --- 1-3: the PDF renderer itself ------------------------------------------

def test_renders_a_pdf_from_a_full_report():
    pdf = render_report_pdf(_report(), SOURCES, title="Acme Corp")
    assert pdf.startswith(b"%PDF-")
    assert len(pdf) > 1024


def test_the_unicode_font_is_embedded():
    # Without this the rupee sign draws as a black box, on exactly the
    # Swiggy/Zomato reports used for the demo.
    pdf = render_report_pdf(_report(), SOURCES, title="Acme Corp")
    assert b"DejaVu" in pdf


def test_renders_rupee_en_dash_and_curly_quote():
    report = _report(executive_summary=UNICODE_TEXT)
    report["comparison"][0]["pricing"] = _claim("\u20b9199/quarter")
    pdf = render_report_pdf(report, SOURCES, title="Swiggy")
    assert pdf.startswith(b"%PDF-")

    from pypdf import PdfReader
    from io import BytesIO
    text = "\n".join(p.extract_text() or "" for p in PdfReader(BytesIO(pdf)).pages)
    assert "\u20b9" in text, "rupee sign did not reach the page"
    assert "\u2013" in text
    assert "\u2019" in text


def test_pdf_carries_page_numbers():
    from pypdf import PdfReader
    from io import BytesIO
    pdf = render_report_pdf(_report(), SOURCES, title="Acme Corp")
    text = "\n".join(p.extract_text() or "" for p in PdfReader(BytesIO(pdf)).pages)
    assert "Page 1 of" in text


# --- 4-5: the HTML layer ----------------------------------------------------

def test_document_is_a_real_html_document():
    doc = render_report_document(_report(), SOURCES, title="Acme Corp")
    assert doc.startswith("<!DOCTYPE html>")
    assert '<meta charset="utf-8">' in doc
    assert "<title>" in doc


def test_email_fragment_is_unchanged_by_the_refactor():
    # render_report_html must stay a bare inline-styled div: that is what mail
    # clients render, and the existing report tests assert on its exact output.
    frag = render_report_html(_report(), SOURCES)
    assert frag.startswith('<div style="font-family:system-ui')
    assert "<!DOCTYPE" not in frag
    assert "<style>" not in frag


def test_document_escapes_an_injected_title():
    doc = render_report_document(_report(), SOURCES, title='<script>alert(1)</script>')
    assert "<script>alert(1)</script>" not in doc
    assert "&lt;script&gt;" in doc


# --- 6-10: the endpoints ----------------------------------------------------

def test_pdf_endpoint_returns_a_pdf(client):
    c, sf = client
    token = _register(c)
    aid = _complete(c, sf, token)

    r = c.get(f"/api/analyses/{aid}/report.pdf", headers=_auth(token))
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert "attachment; filename=" in r.headers["content-disposition"]
    assert r.content.startswith(b"%PDF-")


def test_html_endpoint_returns_a_standalone_page(client):
    c, sf = client
    token = _register(c)
    aid = _complete(c, sf, token)

    r = c.get(f"/api/analyses/{aid}/report.html", headers=_auth(token))
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert r.text.startswith("<!DOCTYPE html>")


def test_another_customers_pdf_is_not_found(client):
    c, sf = client
    owner = _register(c, "owner-pdf@test.com")
    aid = _complete(c, sf, owner)
    intruder = _register(c, "intruder-pdf@test.com")

    for suffix in ("report.pdf", "report.html"):
        r = c.get(f"/api/analyses/{aid}/{suffix}", headers=_auth(intruder))
        # 404, never 403: a 403 would confirm the analysis exists.
        assert r.status_code == 404, suffix
        assert r.json()["error"]["code"] == "ANALYSIS_NOT_FOUND"


def test_pdf_before_the_report_exists_is_not_ready(client):
    c, sf = client
    token = _register(c)
    aid = _create(c, token)

    r = c.get(f"/api/analyses/{aid}/report.pdf", headers=_auth(token))
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "REPORT_NOT_READY"


def test_both_endpoints_require_a_token(client):
    c, sf = client
    token = _register(c)
    aid = _complete(c, sf, token)

    for suffix in ("report.pdf", "report.html"):
        assert c.get(f"/api/analyses/{aid}/{suffix}").status_code == 401, suffix


def test_filename_cannot_inject_a_header(client):
    c, sf = client
    token = _register(c)
    body = dict(ANALYSIS_BODY, company_name='a"b\r\nX-Injected: yes')
    aid = _complete(c, sf, token, body=body)

    r = c.get(f"/api/analyses/{aid}/report.pdf", headers=_auth(token))
    assert r.status_code == 200
    disposition = r.headers["content-disposition"]
    assert "\r" not in disposition and "\n" not in disposition
    assert disposition.count('"') == 2  # only the two that wrap the filename
    assert "X-Injected" not in r.headers


# --- 11-13: the email attachment -------------------------------------------

def test_build_raw_message_carries_the_pdf():
    import base64
    from app.modules.email.email_provider_gmail import build_raw_message

    raw = build_raw_message(
        "me@test.com", "you@test.com", "Subject", "<p>body</p>",
        attachment=(b"%PDF-1.4 fake", "competitive-analysis-Acme.pdf"),
    )
    decoded = base64.urlsafe_b64decode(raw).decode("utf-8", "replace")
    assert "application/pdf" in decoded
    assert "competitive-analysis-Acme.pdf" in decoded
    assert "text/html" in decoded  # the HTML body survives alongside it


def test_build_raw_message_without_an_attachment_is_unchanged():
    import base64
    from app.modules.email.email_provider_gmail import build_raw_message

    raw = build_raw_message("me@test.com", "you@test.com", "S", "<p>b</p>")
    decoded = base64.urlsafe_b64decode(raw).decode("utf-8", "replace")
    assert "application/pdf" not in decoded
    assert "text/html" in decoded


def _connect(sf, customer_email="pdf@test.com"):
    """Insert an active connection directly; OAuth itself is covered elsewhere."""
    from datetime import datetime, timedelta, timezone
    from app.helper.crypto import encrypt
    from app.modules.auth.auth_model import Customer
    from app.modules.email import email_repository

    db = sf()
    customer = db.query(Customer).filter(Customer.email == customer_email).one()
    email_repository.upsert_connection(
        db,
        customer_id=customer.id,
        provider="gmail_oauth",
        sender_email="sender@gmail.com",
        access_token_enc=encrypt("tok"),
        refresh_token_enc=encrypt("ref"),
        token_expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        scopes="openid email https://www.googleapis.com/auth/gmail.send",
    )
    db.commit()
    db.close()


def test_send_attaches_the_pdf(client, monkeypatch):
    c, sf = client
    monkeypatch.setenv("EMAIL_ENCRYPTION_KEY", "7Yk1cRkE0Qv0rTqYhV0cJmJ0cGf0b0y9u0v3nQe0A2c=")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "csecret")
    cfg.settings = None
    from app.helper import crypto
    crypto.reset_cache()

    token = _register(c)
    aid = _complete(c, sf, token)
    _connect(sf)

    with patch(
        "app.modules.email.email_provider_gmail.send_html_email",
        return_value="msg-1",
    ) as send:
        r = c.post(f"/api/analyses/{aid}/send", headers=_auth(token))

    assert r.status_code == 200, r.text
    attachment = send.call_args.kwargs["attachment"]
    assert attachment is not None
    data, filename = attachment
    assert data.startswith(b"%PDF-")
    assert filename == "competitive-analysis-Acme-Corp.pdf"


def test_send_still_delivers_when_the_pdf_fails(client, monkeypatch):
    c, sf = client
    monkeypatch.setenv("EMAIL_ENCRYPTION_KEY", "7Yk1cRkE0Qv0rTqYhV0cJmJ0cGf0b0y9u0v3nQe0A2c=")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "csecret")
    cfg.settings = None
    from app.helper import crypto
    crypto.reset_cache()

    token = _register(c)
    aid = _complete(c, sf, token)
    _connect(sf)

    from app.modules.analysis.analysis_report_pdf import ReportRenderError

    with patch(
        "app.modules.analysis.analysis_service.render_report_pdf",
        side_effect=ReportRenderError("font missing"),
    ), patch(
        "app.modules.email.email_provider_gmail.send_html_email",
        return_value="msg-2",
    ) as send:
        r = c.post(f"/api/analyses/{aid}/send", headers=_auth(token))

    # The email must still go out, with the HTML body and no attachment.
    assert r.status_code == 200, r.text
    assert send.call_args.kwargs["attachment"] is None
    assert send.call_args.kwargs["html_body"]

    report = c.get(f"/api/analyses/{aid}/report", headers=_auth(token)).json()
    assert report["email_status"] == "sent"
    assert "PDF attachment skipped" in (report["email_error"] or "")
