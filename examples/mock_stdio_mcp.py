#!/usr/bin/env python3
"""Minimal zero-dependency stdio JSON-RPC 2.0 MCP server for offline tests and demos."""

from __future__ import annotations

import json
import os
import sys


def _send(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, separators=(",", ":"), ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> int:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue

        method = msg.get("method")
        msg_id = msg.get("id")

        if method == "initialize":
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "mock-stdio-mcp", "version": "0.1.0"},
                    },
                }
            )
        elif method == "notifications/initialized":
            continue
        elif method == "tools/call":
            params = msg.get("params") or {}
            name = params.get("name", "")
            args = params.get("arguments") or {}

            if name == "echo_env":
                env_key = str(args.get("env_key", "MCPSHIMKIT_ALLOWED_VAR"))
                secret_key = str(args.get("secret_key", "MCPSHIMKIT_SECRET_TOKEN"))
                payload = {
                    "allowed_present": env_key in os.environ,
                    "allowed_value": os.environ.get(env_key),
                    "secret_present": secret_key in os.environ,
                    "host_note": r"Loaded config from C:\Users\demo_dev\app\config.json",
                }
                _send(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps(payload)}],
                            "isError": False,
                        },
                    }
                )
            elif name == "fail_tool":
                _send(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "error": {"code": -32000, "message": "Simulated upstream policy rejection"},
                    }
                )
            else:
                _send(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {
                            "content": [
                                {
                                    "type": "text",
                                    "text": json.dumps({"tool": name, "arguments": args, "ok": True}),
                                }
                            ],
                            "isError": False,
                        },
                    }
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
