"""Anthropic and OpenAI transports.

Never required. The deployment runs end to end on the deterministic engine with
no key at all (ADR-005); this exists so that a deployment which *does* have a
key can be measured against that baseline by the same harness.

Both providers are spoken to over plain HTTP rather than their SDKs. One less
dependency, one less thing to pin, and the request shape is three fields -- the
SDKs would mostly be adding a retry policy this code already has.
"""

from __future__ import annotations

import httpx

from ...core.errors import (
    EngineTimeoutError,
    EngineUnavailableError,
    ReasoningError,
)
from ...core.logging import get_logger
from .model_engine import ModelEngine

logger = get_logger(__name__)

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
OPENAI_URL = "https://api.openai.com/v1/chat/completions"
ANTHROPIC_VERSION = "2023-06-01"


class HostedEngine(ModelEngine):
    """A hosted model behind the same interface as everything else."""

    def __init__(
        self,
        *,
        provider: str,
        api_key: str,
        model: str,
        timeout_seconds: float = 30.0,
    ) -> None:
        super().__init__(model=model, timeout_seconds=timeout_seconds)
        if provider not in ("anthropic", "openai"):
            raise ValueError(f"unsupported hosted provider {provider!r}")
        self.provider = provider
        self.api_key = api_key
        self.name = provider

    async def _complete(self, system: str, user: str) -> tuple[str, int]:
        if self.provider == "anthropic":
            url = ANTHROPIC_URL
            headers = {
                "x-api-key": self.api_key,
                "anthropic-version": ANTHROPIC_VERSION,
                "content-type": "application/json",
            }
            payload = {
                "model": self.model,
                "max_tokens": 1500,
                # Deterministic sampling, so a repeated evaluation measures a
                # change in the system rather than a change in the dice.
                "temperature": 0.0,
                "system": system,
                "messages": [{"role": "user", "content": user}],
            }
        else:
            url = OPENAI_URL
            headers = {
                "authorization": f"Bearer {self.api_key}",
                "content-type": "application/json",
            }
            payload = {
                "model": self.model,
                "max_tokens": 1500,
                "temperature": 0.0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            }

        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise EngineTimeoutError(
                f"{self.provider} did not respond within {self.timeout_seconds}s",
                engine=self.name,
            ) from exc
        except httpx.HTTPError as exc:
            raise EngineUnavailableError(
                f"{self.provider} is unreachable", engine=self.name
            ) from exc

        # 401 and 403 are not retried and not fallen back through quietly: a
        # rejected key will be rejected again, and retrying only delays the real
        # error reaching someone who can fix it.
        if response.status_code in (401, 403):
            raise ReasoningError(
                f"{self.provider} rejected the API key",
                engine=self.name,
                status_code=response.status_code,
            )
        if response.status_code == 429:
            raise EngineUnavailableError(
                f"{self.provider} rate limited the request",
                engine=self.name,
                status_code=429,
                retry_after=response.headers.get("retry-after"),
            )
        if response.status_code >= 400:
            raise EngineUnavailableError(
                f"{self.provider} returned {response.status_code}",
                engine=self.name,
                status_code=response.status_code,
            )

        body = response.json()
        if self.provider == "anthropic":
            blocks = body.get("content", [])
            text = "".join(
                block.get("text", "") for block in blocks if block.get("type") == "text"
            )
            usage = body.get("usage", {})
            tokens = int(usage.get("input_tokens", 0)) + int(usage.get("output_tokens", 0))
        else:
            choices = body.get("choices", [])
            text = choices[0]["message"]["content"] if choices else ""
            tokens = int(body.get("usage", {}).get("total_tokens", 0))

        return text, tokens

    async def health_check(self) -> bool:
        """A minimal real call, because a key's validity cannot be inferred.

        Checking that a key is a non-empty string tells you nothing, and
        reporting a capability on that basis is exactly the dishonesty the rest
        of this design is built to avoid. One token is cheap; a wrong readiness
        report is not.
        """
        try:
            await self._complete("Reply with {}", "{}")
        except Exception as exc:
            logger.info(
                "hosted engine health check failed",
                extra={"engine": self.name, "detail": str(exc)[:200]},
            )
            return False
        return True
