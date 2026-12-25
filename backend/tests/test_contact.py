from contextlib import contextmanager
import logging
from unittest.mock import AsyncMock

import pytest

from app.models.contact import ContactInquiry
from app.services.email_service import EmailResult
from app.utils.rate_limiter import contact_limiter


@pytest.fixture(autouse=True)
def reset_contact_rate_limiter():
    contact_limiter.reset()
    yield
    contact_limiter.reset()


@contextmanager
def _enable_logger_temporarily(logger_name: str):
    """Temporarily un-disable a logger (e.g., after Alembic fileConfig) and restore state."""
    target_logger = logging.getLogger(logger_name)
    previous_disabled = target_logger.disabled
    previous_propagate = target_logger.propagate
    target_logger.disabled = False
    target_logger.propagate = True
    try:
        yield target_logger
    finally:
        target_logger.disabled = previous_disabled
        target_logger.propagate = previous_propagate


def _mock_contact_emails(
    monkeypatch,
    *,
    ack_result=None,
    admin_result=None,
):
    """Mock contact route email dispatchers to avoid real Resend requests."""
    mock_ack = AsyncMock(return_value=ack_result or EmailResult(success=True))
    mock_admin = AsyncMock(return_value=admin_result or EmailResult(success=True))
    monkeypatch.setattr("app.routes.contact.send_contact_acknowledgement", mock_ack)
    monkeypatch.setattr("app.routes.contact.send_contact_admin_notification", mock_admin)
    return mock_ack, mock_admin


def test_submit_contact_inquiry_success(client, monkeypatch):
    mock_ack, mock_admin = _mock_contact_emails(monkeypatch)
    response = client.post(
        "/api/v1/contact",
        json={
            "name": "Sarah Connor",
            "email": "sarah@cyberdyne.com",
            "message": "I would like more information on rolling over my 401(k) to a crypto IRA."
        }
    )
    assert response.status_code == 201
    data = response.json()
    assert data["name"] == "Sarah Connor"
    assert data["email"] == "sarah@cyberdyne.com"
    assert "Thank you" in data["message"]
    mock_ack.assert_called_once_with("Sarah Connor", "sarah@cyberdyne.com")
    mock_admin.assert_called_once_with(
        "Sarah Connor",
        "sarah@cyberdyne.com",
        "I would like more information on rolling over my 401(k) to a crypto IRA.",
    )


def test_submit_contact_inquiry_invalid(client):
    # Missing message and invalid email
    response = client.post(
        "/api/v1/contact",
        json={
            "name": "A",
            "email": "invalid-email",
            "message": "short"
        }
    )
    assert response.status_code == 422


def test_contact_acknowledgement_failure_logs_masked_email(
    client, db_session, monkeypatch, caplog
):
    """Acknowledgement failure warning must mask the user's email in route logs."""
    _mock_contact_emails(
        monkeypatch,
        ack_result=EmailResult(success=False, error="Resend outage"),
        admin_result=EmailResult(success=True),
    )

    with _enable_logger_temporarily("app.routes.contact"):
        with caplog.at_level(logging.WARNING, logger="app.routes.contact"):
            response = client.post(
                "/api/v1/contact",
                json={
                    "name": "Sarah Connor",
                    "email": "Secret.Lead@example.com",
                    "message": "I would like guidance on transferring my retirement account.",
                },
            )

    assert response.status_code == 201
    inquiry_id = response.json()["id"]
    saved_inquiry = (
        db_session.query(ContactInquiry)
        .filter(ContactInquiry.id == inquiry_id)
        .first()
    )
    assert saved_inquiry is not None
    assert saved_inquiry.name == "Sarah Connor"
    assert saved_inquiry.email == "secret.lead@example.com"
    assert (
        saved_inquiry.message
        == "I would like guidance on transferring my retirement account."
    )

    route_messages = [
        rec.getMessage()
        for rec in caplog.records
        if rec.name == "app.routes.contact"
    ]
    assert len(route_messages) == 1
    assert "Acknowledgement email failed" in route_messages[0]
    assert "s***@example.com" in route_messages[0]
    all_logged = "\n".join(rec.getMessage() for rec in caplog.records).lower()
    assert "secret.lead@example.com" not in all_logged
    assert "secret.lead" not in all_logged

