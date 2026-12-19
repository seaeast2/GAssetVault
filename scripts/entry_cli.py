"""PyInstaller entry point for the console GAssetVault CLI / MCP stdio server."""

from __future__ import annotations

import sys

from gasset_vault.cli import main


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
