"""Command-line interface for mcpshimkit with deterministic three-state exit codes."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from mcpshimkit import __version__
from mcpshimkit.catalog import audit_catalog, load_catalog
from mcpshimkit.compiler import compile_catalog
from mcpshimkit.errors import EXIT_OK, EXIT_UNABLE, McpShimKitError, UnableError
from mcpshimkit.runner import run_tool
from mcpshimkit.safety import write_create_only_file


class _StrictArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that raises UnableError instead of printing unstructured exit noise."""

    def error(self, message: str) -> None:
        raise UnableError("E_INVALID_CLI_ARGS", message)


def _build_parser() -> argparse.ArgumentParser:
    parser = _StrictArgumentParser(
        prog="mcpshimkit",
        description=(
            "Turn any bloated MCP server catalog into a zero-context-overhead Unix CLI "
            "and a compact SKILL.md."
        ),
    )
    parser.add_argument("--version", action="version", version=f"mcpshimkit {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    # 1. audit
    p_audit = sub.add_parser(
        "audit",
        help="Measure raw/compact MCP schema bytes and estimated tokens vs compiled SKILL.md.",
    )
    p_audit.add_argument("catalog", help="Path to MCP tools/list catalog, multi-server catalog, or .mcp.json bundle")
    p_audit.add_argument("--json", dest="as_json", action="store_true", help="Emit structured JSON report")
    p_audit.add_argument("--out", default=None, metavar="NEW_FILE", help="Write audit report to a brand-new file (create-only)")

    # 2. compile
    p_compile = sub.add_parser(
        "compile",
        help="Compile MCP catalog into standalone bin/ CLI shims, manifest.json, and optional SKILL.md.",
    )
    p_compile.add_argument("catalog", help="Path to MCP catalog or .mcp.json bundle")
    p_compile.add_argument("--out", required=True, metavar="NEW_DIR", help="Brand-new output directory (create-only)")
    p_compile.add_argument("--emit-skill", action="store_true", help="Emit ultra-compact SKILL.md alongside shims")
    p_compile.add_argument(
        "--allow-server",
        action="append",
        default=[],
        metavar="NAME",
        help="Allowlist specific server(s) to include (repeatable)",
    )
    p_compile.add_argument(
        "--allow-env",
        action="append",
        default=[],
        metavar="VAR",
        help="Record explicit env var name(s) allowed for live stdio runs (repeatable)",
    )
    p_compile.add_argument("--json", dest="as_json", action="store_true", help="Emit structured JSON summary")

    # 3. run
    p_run = sub.add_parser(
        "run",
        help="Validate arguments and run a tool via offline replay cassette or isolated stdio JSON-RPC.",
    )
    p_run.add_argument("catalog", help="Path to MCP catalog JSON or compiled manifest.json")
    p_run.add_argument("tool_name", help="Name of the tool to invoke")
    p_run.add_argument("--arg", action="append", default=[], metavar="KEY=VALUE", help="Typed tool argument (repeatable)")
    p_run.add_argument("--args-json", default=None, metavar="JSON", help="Tool arguments as a JSON object string")
    p_run.add_argument("--replay-cassette", default=None, metavar="FILE", help="Offline replay cassette (.json or .jsonl)")
    p_run.add_argument("--stdio-cmd", default=None, metavar="CMD", help="Optional live single-shot stdio JSON-RPC command")
    p_run.add_argument("--allow-server", action="append", default=[], metavar="NAME", help="Enforce runtime server allowlist")
    p_run.add_argument("--allow-env", action="append", default=[], metavar="VAR", help="Explicitly pass env var to --stdio-cmd")
    p_run.add_argument("--jq-path", default=None, metavar="PATH", help="Dot/array path filter (e.g. items.0.title or items[].title)")
    p_run.add_argument("--max-lines", type=int, default=None, metavar="N", help="Cap returned output to N lines")
    p_run.add_argument("--max-chars", type=int, default=None, metavar="N", help="Cap returned output to N characters")
    p_run.add_argument("--overflow-dir", default=None, metavar="DIR", help="Save full redacted output to a create-only file when truncated")
    p_run.add_argument(
        "--redact",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Redact host user paths and secret prefixes (default: enabled)",
    )
    p_run.add_argument(
        "--strict-output-guard",
        action="store_true",
        help="Exit 1 (blocked) if output exceeds --max-lines or --max-chars",
    )
    p_run.add_argument("--timeout", type=float, default=15.0, metavar="SEC", help="Stdio JSON-RPC timeout in seconds (default: 15)")
    p_run.add_argument("--json", dest="as_json", action="store_true", help="Emit structured JSON output")

    return parser


def _format_audit_text(report: dict[str, Any]) -> str:
    lines = [
        f"mcpshimkit audit ({report['source_kind']})",
        f"  Servers / Tools        : {report['server_count']} server(s), {report['tool_count']} tool(s)",
        f"  Raw catalog            : {report['raw_bytes']:,} bytes (~{report['raw_estimated_tokens']:,} tokens)",
        f"  Compact JSON schemas   : {report['compact_json_bytes']:,} bytes (~{report['compact_estimated_tokens']:,} tokens)",
        f"  Compiled SKILL.md      : {report['compiled_skill_bytes']:,} bytes (~{report['compiled_skill_tokens']:,} tokens)",
        f"  Token reduction        : {report['reduction_pct_vs_raw']:.2f}% vs raw ({report['reduction_pct_vs_compact']:.2f}% vs compact)",
        f"  Heuristic              : {report['token_heuristic']} (deterministic local estimate)",
        "  Per-server breakdown:",
    ]
    for srv in report["servers"]:
        lines.append(
            f"    - {srv['server']}: {srv['tool_count']} tools, {srv['compact_bytes']:,} compact bytes (~{srv['estimated_tokens']:,} tokens)"
        )
    return "\n".join(lines)


def _format_compile_text(result: dict[str, Any]) -> str:
    lines = [
        f"mcpshimkit compile -> {result['out_dir']}",
        f"  Allowed servers  : {', '.join(result['allowed_servers'])}",
        f"  Generated shims  : {result['tool_shim_count']} tool wrappers + bin/mcpshimkit_shim.py",
        f"  Manifest         : {result['manifest']} (sha256: {result['input_sha256'][:16]}...)",
    ]
    if result["skill_md"]:
        lines.append(
            f"  SKILL.md         : {result['skill_md']} ({result['skill_bytes']:,} bytes, ~{result['skill_estimated_tokens']} tokens)"
        )
    audit = result["audit"]
    lines.append(
        f"  Context savings  : ~{audit['raw_estimated_tokens']:,} -> ~{audit['compiled_skill_tokens']} tokens ({audit['reduction_pct_vs_raw']:.2f}% reduction)"
    )
    return "\n".join(lines)


def _format_run_text(result: dict[str, Any]) -> str:
    guard = result["guard"]
    parts = [result["output"]]
    meta_notes: list[str] = []
    if guard["redaction"]["total_redactions"] > 0:
        meta_notes.append(f"redacted={guard['redaction']['total_redactions']}")
    if guard["truncated"]:
        meta_notes.append(
            f"truncated {guard['total_lines']}L/{guard['total_chars']}C -> {guard['returned_lines']}L/{guard['returned_chars']}C"
        )
        if guard["overflow_file"]:
            meta_notes.append(f"overflow={guard['overflow_file']}")
    if meta_notes:
        parts.append(f"\n[mcpshimkit guard: {'; '.join(meta_notes)}]")
    return "".join(parts)


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in raw_argv

    try:
        parser = _build_parser()
        ns = parser.parse_args(raw_argv)
        as_json = bool(getattr(ns, "as_json", False))

        if ns.command == "audit":
            catalog = load_catalog(Path(ns.catalog))
            report = audit_catalog(catalog)
            rendered = json.dumps(report, indent=2, ensure_ascii=False) if as_json else _format_audit_text(report)
            if ns.out:
                write_create_only_file(Path(ns.out), rendered + "\n")
            print(rendered)
            return EXIT_OK

        if ns.command == "compile":
            catalog = load_catalog(Path(ns.catalog))
            result = compile_catalog(
                catalog=catalog,
                out_dir=Path(ns.out),
                emit_skill=bool(ns.emit_skill),
                allow_servers=ns.allow_server or None,
                safe_env_allowlist=ns.allow_env or None,
            )
            if as_json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(_format_compile_text(result))
            return EXIT_OK

        if ns.command == "run":
            catalog = load_catalog(Path(ns.catalog))
            result = run_tool(
                catalog=catalog,
                tool_name=ns.tool_name,
                arg_pairs=ns.arg,
                args_json=ns.args_json,
                replay_cassette=Path(ns.replay_cassette) if ns.replay_cassette else None,
                stdio_cmd=ns.stdio_cmd,
                allow_servers=ns.allow_server or None,
                allow_env=ns.allow_env or None,
                jq_path=ns.jq_path,
                max_lines=ns.max_lines,
                max_chars=ns.max_chars,
                overflow_dir=Path(ns.overflow_dir) if ns.overflow_dir else None,
                redact=bool(ns.redact),
                strict_output_guard=bool(ns.strict_output_guard),
                timeout_s=float(ns.timeout),
            )
            if as_json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(_format_run_text(result))
            return EXIT_OK

        raise UnableError("E_UNKNOWN_COMMAND", f"Unknown command: {ns.command}")

    except McpShimKitError as exc:
        if as_json:
            print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
        else:
            print(f"mcpshimkit [{exc.status}] {exc.code}: {exc.message}", file=sys.stderr)
        return exc.exit_code
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else EXIT_UNABLE
    except Exception as exc:  # pragma: no cover
        if as_json:
            print(
                json.dumps(
                    {
                        "status": "unable",
                        "exit_code": EXIT_UNABLE,
                        "error": {"code": "E_INTERNAL", "message": str(exc)},
                    },
                    indent=2,
                )
            )
        else:
            print(f"mcpshimkit [unable] E_INTERNAL: {exc}", file=sys.stderr)
        return EXIT_UNABLE
