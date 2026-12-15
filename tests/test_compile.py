"""Unit tests for `mcpshimkit compile`, create-only safety, --emit-skill, and standalone shims."""

from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from mcpshimkit.cli import main
from mcpshimkit.errors import EXIT_BLOCKED, EXIT_OK, EXIT_UNABLE

REPO_ROOT = Path(__file__).resolve().parent.parent
MULTI_CATALOG = REPO_ROOT / "examples" / "multi-server-catalog.json"
SAMPLE_CASSETTE = REPO_ROOT / "examples" / "sample-cassette.jsonl"


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


class TestCompile(unittest.TestCase):
    def test_stdio_shim_rejects_tool_errors_and_missing_responses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "compiled"
            code, _, err = _run_cli(["compile", str(MULTI_CATALOG), "--out", str(out)])
            self.assertEqual(code, EXIT_OK, err)
            server = Path(tmp) / "server.py"
            for response, expected, error in (
                ({"id": 2, "result": {"isError": True, "content": []}}, EXIT_BLOCKED, "E_TOOL_ERROR"),
                ({"id": 3, "result": {}}, EXIT_UNABLE, "E_STDIO_PROTOCOL"),
                ({"id": 2, "result": {"isError": False, "content": []}}, EXIT_OK, None),
            ):
                with self.subTest(response=response):
                    server.write_text(
                        "import sys\nfor _ in range(3): sys.stdin.readline()\n"
                        f"print({json.dumps(response)!r})\n", encoding="utf-8"
                    )
                    proc = subprocess.run(
                        [sys.executable, str(out / "bin" / "gh_list_issues.py"),
                         "--arg", "repo=acme/widget", "--stdio-cmd", f'"{sys.executable}" "{server}"', "--json"],
                        capture_output=True, text=True, timeout=10,
                    )
                    self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
                    if error:
                        self.assertEqual(json.loads(proc.stdout)["error"]["code"], error)

    def test_compile_emit_skill_and_standalone_shim_execution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "compiled"
            code, stdout, stderr = _run_cli(
                ["compile", str(MULTI_CATALOG), "--out", str(out_dir), "--emit-skill", "--json"]
            )
            self.assertEqual(code, EXIT_OK, stderr)
            res = json.loads(stdout)
            self.assertEqual(res["tool_shim_count"], 42)
            self.assertEqual(res["allowed_servers"], ["github", "linear", "postgres"])

            # Verify SHA-256 of input catalog in manifest.json
            expected_sha = hashlib.sha256(MULTI_CATALOG.read_bytes()).hexdigest()
            manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["format"], "mcpshimkit.manifest.v1")
            self.assertEqual(manifest["input_sha256"], expected_sha)
            self.assertEqual(len(manifest["tools"]), 42)

            # Verify compact SKILL.md exists and fits 150-300 token budget
            skill_path = out_dir / "SKILL.md"
            self.assertTrue(skill_path.is_file())
            self.assertGreaterEqual(res["skill_estimated_tokens"], 150)
            self.assertLessEqual(res["skill_estimated_tokens"], 300)

            # Verify generated shim is valid Python AST
            shim_path = out_dir / "bin" / "mcpshimkit_shim.py"
            ast.parse(shim_path.read_text(encoding="utf-8"))
            wrapper_path = out_dir / "bin" / "gh_get_issue_logs.py"
            self.assertTrue(wrapper_path.is_file())

            # Execute generated per-tool shim completely standalone (without PYTHONPATH)
            clean_env = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
            help_proc = subprocess.run(
                [sys.executable, "-B", str(wrapper_path), "--help"],
                capture_output=True,
                text=True,
                env=clean_env,
                timeout=10,
            )
            self.assertEqual(help_proc.returncode, 0, help_proc.stderr)
            self.assertIn("--repo", help_proc.stdout)
            self.assertIn("--issue-number", help_proc.stdout)
            self.assertIn("--max-lines", help_proc.stdout)

            # Run the standalone wrapper against the offline replay cassette with headroom guard + redaction
            overflow_dir = Path(tmp) / "shim_overflow"
            run_proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(wrapper_path),
                    "--repo",
                    "acme/widget",
                    "--issue-number",
                    "402",
                    "--replay-cassette",
                    str(SAMPLE_CASSETTE),
                    "--max-lines",
                    "8",
                    "--overflow-dir",
                    str(overflow_dir),
                    "--json",
                ],
                capture_output=True,
                text=True,
                env=clean_env,
                timeout=10,
            )
            self.assertEqual(run_proc.returncode, 0, run_proc.stderr)
            payload = json.loads(run_proc.stdout)
            self.assertEqual(payload["status"], "ok")
            self.assertTrue(payload["guard"]["truncated"])
            self.assertEqual(payload["guard"]["returned_lines"], 8)
            self.assertGreaterEqual(payload["guard"]["redactions"], 4)
            self.assertNotIn("demo_dev", payload["output"])
            self.assertNotIn("ghp_ExampleSyntheticToken1234567890", payload["output"])
            self.assertTrue(Path(payload["guard"]["overflow_file"]).is_file())

    def test_compile_allow_server_filter_and_block_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "github_only"
            code, stdout, stderr = _run_cli(
                [
                    "compile",
                    str(MULTI_CATALOG),
                    "--out",
                    str(out_dir),
                    "--allow-server",
                    "github",
                    "--json",
                ]
            )
            self.assertEqual(code, EXIT_OK, stderr)
            res = json.loads(stdout)
            self.assertEqual(res["allowed_servers"], ["github"])
            self.assertEqual(res["tool_shim_count"], 15)

            bad_dir = Path(tmp) / "bad_srv"
            code2, stdout2, _ = _run_cli(
                [
                    "compile",
                    str(MULTI_CATALOG),
                    "--out",
                    str(bad_dir),
                    "--allow-server",
                    "disallowed_server",
                    "--json",
                ]
            )
            self.assertEqual(code2, EXIT_BLOCKED)
            self.assertEqual(json.loads(stdout2)["error"]["code"], "E_SERVER_NOT_ALLOWED")
            self.assertFalse(bad_dir.exists())

    def test_compile_create_only_refuses_existing_dir_file_and_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            existing_dir = tmp_path / "existing_dir"
            existing_dir.mkdir()
            (existing_dir / "keep.txt").write_text("do not touch", encoding="utf-8")
            code, stdout, _ = _run_cli(["compile", str(MULTI_CATALOG), "--out", str(existing_dir), "--json"])
            self.assertEqual(code, EXIT_UNABLE)
            self.assertEqual(json.loads(stdout)["error"]["code"], "E_OUTPUT_EXISTS")
            self.assertEqual((existing_dir / "keep.txt").read_text(encoding="utf-8"), "do not touch")

            existing_file = tmp_path / "existing_file.txt"
            existing_file.write_text("sentinel", encoding="utf-8")
            code2, stdout2, _ = _run_cli(["compile", str(MULTI_CATALOG), "--out", str(existing_file), "--json"])
            self.assertEqual(code2, EXIT_UNABLE)
            self.assertEqual(json.loads(stdout2)["error"]["code"], "E_OUTPUT_EXISTS")

            target = tmp_path / "real_target"
            target.mkdir()
            link = tmp_path / "symlink_out"
            try:
                os.symlink(target, link, target_is_directory=True)
            except (OSError, NotImplementedError):
                return
            code3, stdout3, _ = _run_cli(["compile", str(MULTI_CATALOG), "--out", str(link), "--json"])
            self.assertEqual(code3, EXIT_UNABLE)
            self.assertEqual(json.loads(stdout3)["error"]["code"], "E_SYMLINK_REJECTED")


if __name__ == "__main__":
    unittest.main()
