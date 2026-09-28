"""
conflict_resolver.py

Implements the source reliability hierarchy and conflict resolution
protocol from architecture_specification.md Section 7 (and the project
brief's Section A6.2/A6.3, corrected per this project's ERROR_LOG.md
Error 6 -- major news outlets rank ABOVE anonymous/social sources, not
below).

Core idea: every fact the agent gathers is tagged with a source tier
(1 = highest trust, matching the tiers already used throughout
tools/*.py's ToolResult.source_tier). When multiple facts claim a value
for the same (entity, metric) pair and disagree, this module decides what
to report -- and, just as importantly, documents WHY, rather than
silently picking one.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple


# Configurable weighting system (task 1): a plain dict, not a hardcoded
# chain of if/elif, so the hierarchy can be tuned or extended without
# touching resolution logic. Lower number = more trusted. This matches
# the tiers already assigned throughout tools/*.py.
DEFAULT_SOURCE_TIER_LABELS: Dict[int, str] = {
    1: "Primary regulatory filing / agent-derived calculation",
    2: "Curated financial data API / company profile",
    3: "Earnings call transcript / management commentary",
    4: "News sentiment aggregation",
    5: "General web search / unverified source",
}

# Quantitative triangulation tolerance: two numeric values are considered
# "in agreement" if they're within this fraction of each other.
DEFAULT_TRIANGULATION_TOLERANCE = 0.02  # 2%


@dataclass
class Fact:
    """One claim about one entity, from one source."""

    entity: str  # e.g. ticker "AAPL"
    metric: str  # e.g. "revenue_usd", "operating_margin_pct", "sentiment_score"
    value: Any
    source_name: str
    source_tier: int
    retrieved_at: str  # ISO-8601 timestamp
    raw: Optional[Dict[str, Any]] = None

    def is_numeric(self) -> bool:
        return isinstance(self.value, (int, float)) and not isinstance(self.value, bool)


@dataclass
class ResolvedFact:
    """The outcome of resolving one or more Facts for a single (entity, metric)."""

    entity: str
    metric: str
    chosen_value: Any
    chosen_source: str
    resolution_method: str  # see _RESOLUTION_METHODS below
    conflict_detected: bool
    all_candidates: List[Fact] = field(default_factory=list)
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "entity": self.entity,
            "metric": self.metric,
            "chosen_value": self.chosen_value,
            "chosen_source": self.chosen_source,
            "resolution_method": self.resolution_method,
            "conflict_detected": self.conflict_detected,
            "num_candidates": len(self.all_candidates),
            "all_values": [c.value for c in self.all_candidates],
            "note": self.note,
        }


_RESOLUTION_METHODS = {
    "single_source": "Only one source reported this value.",
    "triangulated_agreement": "Multiple numeric sources agreed within tolerance.",
    "highest_tier": "Sources disagreed; the highest-reliability-tier source was used.",
    "temporal_precedence": "A more recent higher-or-equal-tier source superseded an older one (likely a restatement).",
    "unresolved_range": "Sources disagreed with no clear resolution; reporting the full range.",
}


class ConflictResolver:
    """
    Usage:
        resolver = ConflictResolver()
        resolved = resolver.resolve(facts)
        conflicts = [r for r in resolved if r.conflict_detected]
    """

    def __init__(
        self,
        source_tier_labels: Optional[Dict[int, str]] = None,
        triangulation_tolerance: float = DEFAULT_TRIANGULATION_TOLERANCE,
    ) -> None:
        self.source_tier_labels = source_tier_labels or DEFAULT_SOURCE_TIER_LABELS
        self.triangulation_tolerance = triangulation_tolerance

    # ------------------------------------------------------------------ #
    def resolve(self, facts: List[Fact]) -> List[ResolvedFact]:
        """Group facts by (entity, metric) and resolve each group."""
        groups: Dict[Tuple[str, str], List[Fact]] = defaultdict(list)
        for fact in facts:
            groups[(fact.entity, fact.metric)].append(fact)

        return [self._resolve_group(entity, metric, group) for (entity, metric), group in groups.items()]

    # ------------------------------------------------------------------ #
    def _resolve_group(self, entity: str, metric: str, group: List[Fact]) -> ResolvedFact:
        if len(group) == 1:
            f = group[0]
            return ResolvedFact(
                entity=entity,
                metric=metric,
                chosen_value=f.value,
                chosen_source=f.source_name,
                resolution_method="single_source",
                conflict_detected=False,
                all_candidates=group,
                note=_RESOLUTION_METHODS["single_source"],
            )

        distinct_values = {f.value for f in group}
        if len(distinct_values) == 1:
            # Multiple sources, but they agree -- not a conflict.
            f = group[0]
            return ResolvedFact(
                entity=entity,
                metric=metric,
                chosen_value=f.value,
                chosen_source=f"{len(group)} sources (agreement)",
                resolution_method="single_source",
                conflict_detected=False,
                all_candidates=group,
                note=f"{len(group)} sources independently reported the same value.",
            )

        # Genuine disagreement -- apply the conflict resolution protocol
        # (Section A6.3, steps 1-6).
        if all(f.is_numeric() for f in group) and len(group) >= 3:
            triangulated = self._triangulate(group)
            if triangulated is not None:
                return triangulated

        # Step 3/4: check for temporal precedence (a materially more
        # recent, equal-or-higher-tier source likely reflects a
        # restatement rather than a true disagreement).
        temporal = self._check_temporal_precedence(group)
        if temporal is not None:
            return ResolvedFact(
                entity=entity,
                metric=metric,
                chosen_value=temporal.value,
                chosen_source=temporal.source_name,
                resolution_method="temporal_precedence",
                conflict_detected=True,
                all_candidates=group,
                note=(
                    f"{_RESOLUTION_METHODS['temporal_precedence']} "
                    f"Chose {temporal.source_name} ({temporal.retrieved_at})."
                ),
            )

        # Step 5: apply the highest-tier rule.
        best = min(group, key=lambda f: f.source_tier)
        return ResolvedFact(
            entity=entity,
            metric=metric,
            chosen_value=best.value,
            chosen_source=best.source_name,
            resolution_method="highest_tier",
            conflict_detected=True,
            all_candidates=group,
            note=(
                f"{_RESOLUTION_METHODS['highest_tier']} "
                f"Chose {best.source_name} (tier {best.source_tier}: "
                f"{self.source_tier_labels.get(best.source_tier, 'unknown')}) "
                f"over {len(group) - 1} disagreeing source(s)."
            ),
        )

    # ------------------------------------------------------------------ #
    def _triangulate(self, group: List[Fact]) -> Optional[ResolvedFact]:
        """
        Quantitative triangulation (task 4): with 3+ numeric sources, if
        at least 2 agree within tolerance, use their average as the
        resolved value with high confidence. Otherwise return None so the
        caller falls through to the tier-based resolution steps.
        """
        values = sorted(group, key=lambda f: f.value)
        n = len(values)

        for i in range(n):
            for j in range(i + 1, n):
                a, b = values[i].value, values[j].value
                if a == 0 and b == 0:
                    agree = True
                elif a == 0 or b == 0:
                    agree = False
                else:
                    agree = abs(a - b) / max(abs(a), abs(b)) <= self.triangulation_tolerance
                if agree:
                    agreeing_pair = [values[i], values[j]]
                    avg_value = (a + b) / 2
                    return ResolvedFact(
                        entity=values[i].entity,
                        metric=values[i].metric,
                        chosen_value=round(avg_value, 4) if isinstance(avg_value, float) else avg_value,
                        chosen_source=f"{agreeing_pair[0].source_name} + {agreeing_pair[1].source_name} (triangulated)",
                        resolution_method="triangulated_agreement",
                        conflict_detected=len({f.value for f in group}) > 1,
                        all_candidates=group,
                        note=(
                            f"{_RESOLUTION_METHODS['triangulated_agreement']} "
                            f"{agreeing_pair[0].source_name} and {agreeing_pair[1].source_name} "
                            f"agreed within {self.triangulation_tolerance:.0%}; "
                            f"{n - 2} other source(s) diverged."
                        ),
                    )
        return None

    # ------------------------------------------------------------------ #
    def _check_temporal_precedence(self, group: List[Fact]) -> Optional[Fact]:
        """
        If the most recent fact is equal-or-higher tier than at least one
        older, disagreeing fact, prefer it -- a plausible restatement
        rather than an unresolved conflict. Returns None if no such clear
        temporal ordering exists (falls through to highest-tier rule).
        """
        try:
            sorted_by_time = sorted(group, key=lambda f: f.retrieved_at, reverse=True)
        except TypeError:
            return None

        newest = sorted_by_time[0]
        older = sorted_by_time[1:]
        if older and all(newest.source_tier <= f.source_tier for f in older):
            return newest
        return None
