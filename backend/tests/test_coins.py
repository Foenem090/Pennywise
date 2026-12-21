import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import logging
import time

import httpx
from pydantic import SecretStr, ValidationError
import pytest
import respx

from app.config import Settings, settings
from app.services.crypto_service import (
    COINGECKO_DEMO_API_KEY_HEADER,
    COINGECKO_REFRESH_DEADLINE_SECONDS,
    COINGECKO_TIMEOUT,
    DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS,
    MAX_RETRY_AFTER_SECONDS,
    _parse_retry_after,
    crypto_service,
)
from app.utils.rate_limiter import coins_limiter, search_limiter

COINGECKO_MARKETS_URL = f"{settings.COINGECKO_API_BASE}/coins/markets"


def _sample_market_payload():
    return [
        {
            "id": "bitcoin",
            "symbol": "btc",
            "name": "Bitcoin",
            "image": "https://assets.coingecko.com/coins/images/1/large/bitcoin.png",
            "current_price": 95000.0,
            "price_change_percentage_24h": 4.2,
            "market_cap": 1850000000000.0,
            "market_cap_rank": 1,
            "high_24h": 96000.0,
            "low_24h": 91000.0,
            "total_volume": 42000000000.0,
        },
        {
            "id": "ethereum",
            "symbol": "eth",
            "name": "Ethereum",
            "image": "https://assets.coingecko.com/coins/images/279/large/ethereum.png",
            "current_price": 3800.0,
            "price_change_percentage_24h": -0.8,
            "market_cap": 450000000000.0,
            "market_cap_rank": 2,
            "high_24h": 3900.0,
            "low_24h": 3700.0,
            "total_volume": 19000000000.0,
        },
        {
            "id": "solana",
            "symbol": "sol",
            "name": "Solana",
            "image": "https://assets.coingecko.com/coins/images/4128/large/solana.png",
            "current_price": 210.0,
            "price_change_percentage_24h": 6.1,
            "market_cap": 95000000000.0,
            "market_cap_rank": 5,
            "high_24h": 215.0,
            "low_24h": 198.0,
            "total_volume": 5100000000.0,
        },
        {
            "id": "usd-coin",
            "symbol": "usdc",
            "name": "USDC",
            "image": "https://assets.coingecko.com/coins/images/6319/large/usdc.png",
            "current_price": 1.0,
            "price_change_percentage_24h": 0.01,
            "market_cap": 35000000000.0,
            "market_cap_rank": 6,
            "high_24h": 1.01,
            "low_24h": 0.99,
            "total_volume": 4000000000.0,
        },
    ]


@pytest.fixture(autouse=True)
def isolate_crypto_service_and_limiters(monkeypatch):
    """Reset shared CoinGecko cache/cooldown/locks, key setting, and limiters around every test."""
    monkeypatch.setattr(settings, "COINGECKO_DEMO_API_KEY", None)
    crypto_service.reset_state()
    coins_limiter.reset()
    search_limiter.reset()
    crypto_service._retry_delay_seconds = 0.0
    yield
    crypto_service.reset_state()
    coins_limiter.reset()
    search_limiter.reset()


@contextmanager
def _enable_logger_temporarily(logger_name: str):
    """Temporarily un-disable a logger (e.g., after Alembic fileConfig) and restore prior state."""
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


# ---------------------------------------------------------------------------
# Existing endpoint contract tests (mocked deterministically without live net)
# ---------------------------------------------------------------------------


@respx.mock
def test_get_coins_default(client):
    respx.get(COINGECKO_MARKETS_URL).mock(
        return_value=httpx.Response(200, json=_sample_market_payload())
    )
    response = client.get("/api/v1/coins")
    assert response.status_code == 200
    data = response.json()
    assert "coins" in data
    assert data["count"] <= 6
    assert len(data["coins"]) <= 6
    if len(data["coins"]) > 0:
        first_coin = data["coins"][0]
        assert "name" in first_coin
        assert "symbol" in first_coin
        assert "current_price" in first_coin


@respx.mock
def test_get_coins_custom_limit(client):
    respx.get(COINGECKO_MARKETS_URL).mock(
        return_value=httpx.Response(200, json=_sample_market_payload())
    )
    response = client.get("/api/v1/coins?limit=3")
    assert response.status_code == 200
    data = response.json()
    assert data["count"] <= 3


@respx.mock
def test_search_coins(client):
    respx.get(COINGECKO_MARKETS_URL).mock(
        return_value=httpx.Response(200, json=_sample_market_payload())
    )
    response = client.get("/api/v1/coins/search?q=btc")
    assert response.status_code == 200
    data = response.json()
    assert "coins" in data
    symbols = [coin["symbol"].lower() for coin in data["coins"]]
    assert "btc" in symbols


# ---------------------------------------------------------------------------
# Cache, cooldown, retries, validation, concurrency & metadata tests
# ---------------------------------------------------------------------------


def test_explicit_coingecko_timeout_configured():
    assert COINGECKO_TIMEOUT.connect is not None and COINGECKO_TIMEOUT.connect > 0
    assert COINGECKO_TIMEOUT.read is not None and COINGECKO_TIMEOUT.read > 0
    assert COINGECKO_TIMEOUT.write is not None and COINGECKO_TIMEOUT.write > 0
    assert COINGECKO_TIMEOUT.pool is not None and COINGECKO_TIMEOUT.pool > 0
    assert 0 < COINGECKO_REFRESH_DEADLINE_SECONDS < 15.0


@respx.mock
def test_live_refresh_then_warm_cache_and_search_metadata(client):
    route = respx.get(COINGECKO_MARKETS_URL).mock(
        return_value=httpx.Response(200, json=_sample_market_payload())
    )

    first = client.get("/api/v1/coins?limit=2")
    assert first.status_code == 200
    first_data = first.json()
    assert first_data["source"] == "coingecko"
    assert first_data["cached"] is False
    assert first_data["coins"][0]["current_price"] == 95000.0
    assert len(route.calls) == 1

    second = client.get("/api/v1/coins?limit=2")
    assert second.status_code == 200
    second_data = second.json()
    assert second_data["source"] == "cache"
    assert second_data["cached"] is True
    assert len(route.calls) == 1

    search = client.get("/api/v1/coins/search?q=eth")
    assert search.status_code == 200
    search_data = search.json()
    assert search_data["source"] == "cache"
    assert search_data["cached"] is True
    assert [c["symbol"] for c in search_data["coins"]] == ["eth"]
    assert len(route.calls) == 1


@respx.mock
def test_coingecko_429_without_retry_after_triggers_cooldown_no_retry(client):
    route = respx.get(COINGECKO_MARKETS_URL).mock(
        return_value=httpx.Response(429, json={"error": "rate limited"})
    )

    res1 = client.get("/api/v1/coins")
    assert res1.status_code == 200
    data1 = res1.json()
    assert data1["source"] == "fallback"
    assert data1["cached"] is True
    assert len(data1["coins"]) > 0
    assert len(route.calls) == 1

    # Subsequent calls during cooldown must not hit CoinGecko or retry
    res2 = client.get("/api/v1/coins")
    search_res = client.get("/api/v1/coins/search?q=btc")
    assert res2.status_code == 200
    assert res2.json()["source"] == "fallback"
    assert res2.json()["cached"] is True
    assert search_res.status_code == 200
    assert search_res.json()["source"] == "fallback"
    assert search_res.json()["cached"] is True
    assert len(route.calls) == 1


def test_parse_retry_after_bounds_and_invalid_inputs():
    assert _parse_retry_after(None) == DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS
    assert _parse_retry_after("") == DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS
    assert _parse_retry_after("invalid") == DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS
    assert _parse_retry_after("0") == DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS
    assert _parse_retry_after("-15") == DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS
    assert _parse_retry_after("NaN") == DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS
    assert _parse_retry_after("0.2") == 1.0
    assert _parse_retry_after("25") == 25.0
    assert _parse_retry_after("99999") == MAX_RETRY_AFTER_SECONDS

    future_http_date = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=42), usegmt=True)
    parsed_delta = _parse_retry_after(future_http_date)
    assert 35.0 <= parsed_delta <= 45.0


@respx.mock
def test_coingecko_429_respects_retry_after_header_cooldown(client, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(crypto_service, "_now", lambda: clock[0])

    route = respx.get(COINGECKO_MARKETS_URL).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "12"}),
            httpx.Response(200, json=_sample_market_payload()),
        ]
    )

    first = client.get("/api/v1/coins")
    assert first.status_code == 200
    assert first.json()["source"] == "fallback"
    assert len(route.calls) == 1

    # At +11s still inside the 12s Retry-After cooldown -> no upstream hit
    clock[0] = 1011.0
    during = client.get("/api/v1/coins")
    assert during.status_code == 200
    assert during.json()["source"] == "fallback"
    assert len(route.calls) == 1

    # At +13s cooldown elapsed -> allowed to refresh cleanly
    clock[0] = 1013.0
    recovered = client.get("/api/v1/coins")
    assert recovered.status_code == 200
    assert recovered.json()["source"] == "coingecko"
    assert recovered.json()["cached"] is False
    assert len(route.calls) == 2


@respx.mock
@pytest.mark.parametrize("status_code", [400, 403, 404])
def test_coingecko_other_4xx_does_not_retry_and_enters_cooldown(client, status_code):
    route = respx.get(COINGECKO_MARKETS_URL).mock(
        return_value=httpx.Response(status_code, json={"error": "bad request"})
    )

    first = client.get("/api/v1/coins")
    second = client.get("/api/v1/coins")
    assert first.status_code == 200
    assert first.json()["source"] == "fallback"
    assert first.json()["cached"] is True
    assert second.json()["source"] == "fallback"
    assert len(route.calls) == 1


@respx.mock
def test_coingecko_5xx_bounded_retry_recovers(client):
    route = respx.get(COINGECKO_MARKETS_URL).mock(
        side_effect=[
            httpx.Response(503, json={"error": "unavailable"}),
            httpx.Response(200, json=_sample_market_payload()),
        ]
    )

    res = client.get("/api/v1/coins")
    assert res.status_code == 200
    data = res.json()
    assert data["source"] == "coingecko"
    assert data["cached"] is False
    assert data["coins"][0]["current_price"] == 95000.0
    assert len(route.calls) == 2


@respx.mock
def test_coingecko_5xx_stops_after_one_retry_and_enters_cooldown(client):
    route = respx.get(COINGECKO_MARKETS_URL).mock(
        return_value=httpx.Response(502, text="Bad Gateway")
    )

    first = client.get("/api/v1/coins")
    assert first.status_code == 200
    assert first.json()["source"] == "fallback"
    assert first.json()["cached"] is True
    assert len(route.calls) == 2  # 1 initial + 1 bounded retry

    # Subsequent call during failure cooldown does not trigger another attempt
    second = client.get("/api/v1/coins")
    assert second.status_code == 200
    assert second.json()["source"] == "fallback"
    assert len(route.calls) == 2


@respx.mock
def test_coingecko_timeout_retries_once_and_recovers(client):
    route = respx.get(COINGECKO_MARKETS_URL).mock(
        side_effect=[
            httpx.ReadTimeout("read timed out"),
            httpx.Response(200, json=_sample_market_payload()),
        ]
    )

    res = client.get("/api/v1/coins")
    assert res.status_code == 200
    data = res.json()
    assert data["source"] == "coingecko"
    assert data["cached"] is False
    assert len(route.calls) == 2


@respx.mock
def test_coingecko_connect_error_sanitizes_logs_and_enters_cooldown(client, caplog):
    secret_marker = "secret-internal-token-xyz"
    route = respx.get(COINGECKO_MARKETS_URL).mock(
        side_effect=httpx.ConnectError(f"DNS failure with {secret_marker}")
    )

    crypto_logger = logging.getLogger("pennywise.crypto_service")
    previous_disabled = crypto_logger.disabled
    previous_propagate = crypto_logger.propagate

    with _enable_logger_temporarily("pennywise.crypto_service"):
        with caplog.at_level(logging.WARNING, logger="pennywise.crypto_service"):
            first = client.get("/api/v1/coins")
            second = client.get("/api/v1/coins")

    assert crypto_logger.disabled is previous_disabled
    assert crypto_logger.propagate is previous_propagate
    assert first.status_code == 200
    assert first.json()["source"] == "fallback"
    assert second.json()["source"] == "fallback"
    assert len(route.calls) == 2  # 1 initial + 1 retry, then blocked by cooldown

    logged_text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert secret_marker not in logged_text
    assert "ConnectError" in logged_text


@respx.mock
@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, content=b"<html>not-json</html>"),
        httpx.Response(200, json={"status": {"error_code": 429}}),
        httpx.Response(200, json=[]),
        httpx.Response(200, json=None),
    ],
)
def test_coingecko_invalid_payloads_rejected_with_cooldown(client, response):
    route = respx.get(COINGECKO_MARKETS_URL).mock(return_value=response)

    first = client.get("/api/v1/coins")
    second = client.get("/api/v1/coins")

    assert first.status_code == 200
    assert first.json()["source"] == "fallback"
    assert first.json()["cached"] is True
    assert len(first.json()["coins"]) > 0
    assert all(coin["current_price"] > 0 for coin in first.json()["coins"])
    assert second.json()["source"] == "fallback"
    assert len(route.calls) == 1


@respx.mock
def test_coingecko_filters_malformed_fields_and_invalid_prices(client):
    mixed_payload = [
        "not-a-dict",
        {"id": None, "symbol": "bad1", "name": "Missing Id", "current_price": 100.0},
        {"id": "bad2", "symbol": None, "name": "Null Symbol", "current_price": 100.0},
        {"id": "bad3", "symbol": "bad3", "name": "   ", "current_price": 100.0},
        {"id": "zero-price", "symbol": "zro", "name": "Zero", "current_price": 0},
        {"id": "neg-price", "symbol": "neg", "name": "Negative", "current_price": -12.5},
        {"id": "missing-price", "symbol": "mis", "name": "Missing"},
        {"id": "null-price", "symbol": "nul", "name": "NullPrice", "current_price": None},
        {"id": "bool-price", "symbol": "bol", "name": "BoolPrice", "current_price": True},
        {"id": "nan-price", "symbol": "nan", "name": "NaNPrice", "current_price": "nan"},
        {
            "id": "valid-null-img",
            "symbol": "SOL",
            "name": "Solana",
            "image": None,
            "current_price": 215.5,
            "price_change_percentage_24h": "invalid",
            "market_cap": -10,
            "market_cap_rank": 0,
            "high_24h": None,
            "low_24h": None,
            "total_volume": None,
        },
        _sample_market_payload()[0],
    ]
    respx.get(COINGECKO_MARKETS_URL).mock(
        return_value=httpx.Response(200, json=mixed_payload)
    )

    res = client.get("/api/v1/coins?limit=20")
    assert res.status_code == 200
    data = res.json()
    assert data["source"] == "coingecko"
    assert data["cached"] is False
    ids = [coin["id"] for coin in data["coins"]]
    assert ids == ["valid-null-img", "bitcoin"]
    assert data["coins"][0]["symbol"] == "sol"
    assert data["coins"][0]["image"] == ""
    assert data["coins"][0]["market_cap"] is None
    assert data["coins"][0]["market_cap_rank"] is None
    assert all(coin["current_price"] > 0 for coin in data["coins"])


@respx.mock
def test_coingecko_all_invalid_prices_fall_back_safely(client):
    bad_payload = [
        {"id": "btc", "symbol": "btc", "name": "Bitcoin", "current_price": 0},
        {"id": "eth", "symbol": "eth", "name": "Ethereum", "current_price": -10},
        {"id": "sol", "symbol": "sol", "name": "Solana", "current_price": None},
    ]
    respx.get(COINGECKO_MARKETS_URL).mock(
        return_value=httpx.Response(200, json=bad_payload)
    )

    res = client.get("/api/v1/coins")
    assert res.status_code == 200
    data = res.json()
    assert data["source"] == "fallback"
    assert data["cached"] is True
    assert all(coin["current_price"] > 0 for coin in data["coins"])


@respx.mock
def test_coingecko_rejects_oversized_integer_price_without_dropping_valid_coins(client):
    oversized_int = 10**400
    payload = [
        {
            "id": "overflow-coin",
            "symbol": "ovf",
            "name": "OverflowCoin",
            "image": "https://example.com/ovf.png",
            "current_price": oversized_int,
        },
        {
            "id": "optional-overflow",
            "symbol": "opt",
            "name": "OptionalOverflow",
            "image": None,
            "current_price": 420.5,
            "market_cap": oversized_int,
        },
        _sample_market_payload()[0],
    ]
    respx.get(COINGECKO_MARKETS_URL).mock(
        return_value=httpx.Response(200, json=payload)
    )

    res = client.get("/api/v1/coins?limit=20")
    assert res.status_code == 200
    data = res.json()
    assert data["source"] == "coingecko"
    assert data["cached"] is False
    ids = [coin["id"] for coin in data["coins"]]
    assert ids == ["optional-overflow", "bitcoin"]
    assert data["coins"][0]["current_price"] == 420.5
    assert data["coins"][0]["market_cap"] is None
    assert data["coins"][1]["current_price"] == 95000.0


@pytest.mark.asyncio
@respx.mock
async def test_concurrent_refresh_requests_share_single_upstream_call():
    call_counter = 0

    async def slow_live_response(request):
        nonlocal call_counter
        call_counter += 1
        await asyncio.sleep(0.05)
        return httpx.Response(200, json=_sample_market_payload())

    respx.get(COINGECKO_MARKETS_URL).mock(side_effect=slow_live_response)

    results = await asyncio.gather(*(crypto_service.get_coins(limit=4) for _ in range(10)))

    assert call_counter == 1
    assert sum(1 for r in results if r.source == "coingecko" and not r.cached) == 1
    assert sum(1 for r in results if r.source == "cache" and r.cached) == 9
    assert all(r.coins[0].current_price == 95000.0 for r in results)


@pytest.mark.asyncio
@respx.mock
async def test_concurrent_failed_refresh_requests_trigger_single_upstream_429_call():
    call_counter = 0

    async def slow_rate_limited(request):
        nonlocal call_counter
        call_counter += 1
        await asyncio.sleep(0.05)
        return httpx.Response(429, headers={"Retry-After": "30"})

    respx.get(COINGECKO_MARKETS_URL).mock(side_effect=slow_rate_limited)

    results = await asyncio.gather(*(crypto_service.get_coins(limit=4) for _ in range(8)))

    assert call_counter == 1
    assert all(r.source == "fallback" and r.cached is True for r in results)


@respx.mock
def test_stale_cache_retained_on_failure_and_recovers_after_cooldown(client, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(crypto_service, "_now", lambda: clock[0])

    updated_payload = _sample_market_payload()
    updated_payload[0]["current_price"] = 99500.0

    route = respx.get(COINGECKO_MARKETS_URL).mock(
        side_effect=[
            httpx.Response(200, json=_sample_market_payload()),
            httpx.Response(503, text="upstream down"),
            httpx.Response(503, text="upstream down"),
            httpx.Response(200, json=updated_payload),
        ]
    )

    # 1. Initial live fetch at t=100
    live = client.get("/api/v1/coins")
    assert live.status_code == 200
    assert live.json()["source"] == "coingecko"
    assert live.json()["cached"] is False
    assert live.json()["coins"][0]["current_price"] == 95000.0
    assert len(route.calls) == 1

    # 2. Expire TTL (> 60s) -> CoinGecko 503 x2 -> stale_cache preserves 95000.0
    clock[0] = 165.0
    stale = client.get("/api/v1/coins")
    assert stale.status_code == 200
    stale_data = stale.json()
    assert stale_data["source"] == "stale_cache"
    assert stale_data["cached"] is True
    assert stale_data["coins"][0]["current_price"] == 95000.0
    assert len(route.calls) == 3

    # 3. Search during cooldown preserves stale_cache metadata accurately
    stale_search = client.get("/api/v1/coins/search?q=btc")
    assert stale_search.status_code == 200
    assert stale_search.json()["source"] == "stale_cache"
    assert stale_search.json()["cached"] is True
    assert stale_search.json()["coins"][0]["current_price"] == 95000.0
    assert len(route.calls) == 3

    # 4. Still within 30s failure cooldown at t=185 -> no upstream attempt
    clock[0] = 185.0
    still_stale = client.get("/api/v1/coins")
    assert still_stale.json()["source"] == "stale_cache"
    assert still_stale.json()["cached"] is True
    assert len(route.calls) == 3

    # 5. Past 30s failure cooldown at t=200 -> recovers with live CoinGecko data
    clock[0] = 200.0
    recovered = client.get("/api/v1/coins")
    assert recovered.status_code == 200
    recovered_data = recovered.json()
    assert recovered_data["source"] == "coingecko"
    assert recovered_data["cached"] is False
    assert recovered_data["coins"][0]["current_price"] == 99500.0
    assert len(route.calls) == 4


@respx.mock
def test_coingecko_overall_deadline_exceeded_returns_fallback_and_enters_cooldown(
    client, monkeypatch, caplog
):
    monkeypatch.setattr(crypto_service, "_refresh_deadline_seconds", 0.05)
    attempts = 0

    async def stalled_upstream(request):
        nonlocal attempts
        attempts += 1
        await asyncio.sleep(1.0)
        return httpx.Response(200, json=_sample_market_payload())

    respx.get(COINGECKO_MARKETS_URL).mock(side_effect=stalled_upstream)

    with _enable_logger_temporarily("pennywise.crypto_service"):
        with caplog.at_level(logging.WARNING, logger="pennywise.crypto_service"):
            started = time.monotonic()
            first = client.get("/api/v1/coins")
            elapsed = time.monotonic() - started
            second = client.get("/api/v1/coins")

    assert elapsed < 0.5
    assert first.status_code == 200
    assert first.json()["source"] == "fallback"
    assert first.json()["cached"] is True
    assert second.status_code == 200
    assert second.json()["source"] == "fallback"
    assert attempts == 1  # Deadline abort stopped attempt 1 and cooldown blocked second request
    assert any("deadline" in rec.getMessage().lower() for rec in caplog.records)


@respx.mock
def test_coingecko_overall_deadline_stops_retry_cycle_and_preserves_stale_cache(
    client, monkeypatch
):
    clock = [100.0]
    monkeypatch.setattr(crypto_service, "_now", lambda: clock[0])

    updated_payload = _sample_market_payload()
    updated_payload[0]["current_price"] = 98750.0

    async def slow_retry_target(request):
        await asyncio.sleep(1.5)
        return httpx.Response(200, json=updated_payload)

    call_index = 0

    async def scripted_upstream(request):
        nonlocal call_index
        call_index += 1
        if call_index == 1:
            return httpx.Response(200, json=_sample_market_payload())
        if call_index == 2:
            return httpx.Response(503, text="temporary error")
        if call_index == 3:
            return await slow_retry_target(request)
        return httpx.Response(200, json=updated_payload)

    respx.get(COINGECKO_MARKETS_URL).mock(side_effect=scripted_upstream)

    # 1. Warm live cache at t=100
    warm = client.get("/api/v1/coins")
    assert warm.status_code == 200
    assert warm.json()["source"] == "coingecko"
    assert call_index == 1

    # 2. Expire TTL at t=165; attempt 1 returns 503, attempt 2 stalls past 0.25s deadline
    clock[0] = 165.0
    monkeypatch.setattr(crypto_service, "_refresh_deadline_seconds", 0.25)
    monkeypatch.setattr(crypto_service, "_retry_delay_seconds", 0.01)

    started = time.monotonic()
    degraded = client.get("/api/v1/coins")
    elapsed = time.monotonic() - started

    assert elapsed < 0.8
    assert degraded.status_code == 200
    assert degraded.json()["source"] == "stale_cache"
    assert degraded.json()["cached"] is True
    assert degraded.json()["coins"][0]["current_price"] == 95000.0
    assert call_index == 3

    # 3. Inside cooldown no extra upstream call occurs; past cooldown recovery succeeds cleanly
    clock[0] = 180.0
    still_cooling = client.get("/api/v1/coins")
    assert still_cooling.json()["source"] == "stale_cache"
    assert call_index == 3

    clock[0] = 200.0
    monkeypatch.setattr(crypto_service, "_refresh_deadline_seconds", 5.0)
    recovered = client.get("/api/v1/coins")
    assert recovered.status_code == 200
    assert recovered.json()["source"] == "coingecko"
    assert recovered.json()["cached"] is False
    assert recovered.json()["coins"][0]["current_price"] == 98750.0
    assert call_index == 4


@respx.mock
def test_coingecko_skips_retry_when_remaining_budget_below_retry_delay(
    client, monkeypatch
):
    monkeypatch.setattr(crypto_service, "_refresh_deadline_seconds", 0.03)
    monkeypatch.setattr(crypto_service, "_retry_delay_seconds", 0.5)

    route = respx.get(COINGECKO_MARKETS_URL).mock(
        return_value=httpx.Response(503, text="upstream down")
    )

    started = time.monotonic()
    res = client.get("/api/v1/coins")
    elapsed = time.monotonic() - started

    assert elapsed < 0.4
    assert res.status_code == 200
    assert res.json()["source"] == "fallback"
    assert res.json()["cached"] is True
    assert len(route.calls) == 1  # Retry skipped cleanly instead of sleeping 0.5s


@pytest.mark.asyncio
@respx.mock
async def test_coingecko_cancellation_does_not_leave_refresh_lock_stuck():
    first_call_entered = asyncio.Event()
    call_count = 0

    async def upstream_handler(request):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            first_call_entered.set()
            await asyncio.sleep(5.0)
        return httpx.Response(200, json=_sample_market_payload())

    respx.get(COINGECKO_MARKETS_URL).mock(side_effect=upstream_handler)

    # Cancel first caller while it holds the single-flight refresh lock
    task1 = asyncio.create_task(crypto_service.get_coins(limit=4))
    await asyncio.wait_for(first_call_entered.wait(), timeout=1.0)
    task2 = asyncio.create_task(crypto_service.get_coins(limit=4))
    await asyncio.sleep(0)

    task1.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task1

    # Second waiter must acquire the released lock cleanly and recover live data
    result2 = await asyncio.wait_for(task2, timeout=1.0)
    assert result2.source == "coingecko"
    assert result2.cached is False
    assert result2.coins[0].current_price == 95000.0
    assert call_count == 2


@pytest.mark.asyncio
@respx.mock
async def test_concurrent_deadline_expiration_unblocks_waiters_and_enters_cooldown(
    monkeypatch,
):
    monkeypatch.setattr(crypto_service, "_refresh_deadline_seconds", 0.05)
    attempts = 0

    async def slow_upstream(request):
        nonlocal attempts
        attempts += 1
        await asyncio.sleep(1.0)
        return httpx.Response(200, json=_sample_market_payload())

    respx.get(COINGECKO_MARKETS_URL).mock(side_effect=slow_upstream)
    started = time.monotonic()
    concurrent = await asyncio.gather(*(crypto_service.get_coins(limit=4) for _ in range(5)))
    elapsed = time.monotonic() - started

    assert elapsed < 0.5
    assert attempts == 1
    assert all(item.source == "fallback" and item.cached is True for item in concurrent)

    follow_up = await crypto_service.get_coins(limit=4)
    assert follow_up.source == "fallback"
    assert attempts == 1


# ---------------------------------------------------------------------------
# CoinGecko Demo API authentication tests
# ---------------------------------------------------------------------------


def test_coingecko_demo_api_key_settings_masking_and_normalization():
    secret_key = "CG-synthetic-demo-key-123"

    assert Settings(_env_file=None).COINGECKO_DEMO_API_KEY is None
    assert Settings(_env_file=None, COINGECKO_DEMO_API_KEY="").COINGECKO_DEMO_API_KEY is None
    assert (
        Settings(_env_file=None, COINGECKO_DEMO_API_KEY="   \t\n  ").COINGECKO_DEMO_API_KEY
        is None
    )

    configured = Settings(_env_file=None, COINGECKO_DEMO_API_KEY=f"  {secret_key}  ")
    assert isinstance(configured.COINGECKO_DEMO_API_KEY, SecretStr)
    assert configured.COINGECKO_DEMO_API_KEY.get_secret_value() == secret_key
    assert secret_key not in repr(configured)
    assert secret_key not in str(configured)
    assert secret_key not in repr(configured.COINGECKO_DEMO_API_KEY)
    assert secret_key not in str(configured.COINGECKO_DEMO_API_KEY)
    assert secret_key not in str(configured.model_dump(mode="json"))

    wrapped = Settings(
        _env_file=None,
        COINGECKO_DEMO_API_KEY=SecretStr(f"  {secret_key}  "),
    )
    assert wrapped.COINGECKO_DEMO_API_KEY is not None
    assert wrapped.COINGECKO_DEMO_API_KEY.get_secret_value() == secret_key

    with pytest.raises(ValidationError, match="COINGECKO_DEMO_API_KEY must be a string"):
        Settings(_env_file=None, COINGECKO_DEMO_API_KEY=12345)


@respx.mock
def test_coingecko_sends_demo_api_key_in_header_only(client, monkeypatch):
    secret_key = "CG-synthetic-demo-key-header"
    monkeypatch.setattr(settings, "COINGECKO_DEMO_API_KEY", secret_key)

    route = respx.get(COINGECKO_MARKETS_URL).mock(
        return_value=httpx.Response(200, json=_sample_market_payload())
    )

    res = client.get("/api/v1/coins")
    assert res.status_code == 200
    assert res.json()["source"] == "coingecko"
    assert res.json()["cached"] is False
    assert secret_key not in res.text
    assert len(route.calls) == 1

    request = route.calls[0].request
    assert request.headers.get(COINGECKO_DEMO_API_KEY_HEADER) == secret_key
    assert secret_key not in str(request.url)
    assert "x_cg_demo_api_key" not in request.url.params
    assert COINGECKO_DEMO_API_KEY_HEADER not in request.url.params


@respx.mock
def test_coingecko_trims_surrounding_whitespace_before_sending_key(client, monkeypatch):
    secret_key = "CG-synthetic-trimmed-key"
    monkeypatch.setattr(settings, "COINGECKO_DEMO_API_KEY", f"  {secret_key}\t\n")

    assert settings.COINGECKO_DEMO_API_KEY is not None
    assert settings.COINGECKO_DEMO_API_KEY.get_secret_value() == secret_key

    route = respx.get(COINGECKO_MARKETS_URL).mock(
        return_value=httpx.Response(200, json=_sample_market_payload())
    )

    res = client.get("/api/v1/coins")
    assert res.status_code == 200
    assert res.json()["source"] == "coingecko"
    assert len(route.calls) == 1
    assert route.calls[0].request.headers.get(COINGECKO_DEMO_API_KEY_HEADER) == secret_key
    assert secret_key not in str(route.calls[0].request.url)


@respx.mock
@pytest.mark.parametrize("raw_value", [None, "", "   ", "\t\n"])
def test_coingecko_omits_auth_header_when_key_absent_or_blank(
    client, monkeypatch, raw_value
):
    monkeypatch.setattr(settings, "COINGECKO_DEMO_API_KEY", raw_value)
    assert settings.COINGECKO_DEMO_API_KEY is None

    route = respx.get(COINGECKO_MARKETS_URL).mock(
        return_value=httpx.Response(200, json=_sample_market_payload())
    )

    res = client.get("/api/v1/coins")
    assert res.status_code == 200
    assert res.json()["source"] == "coingecko"
    assert len(route.calls) == 1
    assert COINGECKO_DEMO_API_KEY_HEADER not in route.calls[0].request.headers


@respx.mock
@pytest.mark.parametrize("status_code", [401, 403])
def test_coingecko_auth_failures_do_not_retry_enter_cooldown_and_never_leak_key(
    client, monkeypatch, caplog, status_code
):
    secret_key = "CG-synthetic-secret-auth-fail"
    monkeypatch.setattr(settings, "COINGECKO_DEMO_API_KEY", secret_key)

    route = respx.get(COINGECKO_MARKETS_URL).mock(
        return_value=httpx.Response(
            status_code,
            json={"error": f"unauthorized for {secret_key}"},
        )
    )

    with (
        _enable_logger_temporarily("pennywise.crypto_service"),
        _enable_logger_temporarily("httpx"),
    ):
        with caplog.at_level(logging.DEBUG):
            first = client.get("/api/v1/coins")
            second = client.get("/api/v1/coins")

    assert first.status_code == 200
    assert first.json()["source"] == "fallback"
    assert first.json()["cached"] is True
    assert second.status_code == 200
    assert second.json()["source"] == "fallback"
    assert second.json()["cached"] is True
    assert len(route.calls) == 1  # No retry on 401/403; cooldown blocks second request
    assert route.calls[0].request.headers.get(COINGECKO_DEMO_API_KEY_HEADER) == secret_key

    logged_text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert f"HTTP {status_code}" in logged_text
    assert secret_key not in logged_text
    assert secret_key not in first.text
    assert secret_key not in second.text
    assert secret_key not in repr(settings)


@respx.mock
def test_coingecko_auth_failure_preserves_stale_cache_without_key_leakage(
    client, monkeypatch, caplog
):
    secret_key = "CG-synthetic-secret-stale-401"
    monkeypatch.setattr(settings, "COINGECKO_DEMO_API_KEY", secret_key)

    clock = [100.0]
    monkeypatch.setattr(crypto_service, "_now", lambda: clock[0])

    route = respx.get(COINGECKO_MARKETS_URL).mock(
        side_effect=[
            httpx.Response(200, json=_sample_market_payload()),
            httpx.Response(401, text=f"invalid key {secret_key}"),
            httpx.Response(200, json=_sample_market_payload()),
        ]
    )

    warm = client.get("/api/v1/coins")
    assert warm.status_code == 200
    assert warm.json()["source"] == "coingecko"
    assert len(route.calls) == 1

    # TTL expired -> 401 triggers no retry, preserves stale cache, enters cooldown
    clock[0] = 165.0
    with (
        _enable_logger_temporarily("pennywise.crypto_service"),
        _enable_logger_temporarily("httpx"),
    ):
        with caplog.at_level(logging.DEBUG):
            degraded = client.get("/api/v1/coins")
            during_cooldown = client.get("/api/v1/coins")

    assert degraded.status_code == 200
    assert degraded.json()["source"] == "stale_cache"
    assert degraded.json()["cached"] is True
    assert degraded.json()["coins"][0]["current_price"] == 95000.0
    assert during_cooldown.json()["source"] == "stale_cache"
    assert len(route.calls) == 2  # No retry and cooldown suppressed follow-up

    # Past 30s failure cooldown -> recovers cleanly
    clock[0] = 200.0
    recovered = client.get("/api/v1/coins")
    assert recovered.status_code == 200
    assert recovered.json()["source"] == "coingecko"
    assert len(route.calls) == 3

    logged_text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert secret_key not in logged_text
    assert secret_key not in degraded.text
    assert secret_key not in during_cooldown.text


@respx.mock
@pytest.mark.parametrize(
    "mock_outcome",
    [
        "connect_error",
        "read_timeout",
        "rate_limit",
        "server_error",
    ],
)
def test_coingecko_error_paths_never_leak_demo_api_key(
    client, monkeypatch, caplog, mock_outcome
):
    secret_key = "CG-synthetic-secret-error-path"
    monkeypatch.setattr(settings, "COINGECKO_DEMO_API_KEY", secret_key)

    if mock_outcome == "connect_error":
        mock_kwargs = {"side_effect": httpx.ConnectError(f"failed with {secret_key}")}
    elif mock_outcome == "read_timeout":
        mock_kwargs = {"side_effect": httpx.ReadTimeout(f"timeout with {secret_key}")}
    elif mock_outcome == "rate_limit":
        mock_kwargs = {
            "return_value": httpx.Response(429, text=f"rate limited {secret_key}")
        }
    else:
        mock_kwargs = {
            "return_value": httpx.Response(503, text=f"server error {secret_key}")
        }

    respx.get(COINGECKO_MARKETS_URL).mock(**mock_kwargs)

    with (
        _enable_logger_temporarily("pennywise.crypto_service"),
        _enable_logger_temporarily("httpx"),
    ):
        with caplog.at_level(logging.DEBUG):
            res = client.get("/api/v1/coins")

    assert res.status_code == 200
    assert res.json()["source"] == "fallback"
    assert res.json()["cached"] is True

    logged_text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert secret_key not in logged_text
    assert secret_key not in res.text
    assert secret_key not in repr(settings)

