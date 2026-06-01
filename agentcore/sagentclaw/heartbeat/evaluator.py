"""Post-run evaluation: decide whether a heartbeat result should be delivered."""

from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:
    from sagentclaw.providers import LLMProvider

_EVALUATE_TOOL = [
    {
        "type": "function",
        "function": {
            "name": "evaluate_notification",
            "description": "Decide whether the user should be notified about this background task result.",
            "parameters": {
                "type": "object",
                "properties": {
                    "should_notify": {
                        "type": "boolean",
                        "description": (
                            "true = result contains actionable/important info the user should see; "
                            "false = routine or empty, safe to suppress"
                        ),
                    },
                    "reason": {
                        "type": "string",
                        "description": "One-sentence reason for the decision",
                    },
                },
                "required": ["should_notify"],
            },
        },
    }
]

_SYSTEM_PROMPT = (
    "You are a notification gate for a background agent. "
    "You will be given the original task and the agent's response. "
    "Call the evaluate_notification tool to decide whether the user should be notified.\n\n"
    "Notify when the response contains actionable information, errors, completed deliverables, "
    "scheduled reminder/timer completions, or anything the user explicitly asked to be reminded about.\n\n"
    "A user-scheduled reminder should usually notify even when the response is brief or mostly repeats the original reminder.\n\n"
    "Suppress when the response is a routine status check with nothing new, "
    "a confirmation that everything is normal, or essentially empty.\n\n"
    "Also suppress when the response contains meta-reasoning about the task itself — "
    "descriptions of internal instructions, references to configuration files "
    "(e.g. HEARTBEAT.md), or decision logic about whether to notify the user. "
    "The user should never see the agent reasoning about whether to speak."
)


async def evaluate_response(
    response: str,
    task_context: str,
    provider: LLMProvider,
    model: str,
) -> bool:
    """Decide whether a heartbeat result should be delivered to the user.

    Falls back to True (notify) on any failure so important messages are never dropped.
    """
    try:
        llm_response = await provider.chat_with_retry(
            messages=[
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": f"## Original task\n{task_context}\n\n## Agent response\n{response}"},
            ],
            tools=_EVALUATE_TOOL,
            model=model,
            max_tokens=256,
            temperature=0.0,
        )

        if not llm_response.should_execute_tools:
            logger.warning("evaluate_response: no tool call returned, defaulting to notify")
            return True

        args = llm_response.tool_calls[0].arguments
        should_notify = args.get("should_notify", True)
        reason = args.get("reason", "")
        logger.info("evaluate_response: should_notify={}, reason={}", should_notify, reason)
        return bool(should_notify)

    except Exception:
        logger.exception("evaluate_response failed, defaulting to notify")
        return True
