"""
cache.py
Lazy Redis client. Connects on first use, not at import time.
Returns None if Redis is unavailable; callers must handle a missing client.
"""

import logging
from functools import lru_cache

import redis

from app.config import settings

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def get_redis_client() -> redis.Redis | None:
    """Connect lazily to Redis. Returns None on failure (caching becomes a no-op)."""
    try:
        client = redis.Redis.from_url(
            settings.redis_url,
            socket_connect_timeout=2,
            socket_timeout=5,
            socket_keepalive=True,
            health_check_interval=30,
            retry_on_timeout=True,
        )
        client.ping()
        logger.info("Connected to Redis (%s).", settings.redis_url.split("@")[-1])
        return client
    except Exception as exc:
        logger.warning("Redis unavailable, caching disabled: %s", exc)
        return None


# Backwards-compatible attribute: lazy proxy for legacy `from app.cache import redis_client`.
# Existing imports won't crash, but new code should call `get_redis_client()`.
class _LazyRedisProxy:
    def __getattr__(self, item):
        client = get_redis_client()
        if client is None:
            raise AttributeError("Redis client is not available.")
        return getattr(client, item)

    def __bool__(self) -> bool:
        return get_redis_client() is not None


redis_client = _LazyRedisProxy()
