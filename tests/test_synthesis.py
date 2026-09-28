"""
test_synthesis.py

Tests for Day 8's synthesis engine: source-tier conflict resolution,
quantitative triangulation, sentiment-fact alignment, hypothesis
generation, and fact extraction from a realistic agent trace. All fully
local -- no network, no LLM calls.
"""

from __future__ import annotations

from synthesis.conflict_resolver import ConflictResolver, Fact
from synthesis.engine import SynthesisEngine, extract_facts_from_trace
from synthesis.narrative import NarrativeThreader


# ---------------------------------------------------------------------- #
# ConflictResolver: basic resolution paths
# ---------------------------------------------------------------------- #
def test_single_source_fact_is_not_a_conflict():
    resolver = ConflictResolver()
    facts = [Fact("AAPL", "revenue_usd", 391_035_000_000, "Yahoo Finance", 2, "2025-01-01T00:00:00Z")]

    resolved = resolver.resolve(facts)

    assert len(resolved) == 1
    assert resolved[0].conflict_detected is False
    assert resolved[0].resolution_method == "single_source"
    assert resolved[0].chosen_value == 391_035_000_000


def test_multiple_sources_agreeing_is_not_a_conflict():
    resolver = ConflictResolver()
    facts = [
        Fact("AAPL", "revenue_usd", 391_035_000_000, "Yahoo Finance", 2, "2025-01-01T00:00:00Z"),
        Fact("AAPL", "revenue_usd", 391_035_000_000, "SEC 10-K", 1, "2025-01-01T00:00:00Z"),
    ]

    resolved = resolver.resolve(facts)

    assert resolved[0].conflict_detected is False
    assert resolved[0].chosen_value == 391_035_000_000


def test_disagreement_applies_highest_tier_rule():
    resolver = ConflictResolver()
    facts = [
        Fact("AAPL", "revenue_usd", 380_000_000_000, "Random web article", 5, "2025-01-01T00:00:00Z"),
        Fact("AAPL", "revenue_usd", 391_035_000_000, "SEC 10-K", 1, "2025-01-01T00:00:00Z"),
    ]

    resolved = resolver.resolve(facts)

    assert resolved[0].conflict_detected is True
    assert resolved[0].resolution_method == "highest_tier"
    assert resolved[0].chosen_value == 391_035_000_000
    assert resolved[0].chosen_source == "SEC 10-K"


def test_temporal_precedence_prefers_newer_equal_or_higher_tier_source():
    resolver = ConflictResolver()
    facts = [
        Fact("AAPL", "revenue_usd", 380_000_000_000, "SEC 10-K (original)", 1, "2024-01-01T00:00:00Z"),
        Fact("AAPL", "revenue_usd", 385_000_000_000, "SEC 10-K/A (restated)", 1, "2024-06-01T00:00:00Z"),
    ]

    resolved = resolver.resolve(facts)

    assert resolved[0].conflict_detected is True
    assert resolved[0].resolution_method == "temporal_precedence"
    assert resolved[0].chosen_value == 385_000_000_000


# ---------------------------------------------------------------------- #
# ConflictResolver: quantitative triangulation
# ---------------------------------------------------------------------- #
def test_triangulation_uses_agreeing_pair_when_two_of_three_agree():
    resolver = ConflictResolver(triangulation_tolerance=0.02)
    facts = [
        Fact("AAPL", "revenue_usd", 100.0, "Source A", 2, "2025-01-01T00:00:00Z"),
        Fact("AAPL", "revenue_usd", 100.5, "Source B", 3, "2025-01-01T00:00:00Z"),
        Fact("AAPL", "revenue_usd", 150.0, "Source C", 4, "2025-01-01T00:00:00Z"),
    ]

    resolved = resolver.resolve(facts)

    assert resolved[0].resolution_method == "triangulated_agreement"
    assert resolved[0].conflict_detected is True
    assert 100.0 <= resolved[0].chosen_value <= 100.5


def test_triangulation_falls_through_to_highest_tier_when_no_pair_agrees():
    resolver = ConflictResolver(triangulation_tolerance=0.02)
    facts = [
        Fact("AAPL", "revenue_usd", 100.0, "Source A", 3, "2025-01-01T00:00:00Z"),
        Fact("AAPL", "revenue_usd", 150.0, "Source B", 1, "2025-01-01T00:00:00Z"),
        Fact("AAPL", "revenue_usd", 200.0, "Source C", 4, "2025-01-01T00:00:00Z"),
    ]

    resolved = resolver.resolve(facts)

    # No two values are within 2% of each other -- should fall back to
    # the highest-tier source (Source B, tier 1).
    assert resolved[0].resolution_method == "highest_tier"
    assert resolved[0].chosen_value == 150.0


# ---------------------------------------------------------------------- #
# NarrativeThreader: sectioning and sentiment-fact alignment
# ---------------------------------------------------------------------- #
def test_build_sections_classifies_facts_correctly():
    resolver = ConflictResolver()
    facts = [
        Fact("AAPL", "revenue_usd", 100, "A", 1, "2025-01-01T00:00:00Z"),
        Fact("AAPL", "news_sentiment_score", 0.5, "B", 4, "2025-01-01T00:00:00Z"),
        Fact("AAPL", "insider_selling_flag", 1, "C", 1, "2025-01-01T00:00:00Z"),
        Fact("AAPL", "some_unclassified_metric", "x", "D", 2, "2025-01-01T00:00:00Z"),
    ]
    resolved = resolver.resolve(facts)

    sections = NarrativeThreader().build_sections(resolved)

    assert len(sections.financial) == 1
    assert len(sections.sentiment) == 1
    assert len(sections.risk) == 1
    assert len(sections.other) == 1


def test_sentiment_fact_alignment_flags_divergence():
    """The Challenge 5 scenario: positive sentiment language alongside
    negative growth (or here, the mirror case -- negative sentiment
    alongside positive growth, matching Palantir's setup: news says
    struggling, financials show strong growth)."""
    resolver = ConflictResolver()
    facts = [
        Fact("PLTR", "news_sentiment_score", -0.4, "News Sentiment", 4, "2025-01-01T00:00:00Z"),
        Fact("PLTR", "revenue_growth_pct", 25.0, "Peer Comparison", 2, "2025-01-01T00:00:00Z"),
    ]
    resolved = resolver.resolve(facts)

    threader = NarrativeThreader()
    divergences = threader.check_sentiment_fact_alignment(resolved)

    assert len(divergences) == 1
    assert divergences[0]["entity"] == "PLTR"
    assert divergences[0]["sentiment_value"] == -0.4
    assert divergences[0]["growth_value"] == 25.0


def test_sentiment_fact_alignment_no_flag_when_aligned():
    resolver = ConflictResolver()
    facts = [
        Fact("AAPL", "news_sentiment_score", 0.4, "News Sentiment", 4, "2025-01-01T00:00:00Z"),
        Fact("AAPL", "revenue_growth_pct", 15.0, "Peer Comparison", 2, "2025-01-01T00:00:00Z"),
    ]
    resolved = resolver.resolve(facts)

    divergences = NarrativeThreader().check_sentiment_fact_alignment(resolved)
    assert divergences == []


# ---------------------------------------------------------------------- #
# SynthesisEngine: end-to-end, including hypothesis generation
# ---------------------------------------------------------------------- #
def test_synthesis_engine_produces_hypothesis_for_sentiment_divergence():
    engine = SynthesisEngine()
    facts = [
        Fact("PLTR", "news_sentiment_score", -0.5, "News Sentiment", 4, "2025-01-01T00:00:00Z"),
        Fact("PLTR", "revenue_growth_pct", 30.0, "Peer Comparison", 2, "2025-01-01T00:00:00Z"),
    ]

    result = engine.synthesize(facts)

    assert len(result.hypotheses) >= 1
    assert any("PLTR" == h.entity for h in result.hypotheses)
    assert "diverges" in result.markdown or "Hypotheses" in result.markdown


def test_synthesis_engine_markdown_includes_conflict_flag():
    engine = SynthesisEngine()
    facts = [
        Fact("AAPL", "revenue_usd", 380_000_000_000, "Random web article", 5, "2025-01-01T00:00:00Z"),
        Fact("AAPL", "revenue_usd", 391_035_000_000, "SEC 10-K", 1, "2025-01-01T00:00:00Z"),
    ]

    result = engine.synthesize(facts)

    assert len(result.conflicts) == 1
    assert "conflict resolved" in result.markdown


# ---------------------------------------------------------------------- #
# extract_facts_from_trace: realistic tool-result shapes
# ---------------------------------------------------------------------- #
class _FakeTraceStep:
    """Mimics agent/core.py's TraceStep without importing agent (keeps
    this test module's dependencies minimal)."""

    def __init__(self, step_type, detail):
        self.step_type = step_type
        self.detail = detail


def test_extract_facts_from_trace_parses_financial_data_api_result():
    trace = [
        _FakeTraceStep(
            "tool_call",
            {
                "tool": "financial_data_api",
                "args": {"ticker": "AAPL", "statement_type": "income_statement"},
                "result": {
                    "success": True,
                    "source_name": "Yahoo Finance (yfinance)",
                    "source_tier": 2,
                    "retrieved_at": "2025-01-01T00:00:00Z",
                    "data": {
                        "ticker": "AAPL",
                        "revenue_usd": 391_035_000_000,
                        "operating_margin_pct": 31.5,
                    },
                },
            },
        )
    ]

    facts = extract_facts_from_trace(trace)

    assert len(facts) == 2
    metrics = {f.metric for f in facts}
    assert "revenue_usd" in metrics
    assert "operating_margin_pct" in metrics
    assert all(f.entity == "AAPL" for f in facts)


def test_extract_facts_from_trace_skips_failed_tool_calls():
    trace = [
        _FakeTraceStep(
            "tool_call",
            {
                "tool": "financial_data_api",
                "args": {},
                "result": {"success": False, "error": "not found"},
            },
        )
    ]
    assert extract_facts_from_trace(trace) == []


def test_extract_facts_from_trace_skips_unknown_tools_gracefully():
    trace = [
        _FakeTraceStep(
            "tool_call",
            {
                "tool": "some_tool_with_no_extractor",
                "args": {},
                "result": {"success": True, "data": {"whatever": 1}},
            },
        )
    ]
    assert extract_facts_from_trace(trace) == []


def test_extract_facts_from_trace_ignores_non_tool_call_steps():
    trace = [_FakeTraceStep("plan", {"tasks": ["do something"]})]
    assert extract_facts_from_trace(trace) == []


def test_synthesize_from_trace_end_to_end():
    """Simulates a Challenge-5-like run: financial data shows strong
    growth, news sentiment is negative -- synthesis should flag this."""
    trace = [
        _FakeTraceStep(
            "tool_call",
            {
                "tool": "peer_comparison",
                "args": {"ticker": "PLTR"},
                "result": {
                    "success": True,
                    "source_name": "Peer Comparison",
                    "source_tier": 2,
                    "retrieved_at": "2025-01-01T00:00:00Z",
                    "data": {
                        "ticker": "PLTR",
                        "comparison": {"PLTR": {"revenue_growth_pct": 30.0}},
                    },
                },
            },
        ),
        _FakeTraceStep(
            "tool_call",
            {
                "tool": "news_sentiment",
                "args": {"query": "Palantir"},
                "result": {
                    "success": True,
                    "source_name": "News Sentiment",
                    "source_tier": 4,
                    "retrieved_at": "2025-01-01T00:00:00Z",
                    "data": {"overall_sentiment_score": -0.5},
                },
            },
        ),
    ]

    engine = SynthesisEngine()
    result = engine.synthesize_from_trace(trace, default_entity="PLTR")

    assert len(result.hypotheses) >= 1
    assert any(h.entity == "PLTR" for h in result.hypotheses)
