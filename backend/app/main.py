import time
import uuid
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.observability import (
    set_request_id,
    init_observability,
    HTTP_REQUESTS,
    HTTP_LATENCY,
    update_model_status,
)
from app.database import engine, read_engine, admin_engine, Base
# Register SQLAlchemy models with Base metadata.
from app import models  # pylint: disable=unused-import
from app.database import AsyncSessionLocal
from app.routers import bank_catalogue, care_handoff, specialists, admin, auth, care, compliance, fraud, platform_admin, reports, escalations
from app.routers import knowledge, security_admin, uploads
from app.services.platform_bootstrap import ensure_bootstrap_platform_owner
from app.services.production_hardening import assert_production_hardening


def _production_warnings() -> None:
    import logging

    log = logging.getLogger("app.bootstrap")
    env = (settings.environment or "").strip().lower()
    if env != "production":
        return
    raw = __import__("os").environ.get("CORS_ALLOWED_ORIGINS", "").strip()
    if not raw or "YOUR_FRONTEND" in raw.upper():
        log.warning(
            "CORS_ALLOWED_ORIGINS is empty or still contains YOUR_FRONTEND — "
            "set it to your real frontend origin(s) before going live."
        )


def _build_cors_origins() -> list[str]:
    """
    CORS origin allowlist resolution order:
    1. CORS_ALLOWED_ORIGINS env var (comma-separated) — use this in production to lock down to real domains.
    2. Always include localhost origins for local dev/Docker — safe because the API requires
       X-API-Key authentication on every tenant endpoint regardless of origin.
    """
    import os
    _LOCALHOST_ORIGINS = [
        # 3100 is the admin console's dev port (see frontend/vite.config.js); 3000 stays for the
        # Docker image, which still serves there.
        "http://localhost:3100",
        "http://127.0.0.1:3100",
        "http://localhost:3000",
        "http://localhost:3001",
        "http://localhost:8080",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:3001",
        "http://127.0.0.1:8080",
    ]
    raw = os.environ.get("CORS_ALLOWED_ORIGINS", "").strip()
    if raw:
        explicit = [o.strip() for o in raw.split(",") if o.strip()]
        # Merge localhost origins so Docker dev still works alongside prod domains
        return list(dict.fromkeys(explicit + _LOCALHOST_ORIGINS))
    return _LOCALHOST_ORIGINS


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_observability(
        log_level=settings.log_level,
        sentry_dsn=settings.sentry_dsn,
        environment=settings.environment,
        app_version=settings.release_version,
    )
    assert_production_hardening(settings)
    _production_warnings()
    if "sqlite" in settings.database_url:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    async with AsyncSessionLocal() as session:
        await ensure_bootstrap_platform_owner(session)
        await session.commit()
    if settings.preload_fraud_models_on_startup:
        from app.services.fraud_engine import ensure_fraud_models_loaded
        status = ensure_fraud_models_loaded()
        update_model_status(status.get("mode") == "model")
    else:
        update_model_status(False)

    # Warm the care LLM so the first customer message doesn't pay the model-load and
    # Metal-shader-compile cost (tens of seconds). Local backend loads ~4.4GB, so this
    # is done once here rather than per request. Never fatal: a failure just means the
    # deterministic care engine serves until the model is available.
    if settings.care_llm_enabled:
        try:
            from app.services.care_llm_client import get_care_llm

            client = get_care_llm()
            if client is not None:
                client.warmup()
        except Exception as _care_exc:  # noqa: BLE001
            import logging
            logging.getLogger(__name__).warning("care LLM warmup skipped: %s", _care_exc)

    # The knowledge-base encoder is warmed here, synchronously, but only when it will be used.
    #
    # History matters for understanding why it is written this way. An earlier version loaded
    # it on a background *thread* at startup, to spare an admin the ~8s cold load on their
    # first policy upload. A daemon thread looked safe because it cannot delay startup — but
    # loading a torch model holds the GIL for long stretches while uvicorn runs the event loop
    # on the main thread, so fraud scoring stopped responding: 50ms requests timed out past 45
    # seconds. That warmup was removed, and the encoder went back to loading lazily.
    #
    # Lazy loading was fine while the encoder only served admin uploads. It is not fine now
    # that every care chat turn retrieves against the knowledge base: the ~8s landed on the
    # first customer to send a message after a restart, measured as 8.5s of an 8.9s turn.
    #
    # Warming synchronously here — not on a thread — avoids the original problem entirely,
    # because uvicorn is not serving requests yet, so there is no event loop to starve. It is
    # skipped when no tenant has any knowledge chunks, which is the common case and means a
    # deployment without a knowledge base pays nothing for this.
    #
    # It is nevertheless OFF by default. Loading a torch model next to a resident 4.4GB care
    # LLM was observed starving indefinitely on a memory-constrained host, so the port never
    # bound at all. Trading a slow first turn for a boot that may not complete is the wrong
    # way round; see preload_care_encoder_on_startup in config.py for when to enable it.
    if settings.preload_care_encoder_on_startup:
        try:
            from sqlalchemy import func, select as _select, text as sa_text

            from app.models import KnowledgeChunk

            async with AsyncSessionLocal() as session:
                # RLS forces a tenant context on knowledge_chunks; this is a cross-tenant
                # existence check at boot, so bypass explicitly rather than picking a tenant.
                await session.execute(sa_text("SELECT set_config('app.rls_bypass', 'on', true)"))
                has_chunks = bool(
                    (
                        await session.execute(
                            _select(func.count(KnowledgeChunk.id)).limit(1)  # pylint: disable=not-callable
                        )
                    ).scalar()
                )
            if has_chunks:
                from app.services.knowledge_search import get_embedder

                get_embedder()

            # The care router's stage-two index, warmed here for the same reason and under the
            # same flag. It shares this encoder (all-MiniLM-L6-v2), so once the model above is
            # resident the extra cost is embedding ~1,000 short intent phrases — under a
            # second, and it happens before uvicorn serves anything.
            #
            # Unlike the KB encoder this is warmed even with no knowledge chunks, because the
            # intent phrases always exist. If it is skipped or fails, routing stays purely
            # lexical: care_routing.semantic_candidate() checks index_ready() and declines
            # rather than loading anything on a request.
            from app.ml.intent_search import warm_index

            warm_index()
        except Exception as _kb_exc:  # noqa: BLE001 - warmup is an optimisation, never fatal
            import logging

            logging.getLogger(__name__).warning("care KB encoder warmup skipped: %s", _kb_exc)

    # ── Scheduler ─────────────────────────────────────────────────────────────
    # AsyncIOScheduler runs jobs on the *existing* uvicorn event loop.
    # Never use BackgroundScheduler + asyncio.run() — that creates a second loop
    # which breaks asyncpg connections and SQLAlchemy async sessions.
    scheduler = None
    if settings.run_scheduler_jobs:
        try:
            from apscheduler.schedulers.asyncio import AsyncIOScheduler
            from app.services.job_runs import run_tracked_job

            # ── job wrappers ───────────────────────────────────────────────────────
            # Each wrapper is a plain async function — APScheduler calls it directly
            # on the running event loop, no asyncio.run() needed.

            import asyncio as _asyncio

            async def _tracked(job_name: str, runner, is_async: bool = True):
                async def _body():
                    if is_async:
                        out = await runner()
                    else:
                        # Blocking sync work (e.g. ML training) — offload to thread pool
                        # so the event loop stays unblocked.
                        out = await _asyncio.get_event_loop().run_in_executor(None, runner)
                    return out if out is not None else {"ok": True}
                try:
                    await run_tracked_job(
                        job_name=job_name,
                        trigger_source="scheduler",
                        actor_id="scheduler",
                        runner=_body,
                    )
                except Exception as exc:
                    # Jobs must never crash the scheduler — log and move on.
                    from app.observability import get_logger as _lg
                    _lg(__name__).error("scheduled_job_error", job=job_name, error=str(exc))

            from app.tasks.care_train_scheduled import run_care_training
            from app.tasks.fraud_drift_monitor import run_fraud_drift_checks
            from app.tasks.fraud_train_scheduled import run_fraud_training
            from app.tasks.webhook_retry import run_webhook_retry
            from app.tasks.retention_purge import run_retention_purge
            from app.tasks.model_challenger_evaluator import run_challenger_evaluator
            from app.tasks.model_cutover_executor import run_model_cutover_executor
            from app.tasks.model_guardrails import run_model_guardrails
            from app.tasks.model_kpi_snapshots import run_model_kpi_snapshot
            from app.tasks.warehouse_isolation_verify import run_warehouse_isolation_verification
            from app.tasks.tenant_finetune_scout import run_tenant_finetune_scout
            from app.services.report_jobs import cleanup_old_report_artifacts

            scheduler = AsyncIOScheduler()

            async def _kpi_runner(): return await run_model_kpi_snapshot(30)
            async def _cleanup_runner(): return await cleanup_old_report_artifacts(settings.report_artifact_retention_days)

            # AsyncIOScheduler requires the job to be a coroutine function (async def), not a lambda.
            # We use functools.partial-style closures via default-arg capture to bind each job name+runner.
            import functools

            def _make_job(name, runner, is_async=True):
                async def _job():
                    await _tracked(name, runner, is_async=is_async)
                return _job

            # Build each tenant's graph snapshot ahead of traffic, so no customer request
            # ever pays for a graph build and every worker scores against the same graph.
            # Hourly rather than daily so a restart or a new tenant is picked up quickly;
            # the job no-ops when the snapshot for the date already exists.
            async def _graph_snapshot_runner():
                from app.ml.graph_features import refresh_graph_snapshots

                return await refresh_graph_snapshots()

            scheduler.add_job(_make_job("graph_snapshots", _graph_snapshot_runner), "interval", hours=1, id="graph_snapshots")

            # Online feature store. Scoring reads these profiles, so the cadence is a
            # correctness setting, not a housekeeping one: the tightest window any feature
            # uses is one hour, and a full rebuild takes ~2s across every tenant, so five
            # minutes keeps velocity features honest at negligible cost.
            async def _feature_profile_runner():
                from app.services.feature_store import refresh_all

                return await refresh_all()

            scheduler.add_job(_make_job("feature_profiles", _feature_profile_runner), "interval", minutes=5, id="feature_profiles")
            scheduler.add_job(_make_job("care_train", run_care_training, is_async=False), "interval", hours=6, id="care_train")
            # Trains a model per tenant (each on only its own transactions) and then refreshes
            # the shared fallback for tenants that do not yet have enough labelled data of
            # their own. Replaces the previous global-only retrain, which fitted one model
            # across every tenant's book at once.
            async def _fraud_retrain_runner():
                from app.tasks.train_tenant_fraud_models import retrain_all_fraud_models

                return await retrain_all_fraud_models()

            from app.tasks.promote_customer_authorised import run_promote_customer_authorised
            from app.services.crisis_controls import run_crisis_detector

            # Live attack detector: moves each bank between NORMAL / HEIGHTENED / LOCKDOWN from
            # the model's own scores. Every five minutes; levels only move on readings that
            # persist across consecutive runs, so the cadence is also the debounce.
            scheduler.add_job(_make_job("crisis_detector", run_crisis_detector), "interval", minutes=5, id="crisis_detector")

            scheduler.add_job(_make_job("promote_customer_authorised", run_promote_customer_authorised), "interval", hours=24, id="promote_customer_authorised")
            scheduler.add_job(_make_job("fraud_train", _fraud_retrain_runner), "interval", hours=24, id="fraud_train")
            scheduler.add_job(_make_job("fraud_drift_monitor", run_fraud_drift_checks), "interval", minutes=30, id="fraud_drift_monitor")
            scheduler.add_job(_make_job("model_guardrails", run_model_guardrails), "interval", minutes=30, id="model_guardrails")
            scheduler.add_job(_make_job("challenger_evaluator", run_challenger_evaluator), "interval", minutes=30, id="challenger_evaluator")
            scheduler.add_job(_make_job("model_kpi_snapshots", _kpi_runner), "interval", hours=6, id="model_kpi_snapshots")
            scheduler.add_job(_make_job("model_cutover_executor", run_model_cutover_executor), "interval", minutes=30, id="model_cutover_executor")
            scheduler.add_job(_make_job("warehouse_isolation_verification", run_warehouse_isolation_verification), "interval", hours=6, id="warehouse_isolation_verification")
            scheduler.add_job(_make_job("tenant_finetune_scout", run_tenant_finetune_scout), "interval", hours=24, id="tenant_finetune_scout")
            scheduler.add_job(_make_job("report_artifact_cleanup", _cleanup_runner), "interval", hours=24, id="report_artifact_cleanup")
            scheduler.add_job(_make_job("webhook_retry", run_webhook_retry), "interval", seconds=60, id="webhook_retry")
            scheduler.add_job(_make_job("retention_purge", run_retention_purge), "interval", hours=24, id="retention_purge")

            scheduler.start()
        except ImportError:
            scheduler = None

    try:
        yield
    finally:
        # Ctrl+C cancels the lifespan task, which raises CancelledError out of the yield
        # above. Without the finally, everything below was simply skipped: the scheduler kept
        # its threads and its database sessions, the connection pools were never returned, and
        # the CancelledError escaped the generator — which is the traceback uvicorn printed on
        # every shutdown. Cleanup belongs in a finally precisely because the common way to
        # stop a server is to interrupt it.
        if scheduler is not None:
            try:
                scheduler.shutdown(wait=False)
            except Exception:  # noqa: BLE001 - a failed shutdown must not mask the exit
                pass
        # Return pooled connections rather than leaving the server to drop them. Matters most
        # on a reload loop, where each restart would otherwise strand another set.
        for _eng in {engine, read_engine, admin_engine}:
            try:
                await _eng.dispose()
            except Exception:  # noqa: BLE001
                pass


_app_docs = "/docs" if settings.expose_openapi else None
_app_redoc = "/redoc" if settings.expose_openapi else None

app = FastAPI(
    title=settings.app_name,
    description="White-label Fraud Detection + Customer Care API",
    version=settings.release_version,
    lifespan=lifespan,
    docs_url=_app_docs,
    redoc_url=_app_redoc,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_build_cors_origins(),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-API-Key", "X-Tenant-ID", "X-Request-ID"],
)


@app.middleware("http")
async def production_security_headers(request: Request, call_next):
    response = await call_next(request)
    if (settings.environment or "").strip().lower() == "production":
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        response.headers.setdefault("Strict-Transport-Security", "max-age=63072000; includeSubDomains")
    return response


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    request.state.request_id = request_id
    set_request_id(request_id)
    start = time.perf_counter()
    try:
        response = await call_next(request)
        elapsed = time.perf_counter() - start
        path = request.url.path
        HTTP_REQUESTS.labels(
            method=request.method, path=path, status_code=str(response.status_code)
        ).inc()
        HTTP_LATENCY.labels(method=request.method, path=path).observe(elapsed)
        response.headers["X-Request-ID"] = request_id
        return response
    finally:
        set_request_id(None)


if settings.prometheus_metrics_enabled:
    try:
        from prometheus_fastapi_instrumentator import Instrumentator

        Instrumentator(
            should_group_status_codes=True,
            should_ignore_untemplated=True,
            should_respect_env_var=False,
            excluded_handlers=["/api/v1/health", "/metrics"],
        ).instrument(app).expose(app, endpoint="/metrics")
    except ImportError:
        pass


@app.get("/api/v1/metrics/prometheus", include_in_schema=False)
async def prometheus_raw():
    """Raw Prometheus text exposition (fallback if /metrics not mounted)."""
    try:
        from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)
    except ImportError:
        return {"error": "prometheus_client not installed"}


app.include_router(fraud.router, prefix="/api/v1/fraud", tags=["fraud"])
app.include_router(care.router, prefix="/api/v1/care", tags=["care"])
app.include_router(
    care_handoff.router,
    prefix="/api/v1/care",
    tags=["care-handoff"],
)
app.include_router(auth.router, prefix="/api/v1/auth", tags=["auth"])
app.include_router(platform_admin.router, prefix="/api/v1/platform", tags=["platform"])
app.include_router(admin.router, prefix="/api/v1/admin", tags=["admin"])
app.include_router(security_admin.router, prefix="/api/v1/admin/security", tags=["admin-security"])
app.include_router(reports.router, prefix="/api/v1/admin/reports", tags=["admin-reports"])
app.include_router(uploads.router, prefix="/api/v1/admin", tags=["admin-uploads"])
app.include_router(compliance.router, prefix="/api/v1/admin", tags=["compliance"])
app.include_router(knowledge.router, prefix="/api/v1/admin", tags=["admin-knowledge"])
app.include_router(escalations.router, prefix="/api/v1/admin", tags=["admin-escalations"])
app.include_router(
    specialists.router,
    prefix="/api/v1/admin",
    tags=["product-specialists"],
)
app.include_router(
    bank_catalogue.router,
    prefix="/api/v1/admin",
    tags=["bank-catalogue"],
)


# ── The published API ─────────────────────────────────────────────────────────
#
# Everything below the API is real and supported; not all of it is *promised*. These are the
# routes a customer's engineers integrate against, and the only ones that appear in /docs and
# the OpenAPI document. The distinction is a commitment, not a filter: a published route's
# request and response shape cannot change without a version and a migration window, because
# a payment switch somewhere is parsing it. Everything else — the ~130 console, platform and
# admin routes — backs our own dashboard and stays free to change.
#
# The integration is two calls: score a payment, report what it turned out to be. The rest
# are there for the moments that are not a payment (a login, an analyst investigating an
# alert, a customer asking a question). Listing 149 endpoints made a two-call product look
# like a migration project.
#
# Adding a route here is a support obligation for as long as the contract lives. Take it
# seriously; prefer a query parameter on an existing route over a new one.
PUBLISHED_ROUTES: set[tuple[str, str]] = {
    # Fraud — the authorisation path
    ("POST", "/api/v1/fraud/score"),          # score a payment, act on `decision`
    ("POST", "/api/v1/fraud/outcome"),        # tell us what it turned out to be
    # Fraud — moments that are not a payment
    ("POST", "/api/v1/fraud/device-check"),   # login / enrolment / add-payee
    ("POST", "/api/v1/fraud/score/detail"),   # analyst tool; carries cross-customer evidence
    # Fraud — kept visible *because* it is deprecated: existing integrators need to find the
    # notice telling them to move to /fraud/score.
    ("POST", "/api/v1/fraud/predict"),
    # Care — the end-user app
    ("POST", "/api/v1/care/chat"),
    # Same answer as /care/chat, streamed as it is written (Server-Sent Events). Published
    # because it is the endpoint a chat UI should actually use: /care/chat returns nothing
    # until the whole reply exists, which on a conversational turn is several seconds of blank
    # screen. An integrator who cannot discover this one will build against the wrong endpoint.
    ("POST", "/api/v1/care/chat/stream"),
    ("GET", "/api/v1/care/my-transactions"),
    ("POST", "/api/v1/care/uploads"),
    # Ops
    ("GET", "/api/v1/health"),
}


def _restrict_public_schema() -> None:
    """Hide everything that is not a published route from the OpenAPI document.

    Applied once at import, after every router is registered, so a new console endpoint is
    private by default and becomes public only by being named above — the safe direction for
    a mistake to fall in. Hidden routes remain fully callable; this changes documentation,
    not authorisation, and is no substitute for the auth dependencies on each route.
    """
    for route in app.routes:
        path = getattr(route, "path", None)
        methods = getattr(route, "methods", None)
        if not path or not methods:
            continue
        # FastAPI's own /docs, /redoc and /openapi.json are not part of the contract and are
        # left alone; everything else is public only by being named above. /metrics is an
        # internal Prometheus scrape target, so it is hidden too — a customer's integration
        # guide should not imply it is theirs to call.
        if path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
            continue
        if not any((m, path) in PUBLISHED_ROUTES for m in methods):
            route.include_in_schema = False


@app.get("/api/v1/health")
async def health():
    from app.services.fraud_engine import get_fraud_model_status

    fraud_models = get_fraud_model_status()
    return {"status": "ok", "service": settings.app_name, "fraud_models": fraud_models}


# Last statement in the module on purpose: it has to see every route, including the ones
# declared directly on `app` above rather than through a router.
_restrict_public_schema()
