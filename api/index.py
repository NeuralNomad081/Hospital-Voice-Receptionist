"""
Vercel entrypoint.

`@vercel/python` discovers an `app` ASGI callable in any file under /api,
mounts it, and routes traffic to it. We just re-export the FastAPI app
from `app.main` so all routes (including `/api/converse` SSE) are served.
"""
from app.main import app  # noqa: F401
