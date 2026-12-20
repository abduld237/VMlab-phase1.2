"""VMlab API entrypoint."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from vmlab.api.routes import analyses
from vmlab.config import get_settings
from vmlab.observability import configure_tracing
from vmlab.retrieval.multimodal import finder_notes_loaded, knowledge_loaded, shared_knowledge
from vmlab.tenancy.session import close_pool, open_pool, service_session

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)-8s %(name)s %(message)s"
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Before anything runs a graph: the tracer reads os.environ, and our
    # configuration lives in a Settings object that never touches it.
    configure_tracing()
    await open_pool()
    await assert_rls_enabled()
    if settings.knowledge_mode == "multimodal":
        # In the background: the service is up at once, and the first review finds the
        # index loaded instead of waiting for it. A failure is logged here and tried
        # again by the next review, which runs on today's search if it fails there too.
        loading = asyncio.create_task(warm_knowledge())
        yield
        loading.cancel()
    else:
        yield
    await close_pool()


async def warm_knowledge() -> None:
    try:
        await shared_knowledge()
    except Exception:  # noqa: BLE001 - never a reason not to start
        logger.warning("the knowledge index did not load at start-up", exc_info=True)


async def assert_rls_enabled() -> None:
    """Refuse to start if any tenant-owned table is missing forced RLS.

    A migration that creates a table and forgets its policies is silent: the
    application keeps working, and every tenant can read every row. Checking at
    boot turns that into a failed deploy instead of a data leak nobody notices.
    """
    expected = {
        "tenants", "profiles", "brand_identity", "uploads", "analyses",
        "analysis_sections", "analysis_actions", "feedback", "audit_log",
        "kb_documents", "kb_chunks", "kb_cards",
    }
    # The search works without it, so it may be absent, but never unprotected.
    optional = {"kb_card_vectors"}

    async with service_session() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                """
                select relname, relrowsecurity, relforcerowsecurity
                from pg_class
                where relnamespace = 'public'::regnamespace
                  and relkind = 'r'
                  and relname = any(%s)
                """,
                (list(expected | optional),),
            )
            rows = await cursor.fetchall()

    seen = {name for name, _, _ in rows}
    missing = expected - seen
    unprotected = [
        name for name, enabled, forced in rows if not (enabled and forced)
    ]

    if missing:
        raise RuntimeError(f"tables absent -- run migrations: {sorted(missing)}")
    if unprotected:
        raise RuntimeError(
            f"row level security is not enabled and forced on: {sorted(unprotected)}"
        )
    logger.info("row level security verified on %d tables", len(seen))


settings = get_settings()

app = FastAPI(
    title="VMlab API",
    version="0.1.0",
    description="Retail display analysis — Phase 1 prototype",
    lifespan=lifespan,
)

# Development accepts any origin so a colleague on another host can point a
# local frontend at a shared API. Production accepts exactly what
# CORS_ALLOWED_ORIGINS names -- and if that is empty, nothing, which is a
# deployment that fails visibly on the first request rather than one that
# quietly trusts the internet.
if settings.is_production and not settings.cors_origins:
    logger.warning(
        "ENVIRONMENT=production with no CORS_ALLOWED_ORIGINS -- browser "
        "requests from the deployed frontend will be refused. Set it to the "
        "web service's public URL."
    )

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins if settings.is_production else ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


app.include_router(analyses.router)


@app.get("/health", tags=["ops"])
async def health() -> dict[str, str]:
    return {"status": "ok", "environment": settings.environment}


@app.get("/health/db", tags=["ops"])
async def health_db() -> dict[str, object]:
    async with service_session() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "select (select count(*) from public.kb_chunks), (select count(*) from public.kb_cards),"
                " (select count(*) from public.tenants)"
            )
            chunks, cards, tenants = await cursor.fetchone()
    return {
        "status": "ok", "tenants": tenants, "kb_chunks": chunks, "kb_cards": cards,
        "knowledge_mode": settings.knowledge_mode, "index_loaded": knowledge_loaded(),
        "finder_notes": finder_notes_loaded(),
    }
