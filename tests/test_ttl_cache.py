"""TTLCache: expiry, LRU eviction, per-call ttl, single build under threads."""

import threading
import time

import pytest

from services.ttl_cache import TTLCache


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_get_set_and_default():
    cache = TTLCache(maxsize=4)
    assert cache.get("a") is None
    assert cache.get("a", 7) == 7
    cache.set("a", 1)
    assert cache.get("a") == 1
    cache.set("none", None)  # a cached None is a hit, not a miss
    assert cache.get("none", "default") is None
    assert len(cache) == 2


def test_entries_expire_after_ttl():
    clock = FakeClock()
    cache = TTLCache(maxsize=4, ttl=10, clock=clock)
    cache.set("a", 1)
    clock.now += 9.9
    assert cache.get("a") == 1
    clock.now += 0.2
    assert cache.get("a") is None
    assert len(cache) == 0


def test_no_ttl_never_expires():
    clock = FakeClock()
    cache = TTLCache(maxsize=4, clock=clock)
    cache.set("a", 1)
    clock.now += 10**9
    assert cache.get("a") == 1


def test_per_call_ttl_overrides_default_and_may_be_callable():
    clock = FakeClock()
    cache = TTLCache(maxsize=8, ttl=100, clock=clock)
    cache.set("short", 1, ttl=5)
    cache.set("forever", 2, ttl=None)
    cache.set("by-value", "missing", ttl=lambda v: 1 if v == "missing" else 50)
    cache.set("skip", 3, ttl=0)  # <= 0: not stored
    assert cache.get("skip") is None
    clock.now += 2
    assert cache.get("by-value") is None
    assert cache.get("short") == 1
    clock.now += 4
    assert cache.get("short") is None
    clock.now += 10**6
    assert cache.get("forever") == 2


def test_lru_eviction_keeps_recently_used():
    cache = TTLCache(maxsize=2)
    cache.set("a", 1)
    cache.set("b", 2)
    assert cache.get("a") == 1  # a is now most recent
    cache.set("c", 3)  # evicts b
    assert cache.get("b") is None
    assert cache.get("a") == 1 and cache.get("c") == 3
    assert len(cache) == 2


def test_expired_entries_are_evicted_before_live_ones():
    clock = FakeClock()
    cache = TTLCache(maxsize=2, clock=clock)
    cache.set("old", 1, ttl=1)
    cache.set("live", 2)
    clock.now += 5
    cache.set("new", 3)
    assert cache.get("live") == 2 and cache.get("new") == 3


def test_invalidate_one_and_all():
    cache = TTLCache(maxsize=4)
    cache.set("a", 1)
    cache.set("b", 2)
    cache.invalidate("a")
    assert cache.get("a") is None and cache.get("b") == 2
    cache.invalidate()
    assert len(cache) == 0


def test_get_or_build_builds_once_and_caches():
    cache = TTLCache(maxsize=4)
    calls = []

    def build():
        calls.append(1)
        return "value"

    assert cache.get_or_build("k", build) == "value"
    assert cache.get_or_build("k", build) == "value"
    assert len(calls) == 1


def test_get_or_build_with_skip_ttl_returns_but_does_not_store():
    cache = TTLCache(maxsize=4)
    assert cache.get_or_build("k", lambda: None, ttl=lambda v: 0) is None
    assert cache.get_or_build("k", lambda: 5, ttl=lambda v: 0) == 5
    assert len(cache) == 0


def test_failing_build_stores_nothing_and_releases_the_key():
    cache = TTLCache(maxsize=4)

    def boom():
        raise RuntimeError("build failed")

    with pytest.raises(RuntimeError):
        cache.get_or_build("k", boom)
    assert cache.get("k") is None
    assert cache.get_or_build("k", lambda: 1) == 1
    assert cache._building == {}


def test_single_build_under_threads():
    cache = TTLCache(maxsize=4)
    started = threading.Event()
    calls = []
    lock = threading.Lock()

    def slow_build():
        with lock:
            calls.append(1)
        started.set()
        time.sleep(0.2)
        return object()

    results = []

    def worker():
        results.append(cache.get_or_build("pool", slow_build))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert len(calls) == 1
    assert len(results) == 8 and all(r is results[0] for r in results)
    assert cache._building == {}


def test_different_keys_build_in_parallel():
    cache = TTLCache(maxsize=4)
    barrier = threading.Barrier(2, timeout=2)

    def build():
        barrier.wait()  # deadlocks (BrokenBarrierError) if builds serialise
        return 1

    errors = []

    def worker(key):
        try:
            cache.get_or_build(key, build)
        except threading.BrokenBarrierError as e:
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(k,)) for k in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert errors == []
    assert cache.get("a") == 1 and cache.get("b") == 1


def test_maxsize_must_be_positive():
    with pytest.raises(ValueError):
        TTLCache(maxsize=0)
