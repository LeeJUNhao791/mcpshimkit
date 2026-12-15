"""Module entry point for `python -m mcpshimkit`."""

from __future__ import annotations

import sys

from mcpshimkit.cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
