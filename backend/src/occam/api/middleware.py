"""HTTP middleware.

Four concerns, ordered so that each can rely on the ones before it: request
context, body-size limits, rate limiting, and security headers. Error
translation is a handler rather than middleware because FastAPI's exception
hooks run inside the middleware stack and need to see the correlation id the
context middleware established.
"""

from __future__ import annotations

import json
import re
import time
from collections import defaultdict

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from ..core.config import Settings
from ..core.context import bind_context, current_correlation_id, reset_context
from ..core.errors import OccamError, PayloadTooLargeError, RateLimitedError
from ..core.ids import IdPrefix, new_id
from ..core.logging import get_logger
from ..infrastructure.security.credentials import credential_fingerprint

logger = get_logger("occam.access")

# An inbound correlation id reaches every log line for the request, so it is
# length-capped and charset-restricted before it is used anywhere.
_SAFE_CORRELATION = re.compile(r"^[A-Za-z0-9._:\-]{1,64}$")


class ContextMiddleware(BaseHTTPMiddleware):
    """Establishes the correlation id and logs the request."""

    async def dispatch(self, request: Request, call_next):
        inbound = request.headers.get("X-Correlation-ID", "")
        correlation_id = (
            inbound if _SAFE_CORRELATION.match(inbound) else new_id(IdPrefix.CORRELATION)
        )
        tokens = bind_context(correlation_id=correlation_id)
        request.state.correlation_id = correlation_id

        started = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            duration_ms = (time.perf_counter() - started) * 1000
            reset_context(tokens)

        response.headers["X-Correlation-ID"] = correlation_id
        logger.info(
            "request",
            extra={
                "route": f"{request.method} {request.url.path}",
                "status": response.status_code,
                "duration_ms": round(duration_ms, 2),
                "correlation_id": correlation_id,
            },
        )
        return response


class BodyLimitMiddleware:
    """Caps request bodies twice.

    A declared `Content-Length` over the limit is refused up front, and the
    stream is counted while reading so a chunked body that lies about its
    length is still cut off. Telemetry ingest accepts large JSON batches, so an
    unbounded POST here is a trivial memory-exhaustion vector.

    Pure ASGI rather than `BaseHTTPMiddleware`, and that is not a style choice.
    `BaseHTTPMiddleware` rebuilds the downstream `Request` from the original
    receive channel, so a dispatch method that reads the stream to measure it
    consumes the body and the handler then sees nothing -- every POST becomes a
    422 complaining that the body is missing. Wrapping `receive` keeps the body
    flowing while still counting it.
    """

    def __init__(self, app, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {key.decode("latin-1").lower(): value for key, value in scope.get("headers", [])}
        declared = headers.get("content-length", b"").decode("latin-1")
        if declared.isdigit() and int(declared) > self.max_bytes:
            await self._reject(send)
            return

        counted = 0
        too_large = False

        async def counting_receive():
            nonlocal counted, too_large
            message = await receive()
            if message["type"] == "http.request":
                counted += len(message.get("body", b""))
                if counted > self.max_bytes:
                    too_large = True
                    # Terminate the stream rather than keep buffering. The
                    # handler sees a truncated body and fails validation; the
                    # point is that the process stops accumulating bytes.
                    return {"type": "http.disconnect"}
            return message

        await self.app(scope, counting_receive, send)

    async def _reject(self, send) -> None:
        error = PayloadTooLargeError(
            "request body exceeds the configured limit", limit_bytes=self.max_bytes
        )
        payload = error.to_payload()
        payload["correlation_id"] = current_correlation_id()
        body = json.dumps({"error": payload}).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": error.status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("latin-1")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


class _TokenBucket:
    """A refilling bucket, evaluated lazily.

    Lazy refill means no background sweep and no per-bucket timer: the elapsed
    time since the last request is converted to tokens when the next one
    arrives.
    """

    __slots__ = ("capacity", "refill_per_second", "tokens", "updated_at")

    def __init__(self, capacity: int, refill_per_second: float, now: float) -> None:
        self.capacity = capacity
        self.refill_per_second = refill_per_second
        self.tokens = float(capacity)
        self.updated_at = now

    def take(self, now: float) -> bool:
        elapsed = max(0.0, now - self.updated_at)
        self.tokens = min(self.capacity, self.tokens + elapsed * self.refill_per_second)
        self.updated_at = now
        if self.tokens < 1.0:
            return False
        self.tokens -= 1.0
        return True


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Per-credential and per-IP token buckets.

    Keyed on a *digest* of the credential, never the raw token: a rate-limit
    map keyed on bearer tokens puts live credentials in memory and, eventually,
    in a heap dump.

    Known limit: the counters are in-process, so behind N replicas each
    enforces its own share and the effective limit is N times the configured
    one. No shared limiter is implemented; adding one means replacing this
    dict with a store every replica can reach, and nothing else here changes.
    """

    def __init__(self, app, settings: Settings) -> None:
        super().__init__(app)
        self.settings = settings
        self._buckets: dict[str, _TokenBucket] = {}
        self._last_seen: dict[str, float] = defaultdict(float)
        self._last_sweep = 0.0

    async def dispatch(self, request: Request, call_next):
        if request.url.path in {"/health", "/ready"}:
            return await call_next(request)

        now = time.monotonic()
        self._sweep(now)

        is_auth = request.url.path.startswith("/api/v1/auth/")
        if is_auth:
            # Far tighter, because this is where password guessing happens and
            # a human logs in a handful of times a day.
            key = f"ip:{request.client.host if request.client else 'unknown'}"
            capacity = self.settings.auth_rate_limit_per_minute
        else:
            credential = request.headers.get("authorization") or request.headers.get(
                "x-api-key", ""
            )
            identity = (
                credential_fingerprint(credential)
                if credential
                else (request.client.host if request.client else "unknown")
            )
            key = f"api:{identity}"
            capacity = self.settings.rate_limit_burst

        per_minute = (
            self.settings.auth_rate_limit_per_minute
            if is_auth
            else self.settings.rate_limit_per_minute
        )
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = _TokenBucket(capacity, per_minute / 60.0, now)
            self._buckets[key] = bucket

        self._last_seen[key] = now
        if not bucket.take(now):
            retry_after = max(1, int(1.0 / max(bucket.refill_per_second, 1e-6)))
            response = _error_response(
                RateLimitedError("rate limit exceeded", retry_after_seconds=retry_after),
                request,
            )
            response.headers["Retry-After"] = str(retry_after)
            return response

        return await call_next(request)

    def _sweep(self, now: float) -> None:
        """Drop idle buckets so an IP-keyed map cannot grow without bound."""
        if now - self._last_sweep < 60.0:
            return
        self._last_sweep = now
        stale = [key for key, seen in self._last_seen.items() if now - seen > 600.0]
        for key in stale:
            self._buckets.pop(key, None)
            self._last_seen.pop(key, None)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, settings: Settings) -> None:
        super().__init__(app)
        self.settings = settings

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        # This API serves JSON only, so nothing should ever be loaded from it.
        response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
        if self.settings.is_production:
            response.headers["Strict-Transport-Security"] = (
                "max-age=31536000; includeSubDomains"
            )
        return response


def _error_response(error: OccamError, request: Request) -> JSONResponse:
    correlation_id = getattr(request.state, "correlation_id", None) or current_correlation_id()
    payload = error.to_payload()
    payload["correlation_id"] = correlation_id
    return JSONResponse(status_code=error.status, content={"error": payload})


def register_exception_handlers(app) -> None:
    """One error envelope for everything.

    Clients branch on `error.code`, so it is stable and safe to depend on. An
    unexpected exception becomes a bare 500 with no detail -- its message may
    carry internal state, and a stack trace in a response body is an
    information leak dressed as helpfulness.
    """
    from fastapi.exceptions import RequestValidationError
    from starlette.exceptions import HTTPException as StarletteHTTPException

    @app.exception_handler(OccamError)
    async def _occam_error(request: Request, exc: OccamError):
        level = logger.error if exc.status >= 500 else logger.info
        level(
            "request failed",
            extra={"code": exc.code, "status": exc.status, "detail": exc.message},
        )
        response = _error_response(exc, request)
        if isinstance(exc, RateLimitedError):
            response.headers["Retry-After"] = str(exc.retry_after_seconds)
        return response

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        # Pydantic's raw errors carry `ctx` (which holds the exception object)
        # and `input` (which holds whatever the client sent -- possibly raw
        # bytes, possibly megabytes of it). Serialising them directly raises
        # inside the handler, so a malformed body returns 500 instead of 422:
        # the exact input the validator exists to reject becomes the one that
        # takes the endpoint down. Echoing `input` back would also reflect
        # whatever secret the client mistyped into a field.
        details = [
            {
                "type": str(error.get("type", "invalid")),
                "field": ".".join(str(part) for part in error.get("loc", ())),
                "message": str(error.get("msg", "invalid value")),
            }
            for error in exc.errors()[:10]
        ]
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "validation_error",
                    "message": "the request body or parameters are invalid",
                    "details": {"errors": details},
                    "correlation_id": getattr(request.state, "correlation_id", None),
                }
            },
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException):
        codes = {401: "unauthenticated", 403: "permission_denied", 404: "not_found"}
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": codes.get(exc.status_code, "http_error"),
                    "message": str(exc.detail),
                    "details": {},
                    "correlation_id": getattr(request.state, "correlation_id", None),
                }
            },
        )

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception):
        logger.exception("unhandled exception")
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "internal_error",
                    "message": "an unexpected error occurred",
                    "details": {},
                    "correlation_id": getattr(request.state, "correlation_id", None),
                }
            },
        )


def install(app, settings: Settings) -> None:
    """Add middleware in the order they should execute.

    Starlette applies these inside-out, so the last added runs first. Context
    must be outermost so every other layer -- including the rate limiter's
    rejection -- can attach a correlation id.
    """
    app.add_middleware(SecurityHeadersMiddleware, settings=settings)
    app.add_middleware(RateLimitMiddleware, settings=settings)
    app.add_middleware(BodyLimitMiddleware, max_bytes=settings.max_request_bytes)
    app.add_middleware(ContextMiddleware)
