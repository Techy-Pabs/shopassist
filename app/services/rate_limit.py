"""A sliding window rate limit, counted in memory.

Counts are kept per key (for example a client IP) in this process only, so
they reset when the API restarts, and several instances would each keep
their own counts. That's fine on Render's free plan, which runs one
instance; several instances would need a shared store such as Redis.

Memory: anyone can make new keys (the login limit has one per email typed,
real or made up), so keys must not pile up.

1. Clean-up. A key whose hits have all expired is removed: when it's
   touched, and by a light sweep. Keys are kept in the order of their latest
   hit, so the expired ones are always at the front; the sweep removes them
   from there and stops at the first key still in its window. It looks only
   at keys it removes (plus one), so it is cheap enough to run on every hit.
   Removing an expired key never changes an answer: it had no hits left.
2. A cap, as a last resort. With MAX_KEYS keys all still in their window
   (only a flood can do that), a new key makes room by evicting the key
   whose latest hit is oldest. That forgets a count still in its window, so
   it's logged; the per-IP limits still hold the flood back.
"""
import logging
import math
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable

logger = logging.getLogger(__name__)

# Keys a limit keeps at most (about 90 MB for emails, at ~900 bytes each)
MAX_KEYS = 100_000


class SlidingWindowLimit:
    def __init__(
        self,
        limit: Callable[[], int],
        window_seconds: float | Callable[[], float],
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = MAX_KEYS,
    ):
        # limit (and window_seconds, when it's a function) is read on every
        # hit, so a changed setting applies at once
        self._limit = limit
        self._window_seconds = window_seconds
        self._clock = clock
        self._max_keys = max_keys
        # Key -> its hit times, oldest first. The keys are in the order of
        # their latest hit, oldest first (see _append).
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()  # sync endpoints run in a thread pool
        self._warned_full = False

    def hit(self, key: str) -> int | None:
        """Count a hit for key. None if it's allowed; otherwise the seconds
        until the next one would be (for a Retry-After header), and the hit
        isn't counted."""
        now = self._clock()
        window = self._window()
        with self._lock:
            self._sweep(now, window)
            hits = self._live_hits(key, now, window)
            if len(hits) >= self._limit():
                return max(1, math.ceil(hits[0] + window - now))
            self._append(key, hits, now)
            return None

    def recent(self, key: str) -> list[float]:
        """Seconds until each hit in the window leaves it, oldest first.
        Counts without adding a hit (see add)."""
        now = self._clock()
        window = self._window()
        with self._lock:
            return [h + window - now for h in self._live_hits(key, now, window)]

    def add(self, key: str) -> None:
        """Count a hit for key without checking the limit (the caller has)."""
        now = self._clock()
        window = self._window()
        with self._lock:
            self._sweep(now, window)
            self._append(key, self._live_hits(key, now, window), now)

    def clear(self, key: str) -> None:
        """Forget every hit for key (a successful login clears its email's failures)."""
        with self._lock:
            self._hits.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()

    def __len__(self) -> int:
        """How many keys are kept."""
        with self._lock:
            return len(self._hits)

    def _window(self) -> float:
        return self._window_seconds() if callable(self._window_seconds) else self._window_seconds

    def _live_hits(self, key: str, now: float, window: float) -> deque[float]:
        """key's hits still in the window (expired ones are dropped, and so is
        the key if none are left). Empty for a key that isn't kept."""
        hits = self._hits.get(key)
        if hits is None:
            return deque()
        while hits and hits[0] <= now - window:
            hits.popleft()
        if not hits:
            del self._hits[key]
        return hits

    def _append(self, key: str, hits: deque[float], now: float) -> None:
        if key in self._hits:
            # Its latest hit is now the newest of all: to the back
            self._hits.move_to_end(key)
        else:
            self._make_room()
            self._hits[key] = hits
        hits.append(now)

    def _sweep(self, now: float, window: float) -> None:
        """Remove keys whose hits have all expired: they're at the front."""
        while self._hits:
            key, hits = next(iter(self._hits.items()))
            if hits and hits[-1] > now - window:
                return  # still in its window, and so is every key after it
            del self._hits[key]

    def _make_room(self) -> None:
        # Only reached after the sweep, so every key kept is in its window
        while len(self._hits) >= self._max_keys:
            self._hits.popitem(last=False)
            if not self._warned_full:
                logger.warning(
                    "A rate limit reached its cap of %s keys, all still in their window, so the oldest are being "
                    "forgotten. This only happens under a flood of requests.", self._max_keys,
                )
                self._warned_full = True
