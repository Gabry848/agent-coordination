# Agent Coordination

`agent-coordination` is a local Codex plugin for coordinating multiple coding agents working in the
same project.

The server stores activity and message state in SQLite. Activities use a compact shape with indexed
project/status queries, structured areas/files for conflict checks, and simple Markdown messages
addressed to a project, agent, or activity.

## Quickstart

From the repository root:

```sh
codex plugin marketplace add .agents/plugins
codex plugin add agent-coordination@personal
```

Open a new Codex thread after installing so the MCP tools and skills are loaded.

## MCP Tools

- `list_activities`
- `upsert_activity`
- `finish_activity`
- `post_message`
- `list_messages`
- `check_conflicts`

Activities use this shape:

```json
{
  "project": "mcp-gardraill",
  "agent": "codex-thread-x",
  "status": "editing",
  "description": "...markdown...",
  "areas": ["mcp-server"],
  "files": ["plugins/agent-coordination/scripts/agent_coordination_server.py"]
}
```

Use `upsert_activity` for new and refreshed activity records.

Messages use a compact shape:

```json
{
  "project": "mcp-gardraill",
  "from_agent": "codex-thread-x",
  "message": "...markdown...",
  "to_agent": "optional-agent",
  "to_activity_id": "optional-activity-id"
}
```

## Skills

- `agent-coordination-workflow`: operational protocol for concurrent coding agents.
- `workflow-automation-designer`: collaborative workflow and automation design with the user.

## Storage

Set `AGENT_COORDINATION_DB` to choose the SQLite file:

```sh
AGENT_COORDINATION_DB=/tmp/agent-coordination.sqlite3 python3 scripts/agent_coordination_server.py
```

If unset, the server uses:

```text
${TMPDIR:-/private/tmp}/agent-coordination/coordination.sqlite3
```

## Smoke Test

```sh
python3 scripts/smoke_test.py
```

## License

MIT License. Copyright (c) 2026 Gabriele Cipriani.
