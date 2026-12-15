"""Unit tests for `mcpshimkit run`: schema validation, replay, jq-path, headroom, redaction, and live stdio."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from mcpshimkit.cli import main
from mcpshimkit.errors import EXIT_BLOCKED, EXIT_OK, EXIT_UNABLE
from mcpshimkit.safety import redact_text

REPO_ROOT = Path(__file__).resolve().parent.parent
MULTI_CATALOG = REPO_ROOT / "examples" / "multi-server-catalog.json"
SAMPLE_CASSETTE = REPO_ROOT / "examples" / "sample-cassette.jsonl"
MOCK_STDIO_MCP = REPO_ROOT / "examples" / "mock_stdio_mcp.py"


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


class TestRun(unittest.TestCase):
    def test_schema_validation_errors(self) -> None:
        # Missing required arg
        code, stdout, _ = _run_cli(
            [
                "run",
                str(MULTI_CATALOG),
                "gh_get_issue_logs",
                "--arg",
                "repo=acme/widget",
                "--replay-cassette",
                str(SAMPLE_CASSETTE),
                "--json",
            ]
        )
        self.assertEqual(code, EXIT_UNABLE)
        self.assertEqual(json.loads(stdout)["error"]["code"], "E_MISSING_REQUIRED_ARG")

        # Invalid integer type
        code2, stdout2, _ = _run_cli(
            [
                "run",
                str(MULTI_CATALOG),
                "gh_get_issue_logs",
                "--arg",
                "repo=acme/widget",
                "--arg",
                "issue_number=not_an_int",
                "--replay-cassette",
                str(SAMPLE_CASSETTE),
                "--json",
            ]
        )
        self.assertEqual(code2, EXIT_UNABLE)
        self.assertEqual(json.loads(stdout2)["error"]["code"], "E_INVALID_ARG_TYPE")

        # Invalid enum
        code3, stdout3, _ = _run_cli(
            [
                "run",
                str(MULTI_CATALOG),
                "gh_list_issues",
                "--arg",
                "repo=acme/widget",
                "--arg",
                "state=archived",
                "--replay-cassette",
                str(SAMPLE_CASSETTE),
                "--json",
            ]
        )
        self.assertEqual(code3, EXIT_UNABLE)
        self.assertEqual(json.loads(stdout3)["error"]["code"], "E_INVALID_ENUM")

        # Unknown property when additionalProperties=false
        code4, stdout4, _ = _run_cli(
            [
                "run",
                str(MULTI_CATALOG),
                "gh_list_issues",
                "--args-json",
                '{"repo":"acme/widget","unexpected":true}',
                "--replay-cassette",
                str(SAMPLE_CASSETTE),
                "--json",
            ]
        )
        self.assertEqual(code4, EXIT_UNABLE)
        self.assertEqual(json.loads(stdout4)["error"]["code"], "E_UNKNOWN_ARG")

    def test_replay_headroom_overflow_and_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            overflow_dir = Path(tmp) / "overflow"
            code, stdout, stderr = _run_cli(
                [
                    "run",
                    str(MULTI_CATALOG),
                    "gh_get_issue_logs",
                    "--arg",
                    "repo=acme/widget",
                    "--arg",
                    "issue_number=402",
                    "--replay-cassette",
                    str(SAMPLE_CASSETTE),
                    "--max-lines",
                    "10",
                    "--overflow-dir",
                    str(overflow_dir),
                    "--redact",
                    "--json",
                ]
            )
            self.assertEqual(code, EXIT_OK, stderr)
            res = json.loads(stdout)
            guard = res["guard"]
            self.assertTrue(guard["truncated"])
            self.assertEqual(guard["total_lines"], 200)
            self.assertEqual(guard["returned_lines"], 10)
            self.assertEqual(guard["redaction"]["total_redactions"], 4)

            # Verify preview is redacted
            self.assertNotIn("demo_dev", res["output"])
            self.assertNotIn("ghp_ExampleSyntheticToken1234567890", res["output"])
            self.assertNotIn("sk-proj-SyntheticDemoKey9876543210", res["output"])
            self.assertIn("<REDACTED_USER_PATH>", res["output"])
            self.assertIn("<REDACTED_SECRET>", res["output"])

            # Verify overflow file exists, has all 200 lines, and is ALREADY REDACTED
            overflow_file = Path(guard["overflow_file"])
            self.assertTrue(overflow_file.is_file())
            overflow_text = overflow_file.read_text(encoding="utf-8")
            self.assertEqual(len(overflow_text.splitlines()), 200)
            self.assertNotIn("demo_dev", overflow_text)
            self.assertNotIn("ghp_ExampleSyntheticToken1234567890", overflow_text)
            self.assertNotIn("sk-proj-SyntheticDemoKey9876543210", overflow_text)

            # Repeat run creates a second unique create-only file (never overwrites)
            code2, stdout2, _ = _run_cli(
                [
                    "run",
                    str(MULTI_CATALOG),
                    "gh_get_issue_logs",
                    "--arg",
                    "repo=acme/widget",
                    "--arg",
                    "issue_number=402",
                    "--replay-cassette",
                    str(SAMPLE_CASSETTE),
                    "--max-lines",
                    "10",
                    "--overflow-dir",
                    str(overflow_dir),
                    "--json",
                ]
            )
            self.assertEqual(code2, EXIT_OK)
            overflow_file_2 = Path(json.loads(stdout2)["guard"]["overflow_file"])
            self.assertNotEqual(overflow_file, overflow_file_2)
            self.assertTrue(overflow_file_2.is_file())

    def test_strict_output_guard_blocks_with_exit_1(self) -> None:
        code, stdout, _ = _run_cli(
            [
                "run",
                str(MULTI_CATALOG),
                "gh_get_issue_logs",
                "--arg",
                "repo=acme/widget",
                "--arg",
                "issue_number=402",
                "--replay-cassette",
                str(SAMPLE_CASSETTE),
                "--max-chars",
                "120",
                "--strict-output-guard",
                "--json",
            ]
        )
        self.assertEqual(code, EXIT_BLOCKED)
        err = json.loads(stdout)
        self.assertEqual(err["error"]["code"], "E_OUTPUT_GUARD_BLOCKED")

    def test_jq_path_dot_index_and_projection(self) -> None:
        code, stdout, stderr = _run_cli(
            [
                "run",
                str(MULTI_CATALOG),
                "gh_list_issues",
                "--arg",
                "repo=acme/widget",
                "--arg",
                "state=open",
                "--replay-cassette",
                str(SAMPLE_CASSETTE),
                "--jq-path",
                "items[].title",
                "--json",
            ]
        )
        self.assertEqual(code, EXIT_OK, stderr)
        res = json.loads(stdout)
        self.assertEqual(
            res["structured_output"],
            [
                "Fix webhook delivery_id schema validation",
                "Cap MCP tool output headroom in CI runner",
                "Add offline replay cassette support for regression tests",
            ],
        )

        code2, stdout2, _ = _run_cli(
            [
                "run",
                str(MULTI_CATALOG),
                "gh_list_issues",
                "--arg",
                "repo=acme/widget",
                "--arg",
                "state=open",
                "--replay-cassette",
                str(SAMPLE_CASSETTE),
                "--jq-path",
                "items.0.log_path",
                "--json",
            ]
        )
        self.assertEqual(code2, EXIT_OK)
        self.assertEqual(json.loads(stdout2)["structured_output"], "<REDACTED_USER_PATH>/logs/402.txt")

        # Missing jq path -> exit 2
        code3, stdout3, _ = _run_cli(
            [
                "run",
                str(MULTI_CATALOG),
                "gh_list_issues",
                "--arg",
                "repo=acme/widget",
                "--arg",
                "state=open",
                "--replay-cassette",
                str(SAMPLE_CASSETTE),
                "--jq-path",
                "items.99.title",
                "--json",
            ]
        )
        self.assertEqual(code3, EXIT_UNABLE)
        self.assertEqual(json.loads(stdout3)["error"]["code"], "E_JQ_PATH_NOT_FOUND")

    def test_replay_tool_error_and_server_policy_block_exit_1(self) -> None:
        code, stdout, _ = _run_cli(
            [
                "run",
                str(MULTI_CATALOG),
                "ln_get_issue",
                "--arg",
                "issue_id=ENG-999",
                "--replay-cassette",
                str(SAMPLE_CASSETTE),
                "--json",
            ]
        )
        self.assertEqual(code, EXIT_BLOCKED)
        self.assertEqual(json.loads(stdout)["error"]["code"], "E_TOOL_ERROR")

        # Runtime --allow-server policy violation -> exit 1
        code2, stdout2, _ = _run_cli(
            [
                "run",
                str(MULTI_CATALOG),
                "gh_list_issues",
                "--arg",
                "repo=acme/widget",
                "--allow-server",
                "postgres",
                "--replay-cassette",
                str(SAMPLE_CASSETTE),
                "--json",
            ]
        )
        self.assertEqual(code2, EXIT_BLOCKED)
        self.assertEqual(json.loads(stdout2)["error"]["code"], "E_SERVER_NOT_ALLOWED")

    def test_json_cassette_mcp_vcr_style_shape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cas = Path(tmp) / "vcr-cassette.json"
            cas.write_text(
                json.dumps(
                    {
                        "calls": [
                            {
                                "request": {
                                    "method": "tools/call",
                                    "params": {
                                        "name": "pg_query_readonly",
                                        "arguments": {"database": "analytics", "sql": "SELECT 1"},
                                    },
                                },
                                "response": {
                                    "result": {
                                        "content": [{"type": "text", "text": '{"rows":[{"ok":1}]}'}],
                                        "isError": False,
                                    }
                                },
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            code, stdout, stderr = _run_cli(
                [
                    "run",
                    str(MULTI_CATALOG),
                    "pg_query_readonly",
                    "--arg",
                    "database=analytics",
                    "--arg",
                    "sql=SELECT 1",
                    "--replay-cassette",
                    str(cas),
                    "--jq-path",
                    "rows.0.ok",
                    "--json",
                ]
            )
            self.assertEqual(code, EXIT_OK, stderr)
            self.assertEqual(json.loads(stdout)["structured_output"], 1)

    def test_redaction_covers_all_user_paths_and_secret_prefixes(self) -> None:
        sample = (
            r"win=C:\Users\alice\proj "
            "win2=D:/Users/bob/proj "
            "mac=/Users/carol/app "
            "lin=/home/dave/src "
            "t1=ghp_1234567890abcdef "
            "t2=github_pat_11ABCDEF1234567890 "
            "t3=sk-live-1234567890abcd "
            "t4=AKIA1234567890ABCDEF "
            "t5=AIzaSyDummyKey1234567890"
        )
        redacted, report = redact_text(sample)
        self.assertEqual(report.total_redactions, 9)
        for leaked in (
            "alice",
            "bob",
            "carol",
            "dave",
            "ghp_",
            "github_pat_",
            "sk-live-",
            "AKIA1234",
            "AIzaSy",
        ):
            self.assertNotIn(leaked, redacted)

    def test_live_stdio_jsonrpc_child_process_and_env_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cat_path = Path(tmp) / "stdio-catalog.json"
            cat_path.write_text(
                json.dumps(
                    {
                        "name": "local_mock",
                        "tools": [
                            {
                                "name": "echo_env",
                                "description": "Report whether specific env vars are visible in child.",
                                "inputSchema": {
                                    "type": "object",
                                    "properties": {
                                        "env_key": {"type": "string"},
                                        "secret_key": {"type": "string"},
                                    },
                                    "required": ["env_key", "secret_key"],
                                },
                            },
                            {
                                "name": "fail_tool",
                                "description": "Always returns JSON-RPC error.",
                                "inputSchema": {"type": "object", "properties": {}},
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )

            compiled_dir = Path(tmp) / "compiled"
            c_code, _, c_err = _run_cli(
                [
                    "compile",
                    str(cat_path),
                    "--out",
                    str(compiled_dir),
                    "--allow-env",
                    "MCPSHIMKIT_ALLOWED_VAR",
                    "--json",
                ]
            )
            self.assertEqual(c_code, EXIT_OK, c_err)

            stdio_cmd = f'"{sys.executable}" -B "{MOCK_STDIO_MCP}"'
            prev_allowed = os.environ.get("MCPSHIMKIT_ALLOWED_VAR")
            prev_secret = os.environ.get("MCPSHIMKIT_SECRET_TOKEN")
            os.environ["MCPSHIMKIT_ALLOWED_VAR"] = "safe_demo_value"
            os.environ["MCPSHIMKIT_SECRET_TOKEN"] = "top_secret_do_not_pass"
            try:
                # 1. Explicit --allow-env passes only MCPSHIMKIT_ALLOWED_VAR; ambient secret is NOT leaked
                code, stdout, stderr = _run_cli(
                    [
                        "run",
                        str(compiled_dir / "manifest.json"),
                        "echo_env",
                        "--arg",
                        "env_key=MCPSHIMKIT_ALLOWED_VAR",
                        "--arg",
                        "secret_key=MCPSHIMKIT_SECRET_TOKEN",
                        "--stdio-cmd",
                        stdio_cmd,
                        "--allow-env",
                        "MCPSHIMKIT_ALLOWED_VAR",
                        "--json",
                    ]
                )
                self.assertEqual(code, EXIT_OK, stderr)
                res = json.loads(stdout)
                structured = res["structured_output"]
                self.assertTrue(structured["allowed_present"])
                self.assertEqual(structured["allowed_value"], "safe_demo_value")
                self.assertFalse(structured["secret_present"])
                # Verify host path in stdio response was automatically redacted
                self.assertEqual(structured["host_note"], r"Loaded config from <REDACTED_USER_PATH>\app\config.json")

                # 2. Requesting an env var NOT in manifest safe_env_allowlist is blocked (exit 1)
                code2, stdout2, _ = _run_cli(
                    [
                        "run",
                        str(compiled_dir / "manifest.json"),
                        "echo_env",
                        "--arg",
                        "env_key=MCPSHIMKIT_ALLOWED_VAR",
                        "--arg",
                        "secret_key=MCPSHIMKIT_SECRET_TOKEN",
                        "--stdio-cmd",
                        stdio_cmd,
                        "--allow-env",
                        "MCPSHIMKIT_SECRET_TOKEN",
                        "--json",
                    ]
                )
                self.assertEqual(code2, EXIT_BLOCKED)
                self.assertEqual(json.loads(stdout2)["error"]["code"], "E_DISALLOWED_ENV")

                # 3. Upstream JSON-RPC error from stdio server returns exit 1
                code3, stdout3, _ = _run_cli(
                    [
                        "run",
                        str(compiled_dir / "manifest.json"),
                        "fail_tool",
                        "--stdio-cmd",
                        stdio_cmd,
                        "--json",
                    ]
                )
                self.assertEqual(code3, EXIT_BLOCKED)
                self.assertEqual(json.loads(stdout3)["error"]["code"], "E_TOOL_ERROR")
            finally:
                if prev_allowed is None:
                    os.environ.pop("MCPSHIMKIT_ALLOWED_VAR", None)
                else:
                    os.environ["MCPSHIMKIT_ALLOWED_VAR"] = prev_allowed
                if prev_secret is None:
                    os.environ.pop("MCPSHIMKIT_SECRET_TOKEN", None)
                else:
                    os.environ["MCPSHIMKIT_SECRET_TOKEN"] = prev_secret

    def test_no_redact_opt_out_and_overflow_file_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            blocker_file = Path(tmp) / "not_a_dir.txt"
            blocker_file.write_text("file", encoding="utf-8")

            # Passing an existing file as --overflow-dir must exit 2
            code, stdout, _ = _run_cli(
                [
                    "run",
                    str(MULTI_CATALOG),
                    "gh_get_issue_logs",
                    "--arg",
                    "repo=acme/widget",
                    "--arg",
                    "issue_number=402",
                    "--replay-cassette",
                    str(SAMPLE_CASSETTE),
                    "--max-lines",
                    "5",
                    "--overflow-dir",
                    str(blocker_file),
                    "--json",
                ]
            )
            self.assertEqual(code, EXIT_UNABLE)
            self.assertEqual(json.loads(stdout)["error"]["code"], "E_OUTPUT_EXISTS")

            # Explicit --no-redact leaves synthetic tokens visible
            code2, stdout2, _ = _run_cli(
                [
                    "run",
                    str(MULTI_CATALOG),
                    "gh_get_issue_logs",
                    "--arg",
                    "repo=acme/widget",
                    "--arg",
                    "issue_number=402",
                    "--replay-cassette",
                    str(SAMPLE_CASSETTE),
                    "--max-lines",
                    "5",
                    "--no-redact",
                    "--json",
                ]
            )
            self.assertEqual(code2, EXIT_OK)
            res2 = json.loads(stdout2)
            self.assertEqual(res2["guard"]["redaction"]["total_redactions"], 0)
            self.assertIn("ghp_ExampleSyntheticToken1234567890", res2["output"])

    def test_cli_version_and_invalid_cli_args(self) -> None:
        code, stdout, _ = _run_cli(["--version"])
        self.assertEqual(code, EXIT_OK)
        self.assertIn("mcpshimkit 0.1.0-preview.2", stdout)

        code2, stdout2, _ = _run_cli(["run", "--json"])
        self.assertEqual(code2, EXIT_UNABLE)
        self.assertEqual(json.loads(stdout2)["error"]["code"], "E_INVALID_CLI_ARGS")

    def test_duplicate_tool_names_across_servers_disambiguated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cat = Path(tmp) / "dup.json"
            cat.write_text(
                json.dumps(
                    {
                        "servers": {
                            "alpha": {
                                "tools": [{"name": "search", "description": "Alpha search", "inputSchema": {"type": "object"}}]
                            },
                            "beta": {
                                "tools": [{"name": "search", "description": "Beta search", "inputSchema": {"type": "object"}}]
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )
            out_dir = Path(tmp) / "compiled"
            code, stdout, _ = _run_cli(["compile", str(cat), "--out", str(out_dir), "--json"])
            self.assertEqual(code, EXIT_OK)
            manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
            names = [t["name"] for t in manifest["tools"]]
            self.assertEqual(names, ["search", "beta__search"])


if __name__ == "__main__":
    unittest.main()
