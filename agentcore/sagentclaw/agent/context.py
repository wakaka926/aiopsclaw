"""Context builder: assembles the system prompt + message list.

Order (docs/实施计划.md Phase 4):

    SOUL → USER → MEMORY(recall stub) → history(截断) → tools

The runner feeds the returned messages straight to the provider.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from sagentclaw.agent.memory import MemoryStore
from sagentclaw.agent.skills import SkillsLoader

_MAX_RECENT_HISTORY = 20
_MAX_HISTORY_CHARS = 16_000


@dataclass
class BuildContext:
    """Per-call input to :meth:`ContextBuilder.build_messages`."""

    history: list[dict[str, Any]]
    user_message: str
    user_id: str
    channel: str
    session_id: str


class ContextBuilder:
    def __init__(
        self,
        workspace: Path,
        *,
        skills: SkillsLoader | None = None,
        max_recent_history: int = _MAX_RECENT_HISTORY,
        max_history_chars: int = _MAX_HISTORY_CHARS,
    ) -> None:
        self.workspace = workspace
        self.memory = MemoryStore(workspace)
        self.skills = skills
        self._max_recent_history = max_recent_history
        self._max_history_chars = max_history_chars

    # -- system prompt -------------------------------------------------------

    def build_system_prompt(self, user_id: str) -> str:
        parts: list[str] = []
        sections_log: list[str] = []

        def _section_on(name: str) -> bool:
            return self.skills is None or self.skills.context_section_enabled(user_id, name)

        soul = self.memory.read_soul().strip()
        if soul and _section_on("soul"):
            parts.append(f"# Identity\n\n{soul}")
            sections_log.append(f"Identity({len(soul)} chars)")

        user_profile = self.memory.read_user().strip()
        if user_profile and _section_on("user_profile"):
            parts.append(f"# User Profile\n\n{user_profile}")
            sections_log.append(f"UserProfile({len(user_profile)} chars)")

        agents_instructions = self.memory.read_agents().strip()
        if agents_instructions and _section_on("agent_instructions"):
            parts.append(f"# Agent Instructions\n\n{agents_instructions}")
            sections_log.append(f"AgentInstructions({len(agents_instructions)} chars)")

        tools_guide = self.memory.read_tools().strip()
        if tools_guide and _section_on("tools_guide"):
            parts.append(f"# Tools Guide\n\n{tools_guide}")
            sections_log.append(f"ToolsGuide({len(tools_guide)} chars)")

        mem_ctx = self.memory.read_memory().strip()
        if mem_ctx and _section_on("long_term_memory"):
            parts.append(f"# Long-term Memory\n\n{mem_ctx}")
            sections_log.append(f"Memory({len(mem_ctx)} chars)")

        if self.skills is not None and _section_on("skills"):
            enabled = self.skills.enabled_for_user(user_id)
            if enabled:
                always_skills = [s for s in enabled if self.skills.is_always(s.name)]
                other_skills = [s for s in enabled if not self.skills.is_always(s.name)]

                if always_skills:
                    content = self.skills.load_contents(s.name for s in always_skills)
                    parts.append(content)
                    names = [s.name for s in always_skills]
                    sections_log.append(f"AlwaysSkills({names})")

                if other_skills:
                    skill_lines = []
                    for s in other_skills:
                        skill_lines.append(
                            f"- **{s.name}** — {s.description}  `{s.path / 'SKILL.md'}`"
                        )
                    parts.append(
                        "# Skills\n\n"
                        "The following skills extend your capabilities. "
                        "To use a skill, read its SKILL.md file using the read_file tool, "
                        "then follow the instructions inside.\n\n"
                        + "\n".join(skill_lines)
                    )
                    names = [s.name for s in other_skills]
                    sections_log.append(f"Skills({names})")

        dream_cursor = self.memory.get_last_dream_cursor()
        recent = self.memory.read_unprocessed_history(since_cursor=dream_cursor)
        if recent and _section_on("recent_history"):
            tail = recent[-self._max_recent_history:]
            history_text = "\n".join(
                f"- [{e.get('timestamp', '?')}] {e.get('content', '')}" for e in tail
            )
            if len(history_text) > self._max_history_chars:
                history_text = history_text[-self._max_history_chars:]
            parts.append(f"# Recent History\n\n{history_text}")
            sections_log.append(f"RecentHistory({len(tail)} entries)")

        prompt = "\n\n---\n\n".join(parts) if parts else ""
        logger.debug(
            "[ContextBuilder] system prompt assembled: sections=[{}], total_chars={}",
            ", ".join(sections_log),
            len(prompt),
        )
        logger.trace("[ContextBuilder] full system prompt:\n{}", prompt)
        return prompt

    # -- message list --------------------------------------------------------

    async def build_messages(
        self,
        context: BuildContext,
    ) -> list[dict[str, Any]]:
        """Compose messages in ``SOUL → USER → MEMORY → history → tools``
        order. The ``MEMORY`` recall call is a stub (Phase 3) and may
        grow into a real vector search later without changing callers."""
        messages: list[dict[str, Any]] = []

        # Extract autocompact summary from history and merge into system prompt.
        compact_summary: str | None = None
        filtered_history: list[dict[str, Any]] = []
        for msg in context.history:
            if msg.get("role") == "_autocompact_summary":
                compact_summary = msg.get("content") or None
            else:
                filtered_history.append(msg)

        system = self.build_system_prompt(context.user_id)
        if compact_summary:
            summary_section = (
                f"# 对话历史摘要\n\n"
                f"以下是本次会话早期对话的压缩摘要：\n\n{compact_summary}"
            )
            system = f"{system}\n\n---\n\n{summary_section}" if system else summary_section
        if system:
            messages.append({"role": "system", "content": system})

        # chunks = await self.memory.recall(context.user_message, k=5)
        # if chunks:
        #     recalled = "\n".join(f"- ({c.source}) {c.text}" for c in chunks)
        #     messages.append({
        #         "role": "system",
        #         "content": f"# Recalled Memory\n\n{recalled}",
        #     })

        messages.extend(filtered_history)
        messages.append({"role": "user", "content": context.user_message})

        logger.debug(
            "[ContextBuilder] messages built: {} total (system={}, history={}, user=1)",
            len(messages),
            1 if system else 0,
            len(filtered_history),
        )
        return messages
