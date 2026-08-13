"""Rate limiting and retry-delay handling."""

import time
from unittest.mock import MagicMock

import pytest

from app.services.llm import (
    TokenRateLimiter,
    _is_retryable,
    _parse_duration,
    _suggested_retry_delay,
    estimate_tokens,
)


# ---------------------------------------------------------------------------
# Token estimation
# ---------------------------------------------------------------------------
def test_estimate_tokens_scales_with_length():
    assert estimate_tokens("x" * 400) == 100
    assert estimate_tokens("") == 1


# ---------------------------------------------------------------------------
# Rate limiter
# ---------------------------------------------------------------------------
def test_limiter_disabled_never_blocks():
    limiter = TokenRateLimiter(0)
    start = time.monotonic()
    for _ in range(50):
        limiter.acquire(10_000)
    assert time.monotonic() - start < 0.2


def test_limiter_allows_within_budget():
    limiter = TokenRateLimiter(12_000)
    start = time.monotonic()
    limiter.acquire(5_000)
    limiter.acquire(5_000)
    assert time.monotonic() - start < 0.2


def test_limiter_blocks_when_budget_exhausted(monkeypatch):
    limiter = TokenRateLimiter(10_000)
    limiter.acquire(9_000)

    slept = []
    monkeypatch.setattr("app.services.llm.time.sleep", lambda s: slept.append(s))

    # Force the window to look full, then let it expire on the second pass.
    calls = {"n": 0}
    real_monotonic = time.monotonic
    base = real_monotonic()

    def fake_monotonic():
        calls["n"] += 1
        # First checks see "now"; later checks see a minute later.
        return base if calls["n"] < 3 else base + 61

    monkeypatch.setattr("app.services.llm.time.monotonic", fake_monotonic)
    limiter.acquire(5_000)

    assert slept, "limiter should have waited for budget"


def test_request_larger_than_budget_does_not_deadlock():
    """A single oversized request is let through rather than hanging forever."""
    limiter = TokenRateLimiter(1_000)
    start = time.monotonic()
    limiter.acquire(50_000)
    assert time.monotonic() - start < 0.2


def test_record_extra_consumes_budget():
    limiter = TokenRateLimiter(10_000)
    idx = limiter.acquire(1_000)
    limiter.finalize(idx, 3_000)
    used = limiter._current_usage()
    assert used == 3_000


def test_finalize_refunds_overestimate():
    limiter = TokenRateLimiter(10_000)
    idx = limiter.acquire(5_000)
    limiter.finalize(idx, 2_000)
    assert limiter._current_usage() == 2_000


def test_reset_clears_entries():
    limiter = TokenRateLimiter(10_000)
    limiter.acquire(5_000)
    limiter.reset()
    assert not limiter._entries


def test_limiter_is_thread_safe():
    """Concurrent workers must not oversubscribe the budget."""
    import threading

    limiter = TokenRateLimiter(10_000)
    errors = []

    def worker():
        try:
            limiter.acquire(1_000)
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    assert not errors
    used = limiter._current_usage()
    assert used <= 10_000


# ---------------------------------------------------------------------------
# Retry delay parsing
# ---------------------------------------------------------------------------
def test_parses_groq_style_message():
    """The exact shape Groq returns on a TPM 429."""
    exc = Exception(
        "Error code: 429 - {'error': {'message': 'Rate limit reached for model "
        "`llama-3.3-70b-versatile` ... Please try again in 3.63s.', "
        "'code': 'rate_limit_exceeded'}}"
    )
    assert _suggested_retry_delay(exc) == pytest.approx(3.63)


def test_parses_millisecond_message():
    exc = Exception("Please try again in 850ms")
    assert _suggested_retry_delay(exc) == pytest.approx(0.85)


def test_parses_minute_message():
    exc = Exception("Please try again in 2m")
    assert _suggested_retry_delay(exc) == pytest.approx(120.0)


def test_prefers_retry_after_header():
    exc = Exception("Please try again in 3.63s")
    exc.response = MagicMock()
    exc.response.headers = {"retry-after": "10"}
    assert _suggested_retry_delay(exc) == pytest.approx(10.0)


def test_returns_none_without_a_hint():
    assert _suggested_retry_delay(Exception("something went wrong")) is None


@pytest.mark.parametrize(
    "raw,expected", [("5", 5.0), ("5s", 5.0), ("250ms", 0.25), ("2m", 120.0), ("junk", None)]
)
def test_parse_duration(raw, expected):
    assert _parse_duration(raw) == (pytest.approx(expected) if expected else expected)


def test_429_is_retryable():
    exc = Exception("Error code: 429 - rate_limit_exceeded")
    exc.status_code = 429
    assert _is_retryable(exc) is True


def test_400_is_not_retryable():
    exc = Exception("bad request")
    exc.status_code = 400
    assert _is_retryable(exc) is False
