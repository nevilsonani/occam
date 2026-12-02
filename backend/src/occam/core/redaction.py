"""Secret redaction, applied in the log formatter rather than at call sites.

Doing this at call sites means one forgotten `redact()` leaks a credential
forever. Doing it in the formatter means every line is covered, including lines
written by third-party libraries -- which is where the leaks actually come from:
a driver error quoting the DSN it failed to connect with puts the database
password into plain prose.

Over-redaction is also a failure. A log full of `***` is unreadable, and an
engineer who cannot read the logs turns the redaction off. The patterns below
are deliberately precise: `tokenizer`, `password_policy` and `api_keys_enabled`
survive intact, which is asserted in the test suite.
"""

from __future__ import annotations

import re
from typing import Any

MASK = "***"
_MAX_DEPTH = 12

# Keys whose *values* are secret regardless of what they look like.
_SENSITIVE_KEYS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "secret_key",
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "api_key",
        "apikey",
        "authorization",
        "auth",
        "cookie",
        "set_cookie",
        "session",
        "private_key",
        "client_secret",
        "signing_secret",
        "credentials",
        "anthropic_api_key",
        "openai_api_key",
        "database_url",
        "dsn",
    }
)

# Substrings that make a key sensitive even when the exact name differs, so a
# new `slack_webhook_secret` is covered without anyone remembering to add it.
_SENSITIVE_FRAGMENTS = ("password", "secret", "api_key", "apikey", "token", "credential")

# Keys that *contain* a sensitive fragment but are not themselves secret.
# Without this, `token_budget` and `api_key_prefix` -- both things we log on
# purpose -- would be masked and the logs would lose their most useful fields.
_ALLOWED_KEYS = frozenset(
    {
        "token_budget",
        "token_count",
        "tokens_used",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "api_key_prefix",
        "api_key_id",
        "token_version",
        "max_tokens",
        "tokens_remaining",
    }
)

_SECRET_SHAPES: tuple[tuple[str, re.Pattern[str]], ...] = (
    # Bearer tokens in an Authorization header.
    ("bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{12,}")),
    # JWTs anywhere, including inside prose.
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9._\-]{16,}")),
    # Our own API keys.
    ("occam_key", re.compile(r"\bock_[A-Za-z0-9]{4,}_[A-Za-z0-9._\-]{8,}")),
    # Common vendor key shapes.
    ("anthropic", re.compile(r"\bsk-ant-[A-Za-z0-9._\-]{12,}")),
    ("openai", re.compile(r"\bsk-[A-Za-z0-9]{20,}")),
    ("github", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}")),
    ("slack", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{8,}")),
)

# Inline `key=value` and `key: value` pairs in free text. This is the case that
# matters most in practice, because exception messages are prose.
_INLINE_ASSIGNMENT = re.compile(
    r"(?i)\b(password|passwd|secret|token|api[_\-]?key|authorization|credentials?)"
    r"(\s*[=:]\s*)"
    r"(\"[^\"]*\"|'[^']*'|[^\s,;)\]}&]+)"
)

# Credentials embedded in a URL's userinfo: postgresql://user:password@host.
_URL_CREDENTIALS = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)([^:/\s@]+):([^@/\s]+)@")


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    if lowered in _ALLOWED_KEYS:
        return False
    if lowered in _SENSITIVE_KEYS:
        return True
    return any(fragment in lowered for fragment in _SENSITIVE_FRAGMENTS)


def redact_text(text: str) -> str:
    """Mask secret shapes, inline assignments and URL credentials in free text."""
    if not text:
        return text

    redacted = _URL_CREDENTIALS.sub(lambda m: f"{m.group(1)}{m.group(2)}:{MASK}@", text)
    redacted = _INLINE_ASSIGNMENT.sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK}", redacted)
    for _, pattern in _SECRET_SHAPES:
        redacted = pattern.sub(MASK, redacted)
    return redacted


def redact_value(value: Any, *, _depth: int = 0) -> Any:
    """Recursively redact a structure, by key name and by value shape.

    Depth-limited because audit payloads and tool results are externally
    influenced: a deeply self-nested structure would otherwise be a cheap way
    to exhaust the stack from a log line.
    """
    if _depth > _MAX_DEPTH:
        return "<max depth>"

    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        for key, item in value.items():
            if isinstance(key, str) and _is_sensitive_key(key):
                out[key] = MASK
            else:
                out[key] = redact_value(item, _depth=_depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        rendered = [redact_value(item, _depth=_depth + 1) for item in value]
        return type(value)(rendered) if isinstance(value, tuple) else rendered
    return value


def redact_mapping(payload: dict[str, Any]) -> dict[str, Any]:
    """Redact a log record's extra fields or an audit payload before storage.

    Audit payloads are scrubbed *on write*, not filtered on read: filtering at
    read time leaves the secret in the table, where a backup, a replica or a
    direct query will find it.
    """
    return redact_value(payload)  # type: ignore[return-value]
