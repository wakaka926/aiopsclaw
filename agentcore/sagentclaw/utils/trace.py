"""Lightweight trace-id propagation via contextvars.

Call ``new_trace()`` at the request boundary (SessionRunner.dispatch).
All loguru records are patched to include the current trace_id automatically.
"""

from __future__ import annotations

import uuid
from contextvars import ContextVar

_trace_id: ContextVar[str] = ContextVar("trace_id", default="-")


def new_trace() -> str:
    """Generate a new trace_id and bind it to the current async context."""
    tid = uuid.uuid4().hex[:12]
    _trace_id.set(tid)
    return tid


def current_trace_id() -> str:
    return _trace_id.get()
