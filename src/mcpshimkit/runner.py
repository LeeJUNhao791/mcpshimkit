"""Deterministic tool schema validation, cassette/stdio execution, redaction, and output headroom guard."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import threading
from pathlib import Path
from typing import Any

from mcpshimkit import __version__
from mcpshimkit.catalog import Catalog, ToolSpec, estimate_tokens
from mcpshimkit.errors import BlockedError, UnableError
from mcpshimkit.safety import (
    RedactionReport,
    build_safe_env,
    read_text_file,
    redact_data,
    redact_text,
    write_overflow_file,
)


def _coerce_arg_value(key: str, raw_val: str, prop_schema: dict[str, Any] | None) -> Any:
    """Coerce a CLI `--arg key=value` string using the tool's JSON Schema type."""
    if not prop_schema:
        return raw_val
    expected = prop_schema.get("type")
    if isinstance(expected, list):
        types = [t for t in expected if t != "null"]
        primary = types[0] if types else None
    else:
        primary = expected

    if primary == "integer":
        if re.fullmatch(r"[+-]?\d+", raw_val.strip()):
            return int(raw_val.strip())
        raise UnableError("E_INVALID_ARG_TYPE", f"Argument {key!r} expects integer, got {raw_val!r}.")

    if primary == "number":
        try:
            val = float(raw_val.strip())
        except ValueError as exc:
            raise UnableError("E_INVALID_ARG_TYPE", f"Argument {key!r} expects number, got {raw_val!r}.") from exc
        if val != val or val in (float("inf"), float("-inf")):
            raise UnableError("E_INVALID_ARG_TYPE", f"Argument {key!r} must be a finite number.")
        return val

    if primary == "boolean":
        low = raw_val.strip().lower()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no"):
            return False
        raise UnableError("E_INVALID_ARG_TYPE", f"Argument {key!r} expects boolean (true/false), got {raw_val!r}.")

    if primary in ("array", "object"):
        try:
            parsed = json.loads(raw_val)
        except json.JSONDecodeError as exc:
            raise UnableError(
                "E_INVALID_ARG_TYPE",
                f"Argument {key!r} expects JSON {primary}, got invalid JSON: {exc.msg}",
            ) from exc
        return parsed

    if primary == "null" and raw_val.strip().lower() == "null":
        return None

    return raw_val


def parse_tool_arguments(
    tool: ToolSpec,
    arg_pairs: list[str] | None = None,
    args_json: str | None = None,
) -> dict[str, Any]:
    """Merge `--args-json` and `--arg key=value` and validate against the tool's JSON Schema."""
    merged: dict[str, Any] = {}
    if args_json is not None:
        try:
            parsed = json.loads(args_json)
        except json.JSONDecodeError as exc:
            raise UnableError("E_INVALID_ARGS_JSON", f"Malformed --args-json: {exc.msg}") from exc
        if not isinstance(parsed, dict):
            raise UnableError("E_INVALID_ARGS_JSON", "--args-json must decode to a JSON object.")
        merged.update(parsed)

    props = tool.input_schema.get("properties", {})
    if not isinstance(props, dict):
        props = {}

    for pair in arg_pairs or ():
        if "=" not in pair:
            raise UnableError(
                "E_INVALID_ARG_FORMAT",
                f"Expected --arg in key=value format, got {pair!r}.",
            )
        key, raw_val = pair.split("=", 1)
        key = key.strip()
        if not key:
            raise UnableError("E_INVALID_ARG_FORMAT", f"Empty argument key in {pair!r}.")
        prop_schema = props.get(key) if isinstance(props.get(key), dict) else None
        merged[key] = _coerce_arg_value(key, raw_val, prop_schema)

    validate_arguments_against_schema(tool, merged)
    return merged


def _matches_json_type(value: Any, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "null":
        return value is None
    return True


def validate_arguments_against_schema(tool: ToolSpec, args: dict[str, Any]) -> None:
    """Deterministically validate tool arguments against JSON Schema required/type/enum/additionalProperties."""
    schema = tool.input_schema or {}
    props = schema.get("properties", {})
    if not isinstance(props, dict):
        props = {}
    required = schema.get("required", [])
    if isinstance(required, list):
        missing = [r for r in required if r not in args or args[r] is None]
        if missing:
            raise UnableError(
                "E_MISSING_REQUIRED_ARG",
                f"Tool {tool.name!r} missing required argument(s): {', '.join(missing)}",
                details={"tool": tool.name, "missing": missing},
            )

    if schema.get("additionalProperties") is False:
        extra = sorted(set(args.keys()) - set(props.keys()))
        if extra:
            raise UnableError(
                "E_UNKNOWN_ARG",
                f"Tool {tool.name!r} received disallowed argument(s): {', '.join(extra)}",
                details={"tool": tool.name, "unknown": extra},
            )

    for key, value in args.items():
        prop_schema = props.get(key)
        if not isinstance(prop_schema, dict):
            continue
        expected_type = prop_schema.get("type")
        if isinstance(expected_type, str):
            if not _matches_json_type(value, expected_type):
                raise UnableError(
                    "E_INVALID_ARG_TYPE",
                    f"Argument {key!r} for tool {tool.name!r} must have type {expected_type!r}.",
                    details={"tool": tool.name, "argument": key, "expected_type": expected_type},
                )
        elif isinstance(expected_type, list):
            if not any(_matches_json_type(value, t) for t in expected_type if isinstance(t, str)):
                raise UnableError(
                    "E_INVALID_ARG_TYPE",
                    f"Argument {key!r} for tool {tool.name!r} must match one of types {expected_type!r}.",
                    details={"tool": tool.name, "argument": key, "expected_types": expected_type},
                )

        if "enum" in prop_schema and isinstance(prop_schema["enum"], list):
            if value not in prop_schema["enum"]:
                raise UnableError(
                    "E_INVALID_ENUM",
                    f"Argument {key!r} value {value!r} not in allowed enum {prop_schema['enum']!r}.",
                    details={"tool": tool.name, "argument": key, "allowed": prop_schema["enum"]},
                )


def _load_cassette_frames(cassette_path: Path) -> list[dict[str, Any]]:
    """Load frames from a JSON or JSONL cassette file."""
    _, raw_text = read_text_file(cassette_path, label="replay cassette")
    stripped = raw_text.strip()
    if not stripped:
        raise UnableError("E_EMPTY_CASSETTE", f"Replay cassette is empty: {cassette_path}")

    # Try standard JSON first if file does not look like multi-line JSONL
    if cassette_path.suffix.lower() != ".jsonl":
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            parsed = None
        if parsed is not None:
            if isinstance(parsed, list):
                return [item for item in parsed if isinstance(item, dict)]
            if isinstance(parsed, dict):
                for key in ("frames", "calls", "interactions", "records"):
                    if isinstance(parsed.get(key), list):
                        return [item for item in parsed[key] if isinstance(item, dict)]
                return [parsed]

    # Parse JSONL line by line
    frames: list[dict[str, Any]] = []
    for idx, line in enumerate(raw_text.splitlines(), start=1):
        line_s = line.strip()
        if not line_s or line_s.startswith("#"):
            continue
        try:
            obj = json.loads(line_s)
        except json.JSONDecodeError as exc:
            raise UnableError(
                "E_MALFORMED_CASSETTE",
                f"Malformed JSONL in cassette {cassette_path} line {idx}: {exc.msg}",
            ) from exc
        if not isinstance(obj, dict):
            raise UnableError(
                "E_MALFORMED_CASSETTE",
                f"Cassette line {idx} must be a JSON object: {cassette_path}",
            )
        frames.append(obj)
    if not frames:
        raise UnableError("E_EMPTY_CASSETTE", f"No frames found in cassette: {cassette_path}")
    return frames


def _extract_frame_meta(frame: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None, Any, dict[str, Any] | None, bool]:
    """Normalize cassette frame into (tool_name, arguments, response_payload, error_obj, is_error)."""
    req = frame.get("request") if isinstance(frame.get("request"), dict) else frame
    tool_name: str | None = None
    frame_args: dict[str, Any] | None = None

    if isinstance(req.get("tool"), str):
        tool_name = req["tool"]
        frame_args = req.get("arguments") if isinstance(req.get("arguments"), dict) else None
    elif req.get("method") == "tools/call" and isinstance(req.get("params"), dict):
        params = req["params"]
        if isinstance(params.get("name"), str):
            tool_name = params["name"]
        frame_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else None
    elif isinstance(req.get("name"), str):
        tool_name = req["name"]
        frame_args = req.get("arguments") if isinstance(req.get("arguments"), dict) else None

    resp = frame.get("response")
    if resp is None and "result" in frame:
        resp = frame["result"]

    error_obj: dict[str, Any] | None = None
    is_error = bool(frame.get("isError", False))

    if isinstance(frame.get("error"), dict):
        error_obj = frame["error"]
        is_error = True
    elif isinstance(resp, dict):
        if isinstance(resp.get("error"), dict):
            error_obj = resp["error"]
            is_error = True
        elif "result" in resp and isinstance(resp["result"], dict):
            resp = resp["result"]
            if resp.get("isError") is True:
                is_error = True
        elif resp.get("isError") is True:
            is_error = True

    return tool_name, frame_args, resp, error_obj, is_error


def execute_replay_cassette(
    cassette_path: Path,
    tool: ToolSpec,
    arguments: dict[str, Any],
) -> tuple[Any, dict[str, Any]]:
    """Replay a deterministic recorded tool response from a JSON/JSONL cassette."""
    frames = _load_cassette_frames(cassette_path)
    target_names = {tool.name, tool.original_name}

    exact_match: tuple[Any, dict[str, Any] | None, bool] | None = None
    wildcard_match: tuple[Any, dict[str, Any] | None, bool] | None = None
    fallback_match: tuple[Any, dict[str, Any] | None, bool] | None = None

    for frame in frames:
        f_tool, f_args, resp, err, is_err = _extract_frame_meta(frame)
        if f_tool not in target_names:
            continue
        if f_args is not None and f_args == arguments:
            exact_match = (resp, err, is_err)
            break
        if f_args is None or f_args == {}:
            if wildcard_match is None:
                wildcard_match = (resp, err, is_err)
        elif fallback_match is None:
            fallback_match = (resp, err, is_err)

    chosen = exact_match or wildcard_match or fallback_match
    if chosen is None:
        raise UnableError(
            "E_CASSETTE_MISS",
            f"No replay frame found in {cassette_path} for tool {tool.name!r}.",
            details={"tool": tool.name, "cassette": str(cassette_path)},
        )

    match_mode = "exact" if exact_match is not None else ("wildcard" if wildcard_match is not None else "tool_name")
    resp, err, is_err = chosen
    if is_err:
        msg = err.get("message") if isinstance(err, dict) and err.get("message") else f"Tool {tool.name!r} returned an error."
        raise BlockedError(
            "E_TOOL_ERROR",
            str(msg),
            details={"tool": tool.name, "backend": "replay_cassette", "error": err or resp},
        )
    return resp, {"backend": "replay_cassette", "match_mode": match_mode}


def _split_command(cmd_str: str) -> list[str]:
    if not cmd_str or not cmd_str.strip():
        raise UnableError("E_INVALID_STDIO_CMD", "--stdio-cmd must be a non-empty command string.")
    if os.name == "nt":
        parts = shlex.split(cmd_str, posix=False)
        cleaned: list[str] = []
        for token in parts:
            if len(token) >= 2 and token[0] == token[-1] and token[0] in ("'", '"'):
                cleaned.append(token[1:-1])
            else:
                cleaned.append(token)
        return cleaned
    return shlex.split(cmd_str, posix=True)


def _read_jsonrpc_message(stream: Any, timeout_s: float) -> dict[str, Any]:
    """Read one JSON-RPC 2.0 message (supports newline-delimited JSON and Content-Length framing)."""
    result: list[Any] = []
    error: list[BaseException] = []

    def _reader() -> None:
        try:
            while True:
                line_bytes = stream.readline()
                if not line_bytes:
                    result.append(None)
                    return
                line = line_bytes.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                if line.lower().startswith("content-length:"):
                    length = int(line.split(":", 1)[1].strip())
                    # Consume headers until blank line
                    while True:
                        hdr = stream.readline()
                        if not hdr or hdr in (b"\r\n", b"\n"):
                            break
                    body = stream.read(length)
                    result.append(json.loads(body.decode("utf-8")))
                    return
                result.append(json.loads(line))
                return
        except BaseException as exc:  # pragma: no cover - propagated cleanly
            error.append(exc)

    thread = threading.Thread(target=_reader, daemon=True)
    thread.start()
    thread.join(timeout=timeout_s)
    if thread.is_alive():
        raise UnableError("E_STDIO_TIMEOUT", f"Timed out waiting for stdio MCP server response ({timeout_s}s).")
    if error:
        raise UnableError("E_STDIO_PROTOCOL", f"Malformed JSON-RPC response from stdio server: {error[0]}")
    if not result or result[0] is None:
        raise UnableError("E_STDIO_EOF", "Stdio MCP server closed stdout before returning a response.")
    msg = result[0]
    if not isinstance(msg, dict):
        raise UnableError("E_STDIO_PROTOCOL", "JSON-RPC response must be an object.")
    return msg


def execute_stdio_single_shot(
    stdio_cmd: str,
    tool: ToolSpec,
    arguments: dict[str, Any],
    allow_env: list[str] | None = None,
    policy_env_allowlist: tuple[str, ...] | None = None,
    timeout_s: float = 15.0,
) -> tuple[Any, dict[str, Any]]:
    """Execute a single JSON-RPC 2.0 initialize + tools/call against a stdio MCP server."""
    argv = _split_command(stdio_cmd)
    safe_env = build_safe_env(allow_env=allow_env, policy_allowlist=policy_env_allowlist)

    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=safe_env,
        )
    except OSError as exc:
        raise UnableError("E_STDIO_SPAWN_FAILED", f"Failed to start stdio server {argv[0]!r}: {exc}") from exc

    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

    def _send(payload: dict[str, Any]) -> None:
        encoded = (json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
        proc.stdin.write(encoded)
        proc.stdin.flush()

    try:
        _send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "mcpshimkit", "version": __version__},
                },
            }
        )
        init_resp = _read_jsonrpc_message(proc.stdout, timeout_s=timeout_s)
        if "error" in init_resp and init_resp["error"]:
            raise BlockedError(
                "E_TOOL_ERROR",
                f"MCP initialize failed: {init_resp['error']}",
                details={"backend": "stdio", "error": init_resp["error"]},
            )

        _send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        _send(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": tool.original_name, "arguments": arguments},
            }
        )

        call_resp: dict[str, Any] | None = None
        for _ in range(16):
            msg = _read_jsonrpc_message(proc.stdout, timeout_s=timeout_s)
            if msg.get("id") == 2:
                call_resp = msg
                break
        if call_resp is None:
            raise UnableError("E_STDIO_PROTOCOL", "Did not receive matching JSON-RPC response for tools/call (id=2).")

        if "error" in call_resp and call_resp["error"]:
            err = call_resp["error"]
            msg_text = err.get("message") if isinstance(err, dict) else str(err)
            raise BlockedError(
                "E_TOOL_ERROR",
                f"Tool {tool.name!r} returned JSON-RPC error: {msg_text}",
                details={"tool": tool.name, "backend": "stdio", "error": err},
            )
        result = call_resp.get("result")
        if isinstance(result, dict) and result.get("isError") is True:
            raise BlockedError(
                "E_TOOL_ERROR",
                f"Tool {tool.name!r} returned isError=true.",
                details={"tool": tool.name, "backend": "stdio", "result": result},
            )
        return result, {
            "backend": "stdio",
            "allowed_env_keys": sorted(k for k in (allow_env or ()) if k in safe_env),
        }
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


_SEGMENT_TOKEN_RE = re.compile(r"^([^\[\]]+?)?(?:\[(\d*)\])?$")


def _parse_jq_segments(expr: str) -> list[tuple[str, Any]]:
    """Parse simplified jq-like path expressions (e.g. 'items.0.title', 'items[].title', 'a[1].b')."""
    cleaned = expr.strip()
    if cleaned.startswith("."):
        cleaned = cleaned[1:]
    if not cleaned:
        return []
    tokens: list[tuple[str, Any]] = []
    for raw_part in cleaned.split("."):
        if raw_part == "":
            raise UnableError("E_INVALID_JQ_PATH", f"Invalid empty segment in --jq-path: {expr!r}")
        if raw_part.isdigit():
            tokens.append(("index", int(raw_part)))
            continue
        # Handle chained brackets like items[][0] or items[].title
        rest = raw_part
        first = True
        while rest:
            if "[" in rest:
                prefix, bracket_rest = rest.split("[", 1)
                if "]" not in bracket_rest:
                    raise UnableError("E_INVALID_JQ_PATH", f"Unclosed '[' in --jq-path: {expr!r}")
                inside, rest = bracket_rest.split("]", 1)
                if prefix:
                    if first and prefix.isdigit():
                        tokens.append(("index", int(prefix)))
                    else:
                        tokens.append(("key", prefix))
                if inside == "":
                    tokens.append(("project", None))
                elif inside.isdigit():
                    tokens.append(("index", int(inside)))
                else:
                    raise UnableError("E_INVALID_JQ_PATH", f"Unsupported bracket token [{inside}] in --jq-path: {expr!r}")
                first = False
            else:
                tokens.append(("key", rest))
                rest = ""
    return tokens


def _eval_jq_tokens(value: Any, tokens: list[tuple[str, Any]], full_expr: str) -> Any:
    if not tokens:
        return value
    kind, arg = tokens[0]
    tail = tokens[1:]

    if kind == "key":
        if not isinstance(value, dict) or arg not in value:
            raise UnableError(
                "E_JQ_PATH_NOT_FOUND",
                f"Key {arg!r} not found while evaluating --jq-path {full_expr!r}.",
            )
        return _eval_jq_tokens(value[arg], tail, full_expr)

    if kind == "index":
        if not isinstance(value, list) or arg < 0 or arg >= len(value):
            raise UnableError(
                "E_JQ_PATH_NOT_FOUND",
                f"Index {arg} out of bounds while evaluating --jq-path {full_expr!r}.",
            )
        return _eval_jq_tokens(value[arg], tail, full_expr)

    if kind == "project":
        if not isinstance(value, list):
            raise UnableError(
                "E_JQ_PATH_NOT_FOUND",
                f"Expected array for '[]' projection while evaluating --jq-path {full_expr!r}.",
            )
        return [_eval_jq_tokens(item, tail, full_expr) for item in value]

    raise UnableError("E_INVALID_JQ_PATH", f"Unsupported path operation {kind!r}.")


def _unwrap_mcp_payload(raw_response: Any) -> tuple[Any, Any]:
    """Return (primary_data, envelope_data) so --jq-path works cleanly on MCP text/JSON envelopes."""
    if isinstance(raw_response, dict) and isinstance(raw_response.get("content"), list):
        text_parts = [
            item["text"]
            for item in raw_response["content"]
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
        ]
        if text_parts:
            joined = "\n".join(text_parts)
            stripped = joined.strip()
            if (stripped.startswith("{") and stripped.endswith("}")) or (
                stripped.startswith("[") and stripped.endswith("]")
            ):
                try:
                    return json.loads(stripped), raw_response
                except json.JSONDecodeError:
                    return joined, raw_response
            return joined, raw_response
    return raw_response, raw_response


def apply_jq_path(raw_response: Any, expr: str) -> Any:
    """Apply simplified jq dot/index/projection filtering to structured tool output."""
    tokens = _parse_jq_segments(expr)
    primary, envelope = _unwrap_mcp_payload(raw_response)
    try:
        return _eval_jq_tokens(primary, tokens, expr)
    except UnableError:
        if envelope is not primary:
            return _eval_jq_tokens(envelope, tokens, expr)
        raise


def _render_output_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, indent=2, ensure_ascii=False)


def apply_output_guard(
    tool_name: str,
    raw_response: Any,
    jq_path: str | None = None,
    redact: bool = True,
    max_lines: int | None = None,
    max_chars: int | None = None,
    overflow_dir: Path | None = None,
    strict_output_guard: bool = False,
) -> dict[str, Any]:
    """Apply --jq-path filtering, redaction, headroom truncation, and create-only overflow spilling."""
    if max_lines is not None and max_lines <= 0:
        raise UnableError("E_INVALID_ARG", "--max-lines must be a positive integer.")
    if max_chars is not None and max_chars <= 0:
        raise UnableError("E_INVALID_ARG", "--max-chars must be a positive integer.")

    if jq_path is not None:
        selected = apply_jq_path(raw_response, jq_path)
    else:
        selected, _ = _unwrap_mcp_payload(raw_response)

    redaction_report = RedactionReport()
    if redact:
        selected, redaction_report = redact_data(selected, redaction_report)

    full_text = _render_output_text(selected)
    if redact:
        # Ensure any text serialization also has zero residual leak patterns
        full_text, redaction_report = redact_text(full_text, redaction_report)

    all_lines = full_text.splitlines()
    total_lines = len(all_lines)
    total_chars = len(full_text)
    total_tokens = estimate_tokens(full_text)

    truncated = False
    reasons: list[str] = []
    preview_text = full_text

    if max_lines is not None and total_lines > max_lines:
        preview_text = "\n".join(all_lines[:max_lines])
        truncated = True
        reasons.append(f"max_lines({total_lines}>{max_lines})")

    if max_chars is not None and len(preview_text) > max_chars:
        preview_text = preview_text[:max_chars]
        truncated = True
        reasons.append(f"max_chars({total_chars}>{max_chars})")

    overflow_file: str | None = None
    if truncated and overflow_dir is not None:
        saved = write_overflow_file(overflow_dir, tool_name, full_text)
        overflow_file = str(saved)

    guard_meta = {
        "jq_path": jq_path,
        "redacted": redact,
        "redaction": redaction_report.to_dict(),
        "total_lines": total_lines,
        "total_chars": total_chars,
        "total_estimated_tokens": total_tokens,
        "returned_lines": len(preview_text.splitlines()),
        "returned_chars": len(preview_text),
        "returned_estimated_tokens": estimate_tokens(preview_text),
        "truncated": truncated,
        "truncation_reasons": reasons,
        "overflow_file": overflow_file,
    }

    if truncated and strict_output_guard:
        raise BlockedError(
            "E_OUTPUT_GUARD_BLOCKED",
            f"Output from tool {tool_name!r} exceeded headroom limit ({', '.join(reasons)}).",
            details={"guard": guard_meta, "preview": preview_text},
        )

    return {
        "output": preview_text,
        "structured_output": selected if not truncated else None,
        "guard": guard_meta,
    }


def run_tool(
    catalog: Catalog,
    tool_name: str,
    arg_pairs: list[str] | None = None,
    args_json: str | None = None,
    replay_cassette: Path | None = None,
    stdio_cmd: str | None = None,
    allow_servers: list[str] | None = None,
    allow_env: list[str] | None = None,
    jq_path: str | None = None,
    max_lines: int | None = None,
    max_chars: int | None = None,
    overflow_dir: Path | None = None,
    redact: bool = True,
    strict_output_guard: bool = False,
    timeout_s: float = 15.0,
) -> dict[str, Any]:
    """Validate arguments, check server/env policy, execute tool, and apply output guardrails."""
    tools_by_name = catalog.tool_map()
    tool = tools_by_name.get(tool_name)
    if tool is None:
        # Also allow matching by original_name if unambiguous
        matches = [t for t in catalog.tools if t.original_name == tool_name]
        if len(matches) == 1:
            tool = matches[0]
        else:
            raise UnableError(
                "E_UNKNOWN_TOOL",
                f"Tool {tool_name!r} not found in catalog/manifest.",
                details={"tool": tool_name, "available_count": len(catalog.tools)},
            )

    # Enforce server policy from manifest and/or runtime --allow-server
    if catalog.allowed_servers is not None and tool.server not in catalog.allowed_servers:
        raise BlockedError(
            "E_SERVER_NOT_ALLOWED",
            f"Server {tool.server!r} is disallowed by manifest policy.",
            details={"server": tool.server, "allowed_servers": list(catalog.allowed_servers)},
        )
    if allow_servers:
        if tool.server not in set(allow_servers):
            raise BlockedError(
                "E_SERVER_NOT_ALLOWED",
                f"Server {tool.server!r} is not in --allow-server allowlist.",
                details={"server": tool.server, "allowed_servers": sorted(set(allow_servers))},
            )

    validated_args = parse_tool_arguments(tool, arg_pairs=arg_pairs, args_json=args_json)

    if replay_cassette is None and stdio_cmd is None:
        raise UnableError(
            "E_NO_EXECUTION_BACKEND",
            "Specify either --replay-cassette <file> (offline) or --stdio-cmd <command> (live stdio JSON-RPC).",
        )
    if replay_cassette is not None and stdio_cmd is not None:
        raise UnableError(
            "E_CONFLICTING_BACKENDS",
            "Specify only one of --replay-cassette or --stdio-cmd.",
        )

    if replay_cassette is not None:
        raw_response, backend_meta = execute_replay_cassette(replay_cassette, tool, validated_args)
    else:
        assert stdio_cmd is not None
        raw_response, backend_meta = execute_stdio_single_shot(
            stdio_cmd=stdio_cmd,
            tool=tool,
            arguments=validated_args,
            allow_env=allow_env,
            policy_env_allowlist=catalog.safe_env_allowlist,
            timeout_s=timeout_s,
        )

    guarded = apply_output_guard(
        tool_name=tool.name,
        raw_response=raw_response,
        jq_path=jq_path,
        redact=redact,
        max_lines=max_lines,
        max_chars=max_chars,
        overflow_dir=overflow_dir,
        strict_output_guard=strict_output_guard,
    )

    return {
        "status": "ok",
        "tool": tool.name,
        "server": tool.server,
        "arguments": validated_args,
        "execution": backend_meta,
        "output": guarded["output"],
        "structured_output": guarded["structured_output"],
        "guard": guarded["guard"],
    }
