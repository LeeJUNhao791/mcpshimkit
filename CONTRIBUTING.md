# Contributing to mcpshimkit

Thank you for helping keep agent tool workflows fast, offline, and free of context-window bloat.

## Ground Rules

1. **Zero third-party runtime dependencies**: keep `src/mcpshimkit/` and generated `bin/mcpshimkit_shim.py` strictly on the Python 3.11+ standard library.
2. **Deterministic & offline core**: `audit`, `compile`, and `--replay-cassette` must never make network calls or invoke LLMs.
3. **Create-only & symlink safety**: any `--out` or overflow write must refuse symlinks and existing targets rather than silently overwriting user data.
4. **Synthetic fixtures only**: never commit real host paths, private tokens, or proprietary MCP exports in `examples/` or `tests/`.

## Running Verification Locally

```bash
PYTHONPATH=src python -B -m unittest discover -s tests -v
python -B examples/run_demo.py
```
