"""
Tests for the Penny Wise email service and email-dispatching routes.

All Resend API calls are intercepted with respx so no real emails are sent.
The tests verify:
  - Email service behaviour: success, timeout, 4xx error, missing config
  - Newsletter route: welcome + admin emails on new subscription
  - Newsletter route: NO re-send on duplicate active subscription
  - Newsletter route: DB record survives a failed email dispatch
  - Contact route: ack + admin emails on new inquiry
  - Contact route: DB record survives a failed email dispatch
"""

import asyncio
from contextlib import contextmanager
import json
import logging
import time

import httpx
from pydantic import SecretStr, ValidationError
import pytest
import respx
from httpx import Response as HttpxResponse

from app.config import Settings
from app.services import email_service as email_service_module
from app.services.email_service import (
    RESEND_DISPATCH_DEADLINE_SECONDS,
    RESEND_TIMEOUT,
    EmailResult,
    _dispatch,
    _mask_email,
    send_contact_acknowledgement,
    send_contact_admin_notification,
    send_newsletter_admin_notification,
    send_newsletter_welcome,
)


# ── Helpers ────────────────────────────────────────────────────────────────

RESEND_URL = "https://api.resend.com/emails"

MOCK_API_KEY = "re_test_key_123"
MOCK_FROM = "test@pennywise.test"
MOCK_ADMIN = "admin@pennywise.test"


def _patch_settings(
    monkeypatch,
    *,
    api_key=MOCK_API_KEY,
    mail_from=MOCK_FROM,
    admin=MOCK_ADMIN,
    frontend_url=None,
):
    """Override email-related settings for the duration of a test."""
    from app import config as cfg_module
    monkeypatch.setattr(cfg_module.settings, "RESEND_API_KEY", api_key)
    monkeypatch.setattr(cfg_module.settings, "MAIL_FROM", mail_from)
    monkeypatch.setattr(cfg_module.settings, "ADMIN_EMAIL", admin)
    if frontend_url is not None:
        monkeypatch.setattr(cfg_module.settings, "FRONTEND_URL", frontend_url)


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


# ══════════════════════════════════════════════════════════════════════════
# 1. Email service unit tests
# ══════════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
@respx.mock
async def test_dispatch_success(monkeypatch):
    """_dispatch returns success=True with a message_id on HTTP 200."""
    _patch_settings(monkeypatch)
    respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(200, json={"id": "msg_abc123"})
    )

    result = await _dispatch(
        to="user@example.com",
        subject="Test",
        html_body="<p>Hello</p>",
        text_body="Hello",
    )

    assert result.success is True
    assert result.message_id == "msg_abc123"
    assert result.error is None


@pytest.mark.asyncio
@respx.mock
async def test_dispatch_resend_4xx(monkeypatch):
    """_dispatch returns success=False when Resend returns a 4xx."""
    _patch_settings(monkeypatch)
    respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(422, json={"message": "Invalid from address"})
    )

    result = await _dispatch(
        to="user@example.com",
        subject="Test",
        html_body="<p>Hi</p>",
        text_body="Hi",
    )

    assert result.success is False
    assert "422" in result.error


@pytest.mark.asyncio
@respx.mock
async def test_dispatch_resend_5xx(monkeypatch):
    """_dispatch returns success=False when Resend returns a 5xx."""
    _patch_settings(monkeypatch)
    respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(500, json={"message": "Internal Server Error"})
    )

    result = await _dispatch(
        to="user@example.com",
        subject="Test",
        html_body="<p>Hi</p>",
        text_body="Hi",
    )

    assert result.success is False
    assert "500" in result.error


@pytest.mark.asyncio
async def test_dispatch_missing_api_key(monkeypatch):
    """_dispatch returns success=False when RESEND_API_KEY is not configured."""
    _patch_settings(monkeypatch, api_key=None)

    result = await _dispatch(
        to="user@example.com",
        subject="Test",
        html_body="<p>Hi</p>",
        text_body="Hi",
    )

    assert result.success is False
    assert "not configured" in result.error.lower()


@pytest.mark.asyncio
async def test_dispatch_missing_mail_from(monkeypatch):
    """_dispatch returns success=False when MAIL_FROM is not configured."""
    _patch_settings(monkeypatch, mail_from="")

    result = await _dispatch(
        to="user@example.com",
        subject="Test",
        html_body="<p>Hi</p>",
        text_body="Hi",
    )

    assert result.success is False
    assert "not configured" in result.error.lower()


@pytest.mark.asyncio
@respx.mock
async def test_dispatch_timeout(monkeypatch):
    """_dispatch returns success=False on network timeout."""
    import httpx
    _patch_settings(monkeypatch)
    respx.post(RESEND_URL).mock(side_effect=httpx.TimeoutException("timed out"))

    result = await _dispatch(
        to="user@example.com",
        subject="Test",
        html_body="<p>Hi</p>",
        text_body="Hi",
    )

    assert result.success is False
    assert "timed out" in result.error.lower()


# ── High-level send_* helpers ──────────────────────────────────────────────

@pytest.mark.asyncio
@respx.mock
async def test_send_newsletter_welcome(monkeypatch):
    """send_newsletter_welcome dispatches to the subscriber's address."""
    _patch_settings(monkeypatch)
    route = respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(200, json={"id": "welcome_001"})
    )

    result = await send_newsletter_welcome("alice@example.com")

    assert result.success is True
    # Verify the payload sent to Resend
    request_body = route.calls[0].request
    import json
    body = json.loads(request_body.content)
    assert body["to"] == ["alice@example.com"]
    assert "Welcome" in body["subject"]
    assert MOCK_FROM == body["from"]


@pytest.mark.asyncio
@respx.mock
async def test_send_newsletter_admin_notification(monkeypatch):
    """send_newsletter_admin_notification dispatches to ADMIN_EMAIL."""
    _patch_settings(monkeypatch)
    route = respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(200, json={"id": "admin_001"})
    )

    result = await send_newsletter_admin_notification("alice@example.com")

    assert result.success is True
    import json
    body = json.loads(route.calls[0].request.content)
    assert body["to"] == [MOCK_ADMIN]
    assert "alice@example.com" in body["subject"]


@pytest.mark.asyncio
async def test_send_newsletter_admin_no_admin_email(monkeypatch):
    """send_newsletter_admin_notification returns failure when ADMIN_EMAIL is unset."""
    _patch_settings(monkeypatch, admin=None)

    result = await send_newsletter_admin_notification("alice@example.com")

    assert result.success is False
    assert "admin email" in result.error.lower()


@pytest.mark.asyncio
@respx.mock
async def test_send_contact_acknowledgement(monkeypatch):
    """send_contact_acknowledgement dispatches to the sender's address."""
    _patch_settings(monkeypatch)
    route = respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(200, json={"id": "ack_001"})
    )

    result = await send_contact_acknowledgement("Bob", "bob@example.com")

    assert result.success is True
    import json
    body = json.loads(route.calls[0].request.content)
    assert body["to"] == ["bob@example.com"]
    assert "received" in body["subject"].lower()


@pytest.mark.asyncio
@respx.mock
async def test_send_contact_admin_notification(monkeypatch):
    """send_contact_admin_notification dispatches to ADMIN_EMAIL with full details."""
    _patch_settings(monkeypatch)
    route = respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(200, json={"id": "cadmin_001"})
    )

    result = await send_contact_admin_notification(
        "Bob", "bob@example.com", "I need help with my IRA rollover."
    )

    assert result.success is True
    import json
    body = json.loads(route.calls[0].request.content)
    assert body["to"] == [MOCK_ADMIN]
    assert "Bob" in body["subject"]
    # Ensure the user's message is in the HTML body
    assert "IRA rollover" in body["html"]
    # Ensure user message is HTML-escaped (no raw injection)
    assert "<script>" not in body["html"]


@pytest.mark.asyncio
@respx.mock
async def test_html_escaping_in_contact_admin(monkeypatch):
    """User-supplied HTML is escaped before insertion into email templates."""
    _patch_settings(monkeypatch)
    respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(200, json={"id": "escape_001"})
    )

    malicious_message = "<script>alert('xss')</script> Normal text"
    result = await send_contact_admin_notification(
        "<Evil>", "evil@example.com", malicious_message
    )

    assert result.success is True
    import json
    body = json.loads(respx.calls[0].request.content)
    # Raw tags must not appear in email HTML
    assert "<script>" not in body["html"]
    assert "<Evil>" not in body["html"]
    # Escaped versions must be present
    assert "&lt;script&gt;" in body["html"]


# ══════════════════════════════════════════════════════════════════════════
# 2. Newsletter route integration tests
# ══════════════════════════════════════════════════════════════════════════

@respx.mock
def test_newsletter_subscribe_sends_emails(client, monkeypatch):
    """POST /newsletter/subscribe dispatches welcome + admin emails for new subscriber."""
    _patch_settings(monkeypatch)
    respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(200, json={"id": "mock_id"})
    )

    resp = client.post(
        "/api/v1/newsletter/subscribe",
        json={"email": "new_subscriber@example.com"},
    )

    assert resp.status_code == 201
    data = resp.json()
    assert "inbox" in data["message"].lower() or "subscrib" in data["message"].lower()
    # Two emails dispatched: welcome + admin
    assert len(respx.calls) == 2


@respx.mock
def test_newsletter_duplicate_active_no_emails(client, monkeypatch):
    """Duplicate active subscription does NOT trigger another email dispatch."""
    _patch_settings(monkeypatch)
    respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(200, json={"id": "mock_id"})
    )

    email = "dup_active@example.com"
    # First subscription — 2 emails
    client.post("/api/v1/newsletter/subscribe", json={"email": email})
    call_count_after_first = len(respx.calls)

    # Second subscription (duplicate active) — 0 additional emails
    resp = client.post("/api/v1/newsletter/subscribe", json={"email": email})

    assert resp.status_code == 200
    assert "already subscribed" in resp.json()["message"].lower()
    assert len(respx.calls) == call_count_after_first  # no new calls


@respx.mock
def test_newsletter_db_record_survives_email_failure(client, monkeypatch):
    """DB subscription is saved even when Resend API returns an error."""
    _patch_settings(monkeypatch)
    respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(500, json={"message": "Internal Error"})
    )

    resp = client.post(
        "/api/v1/newsletter/subscribe",
        json={"email": "fail_email@example.com"},
    )

    # API still returns 201 — DB write succeeded
    assert resp.status_code == 201
    # Confirm record exists via duplicate check
    resp2 = client.post(
        "/api/v1/newsletter/subscribe",
        json={"email": "fail_email@example.com"},
    )
    assert resp2.status_code == 200
    assert "already subscribed" in resp2.json()["message"].lower()


# ══════════════════════════════════════════════════════════════════════════
# 3. Contact route integration tests
# ══════════════════════════════════════════════════════════════════════════

@respx.mock
def test_contact_submit_sends_emails(client, monkeypatch):
    """POST /contact dispatches ack + admin emails for a new inquiry."""
    _patch_settings(monkeypatch)
    respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(200, json={"id": "mock_id"})
    )

    resp = client.post(
        "/api/v1/contact",
        json={
            "name": "Jane Doe",
            "email": "jane@example.com",
            "message": "I am interested in rolling over my 401k.",
        },
    )

    assert resp.status_code == 201
    data = resp.json()
    assert "confirmation" in data["message"].lower() or "inbox" in data["message"].lower()
    # Two emails: user ack + admin notification
    assert len(respx.calls) == 2


@respx.mock
def test_contact_db_record_survives_email_failure(client, monkeypatch):
    """Contact inquiry is saved in DB even when Resend API fails."""
    _patch_settings(monkeypatch)
    respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(503, json={"message": "Service Unavailable"})
    )

    resp = client.post(
        "/api/v1/contact",
        json={
            "name": "John Fail",
            "email": "john.fail@example.com",
            "message": "My email provider is down.",
        },
    )

    # Route must still return 201 — DB write succeeded
    assert resp.status_code == 201
    data = resp.json()
    assert data["name"] == "John Fail"
    assert data["email"] == "john.fail@example.com"


def test_contact_invalid_email_rejected(client, monkeypatch):
    """Contact form with an invalid email address is rejected with 422."""
    _patch_settings(monkeypatch)

    resp = client.post(
        "/api/v1/contact",
        json={
            "name": "Bad Actor",
            "email": "not-an-email",
            "message": "Trying to inject bad data.",
        },
    )

    assert resp.status_code == 422


# ══════════════════════════════════════════════════════════════════════════
# 4. Frontend URL & CORS configuration tests
# ══════════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
@respx.mock
async def test_newsletter_welcome_uses_configured_frontend_url(monkeypatch):
    """Newsletter welcome email uses the configured FRONTEND_URL in HTML and text."""
    prod_url = "https://pennywise.example.com"
    _patch_settings(monkeypatch, frontend_url=prod_url)
    route = respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(200, json={"id": "welcome_prod"})
    )

    result = await send_newsletter_welcome("subscriber@example.com")

    assert result.success is True
    import json
    body = json.loads(route.calls[0].request.content)
    assert f'href="{prod_url}"' in body["html"]
    assert f"Visit Penny Wise: {prod_url}" in body["text"]


@pytest.mark.asyncio
@respx.mock
async def test_newsletter_welcome_uses_default_local_url(monkeypatch):
    """Newsletter welcome email uses http://localhost:5173 when default."""
    _patch_settings(monkeypatch, frontend_url="http://localhost:5173")
    route = respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(200, json={"id": "welcome_local"})
    )

    result = await send_newsletter_welcome("subscriber@example.com")

    assert result.success is True
    import json
    body = json.loads(route.calls[0].request.content)
    assert 'href="http://localhost:5173"' in body["html"]
    assert "Visit Penny Wise: http://localhost:5173" in body["text"]


@pytest.mark.asyncio
@respx.mock
async def test_contact_ack_uses_configured_frontend_url(monkeypatch):
    """Contact acknowledgement email uses the configured FRONTEND_URL in links."""
    prod_url = "https://pennywise.example.com"
    _patch_settings(monkeypatch, frontend_url=prod_url)
    route = respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(200, json={"id": "ack_prod"})
    )

    result = await send_contact_acknowledgement("Jane", "jane@example.com")

    assert result.success is True
    import json
    body = json.loads(route.calls[0].request.content)
    assert f'href="{prod_url}"' in body["html"]
    assert f"FAQ: {prod_url}/faq" in body["text"]
    assert f"Markets: {prod_url}/markets" in body["text"]
    assert f"Earn calculator: {prod_url}/earn" in body["text"]


@pytest.mark.asyncio
@respx.mock
async def test_contact_ack_uses_default_local_url(monkeypatch):
    """Contact acknowledgement email uses http://localhost:5173 when default."""
    _patch_settings(monkeypatch, frontend_url="http://localhost:5173")
    route = respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(200, json={"id": "ack_local"})
    )

    result = await send_contact_acknowledgement("Jane", "jane@example.com")

    assert result.success is True
    import json
    body = json.loads(route.calls[0].request.content)
    assert 'href="http://localhost:5173"' in body["html"]
    assert "FAQ: http://localhost:5173/faq" in body["text"]
    assert "Markets: http://localhost:5173/markets" in body["text"]
    assert "Earn calculator: http://localhost:5173/earn" in body["text"]


ALL_LOCALHOST_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]


def test_cors_origins_single_string(monkeypatch):
    """CORS validator handles a single production URL as a string.
    When an external origin is explicitly provided, localhost origins are NOT injected."""
    from app.config import Settings
    s = Settings(CORS_ORIGINS="https://pennywise.example.com")
    assert "https://pennywise.example.com" in s.CORS_ORIGINS
    for local in ALL_LOCALHOST_ORIGINS:
        assert local not in s.CORS_ORIGINS


def test_cors_origins_parsing_comma_separated(monkeypatch):
    """CORS validator correctly parses multiple comma-separated production URLs.
    When external origins are explicitly provided, localhost origins are NOT injected."""
    from app.config import Settings
    s = Settings(CORS_ORIGINS="https://pennywise.example.com, https://preview.example.com, https://admin.example.com")
    assert "https://pennywise.example.com" in s.CORS_ORIGINS
    assert "https://preview.example.com" in s.CORS_ORIGINS
    assert "https://admin.example.com" in s.CORS_ORIGINS
    for local in ALL_LOCALHOST_ORIGINS:
        assert local not in s.CORS_ORIGINS


def test_cors_origins_parsing_json_string(monkeypatch):
    """CORS validator correctly parses JSON string array into a list.
    When external origins are explicitly provided, localhost origins are NOT injected."""
    from app.config import Settings
    s = Settings(CORS_ORIGINS='["https://app.example.com", "https://api.example.com"]')
    assert "https://app.example.com" in s.CORS_ORIGINS
    assert "https://api.example.com" in s.CORS_ORIGINS
    for local in ALL_LOCALHOST_ORIGINS:
        assert local not in s.CORS_ORIGINS


def test_cors_origins_parsing_list(monkeypatch):
    """CORS validator correctly accepts a Python list.
    When external origins are explicitly provided, localhost origins are NOT injected."""
    from app.config import Settings
    s = Settings(CORS_ORIGINS=["https://app.example.com", "https://preview.example.com"])
    assert "https://app.example.com" in s.CORS_ORIGINS
    assert "https://preview.example.com" in s.CORS_ORIGINS
    for local in ALL_LOCALHOST_ORIGINS:
        assert local not in s.CORS_ORIGINS


def test_cors_origins_duplicates_removed(monkeypatch):
    """CORS validator removes duplicate origins while preserving order.
    Mixed external + localhost input: external presence means localhost is NOT injected,
    but duplicates within the provided list are still deduplicated."""
    from app.config import Settings
    s = Settings(CORS_ORIGINS="https://dup.com, http://localhost:5173, https://dup.com")
    assert s.CORS_ORIGINS.count("https://dup.com") == 1
    assert s.CORS_ORIGINS.count("http://localhost:5173") == 1


def test_cors_origins_default_fallback():
    """Default Settings configuration contains exactly the four localhost origins."""
    from app.config import Settings
    s = Settings(CORS_ORIGINS=None)
    for local in ALL_LOCALHOST_ORIGINS:
        assert local in s.CORS_ORIGINS


def test_cors_origins_via_environment_variable(monkeypatch):
    """CORS origins supplied via OS environment variable (as on Render) are genuinely exercised.
    When an external origin is supplied via env var, localhost origins are NOT injected."""
    from app.config import Settings
    monkeypatch.setenv("CORS_ORIGINS", "https://render-deployed-frontend.onrender.com")
    s = Settings()
    assert "https://render-deployed-frontend.onrender.com" in s.CORS_ORIGINS
    for local in ALL_LOCALHOST_ORIGINS:
        assert local not in s.CORS_ORIGINS


# ══════════════════════════════════════════════════════════════════════════
# 5. Email resilience, validation, security & settings hardening tests
# ══════════════════════════════════════════════════════════════════════════


def test_resend_timeouts_and_overall_deadline_configured():
    assert RESEND_TIMEOUT.connect is not None and RESEND_TIMEOUT.connect > 0
    assert RESEND_TIMEOUT.read is not None and RESEND_TIMEOUT.read > 0
    assert RESEND_TIMEOUT.write is not None and RESEND_TIMEOUT.write > 0
    assert RESEND_TIMEOUT.pool is not None and RESEND_TIMEOUT.pool > 0
    assert 0 < RESEND_DISPATCH_DEADLINE_SECONDS <= 10.0


def test_resend_settings_masking_and_whitespace_normalization():
    secret_key = "re_synthetic_secret_key_123"

    default_settings = Settings(_env_file=None)
    assert default_settings.RESEND_API_KEY is None
    assert default_settings.MAIL_FROM == "noreply@example.com"
    assert default_settings.ADMIN_EMAIL is None

    blank_settings = Settings(
        _env_file=None,
        RESEND_API_KEY="   \t\n ",
        MAIL_FROM="   \t ",
        ADMIN_EMAIL="   \n ",
    )
    assert blank_settings.RESEND_API_KEY is None
    assert blank_settings.MAIL_FROM == ""
    assert blank_settings.ADMIN_EMAIL is None

    none_mail_from = Settings(_env_file=None, MAIL_FROM=None)
    assert none_mail_from.MAIL_FROM == ""

    configured = Settings(
        _env_file=None,
        RESEND_API_KEY=f"  {secret_key}\t",
        MAIL_FROM="  sender@pennywise.test  ",
        ADMIN_EMAIL="  admin@pennywise.test  ",
    )
    assert isinstance(configured.RESEND_API_KEY, SecretStr)
    assert configured.RESEND_API_KEY.get_secret_value() == secret_key
    assert configured.MAIL_FROM == "sender@pennywise.test"
    assert configured.ADMIN_EMAIL == "admin@pennywise.test"
    assert secret_key not in repr(configured)
    assert secret_key not in str(configured)
    assert secret_key not in repr(configured.RESEND_API_KEY)
    assert secret_key not in str(configured.RESEND_API_KEY)
    assert secret_key not in str(configured.model_dump(mode="json"))

    wrapped = Settings(_env_file=None, RESEND_API_KEY=SecretStr(f"  {secret_key}  "))
    assert wrapped.RESEND_API_KEY is not None
    assert wrapped.RESEND_API_KEY.get_secret_value() == secret_key

    with pytest.raises(ValidationError, match="RESEND_API_KEY must be a string"):
        Settings(_env_file=None, RESEND_API_KEY=12345)
    with pytest.raises(ValidationError, match="MAIL_FROM must be a string"):
        Settings(_env_file=None, MAIL_FROM=12345)
    with pytest.raises(ValidationError, match="ADMIN_EMAIL must be a string"):
        Settings(_env_file=None, ADMIN_EMAIL=12345)


def test_mask_email_hides_recipient_local_part():
    assert _mask_email("alice.investor@example.com") == "a***@example.com"
    assert _mask_email("x@example.com") == "*@example.com"
    assert _mask_email("invalid-address") == "***"


@pytest.mark.asyncio
@respx.mock
@pytest.mark.parametrize("status_code", [200, 201])
async def test_dispatch_accepts_200_and_201_trims_key_and_masks_logs(
    monkeypatch, caplog, status_code
):
    secret_key = "re_synthetic_trimmed_key"
    recipient = "secret_recipient@example.com"
    _patch_settings(
        monkeypatch,
        api_key=f"  {secret_key}  ",
        mail_from="  sender@pennywise.test  ",
    )
    route = respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(status_code, json={"id": "  msg_valid_201  "})
    )

    with (
        _enable_logger_temporarily("app.services.email_service"),
        _enable_logger_temporarily("httpx"),
    ):
        with caplog.at_level(logging.DEBUG):
            result = await _dispatch(
                to=recipient,
                subject="Test",
                html_body="<p>Hi</p>",
                text_body="Hi",
            )

    assert result.success is True
    assert result.message_id == "msg_valid_201"
    assert result.error is None
    assert len(route.calls) == 1

    sent_req = route.calls[0].request
    assert sent_req.headers.get("Authorization") == f"Bearer {secret_key}"
    assert secret_key not in str(sent_req.url)
    assert json.loads(sent_req.content)["from"] == "sender@pennywise.test"

    logged = "\n".join(rec.getMessage() for rec in caplog.records)
    assert secret_key not in logged
    assert recipient not in logged
    assert "secret_recipient" not in logged
    assert "s***@example.com" in logged
    assert "msg_valid_201" in logged


@pytest.mark.asyncio
@respx.mock
@pytest.mark.parametrize("status_code", [200, 201])
@pytest.mark.parametrize(
    "response_kwargs",
    [
        {"content": b"<html>not-json</html>"},
        {"content": b""},
        {"json": ["msg_1"]},
        {"json": None},
        {"json": "msg_1"},
        {"json": 123},
        {"json": {}},
        {"json": {"id": None}},
        {"json": {"id": ""}},
        {"json": {"id": "   "}},
        {"json": {"id": 999}},
    ],
)
async def test_dispatch_rejects_malformed_or_unexpected_2xx_payloads_without_retry(
    monkeypatch, caplog, status_code, response_kwargs
):
    secret_key = "re_synthetic_malformed_2xx"
    recipient = "victim_user@example.com"
    _patch_settings(monkeypatch, api_key=secret_key)
    route = respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(status_code, **response_kwargs)
    )

    with _enable_logger_temporarily("app.services.email_service"):
        with caplog.at_level(logging.DEBUG):
            result = await _dispatch(
                to=recipient,
                subject="Test",
                html_body="<p>Hi</p>",
                text_body="Hi",
            )

    assert result.success is False
    assert result.message_id is None
    assert result.error is not None
    assert len(route.calls) == 1

    logged = "\n".join(rec.getMessage() for rec in caplog.records)
    assert secret_key not in logged
    assert secret_key not in result.error
    assert recipient not in logged
    assert "victim_user" not in logged
    assert "not-json" not in logged


@pytest.mark.asyncio
@respx.mock
@pytest.mark.parametrize("status_code", [401, 403, 429, 500, 503])
async def test_dispatch_non_2xx_never_retries_and_sanitizes_logs_and_errors(
    monkeypatch, caplog, status_code
):
    secret_key = "re_synthetic_http_fail_key"
    raw_body_marker = "RAW_PROVIDER_DIAGNOSTIC_BODY_XYZ"
    recipient = "private_lead@example.com"
    _patch_settings(monkeypatch, api_key=secret_key)
    route = respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(
            status_code,
            text=f"{raw_body_marker} secret={secret_key} to={recipient}",
        )
    )

    with (
        _enable_logger_temporarily("app.services.email_service"),
        _enable_logger_temporarily("httpx"),
    ):
        with caplog.at_level(logging.DEBUG):
            result = await _dispatch(
                to=recipient,
                subject="Test",
                html_body="<p>Hi</p>",
                text_body="Hi",
            )

    assert result.success is False
    assert str(status_code) in result.error
    assert len(route.calls) == 1

    logged = "\n".join(rec.getMessage() for rec in caplog.records)
    combined = f"{logged}\n{result.error}"
    assert f"HTTP {status_code}" in logged
    assert raw_body_marker not in combined
    assert secret_key not in combined
    assert recipient not in combined
    assert "private_lead" not in combined


@pytest.mark.asyncio
@respx.mock
@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda m: httpx.ConnectError(f"DNS error with {m}"),
        lambda m: httpx.ReadTimeout(f"Read timeout with {m}"),
        lambda m: httpx.TimeoutException(f"Timeout with {m}"),
        lambda m: httpx.DecodingError(f"Bad encoding with {m}"),
        lambda m: RuntimeError(f"Unexpected runtime crash with {m}"),
    ],
)
async def test_dispatch_network_and_unexpected_errors_never_raise_or_retry(
    monkeypatch, caplog, exc_factory
):
    secret_key = "re_synthetic_network_fail_key"
    secret_marker = "INTERNAL_EXC_MARKER_987"
    recipient = "connect_victim@example.com"
    _patch_settings(monkeypatch, api_key=secret_key)
    route = respx.post(RESEND_URL).mock(side_effect=exc_factory(secret_marker))

    with _enable_logger_temporarily("app.services.email_service"):
        with caplog.at_level(logging.DEBUG):
            result = await _dispatch(
                to=recipient,
                subject="Test",
                html_body="<p>Hi</p>",
                text_body="Hi",
            )

    assert result.success is False
    assert result.message_id is None
    assert result.error is not None
    assert len(route.calls) == 1

    logged = "\n".join(rec.getMessage() for rec in caplog.records)
    combined = f"{logged}\n{result.error}"
    assert secret_marker not in combined
    assert secret_key not in combined
    assert recipient not in combined
    assert "connect_victim" not in combined


@pytest.mark.asyncio
@respx.mock
async def test_dispatch_overall_deadline_exceeded_returns_failure_without_retry(
    monkeypatch, caplog
):
    secret_key = "re_synthetic_deadline_key"
    recipient = "deadline_user@example.com"
    _patch_settings(monkeypatch, api_key=secret_key)
    monkeypatch.setattr(email_service_module, "RESEND_DISPATCH_DEADLINE_SECONDS", 0.05)

    attempts = 0

    async def stalled_resend(request):
        nonlocal attempts
        attempts += 1
        await asyncio.sleep(1.0)
        return HttpxResponse(200, json={"id": "too_late"})

    respx.post(RESEND_URL).mock(side_effect=stalled_resend)

    with _enable_logger_temporarily("app.services.email_service"):
        with caplog.at_level(logging.WARNING):
            started = time.monotonic()
            result = await _dispatch(
                to=recipient,
                subject="Test",
                html_body="<p>Hi</p>",
                text_body="Hi",
            )
            elapsed = time.monotonic() - started

    assert elapsed < 0.5
    assert attempts == 1
    assert result.success is False
    assert "timed out" in result.error.lower()

    logged = "\n".join(rec.getMessage() for rec in caplog.records)
    assert secret_key not in logged
    assert recipient not in logged
    assert "deadline_user" not in logged


@pytest.mark.asyncio
@respx.mock
async def test_dispatch_propagates_cancellation_cleanly(monkeypatch):
    _patch_settings(monkeypatch)
    entered = asyncio.Event()

    async def slow_resend(request):
        entered.set()
        await asyncio.sleep(5.0)
        return HttpxResponse(200, json={"id": "never_returned"})

    respx.post(RESEND_URL).mock(side_effect=slow_resend)

    task = asyncio.create_task(
        _dispatch(
            to="cancel_user@example.com",
            subject="Test",
            html_body="<p>Hi</p>",
            text_body="Hi",
        )
    )
    await asyncio.wait_for(entered.wait(), timeout=1.0)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
@respx.mock
@pytest.mark.parametrize("blank_value", [None, "", "   ", "\t\n"])
async def test_dispatch_and_admin_skip_cleanly_on_blank_config(
    monkeypatch, caplog, blank_value
):
    recipient = "blank_config_user@example.com"
    route = respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(200, json={"id": "unexpected_call"})
    )

    with _enable_logger_temporarily("app.services.email_service"):
        with caplog.at_level(logging.WARNING):
            _patch_settings(monkeypatch, api_key=blank_value)
            res_no_key = await _dispatch(
                to=recipient, subject="Test", html_body="<p>Hi</p>", text_body="Hi"
            )
            assert res_no_key.success is False
            assert "not configured" in res_no_key.error.lower()

            _patch_settings(monkeypatch, mail_from=blank_value or "")
            res_no_from = await _dispatch(
                to=recipient, subject="Test", html_body="<p>Hi</p>", text_body="Hi"
            )
            assert res_no_from.success is False
            assert "not configured" in res_no_from.error.lower()

            _patch_settings(monkeypatch, admin=blank_value)
            res_admin_nl = await send_newsletter_admin_notification(recipient)
            res_admin_contact = await send_contact_admin_notification(
                "User", recipient, "Need help with IRA transfer."
            )
            assert res_admin_nl.success is False
            assert res_admin_contact.success is False

    assert len(route.calls) == 0
    logged = "\n".join(rec.getMessage() for rec in caplog.records)
    assert recipient not in logged
    assert "blank_config_user" not in logged


@respx.mock
def test_routes_persist_db_records_even_when_resend_returns_malformed_200(
    client, monkeypatch
):
    from app.utils.rate_limiter import contact_limiter, newsletter_limiter

    contact_limiter.reset()
    newsletter_limiter.reset()
    _patch_settings(monkeypatch)
    route = respx.post(RESEND_URL).mock(
        return_value=HttpxResponse(200, content=b"not-valid-json")
    )

    try:
        contact_res = client.post(
            "/api/v1/contact",
            json={
                "name": "Malformed Resend",
                "email": "malformed_contact@example.com",
                "message": "Testing DB durability on malformed 200 JSON.",
            },
        )
        assert contact_res.status_code == 201
        assert contact_res.json()["email"] == "malformed_contact@example.com"

        sub_res = client.post(
            "/api/v1/newsletter/subscribe",
            json={"email": "malformed_sub@example.com"},
        )
        assert sub_res.status_code == 201

        dup_res = client.post(
            "/api/v1/newsletter/subscribe",
            json={"email": "malformed_sub@example.com"},
        )
        assert dup_res.status_code == 200
        assert "already subscribed" in dup_res.json()["message"].lower()

        # Two contact emails + two newsletter emails, with zero retries or duplicate sends
        assert len(route.calls) == 4
    finally:
        contact_limiter.reset()
        newsletter_limiter.reset()
