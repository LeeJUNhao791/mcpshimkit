"""Unit tests for `mcpshimkit audit` and catalog normalization."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from mcpshimkit.catalog import audit_catalog, estimate_tokens, load_catalog
from mcpshimkit.cli import main
from mcpshimkit.errors import EXIT_OK, EXIT_UNABLE

REPO_ROOT = Path(__file__).resolve().parent.parent
MULTI_CATALOG = REPO_ROOT / "examples" / "multi-server-catalog.json"


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


class TestAudit(unittest.TestCase):
    def test_audit_multi_server_catalog(self) -> None:
        code, stdout, stderr = _run_cli(["audit", str(MULTI_CATALOG), "--json"])
        self.assertEqual(code, EXIT_OK, stderr)
        report = json.loads(stdout)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["server_count"], 3)
        self.assertEqual(report["tool_count"], 42)
        self.assertEqual(report["token_heuristic"], "ceil(chars / 4)")
        self.assertGreater(report["raw_estimated_tokens"], 15000)
        self.assertGreaterEqual(report["compiled_skill_tokens"], 150)
        self.assertLessEqual(report["compiled_skill_tokens"], 300)
        self.assertGreater(report["reduction_pct_vs_raw"], 95.0)
        self.assertGreater(report["reduction_pct_vs_compact"], 95.0)

    def test_audit_single_server_and_jsonrpc_formats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            single = tmp_path / "single.json"
            single.write_text(
                json.dumps(
                    {
                        "name": "calc",
                        "tools": [
                            {
                                "name": "add_numbers",
                                "description": "Add two integers.",
                                "inputSchema": {
                                    "type": "object",
                                    "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
                                    "required": ["a", "b"],
                                },
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            cat = load_catalog(single)
            self.assertEqual(cat.source_kind, "single_server_catalog")
            self.assertEqual(len(cat.tools), 1)
            self.assertEqual(cat.tools[0].server, "calc")

            rpc = tmp_path / "rpc.json"
            rpc.write_text(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "result": {
                            "tools": [
                                {
                                    "name": "ping",
                                    "description": "Health check.",
                                    "inputSchema": {"type": "object", "properties": {}},
                                }
                            ]
                        },
                    }
                ),
                encoding="utf-8",
            )
            rpc_cat = load_catalog(rpc)
            self.assertEqual(rpc_cat.source_kind, "jsonrpc_tools_list")
            self.assertEqual(rpc_cat.tools[0].name, "ping")

    def test_audit_mcp_config_bundle_does_not_leak_env_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "claude_desktop_config.json"
            cfg.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "github": {
                                "command": "npx",
                                "args": ["-y", "@modelcontextprotocol/server-github"],
                                "env": {"GITHUB_TOKEN": "ghp_SyntheticNeverLeakValue99999"},
                            }
                        },
                        "catalog": {
                            "github": {
                                "tools": [
                                    {
                                        "name": "gh_whoami",
                                        "description": "Return authenticated login handle.",
                                        "inputSchema": {"type": "object", "properties": {}},
                                    }
                                ]
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            cat = load_catalog(cfg)
            self.assertEqual(cat.source_kind, "mcp_config_bundle")
            self.assertEqual(cat.servers["github"].env_keys, ("GITHUB_TOKEN",))
            rep = audit_catalog(cat)
            self.assertNotIn("ghp_SyntheticNeverLeakValue99999", json.dumps(rep))

    def test_audit_out_create_only_and_refuses_existing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "audit-report.json"
            code, _, _ = _run_cli(["audit", str(MULTI_CATALOG), "--json", "--out", str(out_file)])
            self.assertEqual(code, EXIT_OK)
            self.assertTrue(out_file.is_file())
            parsed = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(parsed["tool_count"], 42)

            # Second write to same path must fail with exit 2
            code2, stdout2, _ = _run_cli(["audit", str(MULTI_CATALOG), "--json", "--out", str(out_file)])
            self.assertEqual(code2, EXIT_UNABLE)
            err = json.loads(stdout2)
            self.assertEqual(err["error"]["code"], "E_OUTPUT_EXISTS")

    def test_audit_invalid_inputs_return_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            missing = tmp_path / "does-not-exist.json"
            code, stdout, _ = _run_cli(["audit", str(missing), "--json"])
            self.assertEqual(code, EXIT_UNABLE)
            self.assertEqual(json.loads(stdout)["error"]["code"], "E_INPUT_NOT_FOUND")

            bad_json = tmp_path / "bad.json"
            bad_json.write_text("{not valid json", encoding="utf-8")
            code2, stdout2, _ = _run_cli(["audit", str(bad_json), "--json"])
            self.assertEqual(code2, EXIT_UNABLE)
            self.assertEqual(json.loads(stdout2)["error"]["code"], "E_MALFORMED_JSON")

            # Symlink input check (skip gracefully if OS denies symlink privilege)
            link_path = tmp_path / "link.json"
            try:
                os.symlink(MULTI_CATALOG, link_path)
            except (OSError, NotImplementedError):
                return
            code3, stdout3, _ = _run_cli(["audit", str(link_path), "--json"])
            self.assertEqual(code3, EXIT_UNABLE)
            self.assertEqual(json.loads(stdout3)["error"]["code"], "E_SYMLINK_REJECTED")

    def test_estimate_tokens_heuristic(self) -> None:
        self.assertEqual(estimate_tokens(""), 0)
        self.assertEqual(estimate_tokens("a"), 1)
        self.assertEqual(estimate_tokens("abcd"), 1)
        self.assertEqual(estimate_tokens("abcde"), 2)


if __name__ == "__main__":
    unittest.main()
