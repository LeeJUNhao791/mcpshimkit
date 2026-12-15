#!/usr/bin/env python3
"""Offline library demo for mcpshimkit.

Demonstrates:
  1. `mcpshimkit audit` on a 3-server, 42-tool MCP catalog (~16k+ tokens)
  2. `mcpshimkit compile --emit-skill` into a create-only workspace with standalone shims + ~289-token SKILL.md
  3. `mcpshimkit run --replay-cassette --max-lines 12 --overflow-dir ... --redact` on a verbose 200-line log
     containing synthetic host paths and secret prefixes
  4. `mcpshimkit run --jq-path items[].title` on structured JSON output
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from mcpshimkit.catalog import audit_catalog, load_catalog
from mcpshimkit.compiler import compile_catalog
from mcpshimkit.runner import run_tool


def main() -> int:
    catalog_path = ROOT / "examples" / "multi-server-catalog.json"
    cassette_path = ROOT / "examples" / "sample-cassette.jsonl"

    print("=== mcpshimkit offline before/after demo ===\n")

    # 1. Audit bloated catalog
    t0 = time.perf_counter()
    catalog = load_catalog(catalog_path)
    audit = audit_catalog(catalog)
    t_audit_ms = (time.perf_counter() - t0) * 1000.0

    print(f"[1/4] audit examples/multi-server-catalog.json ({t_audit_ms:.2f} ms)")
    print(f"      Servers / Tools    : {audit['server_count']} servers, {audit['tool_count']} tools")
    print(f"      Raw catalog        : {audit['raw_bytes']:,} bytes (~{audit['raw_estimated_tokens']:,} tokens)")
    print(f"      Compact schemas    : {audit['compact_json_bytes']:,} bytes (~{audit['compact_estimated_tokens']:,} tokens)")
    print(f"      Compiled SKILL.md  : {audit['compiled_skill_bytes']:,} bytes (~{audit['compiled_skill_tokens']:,} tokens)")
    print(
        f"      Token reduction    : {audit['reduction_pct_vs_raw']:.2f}% vs raw "
        f"({audit['reduction_pct_vs_compact']:.2f}% vs compact) [heuristic: {audit['token_heuristic']}]\n"
    )

    with tempfile.TemporaryDirectory(prefix="mcpshimkit_demo_") as tmp:
        tmp_path = Path(tmp)
        compiled_dir = tmp_path / "compiled"
        overflow_dir = tmp_path / "overflow"

        # 2. Compile to create-only directory with --emit-skill
        t1 = time.perf_counter()
        comp = compile_catalog(catalog, compiled_dir, emit_skill=True)
        t_compile_ms = (time.perf_counter() - t1) * 1000.0

        print(f"[2/4] compile --out <new-dir> --emit-skill ({t_compile_ms:.2f} ms)")
        print(f"      Generated shims    : {comp['tool_shim_count']} tool shims + bin/mcpshimkit_shim.py")
        print(f"      manifest.json      : sha256={comp['input_sha256'][:16]}...")
        print(f"      SKILL.md           : {comp['skill_bytes']:,} bytes (~{comp['skill_estimated_tokens']} tokens)\n")

        # 3. Run verbose 200-line tool output through headroom guard + redaction
        manifest_catalog = load_catalog(compiled_dir / "manifest.json")
        t2 = time.perf_counter()
        res_logs = run_tool(
            catalog=manifest_catalog,
            tool_name="gh_get_issue_logs",
            arg_pairs=["repo=acme/widget", "issue_number=402"],
            replay_cassette=cassette_path,
            max_lines=12,
            overflow_dir=overflow_dir,
            redact=True,
        )
        t_run_ms = (time.perf_counter() - t2) * 1000.0
        guard = res_logs["guard"]

        print(f"[3/4] run gh_get_issue_logs --replay-cassette --max-lines 12 --redact ({t_run_ms:.2f} ms)")
        print(
            f"      Headroom guard     : {guard['total_lines']} lines (~{guard['total_estimated_tokens']:,} tokens) "
            f"-> {guard['returned_lines']} lines (~{guard['returned_estimated_tokens']} tokens)"
        )
        print(
            f"      Redactions applied : {guard['redaction']['total_redactions']} "
            f"{json.dumps(guard['redaction']['counts_by_category'])}"
        )
        print(f"      Overflow spilled   : {Path(guard['overflow_file']).name} (create-only, already redacted)")
        print("      Preview (first 5 lines):")
        for preview_line in res_logs["output"].splitlines()[:5]:
            print(f"        | {preview_line}")
        print()

        # 4. Run structured jq-path projection
        t3 = time.perf_counter()
        res_jq = run_tool(
            catalog=manifest_catalog,
            tool_name="gh_list_issues",
            arg_pairs=["repo=acme/widget", "state=open"],
            replay_cassette=cassette_path,
            jq_path="items[].title",
            redact=True,
        )
        t_jq_ms = (time.perf_counter() - t3) * 1000.0

        print(f"[4/4] run gh_list_issues --jq-path items[].title ({t_jq_ms:.2f} ms)")
        print(f"      Filtered output    : {res_jq['structured_output']}")
        print(
            f"\nTotal offline pipeline time: {t_audit_ms + t_compile_ms + t_run_ms + t_jq_ms:.2f} ms "
            "(zero network calls, zero LLM tokens)"
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
