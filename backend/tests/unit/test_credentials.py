"""Credential primitives.

Passwords, tokens and API keys. These are short tests guarding properties that
fail silently or intermittently when they break, which is what makes them worth
having.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from occam.core.errors import AuthenticationError
from occam.infrastructure.security.credentials import (
    TokenType,
    create_token,
    decode_token,
    generate_api_key,
    hash_password,
    parse_api_key,
    verify_api_key,
    verify_password,
)

SECRET = "a-test-signing-key-of-at-least-32-characters"


class TestPasswords:
    def test_a_correct_password_verifies(self):
        assert verify_password("correct-horse-battery", hash_password("correct-horse-battery", rounds=4))

    def test_a_wrong_password_does_not(self):
        assert not verify_password("wrong-one-entirely", hash_password("correct-horse-battery", rounds=4))

    def test_a_missing_hash_returns_false_rather_than_raising(self):
        """Login for an unknown user must take the same path as a wrong password.

        Raising here makes the error -- or the response time -- an
        account-enumeration oracle.
        """
        assert verify_password("anything", None) is False
        assert verify_password("anything", "") is False

    def test_a_malformed_hash_returns_false(self):
        assert verify_password("anything", "not-a-bcrypt-hash") is False

    def test_a_password_over_bcrypt_s_limit_is_refused(self):
        """bcrypt truncates silently at 72 bytes.

        Issuing a credential whose tail the user believes is protecting them
        is worse than refusing it.
        """
        with pytest.raises(ValueError, match="72 bytes"):
            hash_password("x" * 100)

    def test_the_same_password_hashes_differently_each_time(self):
        a = hash_password("correct-horse-battery", rounds=4)
        b = hash_password("correct-horse-battery", rounds=4)
        assert a != b, "bcrypt must salt"


class TestTokens:
    def _token(self, kind: TokenType) -> str:
        return create_token(
            subject="usr_1",
            tenant_id="ten_1",
            role="sre",
            secret_key=SECRET,
            token_type=kind,
            expires_in=timedelta(minutes=5),
        )

    def test_a_valid_token_decodes(self):
        payload = decode_token(
            self._token(TokenType.ACCESS), secret_key=SECRET, expected_type=TokenType.ACCESS
        )
        assert payload["sub"] == "usr_1"
        assert payload["tid"] == "ten_1"

    def test_a_refresh_token_is_refused_where_an_access_token_belongs(self):
        """A refresh token lives for weeks.

        Accepting one as an access token turns a stolen refresh into a
        long-lived session.
        """
        with pytest.raises(AuthenticationError):
            decode_token(
                self._token(TokenType.REFRESH),
                secret_key=SECRET,
                expected_type=TokenType.ACCESS,
            )

    def test_a_token_signed_with_another_key_is_refused(self):
        with pytest.raises(AuthenticationError):
            decode_token(
                self._token(TokenType.ACCESS),
                secret_key="a-different-signing-key-of-sufficient-length",
                expected_type=TokenType.ACCESS,
            )

    def test_an_expired_token_is_refused(self):
        expired = create_token(
            subject="usr_1",
            tenant_id="ten_1",
            role="sre",
            secret_key=SECRET,
            token_type=TokenType.ACCESS,
            expires_in=timedelta(seconds=-10),
        )
        with pytest.raises(AuthenticationError):
            decode_token(expired, secret_key=SECRET, expected_type=TokenType.ACCESS)

    def test_every_failure_mode_reports_identically(self):
        """A distinguishable response tells an attacker which half to fix."""
        messages = set()
        for bad in ("not.a.jwt", self._token(TokenType.REFRESH)):
            try:
                decode_token(bad, secret_key=SECRET, expected_type=TokenType.ACCESS)
            except AuthenticationError as exc:
                messages.add(exc.message)
        assert len(messages) == 1


class TestApiKeys:
    def test_a_generated_key_verifies_against_its_hash(self):
        full, _, key_hash = generate_api_key()
        assert verify_api_key(full, key_hash)

    def test_a_different_key_does_not(self):
        _, _, key_hash = generate_api_key()
        other, _, _ = generate_api_key()
        assert not verify_api_key(other, key_hash)

    def test_the_prefix_round_trips_for_every_generated_key(self):
        """The regression that matters.

        `secrets.token_urlsafe` draws from an alphabet containing `_`, so an
        unbounded `split("_")` finds four or more parts for roughly three
        keys in four and rejects them. The failure is intermittent and depends
        on which random bytes came out, so a single hand-rolled example passes
        happily -- hence the loop.
        """
        for _ in range(200):
            full, prefix, _ = generate_api_key()
            assert parse_api_key(full) == prefix, full

    def test_a_key_containing_underscores_still_parses(self):
        assert parse_api_key("ock_abcd1234_secret_with_underscores") == "abcd1234"

    @pytest.mark.parametrize(
        "malformed",
        ["", "nonsense", "ock_only-two-parts", "wrong_abcd1234_secret", "ock__secret"],
    )
    def test_a_malformed_key_yields_no_prefix(self, malformed):
        assert parse_api_key(malformed) is None
