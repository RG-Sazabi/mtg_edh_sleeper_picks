"""
A small in-process cache: LRU-bounded, with an optional expiry per entry, and a
``get_or_build`` that runs at most one build per key at a time.

Used for EDHRec page payloads, Archidekt decks and the scored commander pools
(Milestone 1, WP-1). Everything lives in process memory and dies with the dev
server (and with every Werkzeug reload); nothing is written to disk.

Thread-safe: Flask's dev server is threaded, so three panel requests for the same
commander can arrive together. ``get_or_build`` takes a per-key lock, so they share
one build instead of running it three times; builds for different keys run in
parallel. The build itself runs outside the cache-wide lock.
"""

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable

# Sentinel: "use the cache's default ttl" (None already means "never expires").
DEFAULT = object()
_MISSING = object()


class TTLCache:
    """
    LRU cache of at most ``maxsize`` entries, each expiring ``ttl`` seconds after
    it was stored (``ttl=None``: never). ``clock`` is injectable for tests.

    A per-call ``ttl`` (``set`` / ``get_or_build``) overrides the default. It may be
    a number, ``None`` (never expires) or a callable taking the value and returning
    one of those, so a caller can cache e.g. a "not found" answer for less time
    than a page. A ttl ``<= 0`` means "do not store" (the value is still returned
    by ``get_or_build``).
    """

    def __init__(
        self,
        maxsize: int,
        ttl: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        if maxsize < 1:
            raise ValueError("maxsize must be >= 1")
        self.maxsize = maxsize
        self.ttl = ttl
        self._clock = clock
        self._data: OrderedDict = OrderedDict()  # key -> (value, expires_at | None)
        self._lock = threading.Lock()
        self._building: dict = {}  # key -> [Lock, waiter count]

    def __len__(self) -> int:
        with self._lock:
            self._purge_expired()
            return len(self._data)

    def _purge_expired(self) -> None:
        now = self._clock()
        for key in [k for k, (_, exp) in self._data.items() if exp is not None]:
            if self._data[key][1] <= now:
                del self._data[key]

    def _lookup(self, key: Hashable):
        """The live value for ``key`` (refreshing its LRU position) or _MISSING."""
        with self._lock:
            entry = self._data.get(key, _MISSING)
            if entry is _MISSING:
                return _MISSING
            value, expires_at = entry
            if expires_at is not None and expires_at <= self._clock():
                del self._data[key]
                return _MISSING
            self._data.move_to_end(key)
            return value

    def get(self, key: Hashable, default=None):
        value = self._lookup(key)
        return default if value is _MISSING else value

    def set(self, key: Hashable, value, ttl=DEFAULT) -> None:
        if ttl is DEFAULT:
            ttl = self.ttl
        if callable(ttl):
            ttl = ttl(value)
        with self._lock:
            if ttl is not None and ttl <= 0:
                self._data.pop(key, None)
                return
            expires_at = None if ttl is None else self._clock() + ttl
            self._data[key] = (value, expires_at)
            self._data.move_to_end(key)
            if len(self._data) > self.maxsize:
                self._purge_expired()
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)

    def get_or_build(self, key: Hashable, build: Callable[[], object], ttl=DEFAULT):
        """
        The cached value for ``key``, else ``build()`` stored under ``ttl``.
        Concurrent callers for the same key wait for the first one's build and
        then read its result. A build that raises stores nothing; the exception
        propagates and the next caller builds again.
        """
        value = self._lookup(key)
        if value is not _MISSING:
            return value
        with self._lock:
            slot = self._building.get(key)
            if slot is None:
                slot = self._building[key] = [threading.Lock(), 0]
            slot[1] += 1
        try:
            with slot[0]:
                value = self._lookup(key)
                if value is not _MISSING:
                    return value
                value = build()
                self.set(key, value, ttl)
                return value
        finally:
            with self._lock:
                slot[1] -= 1
                if slot[1] == 0:
                    self._building.pop(key, None)

    def invalidate(self, key: Hashable = None) -> None:
        """Drop one key, or every entry when ``key`` is None (so None is never
        used as a key by callers of this class)."""
        with self._lock:
            if key is None:
                self._data.clear()
            else:
                self._data.pop(key, None)
