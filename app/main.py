"""
main.py
FastAPI application factory with lifespan-managed resource loading.

Startup order:
  1. Validate production config
  2. Create DB tables (idempotent)
  3. LangGraph checkpointer
  4. Set up Redis LLM cache (best-effort)
"""

import logging
import warnings
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from langchain_community.cache import RedisCache
from langchain_core.globals import set_llm_cache
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from app.api.limiter import limiter
from app.api.owner_routes import google_router
from app.api.owner_routes import router as owner_router
from app.api.routes import router
from app.api.telegram_routes import router as telegram_router
from app.cache import get_redis_client
from app.config import _validate_for_production, get_allowed_origins, settings
from app.db.database import Base, engine
from app.graph.builder import setup_checkpointer, teardown_checkpointer
from app.logging_filters import install_pii_filter

# Suppress benign multiprocessing resource_tracker warnings on shutdown
warnings.filterwarnings("ignore", category=UserWarning, module="multiprocessing.resource_tracker")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
)
install_pii_filter()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Runs on startup (before yield) and shutdown (after yield).
    Heavy models are loaded once here so they are reused across all requests.
    """
    logger.info("=== Personal Assistant starting up (env=%s) ===", settings.env)

    # 0. Fail loud in production if required env is missing
    _validate_for_production()

    # 1. Schema: development convenience only. Production uses Alembic (alembic upgrade head).
    if settings.env.lower() != "production":
        Base.metadata.create_all(bind=engine)
        logger.info("Database tables created/verified (dev only).")

    # 2. LangGraph checkpointer — Postgres in prod, in-memory in dev.
    await setup_checkpointer()

    # 4. Redis LLM cache (best-effort, no-op if Redis is down).
    redis_client = get_redis_client()
    if redis_client is not None:
        try:
            set_llm_cache(RedisCache(redis_=redis_client))
            logger.info("Redis LLM cache configured.")
        except Exception as exc:
            logger.warning("Failed to configure LangChain Redis cache: %s", exc)

    logger.info("=== Ready to serve. ===")
    try:
        yield
    finally:
        logger.info("=== Personal Assistant shutting down. ===")
        await teardown_checkpointer()


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------

app = FastAPI(
    title="Personal Voice Assistant",
    description="Single-owner voice assistant that answers calls and manages the owner's calendar.",
    version="0.1.0",
    lifespan=lifespan,
)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)

# CORS — guard against the empty-string wildcard bypass.
allowed_origins = get_allowed_origins()
if not allowed_origins:
    if settings.env.lower() == "production":
        raise RuntimeError("FRONTEND_CORS_ORIGINS must be set in production.")
    # Dev fallback: localhost only. Never use "*" with allow_credentials=True.
    allowed_origins = ["http://localhost:3000"]
    logger.warning("FRONTEND_CORS_ORIGINS is empty; defaulting to %s for development.", allowed_origins)

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
    max_age=600,
)


# Body-size pre-check — reject oversized uploads before reading them.
@app.middleware("http")
async def cap_content_length(request: Request, call_next):
    if request.method == "POST" and request.url.path.startswith("/api/converse"):
        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > settings.max_audio_bytes:
            return JSONResponse(
                status_code=413,
                content={"detail": f"Payload exceeds {settings.max_audio_bytes // (1024 * 1024)} MB limit."},
            )
    return await call_next(request)


@app.get("/healthz")
async def healthz():
    """Liveness probe for container hosts."""
    return {"status": "ok"}


# API routes
app.include_router(router)
app.include_router(telegram_router)
app.include_router(owner_router)
app.include_router(google_router)
