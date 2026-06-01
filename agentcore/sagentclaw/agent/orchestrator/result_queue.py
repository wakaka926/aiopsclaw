"""Result queue: serialises concurrent subagent results for the Orchestrator.

Subagents complete concurrently but their results must be applied to
current_understanding one at a time to avoid write conflicts. This module
provides an asyncio.Queue-backed consumer loop that the Orchestrator runs
as a background task.

Usage::

    queue = ResultQueue()

    # subagent side (called from spawn_request callback):
    await queue.put(SubagentResult(...))

    # orchestrator side (runs as background task):
    async for decision in queue.consume(understanding, task_tree):
        if decision.verification_task:
            task_tree.add(decision.verification_task, node_type="auto_task")
        scheduler.notify()
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

from loguru import logger

from sagentclaw.agent.orchestrator.arbiter import ArbiterDecision, ConflictArbiter, SubagentResult
from sagentclaw.agent.orchestrator.state import CurrentUnderstanding

if TYPE_CHECKING:
    from sagentclaw.agent.orchestrator.task_tree import TaskTree

_SENTINEL = object()


class ResultQueue:
    """Thread-safe (asyncio) queue for subagent results.

    The queue is unbounded — back-pressure is handled upstream by the
    Scheduler's max_concurrent cap, which limits how many subagents can
    produce results simultaneously.
    """

    def __init__(self) -> None:
        self._queue: asyncio.Queue[SubagentResult | object] = asyncio.Queue()
        self._history: list[SubagentResult] = []
        self._arbiter = ConflictArbiter()

    async def put(self, result: SubagentResult) -> None:
        await self._queue.put(result)

    def put_nowait(self, result: SubagentResult) -> None:
        self._queue.put_nowait(result)

    async def consume(
        self,
        understanding: CurrentUnderstanding,
        task_tree: "TaskTree",
        *,
        on_decision: "((ArbiterDecision) -> None) | None" = None,
    ) -> AsyncIterator[ArbiterDecision]:
        """Consume results until stop() is called.

        Yields an ArbiterDecision after each result is applied so the
        caller can react (e.g. insert verification tasks, notify scheduler).
        """
        while True:
            item = await self._queue.get()
            if item is _SENTINEL:
                self._queue.task_done()
                break

            result: SubagentResult = item  # type: ignore[assignment]
            try:
                decision = self._arbiter.apply(
                    result, understanding, existing_results=self._history
                )
                self._history.append(result)

                logger.debug(
                    "[ResultQueue] task_id={} agent={} action={} detail={}",
                    result.task_id, result.agent_id, decision.action, decision.detail,
                )

                if decision.verification_task:
                    task_tree.add(
                        decision.verification_task,
                        node_type="auto_task",
                        priority=50,
                    )
                    logger.info(
                        "[ResultQueue] inserted verification task for conflict on task_id={}",
                        result.task_id,
                    )

                if on_decision:
                    on_decision(decision)

                yield decision
            except Exception:
                logger.exception(
                    "[ResultQueue] error applying result from agent={}", result.agent_id
                )
            finally:
                self._queue.task_done()

    def stop(self) -> None:
        """Signal the consume loop to exit after draining pending items."""
        self._queue.put_nowait(_SENTINEL)

    async def drain(self) -> None:
        """Wait until all currently queued items are processed."""
        await self._queue.join()

    @property
    def history(self) -> list[SubagentResult]:
        return list(self._history)

    def qsize(self) -> int:
        return self._queue.qsize()
