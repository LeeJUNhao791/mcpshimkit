# mcpshimkit

[![CI](https://github.com/LeeJUNhao791/mcpshimkit/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/LeeJUNhao791/mcpshimkit/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/LeeJUNhao791/mcpshimkit)](https://github.com/LeeJUNhao791/mcpshimkit/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**English** | [简体中文](README.zh-CN.md)

**Compile exported MCP tool catalogs into standalone Python CLI wrappers and a compact `SKILL.md`.**

> Stable release [**v0.1.0**](https://github.com/LeeJUNhao791/mcpshimkit/releases/tag/v0.1.0): install from source in a fresh virtual environment (`pip install --no-deps .` or `pip install --no-deps -e .`), or run directly with `PYTHONPATH=src python -B -m mcpshimkit`. GitHub tag `v0.1.0` matches `pyproject.toml` `0.1.0`; `mcpshimkit --version` prints `mcpshimkit 0.1.0`.

*Pure Python 3.11+ standard library &middot; Zero third-party runtime dependencies &middot; 100% offline deterministic core &middot; Cross-platform (Linux, macOS, Windows)*

[Offline demo output](docs/assets/mcpshimkit-demo-transcript.txt)

![mcpshimkit 15-second offline sample · token counts are estimates](docs/assets/mcpshimkit-demo.gif)

![mcpshimkit before/after context budget comparison](docs/assets/mcpshimkit-demo.svg)

---

## Why `mcpshimkit`?

Tool schemas consume context space. Use the included 42-tool fixture to compare the estimated sizes of a raw catalog and a compact guide.

`mcpshimkit` compiles exported MCP tool catalogs into **standalone Unix CLI shims** + an ultra-compact **`SKILL.md` (~150–300 tokens)** so agents discover typed flags on demand via `--help`:

1. **`audit`** — Measure exact raw bytes, compact JSON schema bytes, estimated tokens (`ceil(chars / 4)`), compiled `SKILL.md` tokens, per-server breakdown, and reduction percentage.
2. **`compile`** — Generate a create-only directory containing `manifest.json` (with input SHA-256 and server/env policies), standalone zero-dependency `bin/mcpshimkit_shim.py` + per-tool `bin/<tool>.py` wrappers with JSON-Schema-typed `--help`, and an optional `--emit-skill` `SKILL.md`.
3. **`run`** — Validate arguments deterministically against JSON Schema (`required`, `type`, `enum`, `additionalProperties`), execute offline via `--replay-cassette` (JSON or JSONL, compatible with `mcp-vcr` concepts) or live single-shot `--stdio-cmd` with strict `--allow-env` isolation, filter with `--jq-path`, cap context with `--max-lines`/`--max-chars` + create-only `--overflow-dir`, and scrub host user paths & secret prefixes by default (`--redact`).

---

## 15-Second Quickstart

### Run without installing

```bash
PYTHONPATH=src python -B -m mcpshimkit --version
python -B examples/run_demo.py
```

### Editable install (optional)

```bash
python -m pip install --no-deps -e .
mcpshimkit --version
```

### Core CLI Workflow

```bash
# 1. Audit a bloated 3-server / 42-tool MCP catalog (~17,904 raw tokens -> ~289 SKILL.md tokens)
mcpshimkit audit examples/multi-server-catalog.json --json

# 2. Compile into a brand-new create-only directory with standalone shims + compact SKILL.md
mcpshimkit compile examples/multi-server-catalog.json --out ./compiled --emit-skill --json

# 3. Inspect any compiled tool's typed JSON Schema flags on demand (zero system-prompt overhead)
python ./compiled/bin/gh_get_issue_logs.py --help

# 4. Run offline via replay cassette with headroom guard + create-only overflow spill + auto-redaction
mcpshimkit run ./compiled/manifest.json gh_get_issue_logs \
  --arg repo=acme/widget --arg issue_number=402 \
  --replay-cassette examples/sample-cassette.jsonl \
  --max-lines 12 --overflow-dir ./overflow --redact

# 5. Filter structured JSON output before it ever touches the LLM context window
mcpshimkit run ./compiled/manifest.json gh_list_issues \
  --arg repo=acme/widget --arg state=open \
  --replay-cassette examples/sample-cassette.jsonl \
  --jq-path 'items[].title'

# 6. Make a single stdio call to the local mock server (no GitHub access)
mcpshimkit run ./compiled/manifest.json gh_list_issues \
  --arg repo=acme/widget --arg state=open \
  --stdio-cmd "python -B examples/mock_stdio_mcp.py" --json
```

---

## CLI Reference & Three-State Exit Contract

| Command | Purpose | Key Flags |
| --- | --- | --- |
| `mcpshimkit audit <catalog.json>` | Compute raw/compact bytes & estimated tokens vs compiled `SKILL.md` | `--json`, `--out <new-file>` |
| `mcpshimkit compile <catalog.json> --out <new-dir>` | Emit `manifest.json`, standalone `bin/` shims, and optional `SKILL.md` | `--emit-skill`, `--allow-server <name>`, `--allow-env <VAR>`, `--json` |
| `mcpshimkit run <catalog_or_manifest.json> <tool>` | Validate schema, execute via cassette or stdio, filter, cap & redact | `--arg k=v`, `--args-json`, `--replay-cassette`, `--stdio-cmd`, `--allow-env`, `--jq-path`, `--max-lines`, `--max-chars`, `--overflow-dir`, `--redact` / `--no-redact`, `--strict-output-guard`, `--json` |

### Exit Code Contract

| Exit | Status | Meaning |
| :---: | :---: | :--- |
| `0` | `ok` | Operation succeeded cleanly within declared schema and headroom guards. |
| `1` | `blocked` | Policy violation (`E_SERVER_NOT_ALLOWED`, `E_DISALLOWED_ENV`), upstream tool error (`E_TOOL_ERROR`), or `--strict-output-guard` block (`E_OUTPUT_GUARD_BLOCKED`). |
| `2` | `unable` | Invalid CLI arguments or schema validation failure, missing/symlink/oversized/malformed JSON input, cassette miss, or create-only `--out` target already exists. |

---

## Honest Boundaries

`mcpshimkit` is intentionally small, offline, and deterministic. Know what it does **not** try to replace:

- **Persistent stateful MCP sessions**: `--stdio-cmd` performs a clean single-shot `initialize` -> `tools/call` -> terminate lifecycle. It does **not** replace long-lived MCP servers that maintain in-memory browser tabs, stateful debugging sessions, or streaming subscriptions across calls.
- **Interactive OAuth browser flows / remote SSE/Streamable-HTTP auth**: `mcpshimkit` makes zero network calls and does not run OAuth consent brokers or manage remote token refresh loops.
- **Vendor billing tokenizers**: Token counts use the explicit local heuristic `ceil(chars / 4)` for reproducible offline comparison—never a vendor billing guarantee.
- **Semantic prompt safety**: Built-in `--redact` deterministically scrubs host user paths (`C:\Users\*`, `/Users/*`, `/home/*`) and common secret prefixes (`ghp_`, `github_pat_`, `sk-`, `AKIA`, `AIza`), but does not detect arbitrary unstructured secrets or semantic prompt injections.

---

## Verification

```bash
PYTHONPATH=src python -B -m unittest discover -s tests -v
python -B examples/run_demo.py
```

See [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md), [CHANGELOG.md](CHANGELOG.md), and [LICENSE](LICENSE).
