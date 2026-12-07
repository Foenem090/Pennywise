import inspect
import logging
from contextlib import contextmanager
from datetime import datetime
from unittest.mock import MagicMock

from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError, TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import QueuePool

from app.config import settings
from app.database import get_db
from app.main import app
from app.routes.health import health_check, readiness_check

BASELINE_SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "strict-origin-when-cross-origin",
    "permissions-policy": "geolocation=(), microphone=(), camera=(), payment=(), usb=()",
}


@contextmanager
def _override_get_db(override_fn):
    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_fn
    try:
        yield
    finally:
        if previous is not None:
            app.dependency_overrides[get_db] = previous
        else:
            app.dependency_overrides.pop(get_db, None)


def _assert_security_headers(response, expect_hsts: bool = False):
    for header, expected in BASELINE_SECURITY_HEADERS.items():
        assert response.headers.get(header) == expected
    if expect_hsts:
        assert (
            response.headers.get("strict-transport-security")
            == "max-age=31536000; includeSubDomains"
        )
    else:
        assert "strict-transport-security" not in response.headers


# ---------------------------------------------------------------------------
# Liveness: GET /api/v1/health
# ---------------------------------------------------------------------------


def test_health_check(client):
    response = client.get("/api/v1/health")
    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert data["status"] == "healthy"
    assert data["service"] == settings.PROJECT_NAME
    assert data["version"] == settings.VERSION
    assert "database" not in data
    datetime.fromisoformat(data["timestamp"])
    _assert_security_headers(response)


def test_liveness_remains_healthy_without_database_dependency():
    """Liveness must stay 200 even if no working database session is reachable."""
    def broken_get_db():
        raise AssertionError("Liveness check must not acquire a database session")
        yield  # pragma: no cover

    with _override_get_db(broken_get_db):
        with TestClient(app) as tc:
            response = tc.get("/api/v1/health")

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["status"] == "healthy"


# ---------------------------------------------------------------------------
# Readiness: GET /api/v1/health/ready
# ---------------------------------------------------------------------------


def test_readiness_endpoint_is_sync_to_avoid_blocking_event_loop():
    assert inspect.iscoroutinefunction(health_check)
    assert not inspect.iscoroutinefunction(readiness_check)


def test_readiness_check_database_connected(client):
    """Execute real SELECT 1 against the active test database session."""
    response = client.get("/api/v1/health/ready")
    assert response.status_code == status.HTTP_200_OK

    data = response.json()
    assert data["status"] == "ready"
    assert data["database"] == "connected"
    assert data["service"] == settings.PROJECT_NAME
    assert data["version"] == settings.VERSION
    datetime.fromisoformat(data["timestamp"])
    _assert_security_headers(response)


def test_readiness_check_https_security_headers():
    with TestClient(app, base_url="https://testserver") as https_client:
        response = https_client.get("/api/v1/health/ready")
    assert response.status_code == status.HTTP_200_OK
    _assert_security_headers(response, expect_hsts=True)


def test_readiness_check_database_failure_returns_503_and_sanitizes_output(client, caplog):
    """Connection/query errors must return 503 and never leak DSNs, credentials, SQL, or traces."""
    leaked_dsn = "postgresql+psycopg://secret_user:secret_pass@secret-db.neon.tech:5432/pennywise_prod"
    mock_session = MagicMock()
    mock_session.execute.side_effect = OperationalError(
        "SELECT 1",
        {},
        Exception(f"connection failed to {leaked_dsn} during query SELECT 1"),
    )

    closed = False

    def failing_get_db():
        nonlocal closed
        try:
            yield mock_session
        finally:
            mock_session.close()
            closed = True

    with caplog.at_level(logging.WARNING, logger="pennywise.health"):
        with _override_get_db(failing_get_db):
            response = client.get("/api/v1/health/ready")

    assert closed is True
    mock_session.close.assert_called_once()
    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    _assert_security_headers(response)

    data = response.json()
    assert data["status"] == "unavailable"
    assert data["database"] == "unavailable"
    assert data["service"] == settings.PROJECT_NAME
    assert data["version"] == settings.VERSION
    datetime.fromisoformat(data["timestamp"])

    body_and_logs = response.text + "\n" + "\n".join(rec.getMessage() for rec in caplog.records)
    for forbidden in [
        "secret_user",
        "secret_pass",
        "secret-db.neon.tech",
        "pennywise_prod",
        "postgresql+psycopg",
        "SELECT 1",
        "Traceback",
    ]:
        assert forbidden not in body_and_logs

    assert any("OperationalError" in rec.getMessage() for rec in caplog.records)


def test_readiness_check_pool_acquisition_timeout_returns_503_and_recovers(tmp_path):
    """Real SQLAlchemy QueuePool exhaustion raises TimeoutError -> 503, then recovers cleanly."""
    pool_db = tmp_path / "pool_timeout.db"
    pool_engine = create_engine(
        f"sqlite:///{pool_db}",
        poolclass=QueuePool,
        pool_size=1,
        max_overflow=0,
        pool_timeout=0.05,
    )
    PoolSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=pool_engine)

    def pool_get_db():
        db = PoolSessionLocal()
        try:
            yield db
        finally:
            db.close()

    try:
        with _override_get_db(pool_get_db):
            with TestClient(app) as tc:
                # Hold the only connection in the pool so readiness checkout times out.
                held_conn = pool_engine.connect()
                try:
                    failed_res = tc.get("/api/v1/health/ready")
                finally:
                    held_conn.close()

                assert failed_res.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
                assert failed_res.json()["status"] == "unavailable"
                assert failed_res.json()["database"] == "unavailable"
                _assert_security_headers(failed_res)

                recovered_res = tc.get("/api/v1/health/ready")
                assert recovered_res.status_code == status.HTTP_200_OK
                assert recovered_res.json()["database"] == "connected"
    finally:
        pool_engine.dispose()


def test_readiness_check_driver_timeout_error_returns_503(client, caplog):
    mock_session = MagicMock()
    mock_session.execute.side_effect = TimeoutError("timed out talking to internal-host:5432")

    def timeout_get_db():
        try:
            yield mock_session
        finally:
            mock_session.close()

    with caplog.at_level(logging.WARNING, logger="pennywise.health"):
        with _override_get_db(timeout_get_db):
            response = client.get("/api/v1/health/ready")

    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert response.json()["database"] == "unavailable"
    assert "internal-host" not in response.text
    assert all("internal-host" not in rec.getMessage() for rec in caplog.records)
    assert any("TimeoutError" in rec.getMessage() for rec in caplog.records)


def test_readiness_does_not_swallow_unrelated_programming_errors():
    """Exception boundary is scoped to DB/network/timeout errors, not arbitrary bugs."""
    mock_session = MagicMock()
    mock_session.execute.side_effect = RuntimeError("unexpected programming error")

    def buggy_get_db():
        try:
            yield mock_session
        finally:
            mock_session.close()

    with _override_get_db(buggy_get_db):
        with TestClient(app, raise_server_exceptions=False) as tc:
            response = tc.get("/api/v1/health/ready")

    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert response.json() == {
        "detail": "An unexpected error occurred. Please try again later."
    }


def test_liveness_and_readiness_exempt_from_rate_limiting():
    """Both /api/v1/health and /api/v1/health/ready must never trigger HTTP 429."""
    with TestClient(app, client=("10.0.0.99", 50000)) as ip_client:
        for _ in range(65):
            live_res = ip_client.get("/api/v1/health")
            assert live_res.status_code == status.HTTP_200_OK

            ready_res = ip_client.get("/api/v1/health/ready")
            assert ready_res.status_code == status.HTTP_200_OK
            assert ready_res.json()["database"] == "connected"


def test_real_get_db_closes_session_when_readiness_fails(monkeypatch):
    """Exercise the real get_db() generator to confirm session closure on DB failure."""
    import app.database as database_module

    mock_session = MagicMock()
    mock_session.execute.side_effect = OperationalError(
        "SELECT 1", {}, Exception("db down")
    )
    monkeypatch.setattr(database_module, "SessionLocal", lambda: mock_session)

    previous = app.dependency_overrides.pop(get_db, None)
    try:
        with TestClient(app) as tc:
            response = tc.get("/api/v1/health/ready")
    finally:
        if previous is not None:
            app.dependency_overrides[get_db] = previous

    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert response.json()["database"] == "unavailable"
    mock_session.close.assert_called_once()


def test_readiness_check_works_in_production_mode(db_session):
    """Readiness stays enabled when ENVIRONMENT=production disables docs."""
    from app.config import Settings
    from app.main import create_app

    prod_app = create_app(Settings(_env_file=None, ENVIRONMENT="production"))

    def override_get_db():
        yield db_session

    prod_app.dependency_overrides[get_db] = override_get_db
    with TestClient(prod_app) as prod_client:
        response = prod_client.get("/api/v1/health/ready")

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["status"] == "ready"
    assert response.json()["database"] == "connected"


def test_readiness_check_pre_yield_get_db_failure_returns_503(client, caplog):
    """Failures raised inside get_db() before yielding a session must still return sanitized 503."""
    leaked_dsn = "postgresql+psycopg://secret_user:secret_pass@secret-db.neon.tech:5432/pennywise_prod"

    def pre_yield_failing_get_db():
        raise OperationalError(
            "CONNECT",
            {},
            Exception(f"pre-yield failure connecting to {leaked_dsn}"),
        )
        yield  # pragma: no cover

    with caplog.at_level(logging.WARNING, logger="pennywise.health"):
        with _override_get_db(pre_yield_failing_get_db):
            response = client.get("/api/v1/health/ready")

    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    _assert_security_headers(response)

    data = response.json()
    assert data["status"] == "unavailable"
    assert data["database"] == "unavailable"
    assert data["service"] == settings.PROJECT_NAME
    assert data["version"] == settings.VERSION
    datetime.fromisoformat(data["timestamp"])

    body_and_logs = response.text + "\n" + "\n".join(rec.getMessage() for rec in caplog.records)
    for forbidden in [
        "secret_user",
        "secret_pass",
        "secret-db.neon.tech",
        "pennywise_prod",
        "postgresql+psycopg",
        "CONNECT",
        "Traceback",
    ]:
        assert forbidden not in body_and_logs

    assert any("OperationalError" in rec.getMessage() for rec in caplog.records)


def test_readiness_check_real_get_db_session_acquisition_failure_returns_503(monkeypatch, caplog):
    """Real get_db() failing inside SessionLocal() before yielding must return sanitized 503."""
    import app.database as database_module

    def failing_session_local():
        raise SQLAlchemyTimeoutError("pool acquisition failed at internal-db:5432")

    monkeypatch.setattr(database_module, "SessionLocal", failing_session_local)

    previous = app.dependency_overrides.pop(get_db, None)
    try:
        with caplog.at_level(logging.WARNING, logger="pennywise.health"):
            with TestClient(app) as tc:
                response = tc.get("/api/v1/health/ready")
    finally:
        if previous is not None:
            app.dependency_overrides[get_db] = previous

    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    _assert_security_headers(response)
    assert response.json()["status"] == "unavailable"
    assert response.json()["database"] == "unavailable"
    assert "internal-db" not in response.text
    assert all("internal-db" not in rec.getMessage() for rec in caplog.records)
    assert any("TimeoutError" in rec.getMessage() for rec in caplog.records)


def test_readiness_pre_yield_programming_error_not_swallowed():
    """Unrelated programming errors raised before yield must not be masked as 503."""
    def buggy_pre_yield_get_db():
        raise RuntimeError("unexpected pre-yield bug")
        yield  # pragma: no cover

    with _override_get_db(buggy_pre_yield_get_db):
        with TestClient(app, raise_server_exceptions=False) as tc:
            response = tc.get("/api/v1/health/ready")

    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert response.json() == {
        "detail": "An unexpected error occurred. Please try again later."
    }

