import pytest

from agent.error_handler import (
    ErrorHandler,
    ErrorCategory,
    RecoveryAction,
)


def test_api_unavailable_uses_fallback():
    handler = ErrorHandler()

    event = handler.handle_tool_failure(
        tool_name="sec_filing_search",
        error_message="HTTP 503 service unavailable",
        fallback_available=True,
    )

    assert event.category == ErrorCategory.TOOL_API_UNAVAILABLE
    assert event.recovery_action == RecoveryAction.USE_FALLBACK


def test_rate_limit_recommends_retry():
    handler = ErrorHandler()

    event = handler.handle_tool_failure(
        tool_name="market_data",
        error_message="429 rate limit exceeded",
    )

    assert event.category == ErrorCategory.TOOL_RATE_LIMIT
    assert event.recovery_action == RecoveryAction.RETRY


def test_timeout_is_classified():
    handler = ErrorHandler()

    event = handler.handle_tool_failure(
        tool_name="web_search",
        error_message="Request timed out",
    )

    assert event.category == ErrorCategory.TOOL_TIMEOUT
    assert event.recovery_action == RecoveryAction.RETRY


def test_auth_failure_without_fallback_skips():
    handler = ErrorHandler()

    event = handler.handle_tool_failure(
        tool_name="sec_filing_search",
        error_message="401 unauthorized API key",
        fallback_available=False,
    )

    assert event.category == ErrorCategory.TOOL_AUTH_FAILURE
    assert event.recovery_action == RecoveryAction.SKIP_AND_CONTINUE
    
def test_mark_recovered_updates_event():
    handler = ErrorHandler()

    event = handler.handle_tool_failure(
        tool_name="market_data",
        error_message="HTTP 503 unavailable",
        fallback_available=True,
    )

    handler.mark_recovered(event)

    assert event.recovered is True


def test_error_statistics_are_correct():
    handler = ErrorHandler()

    event1 = handler.handle_tool_failure(
        tool_name="market_data",
        error_message="HTTP 503 unavailable",
    )

    event2 = handler.handle_tool_failure(
        tool_name="web_search",
        error_message="429 rate limit exceeded",
    )

    handler.mark_recovered(event1)

    stats = handler.get_stats()

    assert stats["total_errors"] == 2
    assert stats["recovered_errors"] == 1
    assert stats["error_recovery_rate"] == 0.5
    assert stats["by_category"]["tool_api_unavailable"] == 1
    assert stats["by_category"]["tool_rate_limit"] == 1


def test_clear_removes_all_events():
    handler = ErrorHandler()

    handler.handle_tool_failure(
        tool_name="market_data",
        error_message="HTTP 503 unavailable",
    )

    handler.clear()

    assert handler.get_events() == []
    assert handler.get_stats()["total_errors"] == 0