"""Passwords, tokens and API keys.

Three rules that are easy to get subtly wrong and expensive to get wrong:

**A missing hash verifies as False, never raises.** Login for an unknown user
must take the same code path and roughly the same time as a wrong password.
Raising early makes the response time an account-enumeration oracle.

**Tokens carry their own type.** A refresh token presented where an access
token is expected is rejected. Without the check, a stolen refresh token --
which lives for weeks -- becomes equivalent to a long-lived session.

**Only a hash of an API key is stored.** The prefix is indexed for lookup; the
secret half exists exactly once, in the response that created it.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from functools import lru_cache
from typing import Any

from jose import JWTError, jwt
from passlib.context import CryptContext

from ...core.errors import AuthenticationError
from ...core.ids import IdPrefix, new_id

_ALGORITHM = "HS256"
API_KEY_PREFIX = "ock"

@lru_cache(maxsize=4)
def _context(rounds: int) -> CryptContext:
    """A context per cost factor.

    passlib takes the cost when the scheme is configured, not when a hash is
    computed, so the context is built per rounds value and cached. Tests drop
    to the minimum cost; production uses the configured one.
    """
    return CryptContext(schemes=["bcrypt"], deprecated="auto", bcrypt__default_rounds=rounds)


class TokenType(StrEnum):
    ACCESS = "access"
    REFRESH = "refresh"


# --------------------------------------------------------------------------
# Passwords
# --------------------------------------------------------------------------


def hash_password(password: str, *, rounds: int = 12) -> str:
    if len(password) < 10:
        raise ValueError("password must be at least 10 characters")
    # bcrypt truncates silently at 72 bytes. Refusing is better than issuing a
    # credential whose tail the user believes is protecting them.
    if len(password.encode("utf-8")) > 72:
        raise ValueError("password must be at most 72 bytes")
    return _context(rounds).hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    """Constant-ish time, and never raises.

    A malformed or absent hash returns False so the unknown-user path matches
    the wrong-password path.
    """
    if not password_hash:
        # Still burn a hash so the timing of "no such user" resembles the
        # timing of "wrong password".
        _context(12).dummy_verify()
        return False
    try:
        return _context(12).verify(password, password_hash)
    except (ValueError, TypeError):
        return False


# --------------------------------------------------------------------------
# Tokens
# --------------------------------------------------------------------------


def create_token(
    *,
    subject: str,
    tenant_id: str,
    role: str,
    secret_key: str,
    token_type: TokenType,
    token_version: int = 1,
    expires_in: timedelta,
    extra: dict[str, Any] | None = None,
) -> str:
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": subject,
        "tid": tenant_id,
        "role": role,
        # The type is *inside* the signed payload, so it cannot be changed by
        # an attacker holding a valid token of the other kind.
        "typ": token_type.value,
        "tv": token_version,
        "iat": int(now.timestamp()),
        "exp": int((now + expires_in).timestamp()),
        "jti": new_id(IdPrefix.USER),
    }
    if extra:
        payload.update(extra)
    return jwt.encode(payload, secret_key, algorithm=_ALGORITHM)


def decode_token(
    token: str, *, secret_key: str, expected_type: TokenType
) -> dict[str, Any]:
    """Decode and validate, raising a uniform error on every failure mode.

    Expired, malformed, wrong signature and wrong type all produce the same
    401 with the same message: a distinguishable response tells an attacker
    which part of a forged token to fix.
    """
    try:
        payload = jwt.decode(token, secret_key, algorithms=[_ALGORITHM])
    except JWTError as exc:
        raise AuthenticationError("invalid or expired credentials") from exc

    if payload.get("typ") != expected_type.value:
        raise AuthenticationError("invalid or expired credentials")
    if not payload.get("sub") or not payload.get("tid"):
        raise AuthenticationError("invalid or expired credentials")
    return payload


# --------------------------------------------------------------------------
# API keys
# --------------------------------------------------------------------------


def generate_api_key() -> tuple[str, str, str]:
    """Return `(full_key, prefix, key_hash)`.

    The full key is shown exactly once. Only the prefix and the hash are
    stored, so a database compromise yields no usable credential.
    """
    prefix = secrets.token_hex(4)
    secret = secrets.token_urlsafe(32)
    full = f"{API_KEY_PREFIX}_{prefix}_{secret}"
    return full, prefix, hash_api_key(full)


def hash_api_key(full_key: str) -> str:
    """SHA-256 rather than bcrypt, deliberately.

    An API key is 32 bytes of CSPRNG output, so it has no guessable structure
    for a slow hash to protect -- and keys are verified on every request,
    where bcrypt's cost would be a self-inflicted rate limit.
    """
    return hashlib.sha256(full_key.encode("utf-8")).hexdigest()


def parse_api_key(full_key: str) -> str | None:
    """Extract the lookup prefix, or None if the key is not our shape.

    The split is bounded at two. `secrets.token_urlsafe` draws from an
    alphabet that includes `_`, so an unbounded split finds four or more parts
    for most generated keys and rejects them -- an intermittent authentication
    failure that depends on which random bytes came out, which is close to the
    worst possible way for a bug to behave.
    """
    parts = full_key.split("_", 2)
    if len(parts) != 3 or parts[0] != API_KEY_PREFIX or not parts[2]:
        return None
    return parts[1] or None


def verify_api_key(full_key: str, stored_hash: str) -> bool:
    return hmac.compare_digest(hash_api_key(full_key), stored_hash)


def credential_fingerprint(credential: str) -> str:
    """A stable, non-reversible handle for rate-limit keying and logs.

    Rate limiting has to key on *something* per-credential; keying on the raw
    token would put it in memory structures and, eventually, in a log line.
    """
    return hashlib.sha256(credential.encode("utf-8")).hexdigest()[:24]
