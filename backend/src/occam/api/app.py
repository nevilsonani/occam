"""The ASGI application.

Composition root: this is the only place that knows which concrete
implementations back the ports, which is what keeps the dependency rule
(api -> application -> domain) true everywhere else.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ..core.config import Settings, get_settings
from ..core.logging import configure_logging, get_logger
from ..infrastructure.db.engine import dispose_engine
from . import middleware, routes

logger = get_logger(__name__)

DESCRIPTION = """
Evidence-grounded incident root-cause analysis.

Ingest telemetry, open an incident, and the investigation loop hypothesises,
gathers evidence, and tries to falsify its own leading theory before concluding.
Every claim in a report carries a re-executable query -- `POST
/api/v1/investigations/{id}/verify` re-runs them all and reports whether they
still hold.

Runs with no API key: the default reasoning engine is deterministic and is also
the baseline the evaluation harness measures every other engine against.
"""


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings: Settings = app.state.settings

    problems = settings.production_problems() if settings.is_production else []
    if problems:
        # Logged loudly but not fatal here: `occam check-config` exits non-zero
        # in the deploy pipeline, which is where this should stop a release.
        # Refusing to boot at this point would take a running service down on a
        # config change that a rollback could have fixed.
        logger.error(
            "production configuration problems detected", extra={"problems": problems}
        )

    logger.info(
        "occam starting",
        extra={
            "environment": settings.environment.value,
            "database": settings.redacted_database_url(),
            "reasoning_provider": settings.reasoning_provider.value,
            "reasoning_chain": settings.reasoning_chain(),
        },
    )
    yield
    await dispose_engine()
    logger.info("occam stopped")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings)

    app = FastAPI(
        title="Occam",
        description=DESCRIPTION,
        version=settings.version,
        lifespan=lifespan,
        root_path=settings.root_path,
        # Interactive docs are useful everywhere; the API is credential-gated,
        # so exposing the schema reveals nothing a client could not already see.
        docs_url="/docs",
        redoc_url=None,
        openapi_url="/openapi.json",
    )
    app.state.settings = settings

    if settings.trusted_hosts and "*" not in settings.trusted_hosts:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.trusted_hosts)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        # Credentials travel as headers, so the browser never attaches them
        # automatically. That removes CSRF as a category rather than mitigating
        # it, which is why this is off rather than configurable.
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-API-Key", "X-Correlation-ID"],
        expose_headers=["X-Correlation-ID", "Retry-After"],
        max_age=600,
    )

    middleware.install(app, settings)
    middleware.register_exception_handlers(app)

    app.include_router(routes.system_router)
    app.include_router(routes.auth_router)
    app.include_router(routes.telemetry_router)
    app.include_router(routes.incident_router)
    app.include_router(routes.investigation_router)
    app.include_router(routes.eval_router)

    return app
