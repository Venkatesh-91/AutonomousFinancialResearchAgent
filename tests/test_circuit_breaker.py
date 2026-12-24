import pytest

from agent.circuit_breaker import CircuitBreaker, BreakerState


def test_closed_breaker_allows_calls():
    breaker = CircuitBreaker()
    assert breaker.can_call("test_tool") is True


def test_breaker_opens_after_failure_threshold():
    breaker = CircuitBreaker(failure_threshold=3)

    breaker.record_failure("test_tool")
    breaker.record_failure("test_tool")
    assert breaker.get_state("test_tool") == BreakerState.CLOSED

    breaker.record_failure("test_tool")
    assert breaker.get_state("test_tool") == BreakerState.OPEN
    assert breaker.can_call("test_tool") is False


def test_success_resets_consecutive_failures():
    breaker = CircuitBreaker(failure_threshold=3)

    breaker.record_failure("test_tool")
    breaker.record_failure("test_tool")
    breaker.record_success("test_tool")

    status = breaker._breakers["test_tool"]
    assert status.failure_count == 0


def test_half_open_allows_only_one_probe(monkeypatch):
    breaker = CircuitBreaker(
        failure_threshold=1,
        cooldown_seconds=10,
    )

    breaker.record_failure("test_tool")
    assert breaker.get_state("test_tool") == BreakerState.OPEN

    monkeypatch.setattr(
        "agent.circuit_breaker.time.monotonic",
        lambda: breaker._breakers["test_tool"].last_failure_time + 11,
    )

    assert breaker.can_call("test_tool") is True
    assert breaker.get_state("test_tool") == BreakerState.HALF_OPEN
    assert breaker.can_call("test_tool") is False

def test_half_open_requires_configured_successful_probes(monkeypatch):
    breaker = CircuitBreaker(
        failure_threshold=1,
        cooldown_seconds=10,
        probe_success_count=2,
    )

    breaker.record_failure("test_tool")

    monkeypatch.setattr(
        "agent.circuit_breaker.time.monotonic",
        lambda: breaker._breakers["test_tool"].last_failure_time + 11,
    )

    assert breaker.can_call("test_tool") is True
    breaker.record_success("test_tool")

    assert breaker.get_state("test_tool") == BreakerState.HALF_OPEN
    assert breaker.can_call("test_tool") is True

    breaker.record_success("test_tool")
    assert breaker.get_state("test_tool") == BreakerState.CLOSED
