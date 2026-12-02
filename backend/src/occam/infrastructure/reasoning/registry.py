"""Engine selection, routing and fallback.

Implements ADR-005. The chain is tried in order and terminates in
`deterministic`, which has no external dependency and therefore cannot fail for
lack of a network.

The routing wrapper is where the honesty lives. When a model times out, returns
something that is not the requested schema, or has an open circuit, the request
falls through to the next engine -- and the engine that *actually* served it is
recorded on the investigation. A report never implies a capability that was not
used.
"""

from __future__ import annotations

from ...application.ports.reasoning import (
    EvidenceAssessment,
    FalsificationProbe,
    HypothesisProposal,
    Narrative,
    ReasoningContext,
    ReasoningEngine,
    ToolPlan,
)
from ...core.config import ReasoningProvider, Settings, get_settings
from ...core.errors import ReasoningError
from ...core.logging import get_logger
from ...domain.investigation.models import Hypothesis
from .deterministic import DeterministicEngine

logger = get_logger(__name__)


async def _construct(name: str, settings: Settings) -> ReasoningEngine | None:
    """Build one engine, or None when it cannot be configured.

    Returning None rather than raising means a chain naming an unavailable
    provider degrades to the next entry instead of failing the deployment --
    while `/ready` still reports which engines are genuinely reachable.
    """
    if name == ReasoningProvider.DETERMINISTIC.value:
        return DeterministicEngine()

    if name == ReasoningProvider.LOCAL.value:
        from .local_model import OllamaEngine

        return OllamaEngine(
            base_url=settings.ollama_base_url,
            model=settings.ollama_model,
            timeout_seconds=settings.reasoning_timeout_seconds,
        )

    if name in (ReasoningProvider.ANTHROPIC.value, ReasoningProvider.OPENAI.value):
        key = (
            settings.anthropic_api_key
            if name == ReasoningProvider.ANTHROPIC.value
            else settings.openai_api_key
        )
        if not key:
            # No key means no engine. Constructing one that would fail on first
            # use is how a deployment ends up claiming to be model-backed while
            # silently serving deterministic results.
            logger.info("skipping hosted engine with no API key", extra={"engine": name})
            return None
        from .hosted_model import HostedEngine

        return HostedEngine(
            provider=name,
            api_key=key,
            model=(
                settings.anthropic_model
                if name == ReasoningProvider.ANTHROPIC.value
                else settings.openai_model
            ),
            timeout_seconds=settings.reasoning_timeout_seconds,
        )

    logger.warning("unknown reasoning engine requested", extra={"engine": name})
    return None


async def build_engine(settings: Settings | None = None) -> ReasoningEngine:
    """The configured engine, wrapped in its fallback chain."""
    settings = settings or get_settings()
    chain: list[ReasoningEngine] = []

    for name in settings.reasoning_chain():
        engine = await _construct(name, settings)
        if engine is not None:
            chain.append(engine)

    if not chain:
        chain = [DeterministicEngine()]
    if len(chain) == 1:
        return chain[0]
    return FallbackChain(chain)


async def available_engines(settings: Settings | None = None) -> list[str]:
    """Which engines actually answer a health check right now.

    Reported by `/ready` so an operator can see that a deployment configured
    for a local model is in fact running on the deterministic one.
    """
    settings = settings or get_settings()
    reachable: list[str] = []
    for name in settings.reasoning_chain():
        engine = await _construct(name, settings)
        if engine is None:
            continue
        try:
            if await engine.health_check():
                reachable.append(engine.name)
        except Exception:  # unreachable is a status, not an error
            continue
    return reachable


class FallbackChain(ReasoningEngine):
    """Tries each engine in turn, degrading on failure.

    `name` reports which engine served the most recent call, so the value
    stored on an investigation reflects what actually happened rather than what
    was configured.
    """

    def __init__(self, engines: list[ReasoningEngine]) -> None:
        if not engines:
            raise ValueError("a fallback chain needs at least one engine")
        self.engines = engines
        self._last_used = engines[0].name

    @property
    def name(self) -> str:  # type: ignore[override]
        return self._last_used

    async def _attempt(self, method: str, *args, **kwargs):
        last_error: Exception | None = None
        for engine in self.engines:
            try:
                result = await getattr(engine, method)(*args, **kwargs)
            except ReasoningError as exc:
                # Timeout, malformed output, open circuit -- all recoverable by
                # trying the next engine.
                logger.warning(
                    "reasoning engine failed, falling through",
                    extra={"engine": engine.name, "method": method, "code": exc.code},
                )
                last_error = exc
                continue
            except Exception as exc:
                logger.exception(
                    "reasoning engine raised unexpectedly",
                    extra={"engine": engine.name, "method": method},
                )
                last_error = exc
                continue
            self._last_used = engine.name
            return result

        # Unreachable in practice: the chain always ends in the deterministic
        # engine, which has no dependency that can fail. Raising rather than
        # returning a default keeps that assumption honest if it ever breaks.
        raise ReasoningError(
            "every reasoning engine in the chain failed",
            chain=[engine.name for engine in self.engines],
        ) from last_error

    async def propose_hypotheses(
        self, context: ReasoningContext, *, limit: int
    ) -> list[HypothesisProposal]:
        return await self._attempt("propose_hypotheses", context, limit=limit)

    async def plan_next_action(self, context: ReasoningContext) -> ToolPlan | None:
        return await self._attempt("plan_next_action", context)

    async def assess_evidence(
        self, context: ReasoningContext, *, tool_name: str, result: object
    ) -> list[EvidenceAssessment]:
        return await self._attempt(
            "assess_evidence", context, tool_name=tool_name, result=result
        )

    async def design_falsification(
        self, context: ReasoningContext, *, hypothesis: Hypothesis
    ) -> FalsificationProbe | None:
        return await self._attempt("design_falsification", context, hypothesis=hypothesis)

    async def narrate(self, context: ReasoningContext) -> Narrative:
        return await self._attempt("narrate", context)

    async def health_check(self) -> bool:
        for engine in self.engines:
            if await engine.health_check():
                return True
        return False
