---
name: Feature request
about: Suggest an enhancement aligned with mcpshimkit's offline, zero-dependency design
title: "[feat] "
labels: enhancement
---

## Problem Statement
Describe the MCP catalog, CLI shim, or headroom-guard workflow gap.

## Proposed CLI / Schema Design
Include proposed flags, exit-code behavior (`0` / `1` / `2`), and any backwards-compatibility notes.

## Scope Check
- [ ] Works 100% offline with Python 3.11+ standard library only (no third-party runtime dependencies).
- [ ] Preserves create-only output safety and symlink rejection.
