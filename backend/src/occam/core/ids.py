"""Prefixed, sortable, collision-resistant identifiers.

Every id looks like `inv_01M8R4K2X9...`. Two properties matter:

**The prefix is load-bearing for humans.** An id pasted into a bug report says
what it is. A function that receives `svc_...` where it expected `inc_...` can
say so, instead of returning an empty result that looks like "not found".

**The body is time-ordered.** A ULID's first 48 bits are a millisecond
timestamp, so ids sort chronologically. That makes them usable as a stable
pagination cursor and keeps B-tree inserts at the right-hand edge of the index
rather than scattered through it, which is the difference between an append and
a page split on a high-volume table like `log_events`.
"""

from __future__ import annotations

import os
import time
from typing import Final

# Crockford base32: no I, L, O or U, so an id read aloud or copied by hand
# cannot turn a 1 into an l.
_ALPHABET: Final = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_ENCODED_LENGTH: Final = 26
_RANDOM_BITS: Final = 80


class IdPrefix:
    """The registry of entity prefixes.

    Central so that two entities cannot quietly share one, which would make
    `belongs_to` checks pass when they should fail.
    """

    TENANT = "ten"
    USER = "usr"
    API_KEY = "key"
    SERVICE = "svc"
    DEPLOY = "dep"
    INCIDENT = "inc"
    INVESTIGATION = "inv"
    STEP = "stp"
    HYPOTHESIS = "hyp"
    EVIDENCE = "evd"
    FINDING = "fnd"
    REMEDIATION = "rem"
    LOG_EVENT = "log"
    TEMPLATE = "tpl"
    METRIC = "met"
    TRACE = "trc"
    SPAN = "spn"
    RUNBOOK = "rbk"
    EVAL_RUN = "evr"
    EVAL_CASE = "evc"
    JOB = "job"
    AUDIT = "aud"
    CORRELATION = "corr"


def _encode(value: int, length: int) -> str:
    out = []
    for _ in range(length):
        out.append(_ALPHABET[value & 0x1F])
        value >>= 5
    return "".join(reversed(out))


def new_ulid(when_ms: int | None = None) -> str:
    """A ULID: 48 bits of millisecond timestamp, then 80 bits of randomness."""
    timestamp = when_ms if when_ms is not None else int(time.time() * 1000)
    randomness = int.from_bytes(os.urandom(_RANDOM_BITS // 8), "big")
    return _encode(timestamp, 10) + _encode(randomness, 16)


def new_id(prefix: str, when_ms: int | None = None) -> str:
    return f"{prefix}_{new_ulid(when_ms)}"


def is_valid_id(value: str, prefix: str | None = None) -> bool:
    """Shape check only -- it says nothing about whether the row exists.

    Used to reject obviously malformed path parameters before they reach the
    database, which keeps junk out of query logs and makes a typo a 422 instead
    of a 404.
    """
    if not isinstance(value, str) or "_" not in value:
        return False
    head, _, body = value.partition("_")
    if prefix is not None and head != prefix:
        return False
    if len(body) != _ENCODED_LENGTH:
        return False
    return all(character in _ALPHABET for character in body)


def timestamp_ms_of(value: str) -> int | None:
    """Recover the creation time embedded in an id, or None if it is malformed.

    Useful when an id turns up in a log line with no surrounding context: the
    id itself says when it was minted.
    """
    if not is_valid_id(value):
        return None
    body = value.partition("_")[2][:10]
    total = 0
    for character in body:
        total = (total << 5) | _ALPHABET.index(character)
    return total
