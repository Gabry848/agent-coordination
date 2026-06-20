#!/usr/bin/env python3
"""Small stdio MCP server for coordinating concurrent coding agents."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import traceback
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


SERVER_NAME = "agent-coordination"
SERVER_VERSION = "0.1.0"
PROTOCOL_VERSION = "2024-11-05"

ACTIVE_STATUSES = {"planning", "waiting", "editing", "testing", "blocked", "reviewing"}
FINISHED_STATUSES = {"done", "abandoned"}
VALID_STATUSES = ACTIVE_STATUSES | FINISHED_STATUSES


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def short_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def db_path() -> Path:
    configured = os.environ.get("AGENT_COORDINATION_DB")
    if configured:
        return Path(configured).expanduser()
    base = Path(os.environ.get("TMPDIR", "/private/tmp"))
    return base / "agent-coordination" / "coordination.sqlite3"


def load_json(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def dump_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True)


def as_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    return [str(value)]


def compact_text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value).strip()


class CoordinationStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.init_schema()

    def init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS activities (
                id TEXT PRIMARY KEY,
                project TEXT NOT NULL,
                agent TEXT NOT NULL,
                title TEXT NOT NULL,
                status TEXT NOT NULL,
                summary TEXT NOT NULL DEFAULT '',
                worktree TEXT,
                branch TEXT,
                priority TEXT NOT NULL DEFAULT 'normal',
                eta_minutes INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                data_json TEXT NOT NULL DEFAULT '{}'
            );

            CREATE INDEX IF NOT EXISTS idx_activities_project_status
                ON activities(project, status, updated_at);
            CREATE INDEX IF NOT EXISTS idx_activities_expiry
                ON activities(project, expires_at);

            CREATE TABLE IF NOT EXISTS messages (
                id TEXT PRIMARY KEY,
                project TEXT NOT NULL,
                from_agent TEXT NOT NULL,
                to_agent TEXT,
                to_activity_id TEXT,
                severity TEXT NOT NULL DEFAULT 'info',
                message TEXT NOT NULL,
                created_at TEXT NOT NULL,
                read_at TEXT,
                data_json TEXT NOT NULL DEFAULT '{}'
            );

            CREATE INDEX IF NOT EXISTS idx_messages_project_created
                ON messages(project, created_at);
            CREATE INDEX IF NOT EXISTS idx_messages_targets
                ON messages(project, to_agent, to_activity_id);
            """
        )
        self.conn.commit()

    def row_to_activity(self, row: sqlite3.Row, include_details: bool = False) -> dict[str, Any]:
        data = load_json(row["data_json"], {})
        expires_at = parse_iso(row["expires_at"])
        stale = bool(expires_at and expires_at < now_utc() and row["status"] not in FINISHED_STATUSES)
        activity = {
            "id": row["id"],
            "project": row["project"],
            "agent": row["agent"],
            "title": row["title"],
            "status": "stale" if stale else row["status"],
            "summary": row["summary"],
            "areas": as_str_list(data.get("areas")),
            "files": as_str_list(data.get("files")),
            "eta_minutes": row["eta_minutes"],
            "updated_at": row["updated_at"],
            "expires_at": row["expires_at"],
            "stale": stale,
        }
        if include_details:
            activity.update(
                {
                    "worktree": row["worktree"],
                    "branch": row["branch"],
                    "priority": row["priority"],
                    "created_at": row["created_at"],
                    "notes": data.get("notes", ""),
                    "progress": data.get("progress", ""),
                    "steps": data.get("steps", []),
                    "data": data,
                }
            )
        return activity

    def list_activities(self, args: dict[str, Any]) -> dict[str, Any]:
        project = required_text(args, "project")
        include_done = bool(args.get("include_done", False))
        include_details = bool(args.get("include_details", False))
        include_stale = bool(args.get("include_stale", True))
        limit = int(args.get("limit", 25))
        requested_areas = set(as_str_list(args.get("areas")))
        requested_files = set(as_str_list(args.get("files")))

        sql = "SELECT * FROM activities WHERE project = ?"
        params: list[Any] = [project]
        if not include_done:
            sql += " AND status NOT IN ('done', 'abandoned')"
        sql += " ORDER BY updated_at DESC LIMIT ?"
        params.append(max(1, min(limit * 4, 200)))

        activities: list[dict[str, Any]] = []
        for row in self.conn.execute(sql, params):
            data = load_json(row["data_json"], {})
            area_set = set(as_str_list(data.get("areas")))
            file_set = set(as_str_list(data.get("files")))
            if requested_areas and not (requested_areas & area_set):
                continue
            if requested_files and not (requested_files & file_set):
                continue
            activity = self.row_to_activity(row, include_details=include_details)
            if activity["stale"] and not include_stale:
                continue
            if include_details:
                activity["recent_messages"] = self.recent_messages_for_activity(project, activity["id"])
            activities.append(activity)
            if len(activities) >= limit:
                break

        return {"activities": activities, "count": len(activities), "database": str(self.path)}

    def start_activity(self, args: dict[str, Any]) -> dict[str, Any]:
        project = required_text(args, "project")
        agent = required_text(args, "agent")
        title = required_text(args, "title")
        status = compact_text(args.get("status"), "planning")
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid status '{status}'. Use one of: {', '.join(sorted(VALID_STATUSES))}")

        created_at = iso(now_utc())
        ttl_minutes = int(args.get("ttl_minutes", 60))
        expires_at = iso(now_utc() + timedelta(minutes=max(5, ttl_minutes)))
        data = {
            "areas": as_str_list(args.get("areas")),
            "files": as_str_list(args.get("files")),
            "notes": compact_text(args.get("notes")),
            "progress": compact_text(args.get("progress")),
            "steps": args.get("steps", []),
            "freeform": args.get("freeform", {}),
        }
        extra_data = args.get("data")
        if isinstance(extra_data, dict):
            data.update(extra_data)

        activity_id = short_id("act")
        self.conn.execute(
            """
            INSERT INTO activities (
                id, project, agent, title, status, summary, worktree, branch, priority,
                eta_minutes, created_at, updated_at, expires_at, data_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                activity_id,
                project,
                agent,
                title,
                status,
                compact_text(args.get("summary")),
                optional_text(args.get("worktree")),
                optional_text(args.get("branch")),
                compact_text(args.get("priority"), "normal"),
                optional_int(args.get("eta_minutes")),
                created_at,
                created_at,
                expires_at,
                dump_json(data),
            ),
        )
        self.conn.commit()
        activity = self.get_activity(activity_id, include_details=True)
        conflicts = self.check_conflicts(
            {
                "project": project,
                "requester_agent": agent,
                "areas": data["areas"],
                "files": data["files"],
                "exclude_activity_id": activity_id,
            }
        )
        return {"activity": activity, "conflicts": conflicts}

    def update_activity(self, args: dict[str, Any]) -> dict[str, Any]:
        activity_id = required_text(args, "activity_id")
        row = self.fetch_activity_row(activity_id)
        data = load_json(row["data_json"], {})
        updates: dict[str, Any] = {}

        for key in ["title", "summary", "worktree", "branch", "priority"]:
            if key in args:
                updates[key] = compact_text(args.get(key))
        if "status" in args:
            status = compact_text(args.get("status"))
            if status not in VALID_STATUSES:
                raise ValueError(f"Invalid status '{status}'. Use one of: {', '.join(sorted(VALID_STATUSES))}")
            updates["status"] = status
        if "eta_minutes" in args:
            updates["eta_minutes"] = optional_int(args.get("eta_minutes"))

        for key in ["areas", "files"]:
            if key in args:
                data[key] = as_str_list(args.get(key))
        for key in ["notes", "progress"]:
            if key in args:
                data[key] = compact_text(args.get(key))
        if "steps" in args:
            data["steps"] = args.get("steps", [])
        if "freeform" in args:
            data["freeform"] = args.get("freeform", {})
        extra_data = args.get("data")
        if isinstance(extra_data, dict):
            data.update(extra_data)

        ttl_minutes = int(args.get("ttl_minutes", 60))
        updates["updated_at"] = iso(now_utc())
        updates["expires_at"] = iso(now_utc() + timedelta(minutes=max(5, ttl_minutes)))
        updates["data_json"] = dump_json(data)

        assignments = ", ".join(f"{key} = ?" for key in updates)
        values = list(updates.values()) + [activity_id]
        self.conn.execute(f"UPDATE activities SET {assignments} WHERE id = ?", values)
        self.conn.commit()
        return {"activity": self.get_activity(activity_id, include_details=True)}

    def finish_activity(self, args: dict[str, Any]) -> dict[str, Any]:
        activity_id = required_text(args, "activity_id")
        outcome = compact_text(args.get("outcome"), "completed")
        status = "abandoned" if outcome in {"abandoned", "cancelled", "canceled"} else "done"
        row = self.fetch_activity_row(activity_id)
        data = load_json(row["data_json"], {})
        data["outcome"] = outcome
        if "changed_files" in args:
            data["changed_files"] = as_str_list(args.get("changed_files"))
        if "notes" in args:
            data["finish_notes"] = compact_text(args.get("notes"))

        updated_at = iso(now_utc())
        summary = compact_text(args.get("summary"), row["summary"])
        self.conn.execute(
            """
            UPDATE activities
            SET status = ?, summary = ?, updated_at = ?, expires_at = ?, data_json = ?
            WHERE id = ?
            """,
            (status, summary, updated_at, updated_at, dump_json(data), activity_id),
        )
        self.conn.commit()
        return {"activity": self.get_activity(activity_id, include_details=True)}

    def post_message(self, args: dict[str, Any]) -> dict[str, Any]:
        project = required_text(args, "project")
        from_agent = required_text(args, "from_agent")
        message = required_text(args, "message")
        message_id = short_id("msg")
        created_at = iso(now_utc())
        self.conn.execute(
            """
            INSERT INTO messages (
                id, project, from_agent, to_agent, to_activity_id, severity,
                message, created_at, read_at, data_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                message_id,
                project,
                from_agent,
                optional_text(args.get("to_agent")),
                optional_text(args.get("to_activity_id")),
                compact_text(args.get("severity"), "info"),
                message,
                created_at,
                None,
                dump_json(args.get("data", {})),
            ),
        )
        self.conn.commit()
        return {"message": self.get_message(message_id)}

    def list_messages(self, args: dict[str, Any]) -> dict[str, Any]:
        project = required_text(args, "project")
        agent = optional_text(args.get("agent"))
        activity_id = optional_text(args.get("activity_id"))
        include_broadcast = bool(args.get("include_broadcast", True))
        limit = max(1, min(int(args.get("limit", 25)), 100))

        sql = "SELECT * FROM messages WHERE project = ?"
        params: list[Any] = [project]
        clauses: list[str] = []
        if agent:
            if include_broadcast:
                clauses.append("(to_agent = ? OR to_agent IS NULL)")
            else:
                clauses.append("to_agent = ?")
            params.append(agent)
        if activity_id:
            clauses.append("(to_activity_id = ? OR to_activity_id IS NULL)")
            params.append(activity_id)
        if "since" in args:
            clauses.append("created_at >= ?")
            params.append(compact_text(args.get("since")))
        if clauses:
            sql += " AND " + " AND ".join(clauses)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)

        messages = [self.row_to_message(row) for row in self.conn.execute(sql, params)]
        return {"messages": messages, "count": len(messages)}

    def check_conflicts(self, args: dict[str, Any]) -> dict[str, Any]:
        project = required_text(args, "project")
        requester_agent = optional_text(args.get("requester_agent"))
        exclude_activity_id = optional_text(args.get("exclude_activity_id"))
        requested_areas = set(as_str_list(args.get("areas")))
        requested_files = set(as_str_list(args.get("files")))
        include_stale = bool(args.get("include_stale", False))

        rows = self.conn.execute(
            """
            SELECT * FROM activities
            WHERE project = ? AND status NOT IN ('done', 'abandoned')
            ORDER BY updated_at DESC
            """,
            (project,),
        )
        conflicts: list[dict[str, Any]] = []
        highest = "none"
        should_wait = False
        for row in rows:
            if exclude_activity_id and row["id"] == exclude_activity_id:
                continue
            if requester_agent and row["agent"] == requester_agent:
                continue
            activity = self.row_to_activity(row, include_details=True)
            if activity["stale"] and not include_stale:
                continue
            areas = set(activity["areas"])
            files = set(activity["files"])
            file_overlap = sorted(requested_files & files)
            area_overlap = sorted(requested_areas & areas)
            level = "same_project"
            if area_overlap:
                level = "area_overlap"
            if file_overlap:
                level = "file_overlap"
            if activity["status"] == "blocked":
                level = "blocking" if level != "same_project" else "blocked_peer"
            if activity["stale"]:
                level = "stale"
            if level in {"file_overlap", "blocking"}:
                should_wait = True
            highest = stronger_level(highest, level)
            conflicts.append(
                {
                    "activity_id": activity["id"],
                    "agent": activity["agent"],
                    "title": activity["title"],
                    "status": activity["status"],
                    "summary": activity["summary"],
                    "level": level,
                    "area_overlap": area_overlap,
                    "file_overlap": file_overlap,
                    "eta_minutes": activity["eta_minutes"],
                    "updated_at": activity["updated_at"],
                }
            )

        return {
            "level": highest,
            "should_wait": should_wait,
            "conflicting_activities": conflicts,
            "recommendation": recommendation_for(highest, should_wait),
        }

    def get_activity(self, activity_id: str, include_details: bool = False) -> dict[str, Any]:
        return self.row_to_activity(self.fetch_activity_row(activity_id), include_details=include_details)

    def fetch_activity_row(self, activity_id: str) -> sqlite3.Row:
        row = self.conn.execute("SELECT * FROM activities WHERE id = ?", (activity_id,)).fetchone()
        if row is None:
            raise ValueError(f"Unknown activity_id: {activity_id}")
        return row

    def get_message(self, message_id: str) -> dict[str, Any]:
        row = self.conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
        if row is None:
            raise ValueError(f"Unknown message_id: {message_id}")
        return self.row_to_message(row)

    def row_to_message(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "project": row["project"],
            "from_agent": row["from_agent"],
            "to_agent": row["to_agent"],
            "to_activity_id": row["to_activity_id"],
            "severity": row["severity"],
            "message": row["message"],
            "created_at": row["created_at"],
            "read_at": row["read_at"],
            "data": load_json(row["data_json"], {}),
        }

    def recent_messages_for_activity(self, project: str, activity_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT * FROM messages
            WHERE project = ? AND (to_activity_id = ? OR to_activity_id IS NULL)
            ORDER BY created_at DESC LIMIT 5
            """,
            (project, activity_id),
        )
        return [self.row_to_message(row) for row in rows]


def required_text(args: dict[str, Any], key: str) -> str:
    value = compact_text(args.get(key))
    if not value:
        raise ValueError(f"Missing required argument: {key}")
    return value


def optional_text(value: Any) -> str | None:
    text = compact_text(value)
    return text or None


def optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    return int(value)


def stronger_level(current: str, candidate: str) -> str:
    order = {
        "none": 0,
        "stale": 1,
        "same_project": 2,
        "blocked_peer": 3,
        "area_overlap": 4,
        "file_overlap": 5,
        "blocking": 6,
    }
    return candidate if order.get(candidate, 0) > order.get(current, 0) else current


def recommendation_for(level: str, should_wait: bool) -> str:
    if level == "none":
        return "No active coordination conflict was found."
    if should_wait:
        return "Wait briefly or coordinate before editing overlapping files."
    if level == "area_overlap":
        return "Coordinate with the other agent and avoid overlapping files until scope is clear."
    if level in {"same_project", "blocked_peer"}:
        return "Proceed carefully, update your activity, and watch for messages."
    if level == "stale":
        return "The only matching activity is stale; proceed but mention the stale activity in your notes."
    return "Review the listed activity before proceeding."


TOOL_SCHEMAS: dict[str, dict[str, Any]] = {
    "list_activities": {
        "description": "List active or completed activities for a project. Compact by default; set include_details for steps, notes, and recent messages.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "worktree": {"type": "string"},
                "areas": {"type": "array", "items": {"type": "string"}},
                "files": {"type": "array", "items": {"type": "string"}},
                "include_done": {"type": "boolean", "default": False},
                "include_stale": {"type": "boolean", "default": True},
                "include_details": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "default": 25},
            },
            "required": ["project"],
        },
    },
    "start_activity": {
        "description": "Declare that an agent is starting or reserving work on a project area.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "agent": {"type": "string"},
                "title": {"type": "string"},
                "summary": {"type": "string"},
                "status": {"type": "string", "default": "planning"},
                "worktree": {"type": "string"},
                "branch": {"type": "string"},
                "areas": {"type": "array", "items": {"type": "string"}},
                "files": {"type": "array", "items": {"type": "string"}},
                "eta_minutes": {"type": "integer"},
                "ttl_minutes": {"type": "integer", "default": 60},
                "priority": {"type": "string", "default": "normal"},
                "notes": {"type": "string"},
                "progress": {"type": "string"},
                "steps": {"type": "array", "items": {"type": "object"}},
                "freeform": {"type": "object"},
                "data": {"type": "object"},
            },
            "required": ["project", "agent", "title"],
        },
    },
    "update_activity": {
        "description": "Update status, scope, files, progress, steps, notes, or flexible activity data.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "activity_id": {"type": "string"},
                "title": {"type": "string"},
                "summary": {"type": "string"},
                "status": {"type": "string"},
                "worktree": {"type": "string"},
                "branch": {"type": "string"},
                "areas": {"type": "array", "items": {"type": "string"}},
                "files": {"type": "array", "items": {"type": "string"}},
                "eta_minutes": {"type": "integer"},
                "ttl_minutes": {"type": "integer", "default": 60},
                "priority": {"type": "string"},
                "notes": {"type": "string"},
                "progress": {"type": "string"},
                "steps": {"type": "array", "items": {"type": "object"}},
                "freeform": {"type": "object"},
                "data": {"type": "object"},
            },
            "required": ["activity_id"],
        },
    },
    "finish_activity": {
        "description": "Close an activity as completed or abandoned and record final summary/files.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "activity_id": {"type": "string"},
                "outcome": {"type": "string", "default": "completed"},
                "summary": {"type": "string"},
                "changed_files": {"type": "array", "items": {"type": "string"}},
                "notes": {"type": "string"},
            },
            "required": ["activity_id"],
        },
    },
    "post_message": {
        "description": "Post a short coordination message to a project, agent, or activity.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "from_agent": {"type": "string"},
                "message": {"type": "string"},
                "to_agent": {"type": "string"},
                "to_activity_id": {"type": "string"},
                "severity": {"type": "string", "default": "info"},
                "data": {"type": "object"},
            },
            "required": ["project", "from_agent", "message"],
        },
    },
    "list_messages": {
        "description": "List recent project, agent, or activity coordination messages.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "agent": {"type": "string"},
                "activity_id": {"type": "string"},
                "since": {"type": "string"},
                "include_broadcast": {"type": "boolean", "default": True},
                "limit": {"type": "integer", "default": 25},
            },
            "required": ["project"],
        },
    },
    "check_conflicts": {
        "description": "Check active activities for same-project, area, or file overlaps.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "requester_agent": {"type": "string"},
                "areas": {"type": "array", "items": {"type": "string"}},
                "files": {"type": "array", "items": {"type": "string"}},
                "include_stale": {"type": "boolean", "default": False},
                "exclude_activity_id": {"type": "string"},
            },
            "required": ["project"],
        },
    },
}


class JsonRpcServer:
    def __init__(self) -> None:
        self.store = CoordinationStore(db_path())

    def run(self) -> None:
        for line in sys.stdin:
            if not line.strip():
                continue
            try:
                message = json.loads(line)
                response = self.handle_message(message)
                if response is not None:
                    self.write(response)
            except Exception as exc:
                self.write(error_response(None, -32603, str(exc)))

    def handle_message(self, message: dict[str, Any]) -> dict[str, Any] | None:
        method = message.get("method")
        request_id = message.get("id")
        params = message.get("params") or {}

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                },
            }
        if method == "notifications/initialized":
            return None
        if method == "ping":
            return {"jsonrpc": "2.0", "id": request_id, "result": {}}
        if method == "tools/list":
            tools = [{"name": name, **schema} for name, schema in TOOL_SCHEMAS.items()]
            return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": tools}}
        if method == "tools/call":
            return self.handle_tool_call(request_id, params)
        if method in {"resources/list", "prompts/list"}:
            key = "resources" if method == "resources/list" else "prompts"
            return {"jsonrpc": "2.0", "id": request_id, "result": {key: []}}
        return error_response(request_id, -32601, f"Method not found: {method}")

    def handle_tool_call(self, request_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            if name == "list_activities":
                result = self.store.list_activities(args)
            elif name == "start_activity":
                result = self.store.start_activity(args)
            elif name == "update_activity":
                result = self.store.update_activity(args)
            elif name == "finish_activity":
                result = self.store.finish_activity(args)
            elif name == "post_message":
                result = self.store.post_message(args)
            elif name == "list_messages":
                result = self.store.list_messages(args)
            elif name == "check_conflicts":
                result = self.store.check_conflicts(args)
            else:
                raise ValueError(f"Unknown tool: {name}")
            return tool_response(request_id, result)
        except Exception as exc:
            return tool_response(request_id, {"error": str(exc)}, is_error=True)

    def write(self, message: dict[str, Any]) -> None:
        sys.stdout.write(json.dumps(message, ensure_ascii=True) + "\n")
        sys.stdout.flush()


def tool_response(request_id: Any, result: dict[str, Any], is_error: bool = False) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "result": {
            "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=True, indent=2)}],
            "isError": is_error,
        },
    }


def error_response(request_id: Any, code: int, message: str) -> dict[str, Any]:
    if os.environ.get("AGENT_COORDINATION_DEBUG"):
        traceback.print_exc(file=sys.stderr)
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


if __name__ == "__main__":
    JsonRpcServer().run()
