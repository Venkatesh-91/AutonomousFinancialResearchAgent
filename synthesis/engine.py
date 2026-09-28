"""
engine.py

Top-level synthesis engine: takes the raw tool-call results from a
completed research run and turns them into resolved facts, flagged
conflicts, a threaded narrative, and testable hypotheses.

This module owns `extract_facts_from_trace`, which is the bridge between
"whatever a tool happened to return" (each tool's `data` dict has its own
shape) and the uniform `Fact` objects conflict_resolver.py and
narrative.py operate on. Adding support for a new tool's data shape here
is the only change needed to bring it into synthesis -- the resolution
and narrative logic never needs to know which tool a fact came from.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from synthesis.conflict_resolver import ConflictResolver, Fact, ResolvedFact
from synthesis.narrative import Hypothesis, NarrativeSections, NarrativeThreader


@dataclass
class SynthesisResult:
    resolved_facts: List[ResolvedFact]
    conflicts: List[ResolvedFact]
    sections: NarrativeSections
    hypotheses: List[Hypothesis]
    markdown: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "resolved_facts": [f.to_dict() for f in self.resolved_facts],
            "conflicts": [f.to_dict() for f in self.conflicts],
            "sections": self.sections.to_dict(),
            "hypotheses": [h.to_dict() for h in self.hypotheses],
            "markdown": self.markdown,
        }


# ---------------------------------------------------------------------- #
# Fact extraction: maps each known tool's result `data` shape into Fact
# objects. A tool result missing an expected field is skipped for that
# field only -- extraction is best-effort and never raises, since a
# synthesis failure should never take down an otherwise-successful run.
# ---------------------------------------------------------------------- #
def _extract_from_financial_data_api(entity: str, data: Dict[str, Any], tier: int, source: str, ts: str) -> List[Fact]:
    facts = []
    field_map = {
        "revenue_usd": "revenue_usd",
        "net_income_usd": "net_income_usd",
        "operating_margin_pct": "operating_margin_pct",
        "total_assets_usd": "total_assets_usd",
        "total_liabilities_usd": "total_liabilities_usd",
        "operating_cash_flow_usd": "operating_cash_flow_usd",
        "free_cash_flow_usd": "free_cash_flow_usd",
        "pe_ratio_ttm": "pe_ratio_ttm",
        "return_on_equity_pct": "return_on_equity_pct",
    }
    for data_key, metric_name in field_map.items():
        value = data.get(data_key)
        if value is not None:
            facts.append(Fact(entity, metric_name, value, source, tier, ts, raw=data))
    return facts


def _extract_from_company_profile(entity: str, data: Dict[str, Any], tier: int, source: str, ts: str) -> List[Fact]:
    facts = []
    if data.get("market_cap_usd") is not None:
        facts.append(Fact(entity, "market_cap_usd", data["market_cap_usd"], source, tier, ts, raw=data))
    return facts


def _extract_from_news_sentiment(entity: str, data: Dict[str, Any], tier: int, source: str, ts: str) -> List[Fact]:
    facts = []
    if data.get("overall_sentiment_score") is not None:
        facts.append(
            Fact(entity, "news_sentiment_score", data["overall_sentiment_score"], source, tier, ts, raw=data)
        )
    return facts


def _extract_from_peer_comparison(entity: str, data: Dict[str, Any], tier: int, source: str, ts: str) -> List[Fact]:
    facts = []
    comparison = data.get("comparison", {})
    own = comparison.get(entity)
    if own and own.get("revenue_growth_pct") is not None:
        facts.append(Fact(entity, "revenue_growth_pct", own["revenue_growth_pct"], source, tier, ts, raw=data))
    return facts


_EXTRACTORS = {
    "financial_data_api": _extract_from_financial_data_api,
    "company_profile": _extract_from_company_profile,
    "news_sentiment": _extract_from_news_sentiment,
    "peer_comparison": _extract_from_peer_comparison,
}


def extract_facts_from_trace(trace: List[Any], default_entity: Optional[str] = None) -> List[Fact]:
    """
    Parse an AgentRunResult's trace (a list of TraceStep-like objects with
    `.step_type` and `.detail`) into a list of Fact objects, using each
    tool's known result shape. Tools with no registered extractor, or
    failed tool calls, are silently skipped -- this is best-effort
    enrichment, not a required step.

    `default_entity` is used when a tool result doesn't carry its own
    ticker (falls back to whatever the caller knows the run was about).
    """
    facts: List[Fact] = []

    for step in trace:
        step_type = getattr(step, "step_type", None) or step.get("step_type")
        detail = getattr(step, "detail", None) or step.get("detail")
        if step_type != "tool_call":
            continue

        tool_name = detail.get("tool")
        result = detail.get("result", {})
        if not result.get("success"):
            continue

        data = result.get("data") or {}
        extractor = _EXTRACTORS.get(tool_name)
        if extractor is None:
            continue

        entity = data.get("ticker") or default_entity or "UNKNOWN"
        source_name = result.get("source_name", tool_name)
        source_tier = result.get("source_tier", 5)
        retrieved_at = result.get("retrieved_at", "")

        try:
            facts.extend(extractor(entity, data, source_tier, source_name, retrieved_at))
        except Exception:  # noqa: BLE001 -- extraction is best-effort
            continue

    return facts


class SynthesisEngine:
    """
    Usage:
        engine = SynthesisEngine()
        result = engine.synthesize(facts)
        # or, directly from a completed run:
        result = engine.synthesize_from_trace(agent_run_result.trace, default_entity="AAPL")
    """

    def __init__(self, conflict_resolver: Optional[ConflictResolver] = None) -> None:
        self.conflict_resolver = conflict_resolver or ConflictResolver()
        self.narrative_threader = NarrativeThreader()

    def synthesize(self, facts: List[Fact]) -> SynthesisResult:
        resolved = self.conflict_resolver.resolve(facts)
        conflicts = [r for r in resolved if r.conflict_detected]
        sections = self.narrative_threader.build_sections(resolved)
        hypotheses = self.narrative_threader.generate_hypotheses(resolved, sections)
        markdown = self.narrative_threader.to_markdown(sections, hypotheses)

        return SynthesisResult(
            resolved_facts=resolved,
            conflicts=conflicts,
            sections=sections,
            hypotheses=hypotheses,
            markdown=markdown,
        )

    def synthesize_from_trace(self, trace: List[Any], default_entity: Optional[str] = None) -> SynthesisResult:
        facts = extract_facts_from_trace(trace, default_entity=default_entity)
        return self.synthesize(facts)
