"""The command line.

`occam demo` is the one that matters for a first encounter: it creates a
workspace, generates a realistic incident with a known cause, loads it into the
database, investigates it, and prints the report next to the answer. No API
key, no external service, about ten seconds.

Global options come from a parent parser inherited by every subcommand, so
`occam --database-url ... demo` and `occam demo --database-url ...` both work.
Argparse places options on the parser that declared them, and a global that
only works before the subcommand is a reliable source of confusion.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

from .core.config import Settings, get_settings, reset_settings_cache
from .core.ids import IdPrefix, new_id
from .core.logging import configure_logging

EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_FAILED = 1


def _global_options() -> argparse.ArgumentParser:
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument("--database-url", help="Override OCCAM_DATABASE_URL.")
    parent.add_argument("--log-level", help="Override OCCAM_LOG_LEVEL.")
    parent.add_argument(
        "--log-format", choices=["json", "console"], help="Override OCCAM_LOG_FORMAT."
    )
    return parent


def _apply_overrides(args: argparse.Namespace) -> Settings:
    if getattr(args, "database_url", None):
        os.environ["OCCAM_DATABASE_URL"] = args.database_url
    if getattr(args, "log_level", None):
        os.environ["OCCAM_LOG_LEVEL"] = args.log_level
    if getattr(args, "log_format", None):
        os.environ["OCCAM_LOG_FORMAT"] = args.log_format
    reset_settings_cache()
    settings = get_settings()
    configure_logging(settings)
    return settings


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------


def cmd_check_config(args: argparse.Namespace) -> int:
    """Report the effective configuration and exit non-zero if it is unsafe.

    Run this in a deploy pipeline. A warning in a log nobody reads is not a
    control; a non-zero exit stops the release.
    """
    settings = _apply_overrides(args)
    problems = settings.production_problems()

    print(f"occam {settings.version}")
    print(f"  environment      : {settings.environment.value}")
    print(f"  database         : {settings.redacted_database_url()}")
    print(f"  reasoning        : {settings.reasoning_provider.value}")
    print(f"  fallback chain   : {' -> '.join(settings.reasoning_chain())}")
    print(f"  embeddings       : {settings.embedding_provider.value}")
    print(f"  step budget      : {settings.max_investigation_steps}")
    print(f"  token budget     : {settings.max_investigation_tokens:,}")
    print(f"  wall-clock budget: {settings.max_investigation_seconds}s")
    print(f"  redis            : {settings.redis_url or 'not configured (in-process limits)'}")

    if settings.reasoning_provider.value == "deterministic":
        print("\n  Running the deterministic engine: no API key needed. It is also")
        print("  the baseline the evaluation harness measures other engines against.")

    if problems:
        print(f"\n  {len(problems)} problem(s) for production use:")
        for problem in problems:
            print(f"    - {problem}")
        if settings.is_production:
            return EXIT_CONFIG
        print("\n  (not fatal: OCCAM_ENVIRONMENT is not 'production')")
        return EXIT_OK

    print("\nconfiguration OK")
    return EXIT_OK


def cmd_init_db(args: argparse.Namespace) -> int:
    settings = _apply_overrides(args)

    async def run() -> None:
        from .infrastructure.db.engine import create_all, dispose_engine

        await create_all(settings)
        await dispose_engine()

    asyncio.run(run())
    print(f"schema created in {settings.redacted_database_url()}")
    return EXIT_OK


def cmd_serve(args: argparse.Namespace) -> int:
    settings = _apply_overrides(args)
    import uvicorn

    from .api.app import create_app

    host = args.host or os.environ.get("OCCAM_HOST") or settings.host
    port = args.port or settings.port

    # `log_config=None` leaves our handler in place. Passing a path here --
    # especially /dev/null -- makes uvicorn refuse to start on an empty file,
    # which is an excellent way to build an image that crash-loops.
    uvicorn.run(create_app(settings), host=host, port=port, log_config=None)
    return EXIT_OK


def cmd_evaluate(args: argparse.Namespace) -> int:
    """Run the synthetic suite and report measured quality."""
    settings = _apply_overrides(args)

    async def run() -> int:
        from .eval.runner import EvaluationRunner, format_report
        from .infrastructure.reasoning.registry import build_engine

        engine = await build_engine(settings)
        runner = EvaluationRunner(engine=engine, max_steps=settings.max_investigation_steps)
        suite = await runner.run_suite(
            seeds=tuple(args.seeds), include_quiet=not args.skip_quiet
        )

        baseline = None
        if args.against_baseline and engine.name != "deterministic":
            from .infrastructure.reasoning.deterministic import DeterministicEngine

            baseline_runner = EvaluationRunner(engine=DeterministicEngine())
            baseline = await baseline_runner.run_suite(
                seeds=tuple(args.seeds), include_quiet=not args.skip_quiet
            )

        if args.json:
            print(json.dumps(suite.as_dict(), indent=2))
        else:
            print(format_report(suite, baseline=baseline))

        if args.out:
            with open(args.out, "w", encoding="utf-8") as handle:
                json.dump(suite.as_dict(), handle, indent=2)
            print(f"\nmetrics written to {args.out}")

        # A gate for CI. Below the floor, the build fails -- which is the
        # point of measuring quality rather than describing it.
        if args.min_accuracy and suite.top1_accuracy < args.min_accuracy:
            print(
                f"\nFAIL: exact accuracy {suite.top1_accuracy:.1%} is below the "
                f"required {args.min_accuracy:.1%}"
            )
            return EXIT_FAILED
        if suite.hallucination_rate > 0:
            print(f"\nFAIL: hallucination rate is {suite.hallucination_rate:.1%}, not zero")
            return EXIT_FAILED
        return EXIT_OK

    return asyncio.run(run())


def cmd_demo(args: argparse.Namespace) -> int:
    """Seed a workspace with a real incident and investigate it end to end."""
    settings = _apply_overrides(args)

    async def run() -> int:
        from .application.agent.orchestrator import (
            InvestigationOrchestrator,
            InvestigationRequest,
        )
        from .application.ports.repositories import IncidentRecord
        from .application.tools.telemetry_tools import build_registry
        from .core.clock import system_clock
        from .domain.identity.models import Role
        from .domain.investigation.models import CauseClass
        from .eval.generators.incidents import IncidentGenerator
        from .infrastructure.db import models as db
        from .infrastructure.db.engine import create_all, dispose_engine, session_scope
        from .infrastructure.reasoning.registry import build_engine
        from .infrastructure.repositories.incidents import (
            SqlIncidentRepository,
            SqlInvestigationRepository,
        )
        from .infrastructure.security.credentials import hash_password
        from .infrastructure.telemetry.ingest import IngestService, LogLine
        from .infrastructure.telemetry.sql_store import SqlTelemetryStore

        clock = system_clock()
        await create_all(settings)

        try:
            cause = CauseClass(args.cause)
        except ValueError:
            print(f"unknown cause class {args.cause!r}", file=sys.stderr)
            return EXIT_FAILED

        case = IncidentGenerator(seed=args.seed).generate(cause)
        truth = case.ground_truth

        async with session_scope(settings) as session:
            now = clock.now()
            tenant = db.Tenant(
                id=new_id(IdPrefix.TENANT),
                name="Demo Workspace",
                slug=f"demo-{new_id(IdPrefix.TENANT)[-6:].lower()}",
                created_at=now,
            )
            user = db.User(
                id=new_id(IdPrefix.USER),
                tenant_id=tenant.id,
                email="sre@demo.example",
                name="Demo SRE",
                password_hash=hash_password(args.password, rounds=settings.bcrypt_rounds),
                role=Role.ADMIN.value,
                created_at=now,
            )
            session.add_all([tenant, user])
            await session.flush()

            # Topology first, so ingest-time service discovery does not race
            # with the explicit graph.
            for caller, callees in case.store.export_dependencies(case.tenant_id).items():
                for callee in callees:
                    session.add(
                        db.ServiceDependency(
                            id=new_id(IdPrefix.SERVICE),
                            tenant_id=tenant.id,
                            caller=caller,
                            callee=callee,
                        )
                    )

            print(f"seeding {case.log_line_count:,} log lines ...")
            ingest = IngestService(session, clock)
            for service in await case.store.services(case.tenant_id):
                events = case.store.export_logs(case.tenant_id, service)
                for start in range(0, len(events), 2000):
                    await ingest.ingest_logs(
                        tenant.id,
                        [
                            LogLine(
                                service=event.service,
                                timestamp=event.timestamp,
                                severity=event.severity.label,
                                message=event.message,
                            )
                            for event in events[start : start + 2000]
                        ],
                        similarity=settings.log_template_similarity,
                    )

                for metric in await case.store.metric_names(case.tenant_id, service):
                    points = case.store.export_metrics(case.tenant_id, service, metric)
                    for point in points:
                        session.add(
                            db.MetricSample(
                                id=new_id(IdPrefix.METRIC),
                                tenant_id=tenant.id,
                                service=service,
                                metric=metric,
                                timestamp=point.timestamp,
                                value=point.value,
                            )
                        )

            for deploy in case.store.export_deploys(case.tenant_id):
                session.add(
                    db.Deploy(
                        id=deploy.deploy_id,
                        tenant_id=tenant.id,
                        service=deploy.service,
                        version=deploy.version,
                        deployed_at=deploy.deployed_at,
                        status=deploy.status.value,
                        author=deploy.author,
                        change_summary=deploy.change_summary,
                    )
                )
            await session.flush()

            incidents = SqlIncidentRepository(session, clock)
            record = await incidents.create(
                IncidentRecord(
                    incident_id=new_id(IdPrefix.INCIDENT),
                    tenant_id=tenant.id,
                    title=truth.title,
                    symptom=truth.symptom,
                    status="open",
                    severity="major",
                    window=truth.incident_window,
                    affected_services=truth.affected_services,
                    opened_by=user.id,
                    opened_at=clock.now(),
                )
            )

            print("investigating ...")
            engine = await build_engine(settings)
            store = SqlTelemetryStore(session)
            orchestrator = InvestigationOrchestrator(
                engine=engine,
                tools=build_registry(store),
                store=store,
                clock=clock,
                max_steps=settings.max_investigation_steps,
                max_seconds=settings.max_investigation_seconds,
            )
            investigation = await orchestrator.run(
                InvestigationRequest(
                    tenant_id=tenant.id,
                    incident_id=record.incident_id,
                    title=record.title,
                    symptom=record.symptom,
                    window=record.window,
                    affected_services=record.affected_services,
                )
            )
            await SqlInvestigationRepository(session, clock).save(investigation)

        await dispose_engine()
        _print_demo_report(case, investigation, user.email, args.password)
        return EXIT_OK

    return asyncio.run(run())


def _print_demo_report(case, investigation, email: str, password: str) -> None:
    truth = case.ground_truth
    leader = investigation.leading_hypothesis()

    print("\n" + "=" * 74)
    print(f"INCIDENT  {truth.title}")
    print(f"Symptom   {truth.symptom}")
    print(f"Window    {truth.incident_window}")
    print("-" * 74)
    print(f"Verdict   {investigation.verdict.value if investigation.verdict else 'none'}")
    print(f"Engine    {investigation.engine_used}")
    print(
        f"Budget    {investigation.budget.steps_used}/{investigation.budget.max_steps} steps, "
        f"{investigation.budget.seconds_used:.2f}s"
    )
    print(f"Stopped   {investigation.stopped_because or 'converged'}")

    print("\nTOOL TRAJECTORY")
    for index, record in enumerate(investigation.tool_calls, 1):
        flag = " (repeat)" if record.repeat else ""
        error = f" ERROR: {record.error}" if record.error else ""
        print(f"  {index:>2}. [{record.phase.value:<11}] {record.tool_name}{flag}{error}")

    print("\nRANKED CAUSES")
    for hypothesis in investigation.ranked_hypotheses()[:4]:
        print(
            f"  {hypothesis.confidence:>5.0%}  {hypothesis.cause_class.value:<20} "
            f"@ {hypothesis.service}"
        )
        for evidence in hypothesis.evidence[:3]:
            mark = {"supports": "+", "refutes": "-", "neutral": "."}[evidence.polarity.value]
            print(f"          {mark} {evidence.summary[:84]}")

    print("\nNARRATIVE")
    for line in _wrap(investigation.narrative, 72):
        print(f"  {line}")

    print("\n" + "-" * 74)
    # Printed last and plainly, because this is the number that says whether
    # any of the above is worth anything.
    if leader is not None:
        correct_cause = leader.cause_class is truth.cause_class
        correct_service = leader.service in truth.causal_services
        verdict = "CORRECT" if correct_cause and correct_service else "INCORRECT"
        print(f"GROUND TRUTH (known by construction): {truth.cause_class.value} @ "
              f"{truth.root_service}")
        print(f"SYSTEM SAID: {leader.cause_class.value} @ {leader.service}  -> {verdict}")
    print(f"UNCITED CLAIMS: {len(investigation.uncited_findings())} (must be 0)")
    print("=" * 74)
    print(f"\nSign in at /docs with {email} / {password}")
    print("Run `occam serve` to explore the API.")


def _wrap(text: str, width: int) -> list[str]:
    import textwrap

    return textwrap.wrap(text, width=width) or ["(none)"]


def cmd_openapi(args: argparse.Namespace) -> int:
    settings = _apply_overrides(args)
    from .api.app import create_app

    spec = create_app(settings).openapi()
    rendered = json.dumps(spec, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(rendered)
        print(f"{len(spec['paths'])} paths written to {args.out}")
    else:
        print(rendered)
    return EXIT_OK


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parent = _global_options()
    parser = argparse.ArgumentParser(
        prog="occam",
        description="Evidence-grounded incident root-cause analysis.",
        parents=[parent],
    )
    parser.add_argument("--version", action="store_true", help="Print the version and exit.")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("check-config", parents=[parent], help="Validate the configuration.")
    sub.add_parser("init-db", parents=[parent], help="Create the schema.")

    serve = sub.add_parser("serve", parents=[parent], help="Run the API server.")
    serve.add_argument("--host")
    serve.add_argument("--port", type=int)

    evaluate = sub.add_parser(
        "evaluate", parents=[parent], help="Measure quality against known incidents."
    )
    evaluate.add_argument("--seeds", type=int, nargs="+", default=[11, 23, 37])
    evaluate.add_argument("--skip-quiet", action="store_true", help="Omit abstention cases.")
    evaluate.add_argument("--json", action="store_true")
    evaluate.add_argument("--out", help="Write metrics JSON to this path.")
    evaluate.add_argument(
        "--against-baseline",
        action="store_true",
        help="Also run the deterministic engine and show the difference.",
    )
    evaluate.add_argument(
        "--min-accuracy",
        type=float,
        help="Exit non-zero if exact accuracy falls below this (CI gate).",
    )

    demo = sub.add_parser(
        "demo", parents=[parent], help="Seed a real incident and investigate it."
    )
    demo.add_argument("--cause", default="bad_deploy")
    demo.add_argument("--seed", type=int, default=11)
    demo.add_argument("--password", default="Occam-Demo-Passphrase-2026")

    openapi = sub.add_parser("openapi", parents=[parent], help="Dump the OpenAPI document.")
    openapi.add_argument("--out")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if getattr(args, "version", False):
        print(get_settings().version)
        return EXIT_OK

    handlers = {
        "check-config": cmd_check_config,
        "init-db": cmd_init_db,
        "serve": cmd_serve,
        "evaluate": cmd_evaluate,
        "demo": cmd_demo,
        "openapi": cmd_openapi,
    }
    handler = handlers.get(args.command)
    if handler is None:
        parser.print_help()
        return EXIT_OK
    return handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
