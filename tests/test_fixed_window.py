"""Unit tests for the in-memory fixed-window limiter.

Each test name states one rule the limiter must follow.
A fake clock lets us move through time instantly: no sleeps, no flaky timing.
"""

import pytest

from ratelimiter import InMemoryFixedWindow


class FakeClock:
    """A clock that only moves when the test says so."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        # The limiter calls clock() to read the time; this makes the object callable.
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


# A fixture builds fresh objects for every test that asks for it by name,
# so tests never share state and can run in any order.
@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(start=1000.0)  # 1000 is a window boundary for window_s=10


@pytest.fixture
def limiter(clock: FakeClock) -> InMemoryFixedWindow:
    return InMemoryFixedWindow(limit=5, window_s=10, clock=clock)


# --- Basic counting -----------------------------------------------------------

def test_allows_requests_up_to_the_limit(limiter):
    for expected_remaining in [4, 3, 2, 1, 0]:
        decision = limiter.check("client")
        assert decision.allowed
        assert decision.remaining == expected_remaining
        assert decision.retry_after_s == 0.0


def test_denies_once_the_limit_is_reached(limiter):
    for _ in range(5):
        limiter.check("client")

    decision = limiter.check("client")

    assert not decision.allowed
    assert decision.remaining == 0


def test_retry_after_is_time_until_window_ends(limiter, clock):
    clock.advance(3)  # 3 s into a 10 s window
    for _ in range(5):
        limiter.check("client")

    decision = limiter.check("client")

    assert decision.retry_after_s == pytest.approx(7.0)
    assert decision.reset_after_s == pytest.approx(7.0)


def test_denied_requests_do_not_use_up_quota(limiter, clock):
    for _ in range(5):
        limiter.check("client")
    for _ in range(100):           # a client hammering after being denied
        limiter.check("client")

    clock.advance(10)               # next window

    # A full fresh quota, not "minus 100".
    assert limiter.check("client").remaining == 4


# --- Windows ------------------------------------------------------------------

def test_counter_resets_in_the_next_window(limiter, clock):
    for _ in range(5):
        limiter.check("client")
    assert not limiter.check("client").allowed

    clock.advance(10)

    decision = limiter.check("client")
    assert decision.allowed
    assert decision.remaining == 4


def test_windows_are_aligned_to_the_clock(limiter, clock):
    # Windows are [1000, 1010), [1010, 1020), ... regardless of when the first
    # request arrives. A request at 1009.9 and one at 1010.0 are in different windows.
    clock.advance(9.9)
    for _ in range(5):
        limiter.check("client")
    assert not limiter.check("client").allowed

    clock.advance(0.1)  # now exactly 1010.0

    assert limiter.check("client").allowed


def test_boundary_burst_allows_twice_the_limit(limiter, clock):
    # This is the KNOWN WEAKNESS of fixed windows, written down as a test.
    # 5 requests at the end of one window + 5 at the start of the next
    # = 10 requests within 0.2 seconds, all allowed, despite "5 per 10 s".
    # The sliding-window algorithms in M4 exist to fix this.
    clock.advance(9.9)
    allowed = sum(limiter.check("client").allowed for _ in range(5))

    clock.advance(0.2)
    allowed += sum(limiter.check("client").allowed for _ in range(5))

    assert allowed == 10


# --- Keys and cost ------------------------------------------------------------

def test_each_key_has_its_own_counter(limiter):
    for _ in range(5):
        limiter.check("alice")

    assert not limiter.check("alice").allowed
    assert limiter.check("bob").allowed


def test_cost_spends_several_units_at_once(limiter):
    decision = limiter.check("client", cost=3)

    assert decision.allowed
    assert decision.remaining == 2


def test_request_costing_more_than_remaining_is_denied_but_smaller_fits(limiter):
    limiter.check("client", cost=3)            # 2 left

    assert not limiter.check("client", cost=3).allowed
    assert limiter.check("client", cost=2).allowed


# --- Memory -------------------------------------------------------------------

def test_old_windows_are_evicted(limiter, clock):
    for i in range(1000):
        limiter.check(f"random-key-{i}")       # e.g. an attacker using random keys
    assert len(limiter) == 1000

    clock.advance(10)
    limiter.check("someone-new")

    assert len(limiter) == 1                    # the 1000 stale counters are gone


# --- Input validation ---------------------------------------------------------

# parametrize runs the same test once per set of arguments.
@pytest.mark.parametrize("limit, window_s", [(0, 10), (-1, 10), (5, 0), (5, -1)])
def test_rejects_invalid_configuration(limit, window_s):
    with pytest.raises(ValueError):
        InMemoryFixedWindow(limit=limit, window_s=window_s)


@pytest.mark.parametrize("cost", [0, -1])
def test_rejects_non_positive_cost(limiter, cost):
    with pytest.raises(ValueError):
        limiter.check("client", cost=cost)
