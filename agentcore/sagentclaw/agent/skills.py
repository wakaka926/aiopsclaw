"""Minimal skills loader.

Phase 4 scope:

- A skill is a directory under ``{workspace}/skills/{name}/`` containing
  ``SKILL.md``. The first ``description:`` line (YAML frontmatter or a
  plain line) is used as the summary. Builtin skills live under
  ``sagentclaw.skills`` (empty today — real content lands per-feature).
- ``SkillsLoader`` enumerates names, loads contents on demand, and
  filters by ``PermissionPolicy.enabled_skills`` so denied skills are
  invisible to the LLM.
- No semver, no auto-install, no dependency resolution — a bigger skill
  system is a later phase.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from sagentclaw.users.permissions import PermissionPolicy


def builtin_skills_dir() -> Path:
    """Return the bundled ``sagentclaw/skills`` directory.

    Resolved at runtime rather than import time so test overrides that
    monkey-patch the package path still work.
    """
    return Path(__file__).resolve().parent.parent / "skills"


@dataclass(frozen=True)
class SkillInfo:
    name: str
    description: str
    path: Path


_DESC_LINE_RE = re.compile(
    r"^\s*description:\s*(.+)$",
    re.IGNORECASE | re.MULTILINE,
)

_ALWAYS_RE = re.compile(
    r"^\s*always:\s*true\s*$",
    re.IGNORECASE | re.MULTILINE,
)


class SkillsLoader:
    def __init__(
        self,
        workspace: Path | None = None,
        *,
        builtin_dir: Path | None = None,
        policy: PermissionPolicy | None = None,
    ) -> None:
        self._workspace = workspace
        self._builtin_dir = builtin_dir
        self._policy = policy

    def _roots(self) -> list[Path]:
        roots: list[Path] = []
        if self._workspace is not None:
            ws_skills = self._workspace / "skills"
            if ws_skills.exists():
                roots.append(ws_skills)
        if self._builtin_dir is not None and self._builtin_dir.exists():
            roots.append(self._builtin_dir)
        return roots

    def all_skills(self) -> list[SkillInfo]:
        seen: dict[str, SkillInfo] = {}
        for root in self._roots():
            for entry in sorted(root.iterdir()):
                if not entry.is_dir():
                    continue
                skill_md = entry / "SKILL.md"
                if not skill_md.exists():
                    continue
                # workspace skills shadow builtins of the same name
                if entry.name in seen:
                    continue
                text = skill_md.read_text(encoding="utf-8")[:2000]
                match = _DESC_LINE_RE.search(text)
                desc = match.group(1).strip() if match else "(no description)"
                seen[entry.name] = SkillInfo(name=entry.name, description=desc, path=entry)
        return list(seen.values())

    def enabled_for_user(self, user_id: str) -> list[SkillInfo]:
        all_names = {s.name for s in self.all_skills()}
        if self._policy is not None:
            allowed = self._policy.enabled_skills(user_id, all_names)
        else:
            allowed = all_names
        return [s for s in self.all_skills() if s.name in allowed]

    def load_contents(self, names: Iterable[str]) -> str:
        chunks: list[str] = []
        lookup = {s.name: s for s in self.all_skills()}
        for name in names:
            info = lookup.get(name)
            if info is None:
                continue
            body = (info.path / "SKILL.md").read_text(encoding="utf-8")
            chunks.append(f"## Skill: {name}\n\n{body.strip()}")
        return "\n\n---\n\n".join(chunks)

    def summary_for(self, skills: Iterable[SkillInfo]) -> str:
        return "\n".join(f"- **{s.name}** — {s.description}" for s in skills)

    def context_section_enabled(self, user_id: str, section: str) -> bool:
        """Return True if the context section is enabled for *user_id*.

        Controlled via a ``context:<section>`` entry in skill_permissions.
        Missing row means enabled (default-allow).
        """
        if self._policy is None:
            return True
        allowed = self._policy.enabled_skills(user_id, {f"context:{section}"})
        return f"context:{section}" in allowed

    def is_always(self, name: str) -> bool:
        """Check if a skill has ``always: true`` in its frontmatter."""
        lookup = {s.name: s for s in self.all_skills()}
        info = lookup.get(name)
        if info is None:
            return False
        text = (info.path / "SKILL.md").read_text(encoding="utf-8")[:2000]
        return bool(_ALWAYS_RE.search(text))
