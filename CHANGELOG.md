# Changelog

All notable changes to `mcpshimkit` are documented in this file.

## [0.1.0] - 2026-12-28

First stable SemVer release promoted from `v0.1.0-preview.2`.

### Changed
- Promoted package and runtime version to stable `0.1.0` across `pyproject.toml` (`0.1.0rc2` -> `0.1.0` and Trove classifier `Development Status :: 4 - Beta`), `src/mcpshimkit/__init__.py`, CLI `--version` (`mcpshimkit 0.1.0`), compiled manifest/wrapper metadata, and the overview SVG header badge.
- Updated `README.md` and `README.zh-CN.md` release badges and headers to target stable `v0.1.0` (`/releases/latest`) while preserving exact 119/119 bilingual line parity.
- Updated `tests/test_run.py` CLI version assertion to expect `mcpshimkit 0.1.0`.

### Verification
- Verified offline via `PYTHONPATH=src python -B -m unittest discover -s tests -v` and `python -B examples/run_demo.py` against the bundled synthetic catalog, replay cassette, and local mock stdio server; no external network or third-party MCP servers were contacted.

## [v0.1.0-preview.2] - 2026-12-15

- Regenerate standalone wrappers in a new directory. They now exit 1 for stdio tool errors and 2 for missing or invalid result objects.
- Add a 15-second offline demo to both READMEs and the source distribution.
- Use a dedicated package description with absolute links.

## [v0.1.0-preview.1] - 2026-12-15

### Added
- Pure Python 3.11+ standard-library CLI (`mcpshimkit`) with deterministic three-state exit contract (`0` ok, `1` blocked/tool_error, `2` unable).
- `mcpshimkit audit`: parses single-server `tools/list`, JSON-RPC wrapped `result.tools`, multi-server catalogs, and combined `.mcp.json` / `claude_desktop_config.json` bundles; computes raw bytes, compact JSON bytes, `ceil(chars / 4)` estimated tokens, compiled `SKILL.md` tokens, and reduction percentages.
- `mcpshimkit compile`: create-only output directory compiler emitting `manifest.json` (with input SHA-256 and server/env allowlists), standalone zero-dependency `bin/mcpshimkit_shim.py` + per-tool `bin/<tool>.py` wrappers with JSON-Schema-typed `--help`, and optional `--emit-skill` (~150-300 token `SKILL.md`).
- `mcpshimkit run`: deterministic JSON Schema argument validator (`required`, `type`, `enum`, `additionalProperties`), offline `--replay-cassette` (JSON & JSONL), optional live single-shot `--stdio-cmd` JSON-RPC 2.0 runner with explicit `--allow-env` isolation, `--jq-path` dot/array filtering, `--max-lines`/`--max-chars` headroom guard with create-only `--overflow-dir` spilling, and default-on `--redact` scrubbing host user paths and common secret prefixes.
- Synthetic offline fixtures (`examples/multi-server-catalog.json`, `examples/sample-cassette.jsonl`, `examples/mock_stdio_mcp.py`, `examples/run_demo.py`), SVG and offline demo transcript, bilingual documentation, and cross-platform CI.
