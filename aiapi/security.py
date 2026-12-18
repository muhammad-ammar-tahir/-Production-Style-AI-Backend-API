"""Authenticate API keys/JWTs, enforce roles, and limit requests per identity."""
import datetime
import hmac
import math
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from threading import Lock

import jwt
from fastapi import Depends, Request, Security
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from .config import Settings
from .errors import AppError

api_key_scheme = APIKeyHeader(name="X-API-Key", auto_error=False, scheme_name="ApiKey")
bearer_scheme = HTTPBearer(auto_error=False, scheme_name="BearerAuth")


@dataclass(frozen=True)
class Caller:
    """Authenticated identity and current role."""

    name: str
    role: str


def get_settings_dep(request: Request) -> Settings:
    return request.app.state.settings


def make_token(settings: Settings, caller: Caller) -> str:
    now = datetime.datetime.now(datetime.timezone.utc)
    exp = now + datetime.timedelta(minutes=settings.jwt_minutes)
    return jwt.encode(
        {"sub": caller.name, "role": caller.role, "iat": now,
         "exp": exp, "iss": "orbit-docs", "aud": "orbit-api"},
        settings.jwt_secret, algorithm="HS256",
    )


def read_token(settings: Settings, token: str) -> Caller:
    try:
        data = jwt.decode(
            token, settings.jwt_secret, algorithms=["HS256"],
            issuer="orbit-docs", audience="orbit-api",
            options={"require": ["sub", "role", "iat", "exp", "iss", "aud"]},
        )
    except jwt.ExpiredSignatureError:
        raise AppError("TOKEN_EXPIRED", "Token has expired", 401) from None
    except jwt.InvalidTokenError:
        raise AppError("BAD_TOKEN", "Invalid token", 401) from None
    # Resolving the configured role prevents stale tokens retaining elevated privileges.
    name = data["sub"]
    if name not in settings.api_keys or data["role"] != settings.api_roles.get(name, "reader"):
        raise AppError("BAD_TOKEN", "Invalid token", 401)
    return Caller(name, data["role"])


def identify_key(settings: Settings, supplied: str | None) -> Caller:
    if not supplied:
        raise AppError("NO_CREDENTIALS", "Send an X-API-Key header or a Bearer token", 401)
    # Compare bytes so unexpected non-ASCII input cannot cause a server error.
    for name, key in settings.api_keys.items():
        if hmac.compare_digest(supplied.encode("utf-8"), key.encode("utf-8")):
            return Caller(name, settings.api_roles.get(name, "reader"))
    raise AppError("BAD_API_KEY", "Invalid API key", 401)


def require_caller(
    request: Request,
    settings: Settings = Depends(get_settings_dep),
    x_api_key: str | None = Security(api_key_scheme),
    bearer: HTTPAuthorizationCredentials | None = Security(bearer_scheme),
) -> Caller:
    """Accept either authentication method, never fall back after an invalid JWT."""
    if bearer:
        return read_token(settings, bearer.credentials)
    if request.headers.get("Authorization"):
        raise AppError("BAD_TOKEN", "Invalid token", 401)
    return identify_key(settings, x_api_key)


def require_api_key(
    request: Request,
    settings: Settings = Depends(get_settings_dep),
    x_api_key: str | None = Security(api_key_scheme),
) -> Caller:
    """Only API keys may mint tokens, preventing indefinite bearer-token renewal."""
    caller = identify_key(settings, x_api_key)
    request.app.state.limiter.check(caller.name)
    return caller


def require_role(*allowed: str):
    def checker(caller: Caller = Depends(require_caller)) -> Caller:
        if caller.role not in allowed:
            raise AppError("FORBIDDEN", "This role is not allowed to do this", 403)
        return caller
    return checker


class RateLimiter:
    """Thread-safe, per-identity sliding window (one application process)."""

    def __init__(self, limit: int, window_seconds: int = 60):
        self.limit, self.window = limit, window_seconds
        self.hits: dict[str, deque[float]] = defaultdict(deque)
        self.lock = Lock()

    def check(self, caller_name: str) -> None:
        with self.lock:
            now = time.monotonic()
            hits = self.hits[caller_name]
            while hits and now - hits[0] >= self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                wait = max(1, math.ceil(self.window - (now - hits[0])))
                raise AppError("RATE_LIMITED", "Too many requests", 429,
                               headers={"Retry-After": str(wait)})
            hits.append(now)


def rate_limited(request: Request, caller: Caller = Depends(require_caller)) -> Caller:
    request.app.state.limiter.check(caller.name)
    return caller


def require_role_limited(*allowed: str):
    def checker(caller: Caller = Depends(rate_limited)) -> Caller:
        if caller.role not in allowed:
            raise AppError("FORBIDDEN", "This role is not allowed to do this", 403)
        return caller
    return checker
