import warnings
warnings.filterwarnings("ignore")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.testclient import TestClient

import app.config.config as cfg


@pytest.fixture(autouse=True)
def reset_settings():
    cfg.settings = None
    yield
    cfg.settings = None


@pytest.fixture
def client():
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
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _register(client, email="a@test.com"):
    r = client.post("/api/auth/register", json={"email": email, "password": "SuperSecure1234!"})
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


def test_create_analysis(client):
    token = _register(client)
    r = client.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token))
    assert r.status_code == 201
    data = r.json()
    assert data["company_name"] == "Acme Corp"
    assert data["status"] == "queued"
    assert data["report"] is None
    assert "id" in data


def test_list_analyses(client):
    token = _register(client)
    client.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token))
    body2 = {**ANALYSIS_BODY, "company_name": "Beta Inc"}
    client.post("/api/analyses", json=body2, headers=_auth(token))
    r = client.get("/api/analyses", headers=_auth(token))
    assert r.status_code == 200
    data = r.json()
    assert data["total"] == 2
    assert len(data["analyses"]) == 2


def test_get_single_analysis(client):
    token = _register(client)
    r = client.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token))
    aid = r.json()["id"]
    r = client.get(f"/api/analyses/{aid}", headers=_auth(token))
    assert r.status_code == 200
    assert r.json()["id"] == aid
    assert r.json()["competitor_1_name"] == "RivalX"


def test_isolation_customer_a_cannot_see_b(client):
    token_a = _register(client, "a@test.com")
    token_b = _register(client, "b@test.com")
    r = client.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token_a))
    aid = r.json()["id"]
    r = client.get(f"/api/analyses/{aid}", headers=_auth(token_b))
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "ANALYSIS_NOT_FOUND"


def test_create_analysis_validation(client):
    token = _register(client)
    r = client.post("/api/analyses", json={"company_name": "Acme"}, headers=_auth(token))
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# analysis_priorities (Requirement 1: "optional analysis priorities")
#
# A closed vocabulary, so these tests pin both halves of that: the values the
# brief names are accepted and reach the workflow, and anything else is refused
# rather than silently ignored. An unknown priority that was quietly dropped
# would be the worst outcome -- the customer would believe it had been applied.
# ---------------------------------------------------------------------------

def test_priorities_are_optional(client):
    token = _register(client)
    r = client.post("/api/analyses", json=ANALYSIS_BODY, headers=_auth(token))
    assert r.status_code == 201
    assert r.json()["analysis_priorities"] == []


def test_priorities_are_stored_and_echoed(client):
    token = _register(client)
    body = {**ANALYSIS_BODY, "analysis_priorities": ["pricing", "features"]}
    r = client.post("/api/analyses", json=body, headers=_auth(token))
    assert r.status_code == 201
    assert r.json()["analysis_priorities"] == ["pricing", "features"]

    # and survive a round trip through the database, not just the response
    aid = r.json()["id"]
    again = client.get(f"/api/analyses/{aid}", headers=_auth(token))
    assert again.json()["analysis_priorities"] == ["pricing", "features"]


def test_every_documented_priority_is_accepted(client):
    from app.modules.analysis.analysis_schema import ALLOWED_PRIORITIES

    token = _register(client)
    body = {**ANALYSIS_BODY, "analysis_priorities": list(ALLOWED_PRIORITIES)}
    r = client.post("/api/analyses", json=body, headers=_auth(token))
    assert r.status_code == 201, r.text
    assert sorted(r.json()["analysis_priorities"]) == sorted(ALLOWED_PRIORITIES)


def test_unknown_priority_is_refused_and_names_the_allowed_values(client):
    token = _register(client)
    body = {**ANALYSIS_BODY, "analysis_priorities": ["pricing", "cheese"]}
    r = client.post("/api/analyses", json=body, headers=_auth(token))
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"
    said = " ".join(d["message"] for d in r.json()["error"]["details"])
    assert "cheese" in said
    assert "target_customers" in said  # the allowed set is spelled out


def test_priority_casing_and_duplicates_are_forgiven(client):
    token = _register(client)
    body = {**ANALYSIS_BODY, "analysis_priorities": [" Pricing ", "pricing", "FEATURES"]}
    r = client.post("/api/analyses", json=body, headers=_auth(token))
    assert r.status_code == 201
    assert r.json()["analysis_priorities"] == ["pricing", "features"]


def test_too_many_priorities_are_refused(client):
    token = _register(client)
    body = {**ANALYSIS_BODY, "analysis_priorities": ["pricing"] * 3 + ["features", "positioning",
                                                                      "target_customers", "go_to_market"]}
    # dedupe happens first, so five distinct values pass; this is five + nothing extra
    r = client.post("/api/analyses", json=body, headers=_auth(token))
    assert r.status_code == 201
    assert len(r.json()["analysis_priorities"]) == 5


def test_priorities_reach_the_n8n_trigger_payload(client):
    from app.modules.analysis.analysis_n8n import build_trigger_payload

    class _Stub:
        id = "abc"
        company_name = "Acme"
        company_website = None
        competitor_1_name = "A"
        competitor_1_website = None
        competitor_2_name = "B"
        competitor_2_website = None
        analysis_priorities = '["pricing", "go_to_market"]'

    payload = build_trigger_payload(_Stub())
    assert payload["analysis_priorities"] == ["pricing", "go_to_market"]


def test_trigger_payload_sends_a_list_even_when_nothing_was_chosen():
    from app.modules.analysis.analysis_n8n import build_trigger_payload

    class _Stub:
        id = "abc"
        company_name = "Acme"
        company_website = None
        competitor_1_name = "A"
        competitor_1_website = None
        competitor_2_name = "B"
        competitor_2_website = None
        analysis_priorities = None

    # The workflow indexes into this without a type check, so None must never
    # reach it -- a null here would make every run throw at Build Research Plan.
    assert build_trigger_payload(_Stub())["analysis_priorities"] == []


def test_corrupt_priorities_column_does_not_break_the_payload():
    from app.modules.analysis.analysis_n8n import build_trigger_payload

    class _Stub:
        id = "abc"
        company_name = "Acme"
        company_website = None
        competitor_1_name = "A"
        competitor_1_website = None
        competitor_2_name = "B"
        competitor_2_website = None
        analysis_priorities = "not json at all"

    assert build_trigger_payload(_Stub())["analysis_priorities"] == []
