import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
import time
from typing import Literal

Priority = Literal["interactive", "batch"]
WINDOW_SECONDS = 60.0


class InteractiveFirstRpmLimiter:
    """Sliding-window RPM limiter with 70% batch cap and interactive-first priority."""

    def __init__(
        self,
        rpm: int = 12,
        *,
        clock: Callable[[], float] | None = None,
        sleeper: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self.rpm = max(1, int(rpm))
        self.batch_cap = max(1, int(self.rpm * 0.7))
        self._clock = clock or time.monotonic
        self._sleeper = sleeper or asyncio.sleep
        self._timestamps: deque[float] = deque()
        self._waiting_interactive = 0
        self._lock = asyncio.Lock()

    def _prune(self, now: float) -> None:
        cutoff = now - WINDOW_SECONDS
        while self._timestamps and self._timestamps[0] <= cutoff:
            self._timestamps.popleft()

    async def acquire(
        self,
        priority: Priority = "interactive",
        deadline_monotonic: float | None = None,
    ) -> tuple[bool, int]:
        start = self._clock()
        is_interactive = priority == "interactive"
        if is_interactive:
            self._waiting_interactive += 1
        try:
            while True:
                async with self._lock:
                    now = self._clock()
                    self._prune(now)
                    cap = self.rpm if is_interactive else self.batch_cap
                    used = len(self._timestamps)
                    has_room = used < cap
                    if has_room and (is_interactive or self._waiting_interactive == 0):
                        self._timestamps.append(now)
                        return True, int((now - start) * 1000)

                    if not has_room:
                        wait_s = max(0.001, (self._timestamps[used - cap] + WINDOW_SECONDS) - now)
                    else:
                        wait_s = 0.05

                if deadline_monotonic is not None:
                    remaining = deadline_monotonic - self._clock()
                    if remaining <= 0 or (not has_room and wait_s > remaining):
                        return False, int((self._clock() - start) * 1000)
                    sleep_s = min(wait_s, remaining, 0.25)
                else:
                    sleep_s = min(wait_s, 0.25)
                await self._sleeper(max(0.001, sleep_s))
        finally:
            if is_interactive:
                self._waiting_interactive -= 1


class ProviderCooldown:
    """After 3 consecutive provider failures, skip provider for 60 seconds."""

    def __init__(
        self,
        failure_threshold: int = 3,
        cooldown_seconds: float = 60.0,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock or time.monotonic
        self._consecutive_failures = 0
        self._cooldown_until = 0.0

    def is_cooling_down(self) -> bool:
        now = self._clock()
        if self._cooldown_until > now:
            return True
        if self._cooldown_until > 0.0:
            self._cooldown_until = 0.0
            self._consecutive_failures = 0
        return False

    def record_success(self) -> None:
        self._consecutive_failures = 0
        self._cooldown_until = 0.0

    def record_failure(self) -> bool:
        self._consecutive_failures += 1
        if self._consecutive_failures >= self.failure_threshold:
            self._cooldown_until = self._clock() + self.cooldown_seconds
            return True
        return False
