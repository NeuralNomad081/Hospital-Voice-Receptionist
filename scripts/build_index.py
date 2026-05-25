"""
scripts/build_index.py
One-shot script to embed policy documents and upload them to Supabase pgvector.
Run this whenever policy documents change.

Usage:
    python -m scripts.build_index
"""

import logging
import os
import sys
import warnings

# Suppress benign multiprocessing resource_tracker warnings on shutdown
warnings.filterwarnings("ignore", category=UserWarning, module="multiprocessing.resource_tracker")


# Add project root to path so app.* imports work
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.basicConfig(level=logging.INFO, format="%(levelname)s — %(message)s")

from app.config import settings
from app.tools.rag_tool import GeminiEmbedding2, _build_index, _ensure_pgvector_extension

if not settings.google_api_key:
    print("ERROR: GOOGLE_API_KEY not set in .env")
    sys.exit(1)

if not settings.db_url or settings.db_url.startswith("sqlite"):
    print("ERROR: DB_URL must be a PostgreSQL connection string for pgvector.")
    sys.exit(1)

_ensure_pgvector_extension()

embeddings = GeminiEmbedding2(api_key=settings.google_api_key)

store = _build_index(embeddings)
print(f"\n✅ Policy documents embedded and uploaded to Supabase pgvector (collection: hospital_policies)")
