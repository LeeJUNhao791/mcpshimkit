# Changelog

All notable changes to `mcpshimkit` are documented in this file.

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
