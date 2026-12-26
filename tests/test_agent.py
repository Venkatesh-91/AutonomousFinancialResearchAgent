"""
test_agent.py

Tests the ResearchAgent cognitive loop end-to-end using a scripted fake
LLM client and the REAL tool registry with mock tool data.

Tests cover:
    - Planning and execution
    - Tool calling
    - Re-planning
    - Resource limits
    - LLM failures during execution
    - LLM failures during final wrap-up
    - LLM failures during planning
    - LLM failures during re-planning
"""

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import pytest

from agent.core import ResearchAgent
from agent.llm_client import LLMCallFailedError
from tools.tool_registry import build_default_registry


# ---------------------------------------------------------------------- #
# Fake LLM response structures
# ---------------------------------------------------------------------- #

@dataclass
class FakeFunction:
    name: str
    arguments: str


@dataclass
class FakeToolCall:
    id: str
    function: FakeFunction


@dataclass
class FakeMessage:
    content: Optional[str]
    tool_calls: Optional[List[FakeToolCall]] = None


@dataclass
class FakeChoice:
    message: FakeMessage


@dataclass
class FakeUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0


@dataclass
class FakeChatCompletion:
    choices: List[FakeChoice]
    usage: FakeUsage = field(default_factory=FakeUsage)


def make_text_response(text: str) -> FakeChatCompletion:
    return FakeChatCompletion(
        choices=[
            FakeChoice(
                message=FakeMessage(content=text)
            )
        ]
    )


def make_tool_call_response(
    call_id: str,
    name: str,
    args: Dict[str, Any],
) -> FakeChatCompletion:
    return FakeChatCompletion(
        choices=[
            FakeChoice(
                message=FakeMessage(
                    content=None,
                    tool_calls=[
                        FakeToolCall(
                            id=call_id,
                            function=FakeFunction(
                                name=name,
                                arguments=json.dumps(args),
                            ),
                        )
                    ],
                )
            )
        ]
    )


class FakeLLMClient:
    """Returns scripted fake LLM responses in sequence."""

    def __init__(
        self,
        scripted_responses: List[FakeChatCompletion],
    ) -> None:
        self._responses = list(scripted_responses)
        self.calls_made: List[Dict[str, Any]] = []

    def call(
        self,
        messages,
        system=None,
        tool_schemas=None,
        max_tokens=4096,
        model=None,
    ):
        self.calls_made.append(
            {
                "messages": messages,
                "system": system,
                "tool_schemas": tool_schemas,
            }
        )

        if not self._responses:
            raise AssertionError(
                "FakeLLMClient ran out of scripted responses"
            )

        response = self._responses.pop(0)

        if isinstance(response, Exception):
            raise response

        return response

    def get_usage_summary(self) -> Dict[str, Any]:
        return {
            "total_calls": 0,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "total_tokens": 0,
        }


@pytest.fixture
def default_registry():
    return build_default_registry()


# ---------------------------------------------------------------------- #
# Test 1: Complete Microsoft company profile research
# ---------------------------------------------------------------------- #

def test_agent_run_simple_company_profile_query(default_registry):

    scripted = [
        make_text_response(
            json.dumps(["Get Microsoft's company profile"])
        ),

        make_tool_call_response(
            "call_abc123",
            "company_profile",
            {"ticker": "MSFT"},
        ),

        make_text_response(
            "Microsoft Corporation (MSFT) is a Technology sector company "
            "in the Software industry, with a market cap of roughly "
            "$3.1 trillion."
        ),

        make_text_response(
            json.dumps({
                "needs_more_research": False,
                "reason": "Profile is complete.",
                "additional_tasks": [],
            })
        ),
    ]

    fake_llm = FakeLLMClient(scripted)

    agent = ResearchAgent(
        llm_client=fake_llm,
        tool_registry=default_registry,
    )

    result = agent.run(
        "Create a comprehensive profile of Microsoft Corporation",
        max_tool_calls=20,
        time_budget_seconds=300,
        max_replan_cycles=3,
    )

    assert result.plan == ["Get Microsoft's company profile"]

    assert result.tool_calls_made == 1

    tool_call_steps = [
        step for step in result.trace
        if step.step_type == "tool_call"
    ]

    assert len(tool_call_steps) == 1
    assert tool_call_steps[0].detail["tool"] == "company_profile"
    assert tool_call_steps[0].detail["result"]["success"] is True

    assert (
        tool_call_steps[0].detail["result"]["data"]["name"]
        == "Microsoft Corporation"
    )

    assert "Microsoft" in result.final_answer
    assert result.termination_reason == "no_further_tool_calls"

    assert result.replan_cycles_used == 1

    replan_steps = [
        step for step in result.trace
        if step.step_type == "replan_decision"
    ]

    assert len(replan_steps) == 1
    assert replan_steps[0].detail["needs_more_research"] is False

    step_types = [
        step.step_type for step in result.trace
    ]

    assert step_types[0] == "plan"
    assert step_types[-1] == "final_answer"
    assert "tool_call" in step_types
    assert "replan_decision" in step_types

    last_call_messages = fake_llm.calls_made[-1]["messages"]

    tool_messages = [
        message for message in last_call_messages
        if message.get("role") == "tool"
    ]

    assert len(tool_messages) == 1
    assert tool_messages[0]["tool_call_id"] == "call_abc123"


# ---------------------------------------------------------------------- #
# Test 2: Fallback when planning response is not valid JSON
# ---------------------------------------------------------------------- #

def test_agent_falls_back_to_single_task_plan_on_unparseable_plan(
    default_registry,
):

    scripted = [
        make_text_response(
            "Sure, I'll get started on that right away!"
        ),

        make_text_response(
            "Here is a brief summary."
        ),

        make_text_response(
            json.dumps({
                "needs_more_research": False,
                "reason": "done",
                "additional_tasks": [],
            })
        ),
    ]

    fake_llm = FakeLLMClient(scripted)

    agent = ResearchAgent(
        llm_client=fake_llm,
        tool_registry=default_registry,
    )

    result = agent.run(
        "What is Tesla's risk profile?",
        max_replan_cycles=3,
    )

    assert result.plan == [
        "What is Tesla's risk profile?"
    ]

    assert result.final_answer == "Here is a brief summary."


# ---------------------------------------------------------------------- #
# Test 3: Maximum tool-call limit
# ---------------------------------------------------------------------- #

def test_agent_respects_max_tool_calls_limit(default_registry):

    scripted = [
        make_text_response(
            json.dumps(["Look things up repeatedly"])
        )
    ]

    for i in range(5):
        scripted.append(
            make_tool_call_response(
                f"call_{i}",
                "company_profile",
                {"ticker": "MSFT"},
            )
        )

    fake_llm = FakeLLMClient(scripted)

    agent = ResearchAgent(
        llm_client=fake_llm,
        tool_registry=default_registry,
    )

    result = agent.run(
        "Loop forever",
        max_tool_calls=2,
        time_budget_seconds=300,
        max_replan_cycles=0,
    )

    assert result.tool_calls_made <= 2
    assert result.termination_reason == "max_tool_calls_reached"


# ---------------------------------------------------------------------- #
# Test 4: LLM failure during execution
# ---------------------------------------------------------------------- #

def test_agent_handles_llm_failure_during_execution(default_registry):

    fake_llm = FakeLLMClient([
        make_text_response(
            json.dumps(["Research Tesla's risk profile"])
        ),

        LLMCallFailedError(
            "Groq API unavailable"
        ),
    ])

    agent = ResearchAgent(
        llm_client=fake_llm,
        tool_registry=default_registry,
    )

    result = agent.run(
        "Research Tesla's risk profile"
    )

    assert result.termination_reason == "llm_failure"
    assert result.final_answer is not None
    assert len(agent.error_handler.get_events()) >= 1


# ---------------------------------------------------------------------- #
# Test 5: LLM failure during final wrap-up
# ---------------------------------------------------------------------- #

def test_agent_handles_llm_failure_during_final_wrap_up(default_registry):

    fake_llm = FakeLLMClient([
        make_text_response(
            json.dumps(["Look up Microsoft's company profile"])
        ),

        make_tool_call_response(
            "call_001",
            "company_profile",
            {"ticker": "MSFT"},
        ),

        LLMCallFailedError(
            "Groq API unavailable during wrap-up"
        ),
    ])

    agent = ResearchAgent(
        llm_client=fake_llm,
        tool_registry=default_registry,
    )

    result = agent.run(
        "Research Microsoft",
        max_tool_calls=1,
        max_replan_cycles=0,
    )

    assert result.final_answer is not None

    assert "resource limit" in result.final_answer.lower()
    assert "findings collected" in result.final_answer.lower()

    assert len(agent.error_handler.get_events()) >= 1


# ---------------------------------------------------------------------- #
# Test 6: LLM failure during planning
# ---------------------------------------------------------------------- #

def test_agent_handles_llm_failure_during_planning(default_registry):

    query = "Research Tesla's risk profile"

    fake_llm = FakeLLMClient([
        LLMCallFailedError(
            "Groq API unavailable during planning"
        ),

        make_text_response(
            "Tesla research findings."
        ),
    ])

    agent = ResearchAgent(
        llm_client=fake_llm,
        tool_registry=default_registry,
    )

    result = agent.run(
        query,
        max_replan_cycles=0,
    )

    assert result.plan == [query]

    assert result.final_answer == "Tesla research findings."

    assert len(agent.error_handler.get_events()) >= 1


# ---------------------------------------------------------------------- #
# Test 7: LLM failure during re-planning
# ---------------------------------------------------------------------- #

def test_agent_handles_llm_failure_during_replanning(default_registry):

    fake_llm = FakeLLMClient([
        make_text_response(
            json.dumps(["Research Tesla's risk profile"])
        ),

        make_text_response(
            "Tesla research findings collected."
        ),

        LLMCallFailedError(
            "Groq API unavailable during replanning"
        ),
    ])

    agent = ResearchAgent(
        llm_client=fake_llm,
        tool_registry=default_registry,
    )

    result = agent.run(
        "Research Tesla",
        max_tool_calls=10,
        max_replan_cycles=1,
    )

    assert result.termination_reason == "llm_failure"

    assert (
        result.final_answer
        == "Tesla research findings collected."
    )

    assert len(agent.error_handler.get_events()) >= 1

    assert any(
        step.step_type == "llm_error"
        and step.detail.get("stage") == "replanning"
        for step in result.trace
    )


# Note:
# Context-budget management tests are maintained in tests/test_memory.py.
