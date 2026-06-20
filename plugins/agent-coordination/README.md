# Agent Coordination

`agent-coordination` is a local Codex plugin that provides a small MCP server for coordinating
multiple coding agents working in the same project.

The server stores activity and message state in SQLite. It keeps a minimal indexed schema for
project/status queries and a flexible JSON payload for areas, files, steps, notes, and agent-specific
context.

## MCP Tools

- `list_activities`
- `start_activity`
- `update_activity`
- `finish_activity`
- `post_message`
- `list_messages`
- `check_conflicts`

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
