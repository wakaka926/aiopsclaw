"""Three-level conflict arbitration for concurrent subagent results.

When multiple subagents return conclusions about the same topic, the
arbiter decides how to merge them into current_understanding:

  Level 1 — Mergeable:   conclusions are complementary, not contradictory
                          → append both to facts
  Level 2 — Arbitrable:  one source has higher priority (specialist > generalist)
                          → keep high-priority as fact, demote other to hypothesis
  Level 3 — True conflict: same priority, directly contradictory
                          → write to conflicts, generate a verification subtask

Agent priority is determined by the agent's declared role. Specialist
agents (role contains a domain keyword) outrank generalist agents.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sagentclaw.agent.orchestrator.state import Confidence, CurrentUnderstanding


_SPECIALIST_KEYWORDS = frozenset({
    "analyst", "researcher", "expert", "specialist",
    "data", "code", "security", "finance", "legal",
})


def _is_specialist(agent_id: str, agent_role: str | None) -> bool:
    role = (agent_role or agent_id).lower()
    return any(kw in role for kw in _SPECIALIST_KEYWORDS)


@dataclass
class SubagentResult:
    """Structured result returned by a subagent to the Orchestrator."""

    agent_id: str
    task_id: str
    content: str                        # the conclusion / finding
    topic: str | None = None            # optional topic tag for conflict detection
    confidence: Confidence = "medium"
    agent_role: str | None = None       # e.g. "data analyst", "generalist"
    is_fact: bool = False               # agent asserts this is a confirmed fact


@dataclass
class ArbiterDecision:
    action: str                         # "merged", "arbitrated", "conflict"
    detail: str
    verification_task: str | None = None  # set when action == "conflict"


class ConflictArbiter:
    """Merge a SubagentResult into CurrentUnderstanding.

    Returns an ArbiterDecision describing what was done. The caller
    (ResultQueue consumer) uses the decision to decide whether to insert
    a verification subtask into the TaskTree.
    """

    def apply(
        self,
        result: SubagentResult,
        understanding: CurrentUnderstanding,
        existing_results: list[SubagentResult] | None = None,
    ) -> ArbiterDecision:
        """Apply *result* to *understanding* using three-level arbitration."""
        existing = existing_results or []

        # Find prior results on the same topic.
        if result.topic:
            prior = [r for r in existing if r.topic == result.topic]
        else:
            prior = []

        if not prior:
            return self._merge(result, understanding)

        # Check for contradiction with each prior result.
        for prev in prior:
            if self._contradicts(result, prev):
                return self._arbitrate_or_conflict(result, prev, understanding)

        # No contradiction — complementary findings.
        return self._merge(result, understanding)

    # -- private -------------------------------------------------------------

    def _merge(
        self,
        result: SubagentResult,
        understanding: CurrentUnderstanding,
    ) -> ArbiterDecision:
        if result.is_fact or result.confidence == "high":
            understanding.add_fact(result.content, result.agent_id, result.confidence)
        else:
            understanding.add_hypothesis(result.content, result.agent_id, result.confidence)
        return ArbiterDecision(
            action="merged",
            detail=f"Added to {'facts' if result.is_fact or result.confidence == 'high' else 'hypotheses'}",
        )

    def _arbitrate_or_conflict(
        self,
        incoming: SubagentResult,
        existing: SubagentResult,
        understanding: CurrentUnderstanding,
    ) -> ArbiterDecision:
        incoming_specialist = _is_specialist(incoming.agent_id, incoming.agent_role)
        existing_specialist = _is_specialist(existing.agent_id, existing.agent_role)

        if incoming_specialist == existing_specialist:
            # Same priority level → true conflict, cannot auto-resolve.
            topic = incoming.topic or incoming.content[:40]
            understanding.add_conflict(
                topic=topic,
                positions={
                    existing.agent_id: existing.content,
                    incoming.agent_id: incoming.content,
                },
            )
            verification = (
                f"验证冲突结论：关于「{topic}」，"
                f"{existing.agent_id} 认为「{existing.content}」，"
                f"{incoming.agent_id} 认为「{incoming.content}」，请裁决哪个正确。"
            )
            return ArbiterDecision(
                action="conflict",
                detail=f"True conflict on topic '{topic}', verification task created",
                verification_task=verification,
            )

        # One side is a specialist — keep specialist's conclusion as fact.
        winner = incoming if incoming_specialist else existing
        loser = existing if incoming_specialist else incoming

        understanding.add_fact(winner.content, winner.agent_id, winner.confidence)
        understanding.add_hypothesis(loser.content, loser.agent_id, loser.confidence)

        return ArbiterDecision(
            action="arbitrated",
            detail=(
                f"Specialist {winner.agent_id} wins over {loser.agent_id}; "
                f"loser demoted to hypothesis"
            ),
        )

    @staticmethod
    def _contradicts(a: SubagentResult, b: SubagentResult) -> bool:
        """Heuristic: two results on the same topic contradict if their
        content shares no significant words. A proper implementation would
        use an LLM judge; this is a lightweight fallback."""
        if not a.topic or a.topic != b.topic:
            return False
        words_a = set(a.content.lower().split())
        words_b = set(b.content.lower().split())
        stopwords = {"的", "是", "在", "了", "和", "a", "the", "is", "in", "of"}
        words_a -= stopwords
        words_b -= stopwords
        if not words_a or not words_b:
            return False
        overlap = len(words_a & words_b) / min(len(words_a), len(words_b))
        return overlap < 0.15
