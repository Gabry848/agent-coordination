#!/usr/bin/env python3
"""Protocol smoke test for the agent-coordination MCP server."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "scripts" / "agent_coordination_server.py"


def call(proc: subprocess.Popen[str], request: dict) -> dict:
    assert proc.stdin is not None
    assert proc.stdout is not None
    proc.stdin.write(json.dumps(request) + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError("server exited without response")
    response = json.loads(line)
    if "error" in response:
        raise RuntimeError(response["error"])
    return response


def tool_result(response: dict) -> dict:
    text = response["result"]["content"][0]["text"]
    return json.loads(text)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        env = os.environ.copy()
        env["AGENT_COORDINATION_DB"] = str(Path(tmp) / "coordination.sqlite3")
        proc = subprocess.Popen(
            [sys.executable, str(SERVER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        try:
            call(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            tools = call(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            assert len(tools["result"]["tools"]) == 7
            started = tool_result(
                call(
                    proc,
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {
                            "name": "start_activity",
                            "arguments": {
                                "project": "demo",
                                "agent": "agent-a",
                                "title": "Edit auth",
                                "areas": ["auth"],
                                "files": ["src/auth.ts"],
                                "steps": [{"name": "inspect", "status": "planning"}],
                            },
                        },
                    },
                )
            )
            activity_id = started["activity"]["id"]
            conflicts = tool_result(
                call(
                    proc,
                    {
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "tools/call",
                        "params": {
                            "name": "check_conflicts",
                            "arguments": {
                                "project": "demo",
                                "requester_agent": "agent-b",
                                "areas": ["auth"],
                                "files": ["src/auth.ts"],
                            },
                        },
                    },
                )
            )
            assert conflicts["level"] == "file_overlap"
            message = tool_result(
                call(
                    proc,
                    {
                        "jsonrpc": "2.0",
                        "id": 5,
                        "method": "tools/call",
                        "params": {
                            "name": "post_message",
                            "arguments": {
                                "project": "demo",
                                "from_agent": "agent-b",
                                "to_activity_id": activity_id,
                                "message": "Can I touch auth config after you finish?",
                            },
                        },
                    },
                )
            )
            assert message["message"]["id"].startswith("msg_")
            listed = tool_result(
                call(
                    proc,
                    {
                        "jsonrpc": "2.0",
                        "id": 6,
                        "method": "tools/call",
                        "params": {
                            "name": "list_activities",
                            "arguments": {"project": "demo", "include_details": True},
                        },
                    },
                )
            )
            assert listed["count"] == 1
            finished = tool_result(
                call(
                    proc,
                    {
                        "jsonrpc": "2.0",
                        "id": 7,
                        "method": "tools/call",
                        "params": {
                            "name": "finish_activity",
                            "arguments": {
                                "activity_id": activity_id,
                                "summary": "Auth edit completed",
                                "changed_files": ["src/auth.ts"],
                            },
                        },
                    },
                )
            )
            assert finished["activity"]["status"] == "done"
        finally:
            proc.terminate()
            proc.wait(timeout=5)
    print("agent-coordination smoke test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
