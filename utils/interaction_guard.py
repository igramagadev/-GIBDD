import asyncio
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

logger = logging.getLogger("bot.guard")

class InteractionGuard:
    def __init__(self) -> None:
        self._locks: dict[int, asyncio.Lock] = {}
        self._user_cooldowns: dict[tuple[int, str], float] = {}

    def _prune(self) -> None:
        now = time.monotonic()
        stale = [key for key, seen in self._user_cooldowns.items() if now - seen > 3600]
        for key in stale:
            self._user_cooldowns.pop(key, None)
        if len(self._locks) > 500:
            idle = [key for key, lock in self._locks.items() if not lock.locked()]
            for key in idle:
                self._locks.pop(key, None)

    def _get_lock(self, key: int) -> asyncio.Lock:
        self._prune()
        if key not in self._locks:
            self._locks[key] = asyncio.Lock()
        return self._locks[key]

    @asynccontextmanager
    async def lock(self, key: int) -> AsyncIterator[bool]:
        lock = self._get_lock(key)
        try:
            await asyncio.wait_for(lock.acquire(), timeout=0.05)
        except asyncio.TimeoutError:
            yield False
            return
        try:
            yield True
        finally:
            lock.release()

    def check_cooldown(self, user_id: int, action: str, cooldown: float) -> float | None:
        self._prune()
        now = time.monotonic()
        key = (user_id, action)
        last = self._user_cooldowns.get(key, 0.0)
        remaining = cooldown - (now - last)
        if remaining > 0:
            return remaining
        self._user_cooldowns[key] = now
        return None

interaction_guard = InteractionGuard()
