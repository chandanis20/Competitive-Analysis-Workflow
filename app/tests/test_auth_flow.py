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
    from app.middleware.rate_limit import limiter
    if hasattr(limiter, '_storage') and hasattr(limiter._storage, 'storage'):
        limiter._storage.storage.clear()
    yield
    cfg.settings = None


@pytest.fixture
def client():
    from app.modules.auth.auth_model import Customer, RefreshToken  # noqa: F401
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


def test_register(client):
    r = client.post("/api/auth/register", json={"email": "a@test.com", "password": "SuperSecure1234!"})
    assert r.status_code == 201
    data = r.json()
    assert "access_token" in data
    assert "refresh_token" in data
    assert data["token_type"] == "bearer"
    assert data["expires_in"] == 900


def test_register_duplicate_returns_409(client):
    client.post("/api/auth/register", json={"email": "a@test.com", "password": "SuperSecure1234!"})
    r = client.post("/api/auth/register", json={"email": "a@test.com", "password": "DifferentPass999"})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "AUTH_EMAIL_EXISTS"


def test_login(client):
    client.post("/api/auth/register", json={"email": "a@test.com", "password": "SuperSecure1234!"})
    r = client.post("/api/auth/login", json={"email": "a@test.com", "password": "SuperSecure1234!"})
    assert r.status_code == 200
    data = r.json()
    assert "access_token" in data
    assert "refresh_token" in data
    assert data["token_type"] == "bearer"
    assert data["expires_in"] == 900


def test_me(client):
    r = client.post("/api/auth/register", json={"email": "a@test.com", "password": "SuperSecure1234!"})
    at = r.json()["access_token"]
    r = client.get("/api/auth/me", headers={"Authorization": f"Bearer {at}"})
    assert r.status_code == 200
    assert r.json()["email"] == "a@test.com"


def test_refresh_and_reuse_detection(client):
    r = client.post("/api/auth/register", json={"email": "a@test.com", "password": "SuperSecure1234!"})
    rt1 = r.json()["refresh_token"]
    r = client.post("/api/auth/refresh", json={"refresh_token": rt1})
    assert r.status_code == 200
    rt2 = r.json()["refresh_token"]
    r = client.post("/api/auth/refresh", json={"refresh_token": rt1})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "AUTH_REFRESH_REUSE_DETECTED"
    r = client.post("/api/auth/refresh", json={"refresh_token": rt2})
    assert r.status_code == 401


def test_login_enumeration_parity(client):
    client.post("/api/auth/register", json={"email": "a@test.com", "password": "SuperSecure1234!"})
    r1 = client.post("/api/auth/login", json={"email": "a@test.com", "password": "wrongpassword!!"})
    r2 = client.post("/api/auth/login", json={"email": "nobody@x.com", "password": "wrongpassword!!"})
    assert r1.status_code == 401
    assert r2.status_code == 401
    assert r1.json()["error"]["code"] == r2.json()["error"]["code"]




def test_register_is_rate_limited(client):
    """The limiter must still bite.

    conftest resets its counters between tests so limits cannot leak across the
    suite. That reset would also hide the limiter failing open, so this test
    exhausts the budget inside a single test and asserts the refusal.
    """
    last = None
    for i in range(12):
        last = client.post(
            "/api/auth/register",
            json={"email": f"rl{i}@test.com", "password": "SuperSecure1234!"},
        )
    assert last.status_code == 429
    assert last.json()["error"]["code"] == "RATE_LIMITED"
