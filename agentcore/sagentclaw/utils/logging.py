"""Loguru sink configuration.

Call :func:`configure_logging` once during startup. Idempotent: repeated
calls reset the sinks instead of appending, so the CLI can reconfigure on
config reload without leaking handlers.
"""

from __future__ import annotations

import sys
from pathlib import Path

from loguru import logger

from sagentclaw.utils.trace import current_trace_id

_DEFAULT_FORMAT = (
    "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> "
    "<level>{level: <8}</level> "
    "[{extra[trace_id]}] "
    "<cyan>{name}</cyan>:<cyan>{line}</cyan> "
    "<level>{message}</level>"
)

def configure_logging(
    level: str = "INFO",
    *,
    log_file: Path | None = None,
    rotation: str = "50 MB",
    retention: str = "14 days",
    enabled: bool = True,
) -> None:
    """Reset loguru sinks to stderr (+ optional rotating file)."""
    logger.configure(patcher=lambda r: r["extra"].setdefault("trace_id", current_trace_id()))
    logger.remove()
    if not enabled:
        return
    logger.add(
        sys.stderr,
        level=level,
        format=_DEFAULT_FORMAT,
        backtrace=False,
        diagnose=False,
        enqueue=True,
    )
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        logger.add(
            str(log_file),
            level=level,
            format=_DEFAULT_FORMAT,
            rotation=rotation,
            retention=retention,
            encoding="utf-8",
            enqueue=True,
        )
