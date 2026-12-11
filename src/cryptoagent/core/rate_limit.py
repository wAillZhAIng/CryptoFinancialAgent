"""Redis-backed sliding-window rate limiter with bounded TTL in-memory fallback."""

from __future__ import annotations

import logging
import time
import uuid
from collections import defaultdict, deque

import redis.asyncio as aioredis
from fastapi import HTTPException, status

logger = logging.getLogger(__name__)
_MAX_LOCAL_KEYS = 5000
_LUA_RELEASE_LOCK = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
else
    return 0
end
"""


class RateLimiter:
    """Uses Redis ZSET sliding windows when reachable; falls back to bounded in-memory buckets."""

    def __init__(self, redis_url: str = "") -> None:
        self._redis_url = redis_url.strip()
        self._redis: aioredis.Redis | None = None
        self._redis_disabled_until = 0.0
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._last_prune = time.monotonic()

    async def _get_redis(self) -> aioredis.Redis | None:
        if not self._redis_url or time.monotonic() < self._redis_disabled_until:
            return None
        if self._redis is None:
            self._redis = aioredis.from_url(
                self._redis_url,
                decode_responses=True,
                socket_connect_timeout=1.0,
                socket_timeout=1.0,
            )
        return self._redis

    def _prune_local(self, now: float) -> None:
        if now - self._last_prune < 60.0 and len(self._buckets) < _MAX_LOCAL_KEYS:
            return
        self._last_prune = now
        stale = [k for k, dq in self._buckets.items() if not dq or dq[-1] < now - 300.0]
        for k in stale:
            del self._buckets[k]
        # Hard cap against IP-spray memory exhaustion
        if len(self._buckets) >= _MAX_LOCAL_KEYS:
            for k in list(self._buckets.keys())[: len(self._buckets) // 2]:
                del self._buckets[k]

    async def check(self, key: str, *, max_requests: int, window_seconds: int) -> None:
        client = await self._get_redis()
        if client is not None:
            try:
                now_ms = int(time.time() * 1000)
                cutoff_ms = now_ms - window_seconds * 1000
                rkey = f"ca:rl:{key}"
                pipe = client.pipeline()
                pipe.zremrangebyscore(rkey, 0, cutoff_ms)
                pipe.zcard(rkey)
                pipe.zadd(rkey, {f"{now_ms}:{uuid.uuid4().hex[:8]}": now_ms})
                pipe.expire(rkey, window_seconds + 5)
                _, current_count, _, _ = await pipe.execute()
                if int(current_count) >= max_requests:
                    raise HTTPException(
                        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                        detail={
                            "code": "rate_limit_exceeded",
                            "message": (
                                f"Too many requests. Please wait {window_seconds}s and try again."
                            ),
                        },
                    )
                return
            except HTTPException:
                raise
            except Exception:
                self._redis_disabled_until = time.monotonic() + 30.0
                logger.debug("Redis rate limiter unavailable; using bounded in-memory fallback")

        now = time.monotonic()
        self._prune_local(now)
        cutoff = now - window_seconds
        bucket = self._buckets[key]
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= max_requests:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={
                    "code": "rate_limit_exceeded",
                    "message": (
                        f"Too many requests. Please wait {window_seconds}s and try again."
                    ),
                },
            )
        bucket.append(now)

    async def acquire_leader_lock(
        self,
        lock_name: str,
        token: str,
        ttl_seconds: int = 30,
        *,
        fail_closed: bool = False,
    ) -> bool:
        """Distributed leader lock via Redis so multi-worker deployments never double-run jobs."""
        client = await self._get_redis()
        if client is None:
            return not fail_closed
        try:
            rkey = f"ca:lock:{lock_name}"
            acquired = await client.set(rkey, token, nx=True, ex=ttl_seconds)
            if acquired:
                return True
            current = await client.get(rkey)
            if current == token:
                await client.expire(rkey, ttl_seconds)
                return True
            return False
        except Exception:
            self._redis_disabled_until = time.monotonic() + 30.0
            return not fail_closed

    async def acquire_distributed_lock(
        self,
        lock_name: str,
        token: str,
        ttl_seconds: int = 45,
        *,
        fail_closed: bool = False,
    ) -> tuple[bool, bool]:
        """Non-reentrant cross-process lock via Redis SET NX EX.

        Returns (acquired, used_redis). When Redis is unavailable, returns (not fail_closed, False).
        """
        client = await self._get_redis()
        if client is None:
            return (not fail_closed), False
        try:
            rkey = f"ca:lock:{lock_name}"
            acquired = bool(await client.set(rkey, token, nx=True, ex=ttl_seconds))
            return acquired, True
        except Exception:
            self._redis_disabled_until = time.monotonic() + 30.0
            return (not fail_closed), False

    async def release_distributed_lock(self, lock_name: str, token: str) -> None:
        """Atomically release a Redis lock only if still owned by `token`."""
        client = await self._get_redis()
        if client is None:
            return
        try:
            rkey = f"ca:lock:{lock_name}"
            await client.eval(_LUA_RELEASE_LOCK, 1, rkey, token)
        except Exception:
            self._redis_disabled_until = time.monotonic() + 30.0

    async def close(self) -> None:
        if self._redis is not None:
            await self._redis.aclose()
            self._redis = None
