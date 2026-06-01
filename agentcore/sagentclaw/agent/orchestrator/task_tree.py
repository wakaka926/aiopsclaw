"""DAG task tree and scheduler.

The task tree is a directed acyclic graph where each node is a SubTask.
Edges represent dependencies: a task cannot be dispatched until all its
hard dependencies are done.

Scheduling rules:
- Scan for nodes with status=pending and all hard deps done → dispatchable
- Sort dispatchable nodes by critical path length (longest first)
- Dispatch all dispatchable nodes concurrently (up to max_concurrent cap)
- any-complete triggers the next scheduling round (not all-complete)

Soft dependencies: if a soft dep is not done within soft_dep_timeout_s,
the task is dispatched anyway with whatever context is available.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal


NodeType = Literal["auto_task", "human_gate", "conditional"]
TaskStatus = Literal["pending", "in_progress", "done", "failed", "cancelled"]


@dataclass
class SubTask:
    id: str
    instruction: str
    node_type: NodeType = "auto_task"
    status: TaskStatus = "pending"
    depends_on: list[str] = field(default_factory=list)        # hard deps
    soft_depends_on: list[str] = field(default_factory=list)   # soft deps
    assigned_to: str | None = None
    result_summary: str | None = None
    error: str | None = None
    priority: int = 0                  # higher = dispatched first
    estimated_cost: int = 1            # used for critical path calculation
    created_at: float = field(default_factory=time.monotonic)
    started_at: float | None = None
    finished_at: float | None = None
    # soft dep deadline: set when task enters pending with unfinished soft deps
    soft_dep_deadline: float | None = None
    soft_dep_timeout_s: float = 30.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "instruction": self.instruction,
            "node_type": self.node_type,
            "status": self.status,
            "depends_on": list(self.depends_on),
            "soft_depends_on": list(self.soft_depends_on),
            "assigned_to": self.assigned_to,
            "result_summary": self.result_summary,
            "error": self.error,
            "priority": self.priority,
            "estimated_cost": self.estimated_cost,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "soft_dep_timeout_s": self.soft_dep_timeout_s,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "SubTask":
        t = cls(
            id=d["id"],
            instruction=d["instruction"],
            node_type=d.get("node_type", "auto_task"),
            status=d.get("status", "pending"),
            depends_on=list(d.get("depends_on", [])),
            soft_depends_on=list(d.get("soft_depends_on", [])),
            assigned_to=d.get("assigned_to"),
            result_summary=d.get("result_summary"),
            error=d.get("error"),
            priority=d.get("priority", 0),
            estimated_cost=d.get("estimated_cost", 1),
            created_at=d.get("created_at", time.monotonic()),
            started_at=d.get("started_at"),
            finished_at=d.get("finished_at"),
            soft_dep_timeout_s=d.get("soft_dep_timeout_s", 30.0),
        )
        return t


def _new_task_id() -> str:
    return "sub-" + uuid.uuid4().hex[:8]


class TaskTree:
    """Manages the DAG of subtasks and drives scheduling decisions.

    Not thread-safe — intended to be owned by a single Orchestrator
    coroutine that serialises access via an asyncio event loop.
    """

    _METADATA_KEY = "orchestrator_task_tree"

    def __init__(self) -> None:
        self._tasks: dict[str, SubTask] = {}

    # -- mutation ------------------------------------------------------------

    def add(
        self,
        instruction: str,
        *,
        node_type: NodeType = "auto_task",
        depends_on: list[str] | None = None,
        soft_depends_on: list[str] | None = None,
        priority: int = 0,
        estimated_cost: int = 1,
        soft_dep_timeout_s: float = 30.0,
        task_id: str | None = None,
    ) -> SubTask:
        task = SubTask(
            id=task_id or _new_task_id(),
            instruction=instruction,
            node_type=node_type,
            depends_on=list(depends_on or []),
            soft_depends_on=list(soft_depends_on or []),
            priority=priority,
            estimated_cost=estimated_cost,
            soft_dep_timeout_s=soft_dep_timeout_s,
        )
        self._tasks[task.id] = task
        return task

    def mark_in_progress(self, task_id: str, assigned_to: str | None = None) -> None:
        task = self._tasks[task_id]
        task.status = "in_progress"
        task.assigned_to = assigned_to
        task.started_at = time.monotonic()

    def mark_done(self, task_id: str, result_summary: str | None = None) -> None:
        task = self._tasks[task_id]
        task.status = "done"
        task.result_summary = result_summary
        task.finished_at = time.monotonic()

    def mark_failed(self, task_id: str, error: str | None = None) -> None:
        task = self._tasks[task_id]
        task.status = "failed"
        task.error = error
        task.finished_at = time.monotonic()

    def insert_human_gate(
        self,
        reason: str,
        *,
        before_task_id: str | None = None,
        priority: int = 100,
    ) -> SubTask:
        """Dynamically insert a human_gate node into the tree."""
        gate = self.add(
            instruction=reason,
            node_type="human_gate",
            priority=priority,
        )
        if before_task_id and before_task_id in self._tasks:
            target = self._tasks[before_task_id]
            target.depends_on.append(gate.id)
        return gate

    # -- scheduling ----------------------------------------------------------

    def dispatchable(self) -> list[SubTask]:
        """Return tasks that are ready to dispatch right now.

        A task is dispatchable when:
        1. status == pending
        2. all hard deps are done
        3. either all soft deps are done OR soft_dep_deadline has passed
        """
        now = time.monotonic()
        done_ids = {t.id for t in self._tasks.values() if t.status == "done"}
        result: list[SubTask] = []

        for task in self._tasks.values():
            if task.status != "pending":
                continue
            # hard deps must all be done
            if not all(dep in done_ids for dep in task.depends_on):
                continue
            # soft deps: wait until deadline, then dispatch anyway
            pending_soft = [d for d in task.soft_depends_on if d not in done_ids]
            if pending_soft:
                if task.soft_dep_deadline is None:
                    task.soft_dep_deadline = now + task.soft_dep_timeout_s
                if now < task.soft_dep_deadline:
                    continue  # still waiting
            result.append(task)

        # sort by critical path length descending, then priority descending
        cp = self._critical_path_lengths()
        result.sort(key=lambda t: (cp.get(t.id, 0), t.priority), reverse=True)
        return result

    def is_complete(self) -> bool:
        return all(t.status in ("done", "cancelled") for t in self._tasks.values())

    def has_failures(self) -> bool:
        return any(t.status == "failed" for t in self._tasks.values())

    def pending_human_gates(self) -> list[SubTask]:
        return [
            t for t in self._tasks.values()
            if t.node_type == "human_gate" and t.status == "pending"
        ]

    def get(self, task_id: str) -> SubTask | None:
        return self._tasks.get(task_id)

    def all_tasks(self) -> list[SubTask]:
        return list(self._tasks.values())

    # -- critical path -------------------------------------------------------

    def _critical_path_lengths(self) -> dict[str, int]:
        """Compute critical path length for each node (cost to completion).

        Uses memoised DFS from each node. Higher value = on a longer path
        to the end, so should be dispatched first.
        """
        memo: dict[str, int] = {}

        def _dfs(task_id: str) -> int:
            if task_id in memo:
                return memo[task_id]
            task = self._tasks.get(task_id)
            if task is None or task.status == "done":
                memo[task_id] = 0
                return 0
            # find successors (tasks that depend on this one)
            successors = [
                t for t in self._tasks.values()
                if task_id in t.depends_on or task_id in t.soft_depends_on
            ]
            successor_max = max((_dfs(s.id) for s in successors), default=0)
            result = task.estimated_cost + successor_max
            memo[task_id] = result
            return result

        for tid in self._tasks:
            _dfs(tid)
        return memo

    # -- serialization -------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {"tasks": {tid: t.to_dict() for tid, t in self._tasks.items()}}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "TaskTree":
        tree = cls()
        for tid, tdata in d.get("tasks", {}).items():
            task = SubTask.from_dict(tdata)
            tree._tasks[tid] = task
        return tree

    @classmethod
    def load_from_metadata(cls, metadata: dict[str, Any]) -> "TaskTree":
        raw = metadata.get(cls._METADATA_KEY)
        if not raw:
            return cls()
        return cls.from_dict(raw)

    def save_to_metadata(self, metadata: dict[str, Any]) -> None:
        metadata[self._METADATA_KEY] = self.to_dict()


class Scheduler:
    """Drives the dispatch loop for a TaskTree.

    Usage::

        scheduler = Scheduler(tree, max_concurrent=10)
        async for batch in scheduler.batches():
            # dispatch each task in batch concurrently
            await asyncio.gather(*[dispatch(t) for t in batch])
            # signal completion
            scheduler.notify()
    """

    def __init__(self, tree: TaskTree, max_concurrent: int = 10) -> None:
        self._tree = tree
        self._max_concurrent = max_concurrent
        self._in_flight: set[str] = set()
        self._event = asyncio.Event()

    def notify(self) -> None:
        """Call after any task completes to trigger the next scheduling round."""
        self._event.set()

    async def next_batch(self, timeout: float = 5.0) -> list[SubTask]:
        """Return the next batch of dispatchable tasks.

        Waits up to *timeout* seconds for a completion event before
        re-evaluating (handles soft-dep deadline expiry).
        """
        try:
            await asyncio.wait_for(self._event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        self._event.clear()

        available_slots = self._max_concurrent - len(self._in_flight)
        if available_slots <= 0:
            return []

        candidates = self._tree.dispatchable()
        # exclude already in-flight
        candidates = [t for t in candidates if t.id not in self._in_flight]
        batch = candidates[:available_slots]

        for task in batch:
            self._in_flight.add(task.id)
            self._tree.mark_in_progress(task.id)

        return batch

    def complete(self, task_id: str, result_summary: str | None = None) -> None:
        self._in_flight.discard(task_id)
        self._tree.mark_done(task_id, result_summary)
        self._event.set()

    def fail(self, task_id: str, error: str | None = None) -> None:
        self._in_flight.discard(task_id)
        self._tree.mark_failed(task_id, error)
        self._event.set()
