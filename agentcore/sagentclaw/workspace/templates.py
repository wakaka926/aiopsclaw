"""Seed files written into a brand-new workspace.

Templates are loaded from the ``sagentclaw/templates/`` directory at
import time. Each file is written to ``{workspace}/{name}`` on first
creation. The files are not re-generated if they already exist.

Names use forward-slash separators so nested paths like
``memory/MEMORY.md`` are written under their subdirectory.
"""

from __future__ import annotations

from pathlib import Path

_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"

_TEMPLATE_FILES = [
    "SOUL.md",
    "USER.md",
    "AGENTS.md",
    "HEARTBEAT.md",
    "TOOLS.md",
    "memory/MEMORY.md",
]


def _load_templates() -> dict[str, str]:
    """Load template contents from the templates/ directory."""
    templates: dict[str, str] = {}
    for name in _TEMPLATE_FILES:
        path = _TEMPLATES_DIR / Path(name)
        if path.exists():
            templates[name] = path.read_text(encoding="utf-8")
        else:
            stem = Path(name).stem
            templates[name] = f"# {stem}\n"
    return templates


TEMPLATES: dict[str, str] = _load_templates()
