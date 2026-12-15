# Security Policy

## Scope

`mcpshimkit` is a deterministic offline compiler and runner for MCP tool catalogs. It never makes remote network calls, runs OAuth browser flows, or passes ambient host secrets into `--stdio-cmd` subprocesses unless explicitly allowlisted via `--allow-env`.

### Known Boundaries

- Built-in `--redact` deterministically scrubs host user paths (`C:\Users\*`, `/Users/*`, `/home/*`) and common secret prefixes (`ghp_`, `github_pat_`, `sk-`, `AKIA`, `AIza`) before truncation and before writing overflow files. It does not guarantee detection of arbitrary unprefixed secrets.
- `--stdio-cmd` executes the command explicitly provided by the caller using `subprocess.Popen` (never `shell=True`) with a minimal baseline environment plus `--allow-env` variables. Only invoke trusted local MCP binaries.
- `--out` targets are strictly create-only and reject symlinks to prevent accidental overwrites or symlink traversal.

## Reporting a Vulnerability

Please report security defects, redaction bypasses, or symlink/path safety issues via GitHub Security Advisories with a minimal synthetic reproduction containing no real credentials or private host paths.
