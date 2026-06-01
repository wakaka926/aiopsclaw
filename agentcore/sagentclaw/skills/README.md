# SagentClaw Skills

This directory contains built-in skills that extend sagentclaw's capabilities.

## Skill Format

Each skill is a directory containing a `SKILL.md` file with:
- YAML frontmatter (name, description, metadata)
- Markdown instructions for the agent

When skills reference large local documentation or logs, prefer the built-in
`grep` / `glob` tools to narrow the search space before loading full files.
Use `grep(output_mode="count")` / `files_with_matches` for broad searches first,
use `head_limit` / `offset` to page through large result sets,
and `glob(entry_type="dirs")` when discovering directory structure matters.

## Available Skills

| Skill | Description |
|-------|-------------|
| `weather` | Get weather info using wttr.in and Open-Meteo |
| `clawhub` | Search and install skills from ClawHub registry |
| `skill-creator` | Create new skills |
| `memory` | Two-layer memory system with Dream-managed knowledge files |
| `my` | Check and set the agent's runtime state |
| `cron` | Schedule reminders and recurring tasks |