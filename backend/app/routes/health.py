from datetime import datetime, timezone
import logging
from typing import Optional

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..config import settings
from ..database import get_db

logger = logging.getLogger("pennywise.health")

# Scoped database/driver/network failure boundary shared by the readiness
# handler and its APIRoute wrapper so pre-yield Depends(get_db) failures and
# query/pool failures both return sanitized 503s without masking coding bugs.
_READINESS_DB_ERRORS = (SQLAlchemyError, TimeoutError, OSError)


def _build_health_payload(
    status_value: str,
    database: Optional[str] = None,
) -> dict[str, str]:
    """Build a safe, non-sensitive status payload for health and readiness endpoints."""
    payload = {"status": status_value}
    if database is not None:
        payload["database"] = database
    payload.update({
        "service": settings.PROJECT_NAME,
        "version": settings.VERSION,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })
    return payload


def _build_readiness_failure_response(exc: BaseException) -> JSONResponse:
    """Log only the exception class name and return a sanitized 503 response."""
    logger.warning("Database readiness check failed (%s)", type(exc).__name__)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content=_build_health_payload(
            status_value="unavailable",
            database="unavailable",
        ),
    )


class _ReadinessRoute(APIRoute):
    """Catch pre-yield Depends(get_db) failures on the readiness endpoint."""

    def get_route_handler(self):
        original_route_handler = super().get_route_handler()
        if not self.path.endswith("/health/ready"):
            return original_route_handler

        async def readiness_route_handler(request: Request) -> Response:
            try:
                return await original_route_handler(request)
            except _READINESS_DB_ERRORS as exc:
                return _build_readiness_failure_response(exc)

        return readiness_route_handler


router = APIRouter(tags=["Health"], route_class=_ReadinessRoute)


@router.get("/health", summary="Health Check")
async def health_check():
    """Lightweight liveness check with zero database dependency."""
    return _build_health_payload(status_value="healthy")


@router.get("/health/ready", summary="Readiness Check")
def readiness_check(db: Session = Depends(get_db)):
    """Verify database connectivity without blocking the asyncio event loop.

    Implemented as a synchronous route because SQLAlchemy/psycopg operations are
    synchronous, so FastAPI runs it in its worker threadpool. Catching
    _READINESS_DB_ERRORS around `SELECT 1` (paired with `_ReadinessRoute` for
    pre-yield `Depends(get_db)` session-acquisition failures) handles pool
    exhaustion, connection/statement timeouts, and driver or network errors
    without swallowing unrelated programming errors.
    """
    try:
        db.execute(text("SELECT 1"))
    except _READINESS_DB_ERRORS as exc:
        return _build_readiness_failure_response(exc)

    return _build_health_payload(
        status_value="ready",
        database="connected",
    )

