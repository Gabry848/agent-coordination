---
name: agent-coordination-workflow
description: Coordinate with other coding agents before editing shared projects by using the agent-coordination MCP tools for activity discovery, conflict checks, updates, messages, waits, and closure.
---

# Agent Coordination Workflow

Use this skill whenever work may overlap with other active agents in the same project. The MCP
server is a shared coordination board, not an orchestrator: agents remain responsible for judgment,
scope control, user communication, and final verification.

## Tools

Use the `agent-coordination` MCP server tools:

- `list_activities`: compact project activity list by default; use `include_details: true` only when
  the compact view indicates a likely conflict or useful message context.
- `check_conflicts`: compare planned `areas` and `files` with active work.
- `start_activity`: declare intent before editing.
- `update_activity`: refresh status, ETA, areas, files, steps, notes, and freeform context.
- `post_message`: ask another agent to clarify, hand off, or coordinate.
- `list_messages`: check messages after waiting or before entering an overlapping area.
- `finish_activity`: close work with outcome, summary, and changed files.

## Activity Shape

Keep the required fields clear and compact:

- `project`: stable repo or product identifier.
- `agent`: stable session/thread/agent label.
- `title`: short human-readable task.
- `summary`: one sentence about current work.
- `status`: one of `planning`, `waiting`, `editing`, `testing`, `blocked`, `reviewing`, `done`,
  `abandoned`.

Prefer structured hints when known:

- `worktree`, `branch`
- `areas`: semantic areas such as `auth`, `cli`, `mcp-server`, `docs`, `tests`.
- `files`: exact paths only when known.
- `eta_minutes`
- `steps`: list of objects with at least `name` and `status`.
- `notes`, `progress`, `freeform`, or `data` for flexible context.

Do not over-model. Put details that only humans or LLMs need into `notes`, `progress`, `steps`, or
`freeform`.

## Required Workflow

1. Before editing, infer the likely `project`, `worktree`, `branch`, `areas`, and known `files`.
2. Call `check_conflicts` or `list_activities` for the project and planned areas/files.
3. Call `start_activity` before making edits. Start with `status: planning` unless editing begins
   immediately.
4. After inspecting the code, call `update_activity` with better `areas`, `files`, `summary`, and
   `steps`.
5. Before changing files, set `status: editing`.
6. When testing or reviewing, set `status: testing` or `reviewing`.
7. At completion, call `finish_activity` with a final summary and changed files.

## Conflict Behavior

Treat conflicts as soft coordination signals, not hard locks.

- `file_overlap` or `blocking`: coordinate before editing the overlapping file. Prefer a short wait
  or message.
- `area_overlap`: check details, message if unclear, and avoid overlapping files until scope is
  clear.
- `same_project`: proceed carefully and keep the activity updated.
- `stale`: mention the stale activity in notes and proceed unless the stale activity shows a clear
  risk.

If you can safely do non-overlapping work first, do that instead of waiting.

## Waiting Behavior

Never sleep for a long ETA blindly. Use short cycles:

- light conflict: wait 1-3 minutes, then recheck.
- strong conflict with short ETA: wait 3-5 minutes, then recheck.
- after each wait, call `list_activities` and `list_messages`.
- after 2-3 unchanged cycles, mark your own activity `blocked` or ask the user how to proceed.

When waiting, update your activity with `status: waiting`, a short reason, and fresh `eta_minutes`.

## Messaging

Use concise coordination messages:

- ask whether another agent is still editing an area or file.
- announce that you will work around their scope.
- hand off when you finish an area they were waiting on.

Messages are not a substitute for updating activities. If your scope changes, call
`update_activity`.

## Cleanup

Always close activities you started. Use:

- `finish_activity` with `outcome: completed` for completed work.
- `finish_activity` with `outcome: abandoned` if you stop without completing.

Include changed files when possible, and keep the final summary short.
