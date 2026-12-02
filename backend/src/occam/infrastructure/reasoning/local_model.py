"""Ollama transport.

A local model, so there is no API key and no cost per call -- which is the
whole reason this exists alongside the deterministic engine. Everything that
makes a model usable in production (schema validation, repair, the circuit
breaker) is in `ModelEngine`; this file is only the wire format.

`health_check` asks Ollama which models it has loaded and reports `False`
unless the configured one is actually there. Reporting `True` because the
daemon answered would mean `/ready` claiming a capability the first real call
would fail on.
"""

from __future__ import annotations

import httpx

from ...core.errors import EngineTimeoutError, EngineUnavailableError
from ...core.logging import get_logger
from .model_engine import ModelEngine

logger = get_logger(__name__)


class OllamaEngine(ModelEngine):
    name = "local"

    def __init__(
        self,
        *,
        base_url: str = "http://localhost:11434",
        model: str = "llama3.1:8b",
        timeout_seconds: float = 30.0,
    ) -> None:
        super().__init__(model=model, timeout_seconds=timeout_seconds)
        self.base_url = base_url.rstrip("/")

    async def _complete(self, system: str, user: str) -> tuple[str, int]:
        payload = {
            "model": self.model,
            "system": system,
            "prompt": user,
            "stream": False,
            "options": {
                # Deterministic sampling. A reasoning step that returns a
                # different answer each run makes the evaluation unrepeatable
                # and a regression indistinguishable from noise.
                "temperature": 0.0,
                "num_predict": 1500,
            },
            # Ollama can constrain decoding to JSON, which removes most
            # malformed replies before the repair path is needed.
            "format": "json",
        }

        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.post(f"{self.base_url}/api/generate", json=payload)
        except httpx.TimeoutException as exc:
            raise EngineTimeoutError(
                f"ollama did not respond within {self.timeout_seconds}s", engine=self.name
            ) from exc
        except httpx.HTTPError as exc:
            raise EngineUnavailableError(
                f"ollama is unreachable at {self.base_url}", engine=self.name
            ) from exc

        if response.status_code >= 400:
            raise EngineUnavailableError(
                f"ollama returned {response.status_code}",
                engine=self.name,
                status_code=response.status_code,
            )

        body = response.json()
        # Ollama reports token counts; they are charged against the
        # investigation's budget so a local model is not treated as free.
        tokens = int(body.get("prompt_eval_count", 0)) + int(body.get("eval_count", 0))
        return body.get("response", ""), tokens

    async def health_check(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                response = await client.get(f"{self.base_url}/api/tags")
            if response.status_code >= 400:
                return False
            names = {entry.get("name", "") for entry in response.json().get("models", [])}
        except Exception:
            return False

        # The daemon answering is not the same as the model being present.
        # Tags carry a `:latest` suffix that the configured name often omits.
        return any(
            name == self.model or name.split(":")[0] == self.model.split(":")[0]
            for name in names
        )
