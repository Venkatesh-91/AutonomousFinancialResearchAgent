"""
narrative.py

Narrative threading and hypothesis generation, per architecture_
specification.md Section 6 and the project brief's Section A6.4.

Two things this module does that a plain list of resolved facts doesn't:
  1. Groups facts into analyst-style sections (financial / sentiment /
     risk / other) rather than leaving them as an undifferentiated list.
  2. Checks for "Sentiment-Fact Alignment" (Section A6.4): if qualitative
     sentiment and quantitative financial trend point in different
     directions for the same entity, that divergence is itself a finding
     worth surfacing -- not something to silently average away.

The output also includes a `hypotheses` section, per the course lesson
that "the most valuable research output is not a collection of facts but
a set of testable hypotheses" -- each flagged conflict or sentiment/fact
divergence becomes an explicit, falsifiable hypothesis rather than just an
unexplained data point.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from synthesis.conflict_resolver import ResolvedFact

# Lightweight keyword-based section classification. Not exhaustive --
# unmatched metrics land in "other" rather than being dropped.
_FINANCIAL_KEYWORDS = (
    "revenue", "income", "margin", "assets", "liabilities", "equity",
    "cash_flow", "eps", "pe_ratio", "market_cap", "growth",
)
_SENTIMENT_KEYWORDS = ("sentiment",)
_RISK_KEYWORDS = ("risk", "litigation", "insider", "going_concern", "covenant")


def _classify_metric(metric: str) -> str:
    lowered = metric.lower()
    if any(kw in lowered for kw in _SENTIMENT_KEYWORDS):
        return "sentiment"
    if any(kw in lowered for kw in _RISK_KEYWORDS):
        return "risk"
    if any(kw in lowered for kw in _FINANCIAL_KEYWORDS):
        return "financial"
    return "other"


@dataclass
class Hypothesis:
    """A testable, falsifiable statement generated from a conflict or divergence."""

    entity: str
    statement: str
    supporting_evidence: List[str]
    would_be_falsified_by: str

    def to_dict(self) -> Dict[str, object]:
        return {
            "entity": self.entity,
            "statement": self.statement,
            "supporting_evidence": self.supporting_evidence,
            "would_be_falsified_by": self.would_be_falsified_by,
        }


@dataclass
class NarrativeSections:
    financial: List[ResolvedFact] = field(default_factory=list)
    sentiment: List[ResolvedFact] = field(default_factory=list)
    risk: List[ResolvedFact] = field(default_factory=list)
    other: List[ResolvedFact] = field(default_factory=list)

    def to_dict(self) -> Dict[str, List[Dict[str, object]]]:
        return {
            "financial": [f.to_dict() for f in self.financial],
            "sentiment": [f.to_dict() for f in self.sentiment],
            "risk": [f.to_dict() for f in self.risk],
            "other": [f.to_dict() for f in self.other],
        }


class NarrativeThreader:
    """
    Usage:
        threader = NarrativeThreader()
        sections = threader.build_sections(resolved_facts)
        hypotheses = threader.generate_hypotheses(resolved_facts, sections)
        markdown = threader.to_markdown(sections, hypotheses)
    """

    def build_sections(self, resolved_facts: List[ResolvedFact]) -> NarrativeSections:
        sections = NarrativeSections()
        for fact in resolved_facts:
            category = _classify_metric(fact.metric)
            getattr(sections, category).append(fact)
        return sections

    # ------------------------------------------------------------------ #
    def check_sentiment_fact_alignment(
        self, resolved_facts: List[ResolvedFact]
    ) -> List[Dict[str, object]]:
        """
        Compare each entity's sentiment metric against its financial growth
        metric, if both are present. Flags divergence: positive sentiment
        alongside negative/flat growth, or vice versa -- per Section A6.4's
        "Sentiment-Fact Alignment" technique.
        """
        by_entity: Dict[str, Dict[str, ResolvedFact]] = {}
        for fact in resolved_facts:
            by_entity.setdefault(fact.entity, {})[fact.metric] = fact

        divergences = []
        for entity, facts_by_metric in by_entity.items():
            sentiment_fact = next(
                (f for m, f in facts_by_metric.items() if "sentiment" in m.lower()), None
            )
            growth_fact = next(
                (
                    f
                    for m, f in facts_by_metric.items()
                    if "growth" in m.lower() or m.lower() == "revenue_growth_pct"
                ),
                None,
            )
            if sentiment_fact is None or growth_fact is None:
                continue
            if not isinstance(sentiment_fact.chosen_value, (int, float)):
                continue
            if not isinstance(growth_fact.chosen_value, (int, float)):
                continue

            sentiment_positive = sentiment_fact.chosen_value > 0.1
            sentiment_negative = sentiment_fact.chosen_value < -0.1
            growth_positive = growth_fact.chosen_value > 0
            growth_negative = growth_fact.chosen_value < 0

            diverges = (sentiment_positive and growth_negative) or (sentiment_negative and growth_positive)
            if diverges:
                divergences.append(
                    {
                        "entity": entity,
                        "sentiment_value": sentiment_fact.chosen_value,
                        "sentiment_source": sentiment_fact.chosen_source,
                        "growth_value": growth_fact.chosen_value,
                        "growth_source": growth_fact.chosen_source,
                    }
                )
        return divergences

    # ------------------------------------------------------------------ #
    def generate_hypotheses(
        self,
        resolved_facts: List[ResolvedFact],
        sections: Optional[NarrativeSections] = None,
    ) -> List[Hypothesis]:
        """
        Turn flagged conflicts and sentiment/fact divergences into
        explicit, falsifiable hypotheses rather than leaving them as
        unexplained data points.
        """
        hypotheses: List[Hypothesis] = []

        for fact in resolved_facts:
            if fact.conflict_detected:
                candidate_sources = ", ".join(sorted({c.source_name for c in fact.all_candidates}))
                hypotheses.append(
                    Hypothesis(
                        entity=fact.entity,
                        statement=(
                            f"{fact.entity}'s reported {fact.metric} is best estimated as "
                            f"{fact.chosen_value} (via {fact.chosen_source}), based on "
                            f"{fact.resolution_method.replace('_', ' ')}."
                        ),
                        supporting_evidence=[f"Sources checked: {candidate_sources}"],
                        would_be_falsified_by=(
                            f"A subsequent, higher-tier, or more recent source reporting a "
                            f"materially different value for {fact.metric}."
                        ),
                    )
                )

        divergences = self.check_sentiment_fact_alignment(resolved_facts)
        for div in divergences:
            hypotheses.append(
                Hypothesis(
                    entity=div["entity"],
                    statement=(
                        f"{div['entity']}'s news/market sentiment "
                        f"({div['sentiment_value']}, via {div['sentiment_source']}) diverges from "
                        f"its reported financial growth "
                        f"({div['growth_value']}%, via {div['growth_source']}) -- the market "
                        f"narrative may be lagging or anticipating a change the financials "
                        f"haven't reflected yet."
                    ),
                    supporting_evidence=[
                        f"Sentiment: {div['sentiment_source']}",
                        f"Growth: {div['growth_source']}",
                    ],
                    would_be_falsified_by=(
                        "A subsequent earnings report or sentiment shift that brings the two "
                        "measures back into alignment."
                    ),
                )
            )

        return hypotheses

    # ------------------------------------------------------------------ #
    def to_markdown(
        self,
        sections: NarrativeSections,
        hypotheses: List[Hypothesis],
    ) -> str:
        lines: List[str] = []

        section_titles = {
            "financial": "Financial Analysis",
            "sentiment": "Sentiment Analysis",
            "risk": "Risk Assessment",
            "other": "Additional Findings",
        }
        for attr, title in section_titles.items():
            facts: List[ResolvedFact] = getattr(sections, attr)
            if not facts:
                continue
            lines.append(f"## {title}")
            lines.append("")
            for fact in facts:
                flag = " ⚠️ *(conflict resolved)*" if fact.conflict_detected else ""
                lines.append(f"- **{fact.metric}** ({fact.entity}): {fact.chosen_value}{flag}")
                if fact.conflict_detected:
                    lines.append(f"  - {fact.note}")
            lines.append("")

        if hypotheses:
            lines.append("## Hypotheses")
            lines.append("")
            for h in hypotheses:
                lines.append(f"- **{h.entity}**: {h.statement}")
                lines.append(f"  - Would be falsified by: {h.would_be_falsified_by}")
            lines.append("")

        return "\n".join(lines)
