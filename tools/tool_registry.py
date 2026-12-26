
"""
tool_registry.py

Central tool registry for the Autonomous Financial Research Agent.

Responsibilities:
  1. Tool metadata and JSON schemas.
  2. Tool dispatch and fallback chains.
  3. Input validation.
  4. Uniform ToolResult envelopes.
  5. Timeout handling and execution logging.
"""

from __future__ import annotations

import json
import logging
import time
from concurrent.futures import (
    ThreadPoolExecutor,
    TimeoutError as FutureTimeoutError,
)
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

SCHEMA_DIR = Path(__file__).parent / "schemas"


class ToolValidationError(Exception):
    """Raised when tool arguments don't match the registered schema."""


class ToolNotFoundError(Exception):
    """Raised when a requested tool is not registered."""


@dataclass
class ToolResult:
    """Uniform result envelope for every tool call."""

    success: bool
    data: Any
    source_name: str
    source_tier: int
    retrieved_at: str
    fallback_used: bool = False
    error: Optional[str] = None
    latency_ms: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "success": self.success,
            "data": self.data,
            "source_name": self.source_name,
            "source_tier": self.source_tier,
            "retrieved_at": self.retrieved_at,
            "fallback_used": self.fallback_used,
            "error": self.error,
            "latency_ms": self.latency_ms,
        }


@dataclass
class RegisteredTool:
    """A registered tool with its implementation and fallback."""

    name: str
    schema: Dict[str, Any]
    implementation: Callable[..., ToolResult]
    fallback: Optional["RegisteredTool"] = None


class ToolRegistry:
    """
    Central catalog of tools available to the research agent.

    Each tool attempt has a configurable execution timeout.
    Failed or timed-out tools trigger their registered fallback.
    """

    def __init__(self, timeout_seconds: float = 10.0) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than zero.")

        self.timeout_seconds = timeout_seconds
        self._tools: Dict[str, RegisteredTool] = {}
        self._call_log: List[Dict[str, Any]] = []

    # ------------------------------------------------------------------ #
    # Registration
    # ------------------------------------------------------------------ #

    def register(
        self,
        name: str,
        schema: Dict[str, Any],
        implementation: Callable[..., ToolResult],
        fallback_of: Optional[str] = None,
    ) -> None:
        """Register a tool or attach it to an existing fallback chain."""

        entry = RegisteredTool(
            name=name,
            schema=schema,
            implementation=implementation,
        )

        if fallback_of:
            if fallback_of not in self._tools:
                raise ToolNotFoundError(
                    f"Cannot attach fallback '{name}': primary tool "
                    f"'{fallback_of}' is not registered yet."
                )

            node = self._tools[fallback_of]

            while node.fallback is not None:
                node = node.fallback

            node.fallback = entry
        else:
            self._tools[name] = entry

    def load_schema_from_file(self, tool_name: str) -> Dict[str, Any]:
        """Load a tool schema from its JSON file."""

        path = SCHEMA_DIR / f"{tool_name}.json"

        if not path.exists():
            raise FileNotFoundError(
                f"No schema file found for tool '{tool_name}' at {path}"
            )

        with open(path, "r", encoding="utf-8") as file:
            return json.load(file)

    # ------------------------------------------------------------------ #
    # Introspection
    # ------------------------------------------------------------------ #

    def get_tool_definitions(self) -> List[Dict[str, Any]]:
        """Return schemas for primary tools only."""

        return [entry.schema for entry in self._tools.values()]

    def list_tool_names(self) -> List[str]:
        return list(self._tools.keys())

    # ------------------------------------------------------------------ #
    # Validation
    # ------------------------------------------------------------------ #

    def validate_arguments(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Validate and clean tool arguments against the JSON schema."""

        tool = self._tools.get(tool_name)

        if tool is None:
            raise ToolNotFoundError(
                f"Unknown tool: '{tool_name}'"
            )

        params_schema = tool.schema.get("parameters", {})
        properties = params_schema.get("properties", {})
        required = params_schema.get("required", [])

        missing = [
            field for field in required
            if field not in arguments
        ]

        if missing:
            raise ToolValidationError(
                f"Tool '{tool_name}' call is missing required "
                f"argument(s): {missing}"
            )

        type_map = {
            "string": str,
            "integer": int,
            "number": (int, float),
            "boolean": bool,
            "array": list,
            "object": dict,
        }

        cleaned: Dict[str, Any] = {}

        for key, value in arguments.items():

            if key not in properties:
                logger.warning(
                    "Tool '%s' received unrecognized argument '%s'. "
                    "Dropping it.",
                    tool_name,
                    key,
                )
                continue

            declared_type = properties[key].get("type")

            allowed_type_names = (
                declared_type
                if isinstance(declared_type, list)
                else [declared_type]
            )

            if value is None:
                if "null" not in allowed_type_names:
                    raise ToolValidationError(
                        f"Tool '{tool_name}' argument '{key}' was null, "
                        "but this field's schema does not allow null."
                    )

                continue

            non_null_type_names = [
                item for item in allowed_type_names
                if item != "null"
            ]

            expected_types = tuple(
                type_map[item]
                for item in non_null_type_names
                if item in type_map
            )

            # bool is a subclass of int in Python.
            if (
                expected_types
                and isinstance(value, bool)
                and int in expected_types
                and bool not in expected_types
            ):
                raise ToolValidationError(
                    f"Tool '{tool_name}' argument '{key}' expected "
                    f"type '{declared_type}' but got bool"
                )

            if expected_types and not isinstance(value, expected_types):
                raise ToolValidationError(
                    f"Tool '{tool_name}' argument '{key}' expected "
                    f"type '{declared_type}' but got "
                    f"{type(value).__name__}"
                )

            enum = properties[key].get("enum")

            if enum and value not in enum:
                raise ToolValidationError(
                    f"Tool '{tool_name}' argument '{key}'={value!r} "
                    f"is not one of the allowed values: {enum}"
                )

            cleaned[key] = value

        return cleaned
    @staticmethod
    def _is_empty_response(data: Any) -> bool:
        """Return True when a tool response contains no useful data."""

        if data is None:
            return True

        if isinstance(data, str):
            return not data.strip()

        if isinstance(data, (dict, list, tuple, set)):
            return len(data) == 0

        return False
    # ------------------------------------------------------------------ #
    # Dispatch
    # ------------------------------------------------------------------ #

    def dispatch(
        self,
        tool_name: str,
        *,
        skip_primary: bool = False,
        **arguments: Any,
    ) -> ToolResult:
        """
        Execute a tool with a timeout.

        On failure or timeout, automatically try the next fallback.

        Each attempt is recorded in the call log.
        """

        tool = self._tools.get(tool_name)

        if tool is None:
            raise ToolNotFoundError(
                f"Unknown tool: '{tool_name}'"
            )

        arguments = self.validate_arguments(tool_name, arguments)

        node: Optional[RegisteredTool] = (
            tool.fallback if skip_primary else tool
        )

        if node is None:
            return ToolResult(
                success=False,
                data=None,
                source_name=tool_name,
                source_tier=5,
                retrieved_at=datetime.now(timezone.utc).isoformat(),
                fallback_used=False,
                error=(
                    f"No fallback is registered for tool '{tool_name}'."
                ),
            )

        attempt = 0
        last_result: Optional[ToolResult] = None

        while node is not None:

            attempt += 1
            start = time.perf_counter()

            executor = ThreadPoolExecutor(max_workers=1)

            try:
                future = executor.submit(
                    node.implementation,
                    **arguments,
                )

                result = future.result(
                    timeout=self.timeout_seconds
                )

                result.latency_ms = round(
                    (time.perf_counter() - start) * 1000,
                    2,
                )

                result.fallback_used = (
                    skip_primary or attempt > 1
                )

            except FutureTimeoutError:
                elapsed_ms = round(
                    (time.perf_counter() - start) * 1000,
                    2,
                )

                result = ToolResult(
                    success=False,
                    data=None,
                    source_name=node.name,
                    source_tier=5,
                    retrieved_at=datetime.now(timezone.utc).isoformat(),
                    fallback_used=(
                        skip_primary or attempt > 1
                    ),
                    error=(
                        f"Tool '{node.name}' timed out after "
                        f"{self.timeout_seconds} seconds."
                    ),
                    latency_ms=elapsed_ms,
                )

                logger.warning(
                    "Tool '%s' timed out after %.2f seconds.",
                    node.name,
                    self.timeout_seconds,
                )

            except Exception as exc:
                result = ToolResult(
                    success=False,
                    data=None,
                    source_name=node.name,
                    source_tier=5,
                    retrieved_at=datetime.now(timezone.utc).isoformat(),
                    fallback_used=(
                        skip_primary or attempt > 1
                    ),
                    error=str(exc),
                    latency_ms=round(
                        (time.perf_counter() - start) * 1000,
                        2,
                    ),
                )

                logger.exception(
                    "Tool '%s' execution failed.",
                    node.name,
                )

            finally:
                # Do not wait for a timed-out worker.
                # Python cannot forcibly terminate a running thread.
                executor.shutdown(
                    wait=False,
                    cancel_futures=True,
                )
            # Treat empty successful responses as failures.
            # This allows the fallback tool to execute.
            if result.success and self._is_empty_response(result.data):
                result.success = False
                result.error = (
                    f"Tool '{node.name}' returned an empty response."
                )

                logger.warning(
                    "Tool '%s' returned an empty response. "
                    "Trying fallback if available.",
                    node.name,
                )
            self._call_log.append(
                {
                    "tool_name": node.name,
                    "requested_tool": tool_name,
                    "attempt": attempt,
                    "arguments": arguments,
                    "result": result.to_dict(),
                }
            )

            last_result = result

            if result.success:
                return result

            # Try the next fallback on failure or timeout.
            node = node.fallback

        return last_result  # type: ignore[return-value]

    # ------------------------------------------------------------------ #
    # Logging
    # ------------------------------------------------------------------ #

    def get_call_log(self) -> List[Dict[str, Any]]:
        return list(self._call_log)


# ---------------------------------------------------------------------- #
# Default registry
# ---------------------------------------------------------------------- #

def build_default_registry() -> ToolRegistry:
    """
    Build the registry with all project tools.

    Real API-backed tools use mock implementations as fallbacks.
    """

    from tools import (
        sec_edgar,
        sec_edgar_mock,
        financial_api,
        financial_api_mock,
        web_search,
        web_search_mock,
        news_sentiment,
        news_sentiment_mock,
        earnings,
        earnings_mock,
        company_profile,
        company_profile_mock,
        peer_comparison,
        peer_comparison_mock,
        calculator,
        fact_checker,
        fact_checker_mock,
        report_gen,
        vector_db_search,
        vector_db_store,
    )

    registry = ToolRegistry()

    real_tools_with_fallback = {
        "sec_filing_search": (sec_edgar, sec_edgar_mock),
        "financial_data_api": (financial_api, financial_api_mock),
        "web_search": (web_search, web_search_mock),
        "news_sentiment": (news_sentiment, news_sentiment_mock),
        "earnings_transcript": (earnings, earnings_mock),
        "company_profile": (company_profile, company_profile_mock),
        "peer_comparison": (peer_comparison, peer_comparison_mock),
        "fact_checker": (fact_checker, fact_checker_mock),
    }

    for tool_name, (real_module, mock_module) in (
        real_tools_with_fallback.items()
    ):
        schema = registry.load_schema_from_file(tool_name)

        registry.register(
            tool_name,
            schema,
            real_module.run,
        )

        registry.register(
            tool_name,
            schema,
            mock_module.run,
            fallback_of=tool_name,
        )

    fully_real_no_mock_tools = {
        "calculation_engine": calculator,
        "report_generator": report_gen,
    }

    for tool_name, module in fully_real_no_mock_tools.items():
        schema = registry.load_schema_from_file(tool_name)

        registry.register(
            tool_name,
            schema,
            module.run,
        )

    memory_tools = {
        "vector_db_search": vector_db_search,
        "vector_db_store": vector_db_store,
    }

    for tool_name, module in memory_tools.items():
        schema = registry.load_schema_from_file(tool_name)

        registry.register(
            tool_name,
            schema,
            module.run,
        )

    return registry
