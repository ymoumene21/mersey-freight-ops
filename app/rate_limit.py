"""A rolling-window cap on live requests, to bound API spend on a public deployment.

It is deliberately global rather than per client: client addresses can be forged behind a proxy,
and the thing being protected is one shared bill. State is per process.
"""

import threading
import time
from collections import deque
from collections.abc import Callable


class RollingLimit:
    def __init__(
        self, limit: int, window_seconds: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._limit = limit
        self._window = window_seconds
        self._clock = clock
        self._accepted: deque[float] = deque()
        self._lock = threading.Lock()

    def try_acquire(self) -> bool:
        with self._lock:
            now = self._clock()
            while self._accepted and now - self._accepted[0] >= self._window:
                self._accepted.popleft()
            if len(self._accepted) >= self._limit:
                return False
            self._accepted.append(now)
            return True
