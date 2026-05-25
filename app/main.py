"""
main.py
FastAPI application factory with lifespan-managed resource loading.

Startup order:
  1. Create DB tables (idempotent)
  2. Seed DB if empty
  3. Load Whisper model
  4. Load / build FAISS vector store
  5. Mount frontend static files
  6. Register API router
"""

import logging
import warnings
from contextlib import asynccontextmanager

# Suppress benign multiprocessing resource_tracker warnings on shutdown
warnings.filterwarnings("ignore", category=UserWarning, module="multiprocessing.resource_tracker")


from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.db.database import Base, engine
from app.services.audio_service import load_whisper_model
from app.tools.rag_tool import load_vector_store

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Runs on startup (before yield) and shutdown (after yield).
    Heavy models are loaded once here so they are reused across all requests.
    """
    logger.info("=== Voice Receptionist starting up ===")

    # 1. Create all DB tables
    Base.metadata.create_all(bind=engine)
    logger.info("Database tables created/verified.")

    # 2. Seed DB with sample data if empty
    from app.db.seed import seed_if_empty
    seed_if_empty()

    # 3. Load Whisper STT model (blocks startup briefly — intentional)
    load_whisper_model()

    # 4. Load / build FAISS index
    load_vector_store()

    logger.info("=== All resources loaded. Ready to serve. ===")
    yield

    logger.info("=== Voice Receptionist shutting down. ===")


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------

app = FastAPI(
    title="Voice AI Receptionist",
    description="HIPAA-conscious voice AI for hospital patient intake and FAQs.",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Tighten in production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# API routes
app.include_router(router)

# Explicit root routes so landing.html is the entry point
from fastapi import Response
from fastapi.staticfiles import StaticFiles as _StaticFiles
import os

@app.get("/")
async def root():
    with open(os.path.join("frontend", "landing.html"), "rb") as f:
        content = f.read()
    return Response(content=content, media_type="text/html")

@app.get("/app")
async def app_page():
    with open(os.path.join("frontend", "index.html"), "rb") as f:
        content = f.read()
    return Response(content=content, media_type="text/html")

# Serve all static assets (js, css, fonts, etc.) — mounted after explicit routes
app.mount("/", StaticFiles(directory="frontend"), name="frontend")
