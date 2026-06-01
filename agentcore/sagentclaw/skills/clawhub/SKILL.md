---
name: clawhub
description: Search and install agent skills from ClawHub, the public skill registry.
homepage: https://clawhub.ai
---

# ClawHub

Public skill registry for AI agents. Search by natural language (vector search).

## When to use

Use this skill when the user asks any of:
- "find a skill for …"
- "search for skills"
- "install a skill"
- "what skills are available?"
- "update my skills"

## Search

```bash
npx --yes clawhub@latest search "web scraping" --limit 5
```

## Install

```bash
npx --yes clawhub@latest install <slug> --workdir <workspace>/skills
```

Replace `<slug>` with the skill name from search results. Replace `<workspace>` with the current workspace path (use the workspace directory that the agent is operating in). Always include `--workdir` to ensure skills install into the correct location.

## Update

```bash
npx --yes clawhub@latest update --all --workdir <workspace>/skills
```

## List installed

```bash
npx --yes clawhub@latest list --workdir <workspace>/skills
```

## Notes

- Requires Node.js (`npx` comes with it).
- No API key needed for search and install.
- Login (`npx --yes clawhub@latest login`) is only required for publishing.
- `--workdir <workspace>/skills` is critical — without it, skills install to the current directory instead of the workspace skills directory.
- After install, remind the user to start a new session to load the skill.
