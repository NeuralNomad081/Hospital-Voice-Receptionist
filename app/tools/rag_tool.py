"""
rag_tool.py
LangChain @tool: search_hospital_policy
Uses FAISS + Google gemini-embedding-2 (via google-genai SDK) to retrieve relevant policy chunks.

Uses a custom GeminiEmbedding2 class that calls the google-genai SDK directly,
because langchain-google-genai's GoogleGenerativeAIEmbeddings does not correctly
handle gemini-embedding-2's batch response format.
"""

import logging
import os
from typing import List

from google import genai
from langchain_community.vectorstores import FAISS
from langchain_core.embeddings import Embeddings
from langchain_core.tools import tool
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.config import settings

logger = logging.getLogger(__name__)

_vector_store: FAISS | None = None


# ---------------------------------------------------------------------------
# Custom Embeddings class using google-genai SDK directly
# ---------------------------------------------------------------------------

class GeminiEmbedding2(Embeddings):
    """
    LangChain Embeddings implementation backed by the google-genai SDK.
    Uses gemini-embedding-2 via client.models.embed_content() per the official docs:
    https://ai.google.dev/gemini-api/docs/embeddings#python_9
    """

    def __init__(self, api_key: str, model: str = "gemini-embedding-2"):
        self._client = genai.Client(api_key=api_key)
        self._model = model

    def _embed(self, text: str) -> List[float]:
        """Embed a single string."""
        result = self._client.models.embed_content(
            model=self._model,
            contents=text,
        )
        return result.embeddings[0].values

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        """Embed a list of documents — one embedding per text."""
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> List[float]:
        """Embed a search query."""
        return self._embed(text)


# ---------------------------------------------------------------------------
# Vector store lifecycle
# ---------------------------------------------------------------------------

def load_vector_store() -> FAISS:
    """
    Called once at app startup.
    Tries to load a pre-built FAISS index from disk; falls back to building from raw docs.
    """
    global _vector_store

    embeddings = GeminiEmbedding2(api_key=settings.google_api_key)

    index_path = settings.faiss_index_path

    if os.path.exists(os.path.join(index_path, "index.faiss")):
        logger.info("Loading existing FAISS index from %s", index_path)
        _vector_store = FAISS.load_local(
            index_path,
            embeddings,
            allow_dangerous_deserialization=True,
        )
    else:
        logger.info("No FAISS index found. Building from policy documents in %s", settings.policies_dir)
        _vector_store = _build_index(embeddings)

    logger.info("FAISS vector store ready.")
    return _vector_store


def _build_index(embeddings: Embeddings) -> FAISS:
    """Chunks all .txt files in POLICIES_DIR and creates a new FAISS index."""
    splitter = RecursiveCharacterTextSplitter(chunk_size=500, chunk_overlap=50)
    docs = []

    for fname in os.listdir(settings.policies_dir):
        if fname.endswith(".txt") or fname.endswith(".md"):
            fpath = os.path.join(settings.policies_dir, fname)
            with open(fpath, encoding="utf-8") as f:
                text = f.read()
            chunks = splitter.create_documents([text], metadatas=[{"source": fname}])
            docs.extend(chunks)

    if not docs:
        raise RuntimeError(f"No policy documents found in {settings.policies_dir}")

    logger.info("Embedding %d document chunks...", len(docs))
    store = FAISS.from_documents(docs, embeddings)

    os.makedirs(settings.faiss_index_path, exist_ok=True)
    store.save_local(settings.faiss_index_path)
    logger.info("FAISS index saved to %s", settings.faiss_index_path)
    return store


def get_vector_store() -> FAISS:
    if _vector_store is None:
        raise RuntimeError("Vector store not loaded. Call load_vector_store() at startup.")
    return _vector_store


# ---------------------------------------------------------------------------
# LangChain Tool
# ---------------------------------------------------------------------------

@tool
def search_hospital_policy(query: str) -> str:
    """
    Search the hospital's policy documents for information about departments,
    hours of operation, procedures, billing, insurance, and general FAQs.
    Use this tool whenever a patient asks about hospital policies or services.

    Args:
        query: The patient's question or topic to look up.

    Returns:
        Relevant excerpts from the hospital's policy documents.
    """
    store = get_vector_store()
    results = store.similarity_search(query, k=3)

    if not results:
        return "No relevant policy information found."

    excerpts = "\n\n---\n\n".join(
        f"[{doc.metadata.get('source', 'unknown')}]\n{doc.page_content}"
        for doc in results
    )
    return excerpts
