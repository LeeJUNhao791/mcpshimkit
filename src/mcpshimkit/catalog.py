"""MCP catalog/config parsing, normalization, and deterministic token auditing."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mcpshimkit.errors import BlockedError, UnableError
from mcpshimkit.safety import read_json_file

TOKEN_HEURISTIC_NAME = "ceil(chars / 4)"
_TOOL_NAME_SAFE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


def estimate_tokens(text: str) -> int:
    """Deterministic token estimate heuristic: ceil(chars / 4).

    This is a transparent, vendor-neutral approximation for local budget comparisons,
    not an exact provider billing tokenizer count.
    """
    if not text:
        return 0
    return math.ceil(len(text) / 4)


@dataclass(frozen=True)
class ToolSpec:
    """Normalized MCP tool definition."""

    name: str
    server: str
    description: str
    input_schema: dict[str, Any]
    original_name: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "original_name": self.original_name,
            "server": self.server,
            "description": self.description,
            "inputSchema": self.input_schema,
        }


@dataclass(frozen=True)
class ServerSpec:
    """Normalized MCP server metadata."""

    name: str
    command: str | None = None
    args: tuple[str, ...] = ()
    env_keys: tuple[str, ...] = ()
    tool_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "tool_count": self.tool_count,
        }
        if self.command is not None:
            data["command"] = self.command
        if self.args:
            data["args"] = list(self.args)
        if self.env_keys:
            data["configured_env_keys"] = list(self.env_keys)
        return data


@dataclass
class Catalog:
    """Normalized collection of MCP servers and tools loaded from catalog, config, or manifest."""

    source_kind: str
    source_sha256: str
    raw_bytes: int
    raw_chars: int
    servers: dict[str, ServerSpec] = field(default_factory=dict)
    tools: list[ToolSpec] = field(default_factory=list)
    allowed_servers: tuple[str, ...] | None = None
    safe_env_allowlist: tuple[str, ...] | None = None

    def tool_map(self) -> dict[str, ToolSpec]:
        return {tool.name: tool for tool in self.tools}

    def compact_json(self) -> str:
        """Canonical compact JSON representation of all MCP tool schemas."""
        payload = {
            "servers": {
                srv_name: {
                    "tools": [
                        {
                            "name": t.original_name,
                            "description": t.description,
                            "inputSchema": t.input_schema,
                        }
                        for t in self.tools
                        if t.server == srv_name
                    ]
                }
                for srv_name in sorted(self.servers.keys())
            }
        }
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


def _normalize_tool(raw_tool: Any, server_name: str, seen_names: set[str]) -> ToolSpec:
    if not isinstance(raw_tool, dict):
        raise UnableError("E_INVALID_TOOL_SCHEMA", f"Tool entry in server {server_name!r} must be an object.")
    orig_name = raw_tool.get("name")
    if not isinstance(orig_name, str) or not orig_name.strip():
        raise UnableError("E_INVALID_TOOL_SCHEMA", f"Tool entry in server {server_name!r} missing string 'name'.")
    orig_name = orig_name.strip()
    if not _TOOL_NAME_SAFE_RE.match(orig_name):
        raise UnableError(
            "E_INVALID_TOOL_NAME",
            f"Tool name {orig_name!r} contains unsupported characters.",
        )

    cli_name = orig_name
    if cli_name in seen_names:
        candidate = f"{server_name}__{orig_name}"
        if candidate in seen_names:
            raise UnableError(
                "E_DUPLICATE_TOOL_NAME",
                f"Duplicate tool name {orig_name!r} in server {server_name!r}.",
            )
        cli_name = candidate
    seen_names.add(cli_name)

    description = raw_tool.get("description", "")
    if description is None:
        description = ""
    if not isinstance(description, str):
        raise UnableError("E_INVALID_TOOL_SCHEMA", f"Tool {orig_name!r} description must be a string.")

    schema = raw_tool.get("inputSchema")
    if schema is None:
        schema = raw_tool.get("input_schema", {"type": "object", "properties": {}})
    if not isinstance(schema, dict):
        raise UnableError("E_INVALID_TOOL_SCHEMA", f"Tool {orig_name!r} inputSchema must be a JSON object.")

    return ToolSpec(
        name=cli_name,
        original_name=orig_name,
        server=server_name,
        description=description.strip(),
        input_schema=schema,
    )


def _extract_server_meta(name: str, entry: dict[str, Any], tool_count: int) -> ServerSpec:
    cmd = entry.get("command")
    if cmd is not None and not isinstance(cmd, str):
        raise UnableError("E_INVALID_SERVER_CONFIG", f"Server {name!r} command must be a string.")
    raw_args = entry.get("args", [])
    if raw_args is None:
        raw_args = []
    if not isinstance(raw_args, list) or not all(isinstance(a, str) for a in raw_args):
        raise UnableError("E_INVALID_SERVER_CONFIG", f"Server {name!r} args must be a list of strings.")
    raw_env = entry.get("env", {})
    env_keys: tuple[str, ...] = ()
    if isinstance(raw_env, dict):
        # Never copy raw secret values into catalog/manifest; record key names only.
        env_keys = tuple(sorted(str(k) for k in raw_env.keys()))
    return ServerSpec(
        name=name,
        command=cmd,
        args=tuple(raw_args),
        env_keys=env_keys,
        tool_count=tool_count,
    )


def load_catalog(path: Path) -> Catalog:
    """Load and normalize a single-server catalog, multi-server catalog, .mcp.json bundle, or manifest.json."""
    data, raw_bytes, raw_text, digest = read_json_file(path, label="catalog")
    if not isinstance(data, dict):
        raise UnableError("E_INVALID_CATALOG", f"Catalog root must be a JSON object: {path}")

    # Case 1: Compiled mcpshimkit manifest.json
    if data.get("format") == "mcpshimkit.manifest.v1":
        raw_tools = data.get("tools")
        raw_servers = data.get("servers", {})
        if not isinstance(raw_tools, list) or not isinstance(raw_servers, dict):
            raise UnableError("E_INVALID_MANIFEST", f"Malformed mcpshimkit manifest: {path}")
        seen: set[str] = set()
        tools: list[ToolSpec] = []
        server_counts: dict[str, int] = {}
        for item in raw_tools:
            if not isinstance(item, dict):
                raise UnableError("E_INVALID_MANIFEST", "Manifest tool entry must be an object.")
            srv = str(item.get("server", "default"))
            spec = _normalize_tool(item, srv, seen)
            tools.append(spec)
            server_counts[srv] = server_counts.get(srv, 0) + 1
        servers: dict[str, ServerSpec] = {}
        for srv_name, srv_obj in raw_servers.items():
            if not isinstance(srv_obj, dict):
                continue
            servers[srv_name] = ServerSpec(
                name=srv_name,
                command=srv_obj.get("command"),
                args=tuple(srv_obj.get("args", ())),
                env_keys=tuple(srv_obj.get("configured_env_keys", ())),
                tool_count=server_counts.get(srv_name, 0),
            )
        for srv_name, count in server_counts.items():
            if srv_name not in servers:
                servers[srv_name] = ServerSpec(name=srv_name, tool_count=count)

        allowed_servers_raw = data.get("allowed_servers")
        allowed_servers = tuple(allowed_servers_raw) if isinstance(allowed_servers_raw, list) else None
        safe_env_raw = data.get("safe_env_allowlist")
        safe_env = tuple(safe_env_raw) if isinstance(safe_env_raw, list) else None
        return Catalog(
            source_kind="manifest",
            source_sha256=str(data.get("input_sha256", digest)),
            raw_bytes=len(raw_bytes),
            raw_chars=len(raw_text),
            servers=servers,
            tools=tools,
            allowed_servers=allowed_servers,
            safe_env_allowlist=safe_env,
        )

    # Case 2: JSON-RPC wrapped single-server tools/list response: {"result": {"tools": [...]}}
    if "result" in data and isinstance(data["result"], dict) and isinstance(data["result"].get("tools"), list):
        srv_name = str(data.get("server") or data.get("name") or "default")
        seen = set()
        tools = [_normalize_tool(t, srv_name, seen) for t in data["result"]["tools"]]
        if not tools:
            raise UnableError("E_EMPTY_CATALOG", "Catalog contains zero tools.")
        return Catalog(
            source_kind="jsonrpc_tools_list",
            source_sha256=digest,
            raw_bytes=len(raw_bytes),
            raw_chars=len(raw_text),
            servers={srv_name: ServerSpec(name=srv_name, tool_count=len(tools))},
            tools=tools,
        )

    # Case 3: Combined .mcp.json / claude_desktop_config.json + catalog bundle
    if "mcpServers" in data and isinstance(data["mcpServers"], dict):
        mcp_servers = data["mcpServers"]
        extra_catalog = data.get("catalog") or data.get("servers") or {}
        if not isinstance(extra_catalog, dict):
            raise UnableError("E_INVALID_CATALOG", "'catalog'/'servers' section must be an object.")
        if "servers" in extra_catalog and isinstance(extra_catalog["servers"], dict):
            extra_catalog = extra_catalog["servers"]

        seen = set()
        tools = []
        servers = {}
        all_server_names = sorted(set(mcp_servers.keys()) | set(extra_catalog.keys()))
        for srv_name in all_server_names:
            cfg_entry = mcp_servers.get(srv_name, {})
            cat_entry = extra_catalog.get(srv_name, {})
            if not isinstance(cfg_entry, dict) or not isinstance(cat_entry, dict):
                raise UnableError("E_INVALID_CATALOG", f"Server {srv_name!r} config must be a JSON object.")
            raw_list = cfg_entry.get("tools")
            if raw_list is None:
                raw_list = cat_entry.get("tools", [])
            if not isinstance(raw_list, list):
                raise UnableError("E_INVALID_CATALOG", f"Server {srv_name!r} tools must be a list.")
            srv_tools = [_normalize_tool(t, srv_name, seen) for t in raw_list]
            tools.extend(srv_tools)
            merged_meta = dict(cat_entry)
            merged_meta.update(cfg_entry)
            servers[srv_name] = _extract_server_meta(srv_name, merged_meta, len(srv_tools))

        if not tools:
            raise UnableError(
                "E_EMPTY_CATALOG",
                "Config defines mcpServers without exported 'tools' arrays. Export tools/list into the bundle first.",
            )
        return Catalog(
            source_kind="mcp_config_bundle",
            source_sha256=digest,
            raw_bytes=len(raw_bytes),
            raw_chars=len(raw_text),
            servers=servers,
            tools=tools,
        )

    # Case 4: Multi-server catalog: {"servers": {"name": {"tools": [...]}}}
    if "servers" in data and isinstance(data["servers"], dict):
        seen = set()
        tools = []
        servers = {}
        for srv_name in sorted(data["servers"].keys()):
            entry = data["servers"][srv_name]
            if not isinstance(entry, dict):
                raise UnableError("E_INVALID_CATALOG", f"Server {srv_name!r} entry must be a JSON object.")
            raw_list = entry.get("tools")
            if not isinstance(raw_list, list):
                raise UnableError("E_INVALID_CATALOG", f"Server {srv_name!r} missing 'tools' list.")
            srv_tools = [_normalize_tool(t, srv_name, seen) for t in raw_list]
            tools.extend(srv_tools)
            servers[srv_name] = _extract_server_meta(srv_name, entry, len(srv_tools))
        if not tools:
            raise UnableError("E_EMPTY_CATALOG", "Multi-server catalog contains zero tools.")
        return Catalog(
            source_kind="multi_server_catalog",
            source_sha256=digest,
            raw_bytes=len(raw_bytes),
            raw_chars=len(raw_text),
            servers=servers,
            tools=tools,
        )

    # Case 5: Single-server catalog: {"tools": [...]}
    if "tools" in data and isinstance(data["tools"], list):
        srv_name = str(data.get("server") or data.get("name") or "default")
        seen = set()
        tools = [_normalize_tool(t, srv_name, seen) for t in data["tools"]]
        if not tools:
            raise UnableError("E_EMPTY_CATALOG", "Catalog contains zero tools.")
        return Catalog(
            source_kind="single_server_catalog",
            source_sha256=digest,
            raw_bytes=len(raw_bytes),
            raw_chars=len(raw_text),
            servers={srv_name: _extract_server_meta(srv_name, data, len(tools))},
            tools=tools,
        )

    raise UnableError(
        "E_UNSUPPORTED_CATALOG_FORMAT",
        "Input JSON must contain 'tools', 'servers', 'mcpServers', 'result.tools', or a compiled mcpshimkit manifest.",
    )


def filter_catalog_by_servers(catalog: Catalog, allow_servers: list[str] | None) -> Catalog:
    """Filter a catalog to only the requested allowlisted servers, raising BlockedError if disallowed."""
    if not allow_servers:
        return catalog
    requested = set(allow_servers)
    unknown = sorted(requested - set(catalog.servers.keys()))
    if unknown:
        raise BlockedError(
            "E_SERVER_NOT_ALLOWED",
            f"Requested --allow-server name(s) not present in catalog: {', '.join(unknown)}",
            details={"unknown_servers": unknown, "available_servers": sorted(catalog.servers.keys())},
        )
    filtered_tools = [t for t in catalog.tools if t.server in requested]
    filtered_servers = {k: v for k, v in catalog.servers.items() if k in requested}
    if not filtered_tools:
        raise BlockedError("E_SERVER_EMPTY", "Allowed server filter produced zero tools.")
    return Catalog(
        source_kind=catalog.source_kind,
        source_sha256=catalog.source_sha256,
        raw_bytes=catalog.raw_bytes,
        raw_chars=catalog.raw_chars,
        servers=filtered_servers,
        tools=filtered_tools,
        allowed_servers=tuple(sorted(requested)),
        safe_env_allowlist=catalog.safe_env_allowlist,
    )


def render_compact_skill_md(catalog: Catalog, shim_relpath: str = "bin/mcpshimkit_shim.py") -> str:
    """Render an ultra-compact SKILL.md (~150-300 tokens for typical multi-server catalogs).

    Instead of embedding full JSON schemas for every tool into the LLM system prompt,
    agents discover flags on demand via `<tool> --help` and cap responses with output guards.
    """
    server_names = sorted(catalog.servers.keys())
    tool_count = len(catalog.tools)
    lines: list[str] = [
        "---",
        "name: mcpshimkit-tools",
        f"description: CLI shims for {len(server_names)} MCP servers ({tool_count} tools). Discover flags via `<tool> --help`.",
        "---",
        f"Run: `python {shim_relpath} <tool> [--arg k=v] [--jq-path p] [--max-lines 20] [--overflow-dir d]`",
        "",
    ]
    for srv in server_names:
        srv_tools = [t.name for t in catalog.tools if t.server == srv]
        lines.append(f"- **{srv}**: {', '.join(srv_tools)}")

    lines.append("")
    lines.append("Rules: inspect `<tool> --help` on demand; filter via `--jq-path`; cap output (`--max-lines`/`--max-chars`); `--redact` is on by default.")
    return "\n".join(lines) + "\n"


def audit_catalog(catalog: Catalog) -> dict[str, Any]:
    """Compute exact byte/token audit metrics comparing raw MCP schemas vs compiled SKILL.md."""
    compact_text = catalog.compact_json()
    compact_bytes = len(compact_text.encode("utf-8"))
    raw_tokens = estimate_tokens("x" * catalog.raw_chars)
    compact_tokens = estimate_tokens(compact_text)

    skill_md = render_compact_skill_md(catalog)
    skill_bytes = len(skill_md.encode("utf-8"))
    skill_tokens = estimate_tokens(skill_md)

    reduction_vs_raw = round((1.0 - (skill_tokens / raw_tokens)) * 100.0, 2) if raw_tokens > 0 else 0.0
    reduction_vs_compact = round((1.0 - (skill_tokens / compact_tokens)) * 100.0, 2) if compact_tokens > 0 else 0.0

    per_server: list[dict[str, Any]] = []
    tool_weights: list[dict[str, Any]] = []

    for srv_name in sorted(catalog.servers.keys()):
        srv_tools = [t for t in catalog.tools if t.server == srv_name]
        srv_compact = json.dumps(
            [
                {"name": t.original_name, "description": t.description, "inputSchema": t.input_schema}
                for t in srv_tools
            ],
            separators=(",", ":"),
            ensure_ascii=False,
        )
        per_server.append(
            {
                "server": srv_name,
                "tool_count": len(srv_tools),
                "compact_bytes": len(srv_compact.encode("utf-8")),
                "estimated_tokens": estimate_tokens(srv_compact),
            }
        )
        for t in srv_tools:
            t_compact = json.dumps(
                {"name": t.original_name, "description": t.description, "inputSchema": t.input_schema},
                separators=(",", ":"),
                ensure_ascii=False,
            )
            tool_weights.append(
                {
                    "tool": t.name,
                    "server": srv_name,
                    "compact_bytes": len(t_compact.encode("utf-8")),
                    "estimated_tokens": estimate_tokens(t_compact),
                }
            )

    tool_weights.sort(key=lambda item: (-item["estimated_tokens"], item["tool"]))

    return {
        "status": "ok",
        "source_kind": catalog.source_kind,
        "input_sha256": catalog.source_sha256,
        "token_heuristic": TOKEN_HEURISTIC_NAME,
        "token_heuristic_note": "Deterministic local heuristic ceil(chars / 4); not a vendor billing tokenizer claim.",
        "server_count": len(catalog.servers),
        "tool_count": len(catalog.tools),
        "raw_bytes": catalog.raw_bytes,
        "raw_estimated_tokens": raw_tokens,
        "compact_json_bytes": compact_bytes,
        "compact_estimated_tokens": compact_tokens,
        "compiled_skill_bytes": skill_bytes,
        "compiled_skill_tokens": skill_tokens,
        "reduction_pct_vs_raw": reduction_vs_raw,
        "reduction_pct_vs_compact": reduction_vs_compact,
        "servers": per_server,
        "heaviest_tools": tool_weights[:5],
    }
