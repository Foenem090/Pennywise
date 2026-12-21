import asyncio
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import logging
import math
import time
from typing import Any, List, Optional
import weakref

import httpx
from pydantic import SecretStr

from ..config import settings
from ..schemas.coin import CoinListResponse, CoinMarket

logger = logging.getLogger("pennywise.crypto_service")

COINGECKO_DEMO_API_KEY_HEADER = "x-cg-demo-api-key"
COINGECKO_TIMEOUT = httpx.Timeout(connect=3.0, read=6.0, write=3.0, pool=3.0)
# Hard ceiling covering both attempts + retry backoff, safely below the frontend's 15s timeout.
COINGECKO_REFRESH_DEADLINE_SECONDS = 10.0
MAX_TRANSIENT_RETRIES = 1
RETRY_DELAY_SECONDS = 0.25
DEFAULT_FAILURE_COOLDOWN_SECONDS = 30.0
DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS = 60.0
MIN_RETRY_AFTER_SECONDS = 1.0
MAX_RETRY_AFTER_SECONDS = 300.0

# Resilient fallback list for zero-blackout reliability
FALLBACK_COINS = [
    {
        "id": "bitcoin",
        "symbol": "btc",
        "name": "Bitcoin",
        "image": "https://assets.coingecko.com/coins/images/1/large/bitcoin.png",
        "current_price": 64250.0,
        "price_change_percentage_24h": 2.35,
        "market_cap": 1265000000000.0,
        "market_cap_rank": 1,
        "high_24h": 65100.0,
        "low_24h": 63400.0,
        "total_volume": 28400000000.0,
    },
    {
        "id": "ethereum",
        "symbol": "eth",
        "name": "Ethereum",
        "image": "https://assets.coingecko.com/coins/images/279/large/ethereum.png",
        "current_price": 3480.0,
        "price_change_percentage_24h": -1.12,
        "market_cap": 418000000000.0,
        "market_cap_rank": 2,
        "high_24h": 3550.0,
        "low_24h": 3420.0,
        "total_volume": 16200000000.0,
    },
    {
        "id": "solana",
        "symbol": "sol",
        "name": "Solana",
        "image": "https://assets.coingecko.com/coins/images/4128/large/solana.png",
        "current_price": 145.0,
        "price_change_percentage_24h": 5.64,
        "market_cap": 67000000000.0,
        "market_cap_rank": 5,
        "high_24h": 149.0,
        "low_24h": 139.5,
        "total_volume": 4100000000.0,
    },
    {
        "id": "binancecoin",
        "symbol": "bnb",
        "name": "BNB",
        "image": "https://assets.coingecko.com/coins/images/825/large/bnb-icon2_2x.png",
        "current_price": 580.0,
        "price_change_percentage_24h": 0.85,
        "market_cap": 89000000000.0,
        "market_cap_rank": 4,
        "high_24h": 589.0,
        "low_24h": 574.0,
        "total_volume": 1200000000.0,
    },
    {
        "id": "ripple",
        "symbol": "xrp",
        "name": "XRP",
        "image": "https://assets.coingecko.com/coins/images/44/large/xrp-symbol-white-128.png",
        "current_price": 0.58,
        "price_change_percentage_24h": -0.45,
        "market_cap": 32000000000.0,
        "market_cap_rank": 7,
        "high_24h": 0.60,
        "low_24h": 0.57,
        "total_volume": 1100000000.0,
    },
    {
        "id": "cardano",
        "symbol": "ada",
        "name": "Cardano",
        "image": "https://assets.coingecko.com/coins/images/975/large/cardano.png",
        "current_price": 0.38,
        "price_change_percentage_24h": 1.20,
        "market_cap": 13500000000.0,
        "market_cap_rank": 10,
        "high_24h": 0.39,
        "low_24h": 0.37,
        "total_volume": 420000000.0,
    },
    {
        "id": "dogecoin",
        "symbol": "doge",
        "name": "Dogecoin",
        "image": "https://assets.coingecko.com/coins/images/5/large/dogecoin.png",
        "current_price": 0.12,
        "price_change_percentage_24h": 3.82,
        "market_cap": 17800000000.0,
        "market_cap_rank": 8,
        "high_24h": 0.13,
        "low_24h": 0.11,
        "total_volume": 980000000.0,
    },
    {
        "id": "avalanche-2",
        "symbol": "avax",
        "name": "Avalanche",
        "image": "https://assets.coingecko.com/coins/images/12559/large/Avalanche_Circle_RedWhite_Trans.png",
        "current_price": 28.5,
        "price_change_percentage_24h": -2.15,
        "market_cap": 11200000000.0,
        "market_cap_rank": 12,
        "high_24h": 29.8,
        "low_24h": 27.9,
        "total_volume": 350000000.0,
    },
]


def _build_coingecko_headers() -> Optional[dict[str, str]]:
    """Build CoinGecko Demo API auth header when a non-empty key is configured."""
    raw_key = settings.COINGECKO_DEMO_API_KEY
    if raw_key is None:
        return None
    api_key = raw_key.get_secret_value() if isinstance(raw_key, SecretStr) else raw_key
    if not isinstance(api_key, str):
        return None
    cleaned = api_key.strip()
    if not cleaned:
        return None
    return {COINGECKO_DEMO_API_KEY_HEADER: cleaned}


def _clean_required_str(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _parse_optional_float(value: Any, *, non_negative: bool = False) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(parsed):
        return None
    if non_negative and parsed < 0:
        return None
    return parsed


def _parse_positive_float(value: Any) -> Optional[float]:
    parsed = _parse_optional_float(value)
    if parsed is None or parsed <= 0:
        return None
    return parsed


def _parse_optional_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, float) and math.isfinite(value) and value.is_integer() and value > 0:
        return int(value)
    return None


def _parse_retry_after(header_value: Optional[str]) -> float:
    """Parse HTTP Retry-After (seconds or HTTP-date) into a bounded cooldown."""
    if not header_value or not isinstance(header_value, str):
        return DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS

    raw = header_value.strip()
    if not raw:
        return DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS

    try:
        seconds = float(raw)
        if not math.isfinite(seconds) or seconds <= 0:
            return DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS
        return max(MIN_RETRY_AFTER_SECONDS, min(seconds, MAX_RETRY_AFTER_SECONDS))
    except ValueError:
        pass

    try:
        retry_dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        return DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS

    if retry_dt.tzinfo is None:
        retry_dt = retry_dt.replace(tzinfo=timezone.utc)
    delta = (retry_dt - datetime.now(timezone.utc)).total_seconds()
    if not math.isfinite(delta) or delta <= 0:
        return DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS
    return max(MIN_RETRY_AFTER_SECONDS, min(delta, MAX_RETRY_AFTER_SECONDS))


def _parse_market_item(item: Any) -> Optional[CoinMarket]:
    if not isinstance(item, dict):
        return None

    coin_id = _clean_required_str(item.get("id"))
    symbol = _clean_required_str(item.get("symbol"))
    name = _clean_required_str(item.get("name"))
    current_price = _parse_positive_float(item.get("current_price"))

    if not coin_id or not symbol or not name or current_price is None:
        return None

    raw_image = item.get("image")
    image = raw_image.strip() if isinstance(raw_image, str) else ""

    return CoinMarket(
        id=coin_id,
        symbol=symbol.lower(),
        name=name,
        image=image,
        current_price=current_price,
        price_change_percentage_24h=_parse_optional_float(
            item.get("price_change_percentage_24h")
        ),
        market_cap=_parse_optional_float(item.get("market_cap"), non_negative=True),
        market_cap_rank=_parse_optional_int(item.get("market_cap_rank")),
        high_24h=_parse_optional_float(item.get("high_24h"), non_negative=True),
        low_24h=_parse_optional_float(item.get("low_24h"), non_negative=True),
        total_volume=_parse_optional_float(item.get("total_volume"), non_negative=True),
    )


def _parse_markets_payload(raw_data: Any) -> Optional[List[CoinMarket]]:
    if not isinstance(raw_data, list):
        logger.warning(
            "CoinGecko returned unexpected payload type (%s).",
            type(raw_data).__name__,
        )
        return None

    if not raw_data:
        logger.warning("CoinGecko returned an empty market payload.")
        return None

    parsed: List[CoinMarket] = []
    skipped = 0
    for item in raw_data:
        coin = _parse_market_item(item)
        if coin is not None:
            parsed.append(coin)
        else:
            skipped += 1

    if skipped:
        logger.debug("Skipped %d malformed or invalid-price CoinGecko entries.", skipped)

    if not parsed:
        logger.warning("CoinGecko payload contained no valid cryptocurrency entries.")
        return None

    return parsed


class CryptoService:
    def __init__(self):
        self._refresh_locks: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, asyncio.Lock
        ] = weakref.WeakKeyDictionary()
        self._retry_delay_seconds: float = RETRY_DELAY_SECONDS
        self._refresh_deadline_seconds: float = COINGECKO_REFRESH_DEADLINE_SECONDS
        self._failure_cooldown_seconds: float = DEFAULT_FAILURE_COOLDOWN_SECONDS
        self._cache: List[CoinMarket] = [CoinMarket(**coin) for coin in FALLBACK_COINS]
        self._last_fetched_at: Optional[float] = None
        self._has_live_data: bool = False
        self._cooldown_until: Optional[float] = None
        self._last_error_cooldown: Optional[float] = None

    def reset_state(self) -> None:
        """Reset in-memory cache, cooldown, and lock state cleanly."""
        self._cache = [CoinMarket(**coin) for coin in FALLBACK_COINS]
        self._last_fetched_at = None
        self._has_live_data = False
        self._cooldown_until = None
        self._last_error_cooldown = None
        self._retry_delay_seconds = RETRY_DELAY_SECONDS
        self._refresh_deadline_seconds = COINGECKO_REFRESH_DEADLINE_SECONDS
        self._failure_cooldown_seconds = DEFAULT_FAILURE_COOLDOWN_SECONDS
        self._refresh_locks.clear()

    @staticmethod
    def _now() -> float:
        return time.monotonic()

    def _get_refresh_lock(self) -> asyncio.Lock:
        """Bind a single-flight lock to the active running event loop."""
        loop = asyncio.get_running_loop()
        lock = self._refresh_locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._refresh_locks[loop] = lock
        return lock

    def _in_cooldown(self, now: float) -> bool:
        return self._cooldown_until is not None and now < self._cooldown_until

    def _needs_refresh(self, now: float) -> bool:
        if self._in_cooldown(now):
            return False
        if not self._cache or not self._has_live_data or self._last_fetched_at is None:
            return True
        return (now - self._last_fetched_at) > settings.CACHE_TTL_SECONDS

    def _cached_source(self, now: float) -> str:
        if not self._has_live_data or self._last_fetched_at is None:
            return "fallback"
        is_expired = (now - self._last_fetched_at) > settings.CACHE_TTL_SECONDS
        if self._cooldown_until is not None or is_expired:
            return "stale_cache"
        return "cache"

    async def _fetch_markets_with_retries(
        self,
        url: str,
        deadline_seconds: float,
        headers: Optional[dict[str, str]] = None,
    ) -> Optional[List[CoinMarket]]:
        """Execute upstream requests and up to one transient retry inside the overall deadline."""
        max_attempts = 1 + MAX_TRANSIENT_RETRIES
        loop = asyncio.get_running_loop()
        deadline_at = loop.time() + max(0.0, deadline_seconds)

        async with httpx.AsyncClient(timeout=COINGECKO_TIMEOUT) as client:
            for attempt in range(max_attempts):
                should_retry = False
                try:
                    response = await client.get(url, headers=headers)
                except httpx.TimeoutException as exc:
                    logger.warning(
                        "CoinGecko request timed out (%s, attempt %d/%d).",
                        type(exc).__name__,
                        attempt + 1,
                        max_attempts,
                    )
                    self._last_error_cooldown = self._failure_cooldown_seconds
                    should_retry = True
                except httpx.RequestError as exc:
                    logger.warning(
                        "CoinGecko network error (%s, attempt %d/%d).",
                        type(exc).__name__,
                        attempt + 1,
                        max_attempts,
                    )
                    self._last_error_cooldown = self._failure_cooldown_seconds
                    should_retry = True
                else:
                    if response.status_code == 200:
                        try:
                            raw_data = response.json()
                        except (ValueError, TypeError) as exc:
                            logger.warning(
                                "CoinGecko returned malformed JSON (%s).",
                                type(exc).__name__,
                            )
                            self._last_error_cooldown = self._failure_cooldown_seconds
                            return None

                        parsed = _parse_markets_payload(raw_data)
                        if parsed:
                            self._last_error_cooldown = None
                            return parsed

                        self._last_error_cooldown = self._failure_cooldown_seconds
                        return None

                    if response.status_code == 429:
                        cooldown = _parse_retry_after(
                            response.headers.get("Retry-After")
                        )
                        logger.warning(
                            "CoinGecko rate limit reached (HTTP 429); cooling down for %.1fs.",
                            cooldown,
                        )
                        self._last_error_cooldown = cooldown
                        return None

                    if 500 <= response.status_code < 600:
                        logger.warning(
                            "CoinGecko server error (HTTP %d, attempt %d/%d).",
                            response.status_code,
                            attempt + 1,
                            max_attempts,
                        )
                        self._last_error_cooldown = self._failure_cooldown_seconds
                        should_retry = True
                    else:
                        logger.warning(
                            "CoinGecko returned non-retryable status (HTTP %d).",
                            response.status_code,
                        )
                        self._last_error_cooldown = self._failure_cooldown_seconds
                        return None

                if should_retry and attempt + 1 < max_attempts:
                    remaining = deadline_at - loop.time()
                    if remaining <= self._retry_delay_seconds:
                        logger.warning(
                            "Skipping CoinGecko retry to stay within %.1fs refresh deadline.",
                            deadline_seconds,
                        )
                        return None
                    await asyncio.sleep(self._retry_delay_seconds)

        return None

    async def fetch_markets_from_coingecko(self, count: int = 50) -> Optional[List[CoinMarket]]:
        url = (
            f"{settings.COINGECKO_API_BASE}/coins/markets"
            f"?vs_currency=usd&order=market_cap_desc&per_page={count}&page=1&sparkline=false"
        )
        headers = _build_coingecko_headers()
        self._last_error_cooldown = None
        deadline_seconds = max(0.0, self._refresh_deadline_seconds)

        try:
            return await asyncio.wait_for(
                self._fetch_markets_with_retries(
                    url,
                    deadline_seconds,
                    headers=headers,
                ),
                timeout=deadline_seconds,
            )
        except asyncio.CancelledError:
            # Propagate task cancellation cleanly so callers releasing the lock leave no stale state.
            self._last_error_cooldown = None
            raise
        except (asyncio.TimeoutError, TimeoutError):
            logger.warning(
                "CoinGecko refresh exceeded %.1fs overall deadline.",
                deadline_seconds,
            )
            self._last_error_cooldown = self._failure_cooldown_seconds
            return None
        except Exception as exc:
            logger.warning(
                "Unexpected failure during CoinGecko refresh (%s).",
                type(exc).__name__,
            )
            self._last_error_cooldown = self._failure_cooldown_seconds
            return None

    @staticmethod
    def _slice_response(
        coins: List[CoinMarket],
        limit: int,
        source: str,
        cached: bool,
    ) -> CoinListResponse:
        coins_slice = coins[:limit]
        return CoinListResponse(
            coins=coins_slice,
            count=len(coins_slice),
            source=source,
            cached=cached,
        )

    async def get_coins(self, limit: int = 6) -> CoinListResponse:
        now = self._now()
        if not self._needs_refresh(now):
            return self._slice_response(
                self._cache,
                limit,
                source=self._cached_source(now),
                cached=True,
            )

        async with self._get_refresh_lock():
            now = self._now()
            if not self._needs_refresh(now):
                return self._slice_response(
                    self._cache,
                    limit,
                    source=self._cached_source(now),
                    cached=True,
                )

            fresh_coins = await self.fetch_markets_from_coingecko(count=50)
            finished_at = self._now()
            if fresh_coins:
                self._cache = fresh_coins
                self._last_fetched_at = finished_at
                self._has_live_data = True
                self._cooldown_until = None
                return self._slice_response(
                    self._cache,
                    limit,
                    source="coingecko",
                    cached=False,
                )

            if not self._cache:
                self._cache = [CoinMarket(**coin) for coin in FALLBACK_COINS]
                self._has_live_data = False

            cooldown_seconds = (
                self._last_error_cooldown
                if self._last_error_cooldown is not None
                else self._failure_cooldown_seconds
            )
            self._cooldown_until = finished_at + cooldown_seconds
            source = "stale_cache" if self._has_live_data else "fallback"
            return self._slice_response(self._cache, limit, source=source, cached=True)

    async def search_coins(self, query: str, limit: int = 10) -> CoinListResponse:
        # Ensure cache/cooldown state is populated and reflect underlying freshness accurately.
        cache_state = await self.get_coins(limit=50)

        q = query.strip().lower()
        if not q:
            return self._slice_response(
                cache_state.coins,
                limit,
                source=cache_state.source,
                cached=cache_state.cached,
            )

        matches = [
            coin for coin in cache_state.coins
            if q in coin.name.lower() or q in coin.symbol.lower() or q in coin.id.lower()
        ]
        return self._slice_response(
            matches,
            limit,
            source=cache_state.source,
            cached=cache_state.cached,
        )


crypto_service = CryptoService()

