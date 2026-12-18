import warnings
warnings.filterwarnings("ignore")

import hashlib
import hmac
import json
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.testclient import TestClient

import app.config.config as cfg


@pytest.fixture(autouse=True)
def reset_settings():
    cfg.settings = None
    from app.middleware.rate_limit import limiter
    if hasattr(limiter, "_storage") and hasattr(limiter._storage, "storage"):
        limiter._storage.storage.clear()
    yield
    cfg.settings = None


CALLBACK_SECRET = "a" * 64

# The callback now requires X-Callback-Token (or a valid X-Signature). The test
# client sends this by default so the dozen existing callback posts keep working;
# the tests that assert a 401 build their own client without it.
CALLBACK_TOKEN = "t" * 64


def _sign(body: bytes) -> str:
    return hmac.new(CALLBACK_SECRET.encode(), body, hashlib.sha256).hexdigest()


@pytest.fixture
def client():
    import os
    os.environ["N8N_WEBHOOK_URL"] = ""
    os.environ["N8N_CALLBACK_TOKEN"] = CALLBACK_TOKEN
    os.environ["N8N_CALLBACK_SECRET"] = CALLBACK_SECRET

    from app.modules.auth.auth_model import Customer, RefreshToken  # noqa: F401
    from app.modules.analysis.analysis_model import Analysis, AnalysisReport  # noqa: F401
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
    os.environ.pop("N8N_CALLBACK_SECRET", None)


def _register(c, email="bridge@test.com"):
    r = c.post("/api/auth/register", json={"email": email, "password": "SuperSecure1234!"})
    return r.json()["access_token"]


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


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
    return {"value": value, "support": support, "source_urls": urls if urls is not None else []}


def _company(name, role):
    return {
        "name": name,
        "role": role,
        "profile": _claim(),
        "target_customer": _claim(),
        "key_features": [_claim("feature one")],
        "pricing": _claim("not published", "not_found"),
        "positioning": _claim(),
        "go_to_market": _claim(),
        "strengths": ["fast"],
        "weaknesses": ["narrow"],
    }


STUB_REPORT = {
    "executive_summary": "stub",
    "company_overview": "stub",
    "competitor_analysis": "stub",
    "market_positioning": "stub",
    "key_differentiators": "stub",
    "strengths_weaknesses": "stub",
    "opportunities_threats": "stub",
    "recommendations": "stub",
    "comparison": [
        _company("Acme Corp", "customer"),
        _company("RivalX", "competitor"),
        _company("CompeteY", "competitor"),
    ],
}


def test_create_analysis_status_queued(client):
    c, _ = client
    token = _register(c)
    r = c.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token))
    assert r.status_code == 201
    assert r.json()["status"] == "queued"


def test_run_other_customers_analysis_returns_404(client):
    c, _ = client
    token_a = _register(c, "a@test.com")
    token_b = _register(c, "b@test.com")
    r = c.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token_a))
    aid = r.json()["id"]
    r = c.post(f"/api/analyses/{aid}/run", headers=_auth(token_b))
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "ANALYSIS_NOT_FOUND"


def test_run_completed_analysis_returns_409(client):
    c, session_factory = client
    token = _register(c)
    r = c.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token))
    aid = r.json()["id"]

    db = session_factory()
    from app.modules.analysis import analysis_repository as repo
    repo.update_analysis_status(db, aid, "completed")
    db.commit()
    db.close()

    r = c.post(f"/api/analyses/{aid}/run", headers=_auth(token))
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "ANALYSIS_NOT_RETRYABLE"


def test_callback_without_credentials_returns_401(client):
    """No X-Callback-Token and no X-Signature is refused.

    Was xfailed through Phases 3-7, when an absent header meant "allow": the
    endpoint stores a report and moves an analysis to a final state, so that was
    an unauthenticated write. The fixture's client sends a valid token by
    default, so this drops it to get an anonymous request.
    """
    c, _ = client
    del c.headers["X-Callback-Token"]
    body = json.dumps({"analysis_id": str(uuid.uuid4()), "status": "completed"}).encode()
    r = c.post("/api/webhook/n8n-callback", content=body, headers={"Content-Type": "application/json"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "CALLBACK_SIGNATURE_INVALID"


def test_callback_wrong_token_returns_401(client):
    c, _ = client
    body = json.dumps({"analysis_id": str(uuid.uuid4()), "status": "completed"}).encode()
    r = c.post(
        "/api/webhook/n8n-callback",
        content=body,
        headers={"Content-Type": "application/json", "X-Callback-Token": "n" * 64},
    )
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "CALLBACK_SIGNATURE_INVALID"


def test_callback_rejected_before_the_payload_is_parsed(client):
    """An anonymous caller learns nothing about the schema.

    Deliberately sends a body that is not JSON at all: with the auth gate after
    parsing it would come back 400 INVALID_PAYLOAD, telling an unauthenticated
    caller what a valid body looks like. 401 means the gate runs first.
    """
    c, _ = client
    del c.headers["X-Callback-Token"]
    r = c.post(
        "/api/webhook/n8n-callback",
        content=b"not json at all",
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 401


def test_callback_wrong_signature_returns_401(client):
    c, _ = client
    del c.headers["X-Callback-Token"]
    body = json.dumps({"analysis_id": str(uuid.uuid4()), "status": "completed"}).encode()
    r = c.post(
        "/api/webhook/n8n-callback",
        content=body,
        headers={"Content-Type": "application/json", "X-Signature": "deadbeef" * 8},
    )
    assert r.status_code == 401


def test_callback_valid_signature_is_accepted_without_a_token(client):
    """HMAC remains a first-class alternative, not dead code.

    n8n sends the token because a Code node has no crypto module, but any caller
    that can sign the raw body is still accepted - and /expire-stale depends on
    exactly this path.
    """
    c, _ = client
    del c.headers["X-Callback-Token"]
    body = json.dumps({"analysis_id": str(uuid.uuid4()), "status": "completed"}).encode()
    r = c.post(
        "/api/webhook/n8n-callback",
        content=body,
        headers={"Content-Type": "application/json", "X-Signature": _sign(body)},
    )
    # 404, not 401: authentication passed and the unknown analysis_id is what failed.
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "ANALYSIS_NOT_FOUND"


def test_callback_unknown_analysis_returns_404(client):
    c, _ = client
    body = json.dumps({"analysis_id": str(uuid.uuid4()), "status": "completed"}).encode()
    sig = _sign(body)
    r = c.post(
        "/api/webhook/n8n-callback",
        content=body,
        headers={"Content-Type": "application/json", "X-Signature": sig},
    )
    assert r.status_code == 404


def test_valid_callback_completes_analysis(client):
    c, session_factory = client
    token = _register(c)
    r = c.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token))
    aid = r.json()["id"]

    db = session_factory()
    from app.modules.analysis import analysis_repository as repo
    repo.update_analysis_status(db, aid, "running")
    db.commit()
    db.close()

    callback_body = json.dumps({
        "analysis_id": aid,
        "status": "completed",
        "report": {"report_json": STUB_REPORT, "sources": [{"url": "https://example.com", "title": "Example"}]},
    }).encode()
    sig = _sign(callback_body)
    r = c.post(
        "/api/webhook/n8n-callback",
        content=callback_body,
        headers={"Content-Type": "application/json", "X-Signature": sig},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "completed"

    r = c.get(f"/api/analyses/{aid}", headers=_auth(token))
    assert r.json()["status"] == "completed"
    assert r.json()["report"] is not None
    assert r.json()["report"]["email_status"] == "not_sent"


def test_duplicate_callback_ignored(client):
    c, session_factory = client
    token = _register(c)
    r = c.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token))
    aid = r.json()["id"]

    db = session_factory()
    from app.modules.analysis import analysis_repository as repo
    repo.update_analysis_status(db, aid, "running")
    db.commit()
    db.close()

    callback_body = json.dumps({
        "analysis_id": aid,
        "status": "completed",
        "report": {"report_json": STUB_REPORT},
    }).encode()
    sig = _sign(callback_body)
    c.post("/api/webhook/n8n-callback", content=callback_body,
           headers={"Content-Type": "application/json", "X-Signature": sig})

    r = c.post("/api/webhook/n8n-callback", content=callback_body,
               headers={"Content-Type": "application/json", "X-Signature": sig})
    assert r.status_code == 200
    assert r.json()["status"] == "ignored"


def test_callback_failed_status(client):
    c, session_factory = client
    token = _register(c)
    r = c.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token))
    aid = r.json()["id"]

    db = session_factory()
    from app.modules.analysis import analysis_repository as repo
    repo.update_analysis_status(db, aid, "running")
    db.commit()
    db.close()

    callback_body = json.dumps({
        "analysis_id": aid,
        "status": "failed",
        "error": "scraping timeout on competitor site",
    }).encode()
    sig = _sign(callback_body)
    r = c.post(
        "/api/webhook/n8n-callback",
        content=callback_body,
        headers={"Content-Type": "application/json", "X-Signature": sig},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "failed"

    r = c.get(f"/api/analyses/{aid}", headers=_auth(token))
    assert r.json()["status"] == "failed"
    assert "scraping timeout" in r.json()["error_message"]
    assert r.json()["report"] is None


def test_perform_trigger_failure_marks_failed(client):
    c, session_factory = client
    token = _register(c)
    r = c.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token))
    aid = r.json()["id"]

    from app.modules.analysis import analysis_service as service
    from app.modules.analysis.analysis_n8n import N8nUnavailable

    with patch.object(service, "trigger_workflow", side_effect=N8nUnavailable("connection refused")):
        service.perform_trigger(aid, session_factory=session_factory)

    r = c.get(f"/api/analyses/{aid}", headers=_auth(token))
    data = r.json()
    assert data["status"] == "failed"
    assert "connection refused" in data["error_message"]
    assert "secret" not in data["error_message"].lower()


def test_callback_does_not_widen_access(client):
    c, session_factory = client
    token_a = _register(c, "a@test.com")
    token_b = _register(c, "b@test.com")

    r = c.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token_a))
    aid = r.json()["id"]

    db = session_factory()
    from app.modules.analysis import analysis_repository as repo
    repo.update_analysis_status(db, aid, "running")
    db.commit()
    db.close()

    callback_body = json.dumps({
        "analysis_id": aid,
        "status": "completed",
        "report": {"report_json": STUB_REPORT},
    }).encode()
    sig = _sign(callback_body)
    c.post("/api/webhook/n8n-callback", content=callback_body,
           headers={"Content-Type": "application/json", "X-Signature": sig})

    r = c.get(f"/api/analyses/{aid}", headers=_auth(token_b))
    assert r.status_code == 404


def test_workflow_stub_body_is_accepted(client):
    """The exact body n8n/competitive-analysis-workflow.json emits.

    Guards the contract: fails the moment either side's field names drift.
    """
    c, session_factory = client
    token = _register(c)
    r = c.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token))
    aid = r.json()["id"]

    db = session_factory()
    from app.modules.analysis import analysis_repository as repo
    repo.update_analysis_status(db, aid, "running")
    db.commit()
    db.close()

    callback_body = json.dumps({
        "analysis_id": aid,
        "status": "completed",
        "report": {
            "report_json": {
                "executive_summary": "Competitive analysis for Acme Corp against RivalX and CompeteY. Placeholder.",
                "company_overview": "Acme Corp operates at https://acme.com. Placeholder.",
                "competitor_analysis": "Competitors under analysis: RivalX and CompeteY. Placeholder.",
                "market_positioning": "Placeholder.",
                "key_differentiators": "Placeholder.",
                "strengths_weaknesses": "Placeholder.",
                "opportunities_threats": "Placeholder.",
                "recommendations": "Placeholder.",
                "comparison": [
                    _company("Acme Corp", "customer"),
                    _company("RivalX", "competitor"),
                    _company("CompeteY", "competitor"),
                ],
            },
            "report_html": None,
            "sources": [
                {"url": "https://acme.com", "title": "Acme Corp", "retrieved_at": "2026-12-17T10:00:00.000Z"},
                {"url": "https://rivalx.com", "title": "RivalX", "retrieved_at": "2026-12-17T10:00:00.000Z"},
                {"url": "https://competey.com", "title": "CompeteY", "retrieved_at": "2026-12-17T10:00:00.000Z"},
            ],
        },
    }).encode()

    r = c.post(
        "/api/webhook/n8n-callback",
        content=callback_body,
        headers={"Content-Type": "application/json", "X-Signature": _sign(callback_body)},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "completed"

    db = session_factory()
    from app.modules.analysis.analysis_model import AnalysisReport
    report = db.query(AnalysisReport).filter(AnalysisReport.analysis_id == uuid.UUID(aid)).first()
    stored_sources = json.loads(report.sources)
    db.close()
    assert len(stored_sources) == 3
    assert stored_sources[0]["url"] == "https://acme.com"
    assert stored_sources[0]["title"] == "Acme Corp"


def test_callback_body_must_be_an_object(client):
    c, _ = client
    body = json.dumps(json.dumps({"analysis_id": "x", "status": "completed"})).encode()
    r = c.post(
        "/api/webhook/n8n-callback",
        content=body,
        headers={"Content-Type": "application/json", "X-Signature": _sign(body)},
    )
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "INVALID_PAYLOAD"


def test_run_resets_failed_analysis_to_queued(client):
    c, session_factory = client
    token = _register(c)
    r = c.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token))
    aid = r.json()["id"]

    db = session_factory()
    from app.modules.analysis import analysis_repository as repo
    repo.update_analysis_status(db, aid, "failed", error_message="n8n unreachable")
    db.commit()
    db.close()

    r = c.post(f"/api/analyses/{aid}/run", headers=_auth(token))
    assert r.status_code == 200
    assert r.json()["status"] == "queued"

    r = c.get(f"/api/analyses/{aid}", headers=_auth(token))
    assert r.json()["status"] == "queued"
    assert r.json()["error_message"] is None


def test_trigger_does_not_clobber_a_completed_analysis(client):
    """A fast callback can finish the run before perform_trigger writes "running"."""
    c, session_factory = client
    token = _register(c)
    r = c.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token))
    aid = r.json()["id"]

    from app.modules.analysis import analysis_service as service
    from app.modules.analysis import analysis_repository as repo

    def complete_it_mid_flight(payload):
        db = session_factory()
        repo.update_analysis_status(db, aid, "completed")
        db.commit()
        db.close()
        return "exec-42"

    with patch.object(service, "trigger_workflow", side_effect=complete_it_mid_flight):
        service.perform_trigger(aid, session_factory=session_factory)

    data = c.get(f"/api/analyses/{aid}", headers=_auth(token)).json()
    assert data["status"] == "completed"
    assert data["n8n_execution_id"] == "exec-42"


def test_expire_stale_runs(client):
    c, session_factory = client
    token = _register(c)
    r = c.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token))
    aid = r.json()["id"]

    db = session_factory()
    from app.modules.analysis.analysis_model import Analysis
    analysis = db.query(Analysis).filter(Analysis.id == uuid.UUID(aid)).first()
    analysis.status = "running"
    analysis.updated_at = datetime.now(timezone.utc) - timedelta(minutes=60)
    db.commit()
    db.close()

    expire_body = b""
    sig = _sign(expire_body)
    r = c.post(
        "/api/webhook/expire-stale",
        content=expire_body,
        headers={"Content-Type": "application/json", "X-Signature": sig},
    )
    assert r.status_code == 200
    assert r.json()["expired"] == 1

    r = c.get(f"/api/analyses/{aid}", headers=_auth(token))
    assert r.json()["status"] == "failed"
    assert "no callback received" in r.json()["error_message"]
