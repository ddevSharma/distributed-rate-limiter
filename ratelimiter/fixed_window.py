"""Fixed-window rate limiting, stored in this process's memory.

Time is cut into windows of `window_s` seconds. Each key (client) gets a counter
per window. When the counter would exceed `limit`, the request is rejected.

This version is deliberately single-process. In M2 we'll run it on 3 instances
and watch it fail, which is the reason Redis enters the picture in M3.
"""

import time
from typing import Callable

from ratelimiter.decision import Decision


class InMemoryFixedWindow:
    def __init__(
        self,
        limit: int,
        window_s: float,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if limit <= 0:
            raise ValueError("limit must be positive")
        if window_s <= 0:
            raise ValueError("window_s must be positive")

        self.limit = limit
        self.window_s = window_s

        # The clock is a parameter ("dependency injection") so tests can pass a
        # fake clock and jump through time instantly instead of sleeping.
        #
        # Why time.time (wall clock) and not time.monotonic?
        # monotonic never jumps backwards, which is safer in general. But its
        # zero point is arbitrary per process, so 3 instances would each have
        # differently-aligned windows. Wall-clock windows line up on "real"
        # boundaries (e.g. every minute at :00), the same on every instance.
        self._clock = clock

        # key -> (window_number, count). One small tuple per active client.
        self._counters: dict[str, tuple[int, int]] = {}
        self._current_window = -1

    def check(self, key: str, cost: int = 1) -> Decision:
        """Decide whether `key` may spend `cost` units now, and record it if so.

        cost is usually 1 (one request). The LLM gateway will pass a token count.
        """
        if cost <= 0:
            raise ValueError("cost must be positive")

        now = self._clock()
        # Which window are we in? e.g. now=125 s, window=60 s → window #2 (120–180 s)
        window = int(now // self.window_s)
        reset_after = (window + 1) * self.window_s - now

        self._evict_old_windows(window)

        stored_window, count = self._counters.get(key, (window, 0))
        if stored_window != window:
            # The counter is from an earlier window: it no longer counts.
            count = 0

        if count + cost > self.limit:
            # Denied: record nothing. A rejected request doesn't use up quota.
            # The client can retry when this window ends.
            return Decision(
                allowed=False,
                limit=self.limit,
                remaining=self.limit - count,
                reset_after_s=reset_after,
                retry_after_s=reset_after,
            )

        count += cost
        self._counters[key] = (window, count)
        return Decision(
            allowed=True,
            limit=self.limit,
            remaining=self.limit - count,
            reset_after_s=reset_after,
            retry_after_s=0.0,
        )

    def _evict_old_windows(self, window: int) -> None:
        # Without this, every key ever seen stays in memory forever. An attacker
        # sending requests with random API keys could grow the dict until the
        # process runs out of memory: a memory leak that is also a DoS vector.
        #
        # Once per new window, drop every counter from older windows.
        # It's O(number of keys), but it runs at most once per window.
        if window != self._current_window:
            self._counters = {
                k: v for k, v in self._counters.items() if v[0] == window
            }
            self._current_window = window

    def __len__(self) -> int:
        # Number of keys currently tracked (handy in tests).
        return len(self._counters)
