"""The in-memory sliding window limit: its answers, and that its keys can't pile up."""
import math
import random

from app.services.rate_limit import SlidingWindowLimit


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def limiter(limit=3, window=60, max_keys=100):
    clock = FakeClock()
    return SlidingWindowLimit(lambda: limit, window_seconds=window, clock=clock, max_keys=max_keys), clock


def test_allows_up_to_the_limit_then_gives_the_wait():
    limit, clock = limiter(limit=3, window=60)
    assert [limit.hit("a") for _ in range(3)] == [None, None, None]
    clock.now += 10
    assert limit.hit("a") == 50  # the first hit leaves the window in 50 seconds
    clock.now += 50
    assert limit.hit("a") is None


def test_a_refused_hit_isnt_counted():
    limit, clock = limiter(limit=1, window=60)
    limit.hit("a")
    for _ in range(5):
        clock.now += 10
        limit.hit("a")
    clock.now += 10  # 60 seconds after the only counted hit
    assert limit.hit("a") is None


def test_clear_forgets_a_key():
    limit, _ = limiter(limit=1)
    limit.hit("a")
    limit.clear("a")
    assert len(limit) == 0
    assert limit.hit("a") is None


def test_an_expired_key_is_removed_when_touched():
    limit, clock = limiter(limit=3, window=60)
    limit.hit("a")
    clock.now += 61
    assert limit.recent("a") == []
    assert len(limit) == 0


def test_an_untouched_expired_key_is_removed_by_the_sweep():
    limit, clock = limiter(window=60)
    limit.hit("old")
    clock.now += 61
    limit.hit("new")  # any hit sweeps
    assert len(limit) == 1
    assert limit.recent("new") != []


def test_keys_with_recent_hits_survive_a_sweep():
    limit, clock = limiter(limit=5, window=60)
    limit.hit("expires")
    clock.now += 30
    limit.hit("recent")
    limit.hit("expires")  # its latest hit is now the newest: it stays, with 1 hit left after the next move
    clock.now += 31  # "recent" was hit 31 seconds ago, the first "expires" hit 61 seconds ago
    limit.hit("other")
    assert len(limit) == 3
    assert len(limit.recent("recent")) == 1
    assert len(limit.recent("expires")) == 1  # the old hit expired, the newer one is kept


def test_a_refused_hit_doesnt_hide_its_key_from_the_sweep():
    # Keys are kept in the order of their latest counted hit. A refused hit
    # isn't counted, so it mustn't move its key behind newer ones, or the
    # sweep would stop at a live key before reaching it
    limit, clock = limiter(limit=1, window=60)
    limit.hit("a")       # counted at 0
    clock.now += 10
    limit.hit("b")       # counted at 10
    clock.now += 10
    assert limit.hit("a") is not None  # refused at 20
    clock.now += 41      # 61: "a" has expired, "b" hasn't
    limit.hit("c")
    assert set(limit._hits) == {"b", "c"}


def test_the_sweep_only_looks_at_the_front():
    # Keys are kept in the order of their latest hit, so the sweep can stop
    # at the first live key however many keys are kept
    limit, clock = limiter(window=60, max_keys=10_000)
    for i in range(5_000):
        limit.hit(f"live-{i}")
    keys_before = list(limit._hits)
    limit.hit("one-more")
    assert list(limit._hits)[:-1] == keys_before


def test_the_cap_holds_under_a_flood():
    limit, clock = limiter(limit=5, window=900, max_keys=100)
    for i in range(1_000):
        limit.hit(f"made-up-{i}@example.com")
        clock.now += 0.1  # all still in their window
        assert len(limit) <= 100
    assert len(limit) == 100
    # The oldest were evicted; the newest are kept
    assert limit.recent("made-up-899@example.com") == []
    assert limit.recent("made-up-999@example.com") != []


def test_the_cap_only_applies_once_expired_keys_are_gone():
    limit, clock = limiter(limit=5, window=60, max_keys=3)
    limit.hit("a")
    limit.hit("b")
    clock.now += 30
    limit.hit("c")
    clock.now += 31  # "a" and "b" have expired; "c" hasn't
    limit.hit("d")
    limit.hit("e")
    assert set(limit._hits) == {"c", "d", "e"}  # no live key was evicted to make room


def test_the_clean_up_never_changes_an_answer():
    """Against a plain model that keeps every hit forever, over random hits,
    clears and gaps in time: the answers must be the same."""
    rng = random.Random(8_2)
    window, limit_n = 60, 4
    limit, clock = limiter(limit=limit_n, window=window, max_keys=10_000)
    every_hit: dict[str, list[float]] = {}  # the model: nothing is ever removed

    def model_hit(key):
        live = [t for t in every_hit.get(key, []) if t > clock.now - window]
        if len(live) >= limit_n:
            return max(1, math.ceil(live[0] + window - clock.now))
        every_hit.setdefault(key, []).append(clock.now)
        return None

    # Few keys and short gaps, so keys often have several hits in the window
    # and reach the limit; the odd long gap lets everything expire
    answers = []
    for _ in range(20_000):
        clock.now += 120 if rng.random() < 0.005 else rng.choice([0, 0.5, 1, 2, 3])
        key = f"k{rng.randrange(6)}"
        if rng.random() < 0.02:
            limit.clear(key)
            every_hit.pop(key, None)
            continue
        expected = model_hit(key)
        assert limit.hit(key) == expected
        answers.append(expected)
    refused = sum(a is not None for a in answers)
    assert 0.1 < refused / len(answers) < 0.9  # a real mix of allowed and refused
    # And the keys kept are only those with hits in the window
    assert set(limit._hits) == {k for k, ts in every_hit.items() if any(t > clock.now - window for t in ts)}
