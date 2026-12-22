"""The Redis client for code in ``/shared``, in the api and in the workers.

``/shared`` is on the path of both images, but only the api has
``redis_cache``. The client therefore comes from the api's ``redis_cache``
when that module exists (``None`` while that cache is unavailable) and from
``REDIS_URI``, or a Redis Celery broker URL, otherwise. Never raises: callers
treat ``None`` as "no Redis" and fall back.
"""

import logging
import os
from typing import Optional

logger = logging.getLogger(__name__)

_url_client = None


def redis_url() -> Optional[str]:
    url = os.environ.get("REDIS_URI")
    if url:
        return url
    broker = os.environ.get("CELERY_BROKER_URL", "")
    if broker.startswith(("redis://", "rediss://")):
        return broker
    return None


def get_redis_client():
    try:
        from redis_cache import cache
    except ImportError:
        cache = None
    except Exception:  # pragma: no cover - redis_cache failed to initialize
        logger.warning("shared redis client: redis_cache import failed", exc_info=True)
        return None
    if cache is not None:
        return cache.redis_client if getattr(cache, "is_available", False) else None

    global _url_client
    if _url_client is None:
        url = redis_url()
        if not url:
            return None
        try:
            import redis

            _url_client = redis.from_url(url, socket_connect_timeout=2, socket_timeout=2)
        except Exception:
            logger.warning("shared redis client: no Redis client", exc_info=True)
            return None
    return _url_client
