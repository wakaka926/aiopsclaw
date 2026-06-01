"""Human gate — active insertion of human approval checkpoints.

Complements AskUserTool (which is LLM-initiated) with Orchestrator-driven
gates that block task dispatch until a human responds.

A HumanGate is inserted into the TaskTree as a node_type="human_gate"
subtask. The Orchestrator's dispatch loop skips execution of human_gate
nodes and waits for external resolution via resolve().

Typical triggers:
  - ToolRiskGuard raises RiskDenied
  - ConflictArbiter returns action="conflict" with no auto-resolution
  - Any result confidence < LOW_CONFIDENCE_THRESHOLD
  - Orchestrator detects task deviation from original goal
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Literal

from loguru import logger

HumanGateResolution = Literal["approved", "rejected", "modified", "info_provided"]


@dataclass
class HumanGateRequest:
    """Presented to the human when a gate fires."""

    gate_id: str
    reason: str
    goal_summary: str
    current_understanding_summary: str
    options: list[str] = field(default_factory=lambda: ["批准", "拒绝", "终止任务"])
    timeout_s: float = 300.0
    default_on_timeout: HumanGateResolution = "rejected"
    created_at: float = field(default_factory=time.monotonic)

    def to_dict(self) -> dict[str, Any]:
        return {
            "gate_id": self.gate_id,
            "reason": self.reason,
            "goal_summary": self.goal_summary,
            "current_understanding_summary": self.current_understanding_summary,
            "options": self.options,
            "timeout_s": self.timeout_s,
            "default_on_timeout": self.default_on_timeout,
        }


@dataclass
class HumanGateResponse:
    gate_id: str
    resolution: HumanGateResolution
    message: str | None = None          # free-text from human
    modified_instruction: str | None = None  # if resolution == "modified"


class HumanGateManager:
    """Manages pending human gates and their resolution.

    The Orchestrator holds one instance. External systems (API handlers,
    chat channels) call resolve() when the human responds.
    """

    def __init__(self) -> None:
        self._pending: dict[str, asyncio.Future[HumanGateResponse]] = {}

    async def wait(self, request: HumanGateRequest) -> HumanGateResponse:
        """Block until the gate is resolved or times out.

        On timeout, returns the default resolution defined in the request.
        """
        loop = asyncio.get_event_loop()
        future: asyncio.Future[HumanGateResponse] = loop.create_future()
        self._pending[request.gate_id] = future

        logger.info(
            "[HumanGate] gate_id={} waiting (timeout={}s) reason={!r}",
            request.gate_id, request.timeout_s, request.reason,
        )

        try:
            return await asyncio.wait_for(
                asyncio.shield(future), timeout=request.timeout_s
            )
        except asyncio.TimeoutError:
            logger.warning(
                "[HumanGate] gate_id={} timed out, applying default={}",
                request.gate_id, request.default_on_timeout,
            )
            return HumanGateResponse(
                gate_id=request.gate_id,
                resolution=request.default_on_timeout,
                message="Timed out — default action applied.",
            )
        finally:
            self._pending.pop(request.gate_id, None)

    def resolve(self, response: HumanGateResponse) -> bool:
        """Resolve a pending gate from an external caller.

        Returns True if the gate was found and resolved, False if it had
        already timed out or never existed.
        """
        future = self._pending.get(response.gate_id)
        if future is None or future.done():
            logger.warning(
                "[HumanGate] resolve called for unknown/expired gate_id={}",
                response.gate_id,
            )
            return False
        future.set_result(response)
        logger.info(
            "[HumanGate] gate_id={} resolved resolution={}",
            response.gate_id, response.resolution,
        )
        return True

    def pending_gate_ids(self) -> list[str]:
        return list(self._pending.keys())

    def has_pending(self) -> bool:
        return bool(self._pending)
