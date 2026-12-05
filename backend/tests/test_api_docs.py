"""
Tests for environment-gated FastAPI documentation endpoints (/docs, /redoc, /openapi.json).

All tests construct isolated Settings and FastAPI instances via create_app()
so production configuration tests never leak into global settings or other test suites.
"""
from fastapi import status
from fastapi.testclient import TestClient

from app.config import Settings, settings as global_settings
from app.database import get_db
from app.main import create_app


def _make_isolated_client(env_value: str | None, db_session=None) -> TestClient:
    isolated_settings = Settings(_env_file=None, ENVIRONMENT=env_value)
    isolated_app = create_app(isolated_settings)

    if db_session is not None:
        def override_get_db():
            try:
                yield db_session
            finally:
                pass

        isolated_app.dependency_overrides[get_db] = override_get_db

    return TestClient(isolated_app)


# ---------------------------------------------------------------------------
# Settings environment normalization tests
# ---------------------------------------------------------------------------


def test_environment_defaults_to_development(monkeypatch):
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    s = Settings(_env_file=None)
    assert s.ENVIRONMENT == "development"
    assert s.is_production is False
    assert s.docs_enabled is True


def test_environment_normalizes_case_and_whitespace(monkeypatch):
    s_upper = Settings(_env_file=None, ENVIRONMENT="  PRODUCTION  ")
    assert s_upper.ENVIRONMENT == "production"
    assert s_upper.is_production is True
    assert s_upper.docs_enabled is False

    s_mixed = Settings(_env_file=None, ENVIRONMENT="\tStaging\n")
    assert s_mixed.ENVIRONMENT == "staging"
    assert s_mixed.is_production is False
    assert s_mixed.docs_enabled is True

    s_blank = Settings(_env_file=None, ENVIRONMENT="   ")
    assert s_blank.ENVIRONMENT == "development"
    assert s_blank.docs_enabled is True

    s_none = Settings(_env_file=None, ENVIRONMENT=None)
    assert s_none.ENVIRONMENT == "development"
    assert s_none.docs_enabled is True

    monkeypatch.setenv("ENVIRONMENT", " Production ")
    s_env = Settings(_env_file=None)
    assert s_env.ENVIRONMENT == "production"
    assert s_env.docs_enabled is False


# ---------------------------------------------------------------------------
# Development / default mode tests
# ---------------------------------------------------------------------------


def test_docs_endpoints_enabled_in_development_mode():
    with _make_isolated_client("development") as dev_client:
        for endpoint in ["/docs", "/redoc", "/openapi.json"]:
            response = dev_client.get(endpoint)
            assert response.status_code == status.HTTP_200_OK, f"Expected 200 for {endpoint}"

        root_res = dev_client.get("/")
        assert root_res.status_code == status.HTTP_200_OK
        root_body = root_res.json()
        assert root_body["message"] == "Welcome to Penny Wise API"
        assert root_body["health"] == "/api/v1/health"
        assert root_body["documentation"] == "/docs"


def test_docs_endpoints_enabled_for_non_production_environments():
    with _make_isolated_client("staging") as staging_client:
        for endpoint in ["/docs", "/redoc", "/openapi.json"]:
            assert staging_client.get(endpoint).status_code == status.HTTP_200_OK
        assert staging_client.get("/").json().get("documentation") == "/docs"


# ---------------------------------------------------------------------------
# Production mode tests
# ---------------------------------------------------------------------------


def test_docs_endpoints_disabled_in_production_mode():
    with _make_isolated_client("  PRODUCTION ") as prod_client:
        for endpoint in ["/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"]:
            response = prod_client.get(endpoint)
            assert response.status_code == status.HTTP_404_NOT_FOUND, (
                f"Expected 404 for {endpoint} in production mode"
            )
            assert response.headers.get("x-content-type-options") == "nosniff"
            assert response.headers.get("x-frame-options") == "DENY"


def test_root_does_not_advertise_docs_in_production_mode():
    with _make_isolated_client("production") as prod_client:
        response = prod_client.get("/")
        assert response.status_code == status.HTTP_200_OK
        body = response.json()
        assert body["message"] == "Welcome to Penny Wise API"
        assert body["health"] == "/api/v1/health"
        assert "documentation" not in body


def test_api_endpoints_remain_functional_in_production_mode(db_session):
    with _make_isolated_client("production", db_session=db_session) as prod_client:
        health_res = prod_client.get("/api/v1/health")
        assert health_res.status_code == status.HTTP_200_OK
        assert health_res.json()["status"] == "healthy"

        rates_res = prod_client.get("/api/v1/calculator/rates")
        assert rates_res.status_code == status.HTTP_200_OK
        assert "rates" in rates_res.json()

        estimate_res = prod_client.post(
            "/api/v1/calculator/estimate",
            json={"asset": "USDC", "amount": 1000},
        )
        assert estimate_res.status_code == status.HTTP_200_OK
        assert estimate_res.json()["asset"] == "USDC"


def test_production_mode_tests_do_not_leak_into_default_app(client: TestClient):
    assert global_settings.ENVIRONMENT != "production"
    for endpoint in ["/docs", "/redoc", "/openapi.json"]:
        assert client.get(endpoint).status_code == status.HTTP_200_OK
    assert client.get("/").json().get("documentation") == "/docs"
