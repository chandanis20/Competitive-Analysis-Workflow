import warnings
warnings.filterwarnings("ignore")

import json
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.testclient import TestClient

import app.config.config as cfg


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
    return {"value": value, "support": support, "source_urls": urls if urls is not None else []}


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


def _register(c, email="report@test.com"):
    r = c.post("/api/auth/register", json={"email": email, "password": "SuperSecure1234!"})
    return r.json()["access_token"]


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _complete(c, session_factory, token, report=None, sources=None):
    """Create an analysis and drive it to completed via the callback."""
    aid = c.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token)).json()["id"]

    db = session_factory()
    from app.modules.analysis import analysis_repository as repo
    repo.update_analysis_status(db, aid, "running")
    db.commit()
    db.close()

    body = {"analysis_id": aid, "status": "completed",
            "report": {"report_json": report if report is not None else _report()}}
    if sources is not None:
        body["report"]["sources"] = sources

    r = c.post("/api/webhook/n8n-callback", json=body)
    return aid, r


# --- validation is now enforced, not advisory -------------------------------

def test_report_missing_section_fails_the_analysis(client):
    c, sf = client
    token = _register(c)
    bad = _report()
    del bad["recommendations"]
    aid, r = _complete(c, sf, token, report=bad)

    assert r.status_code == 200
    assert r.json()["status"] == "failed"

    data = c.get(f"/api/analyses/{aid}", headers=_auth(token)).json()
    assert data["status"] == "failed"
    assert "recommendations" in data["error_message"]
    assert data["report"] is None


def test_report_with_two_comparison_entries_fails(client):
    c, sf = client
    token = _register(c)
    bad = _report(comparison=[_company("Acme Corp", "customer"), _company("RivalX", "competitor")])
    aid, r = _complete(c, sf, token, report=bad)

    assert r.json()["status"] == "failed"
    assert "3 entries" in c.get(f"/api/analyses/{aid}", headers=_auth(token)).json()["error_message"]


def test_report_without_a_customer_entry_fails(client):
    c, sf = client
    token = _register(c)
    bad = _report(comparison=[
        _company("Acme Corp", "competitor"),
        _company("RivalX", "competitor"),
        _company("CompeteY", "competitor"),
    ])
    aid, r = _complete(c, sf, token, report=bad)
    assert r.json()["status"] == "failed"
    assert "customer" in c.get(f"/api/analyses/{aid}", headers=_auth(token)).json()["error_message"]


def test_report_with_unsupported_claim_shape_fails(client):
    c, sf = client
    token = _register(c)
    bad = _report()
    bad["comparison"][1]["pricing"] = "49 USD per month"  # a bare string, not a Claim
    aid, r = _complete(c, sf, token, report=bad)
    assert r.json()["status"] == "failed"


# --- retrieval ---------------------------------------------------------------

def test_get_report_returns_json_html_and_sources(client):
    c, sf = client
    token = _register(c)
    sources = [{"url": "https://acme.com", "title": "Acme Corp", "retrieved_at": "2026-12-17T10:00:00Z"}]
    aid, _ = _complete(c, sf, token, sources=sources)

    r = c.get(f"/api/analyses/{aid}/report", headers=_auth(token))
    assert r.status_code == 200, r.text
    d = r.json()

    assert d["analysis_id"] == aid
    assert d["report_json"]["executive_summary"] == "summary"
    assert len(d["report_json"]["comparison"]) == 3
    assert d["sources"][0]["url"] == "https://acme.com"
    assert d["email_status"] == "not_sent"
    assert d["email_error"] is None
    assert "Competitive analysis report" in d["report_html"]


def test_get_report_on_another_customers_analysis_returns_404(client):
    c, sf = client
    token_a = _register(c, "a@test.com")
    token_b = _register(c, "b@test.com")
    aid, _ = _complete(c, sf, token_a)

    r = c.get(f"/api/analyses/{aid}/report", headers=_auth(token_b))
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "ANALYSIS_NOT_FOUND"


def test_get_report_before_completion_returns_not_ready(client):
    c, _ = client
    token = _register(c)
    aid = c.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token)).json()["id"]

    r = c.get(f"/api/analyses/{aid}/report", headers=_auth(token))
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "REPORT_NOT_READY"
    assert "queued" in r.json()["error"]["message"]


def test_get_report_requires_auth(client):
    c, sf = client
    token = _register(c)
    aid, _ = _complete(c, sf, token)
    assert c.get(f"/api/analyses/{aid}/report").status_code == 401


# --- honesty survives the round trip -----------------------------------------

def test_not_found_pricing_survives_and_is_rendered(client):
    c, sf = client
    token = _register(c)
    aid, _ = _complete(c, sf, token)

    d = c.get(f"/api/analyses/{aid}/report", headers=_auth(token)).json()
    pricing = d["report_json"]["comparison"][0]["pricing"]
    assert pricing["support"] == "not_found"
    assert pricing["value"] == "not published"
    # and it is visible in the rendered page, not silently blank
    assert "Not found" in d["report_html"]
    assert "not published" in d["report_html"]


# --- the renderer treats model output as untrusted ---------------------------

def test_renderer_escapes_injected_markup():
    from app.modules.analysis.analysis_report_html import render_report_html

    html = render_report_html(
        _report(executive_summary='<script>alert(1)</script> & "quoted"'),
        [{"url": 'https://x.com/"><script>bad()</script>', "title": "<b>evil</b>"}],
    )

    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "&amp;" in html
    assert "<b>evil</b>" not in html


def test_renderer_handles_a_report_with_no_comparison():
    from app.modules.analysis.analysis_report_html import render_report_html

    html = render_report_html({"executive_summary": "only this"}, [])
    assert "only this" in html
    assert "Side-by-side comparison" not in html


# ---------------------------------------------------------------------------
# key_differentiators (Requirement 5) and the priority chips
# ---------------------------------------------------------------------------

def test_report_without_key_differentiators_fails_the_analysis(client):
    """The brief names it as a required section, so its absence is a failure.

    Mirrors the recommendations case above: a report missing a required part is
    not stored as a partial success, it fails the analysis with a reason.
    """
    c, sf = client
    token = _register(c)
    bad = _report()
    del bad["key_differentiators"]
    aid, r = _complete(c, sf, token, report=bad)

    assert r.status_code == 200
    assert r.json()["status"] == "failed"

    data = c.get(f"/api/analyses/{aid}", headers=_auth(token)).json()
    assert data["status"] == "failed"
    assert "key_differentiators" in data["error_message"]
    assert data["report"] is None


def test_key_differentiators_renders_as_its_own_section():
    from app.modules.analysis.analysis_report_html import render_report_html

    html = render_report_html(_report(key_differentiators="Only one with offline sync."))
    assert "Key differentiators" in html
    assert "Only one with offline sync." in html


def test_priority_chips_appear_only_when_priorities_are_present():
    from app.modules.analysis.analysis_report_html import render_report_html

    without = render_report_html(_report())
    assert "Weighted toward" not in without

    with_ = render_report_html(_report(analysis_priorities=["pricing", "go_to_market"]))
    assert "Weighted toward" in with_
    assert "Pricing" in with_
    assert "Go to market" in with_


def test_a_report_stored_before_these_fields_existed_still_renders():
    """The 19 reports already in the database have neither key.

    The renderer must skip both silently rather than raise or emit an empty
    section, or every historical report would break the moment this shipped.
    """
    from app.modules.analysis.analysis_report_html import render_report_html

    old = _report()
    del old["key_differentiators"]
    html = render_report_html(old)
    assert "Executive summary" in html
    assert "Key differentiators" not in html
    assert "Weighted toward" not in html


def test_priority_chips_escape_their_input():
    from app.modules.analysis.analysis_report_html import render_report_html

    html = render_report_html(_report(analysis_priorities=["<img src=x onerror=1>"]))
    assert "<img" not in html
    assert "&lt;img" in html
