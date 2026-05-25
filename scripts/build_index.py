"""
scripts/build_index.py
One-shot script to embed policy documents and persist the FAISS index to disk.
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
from app.tools.rag_tool import GeminiEmbedding2, _build_index

if not settings.google_api_key:
    print("ERROR: GOOGLE_API_KEY not set in .env")
    sys.exit(1)

embeddings = GeminiEmbedding2(api_key=settings.google_api_key)

store = _build_index(embeddings)
print(f"\n✅ FAISS index built and saved to: {settings.faiss_index_path}")
