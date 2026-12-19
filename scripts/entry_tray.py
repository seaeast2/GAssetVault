"""PyInstaller entry point for the consoleless GAssetVault tray application."""

from __future__ import annotations

import os
import sys

# In PyInstaller console=False builds, sys.stdout/sys.stderr are None,
# which crashes libraries (like uvicorn logging) that call .isatty() or .write().
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

from gasset_vault.cli import main


if __name__ == "__main__":
    if len(sys.argv) <= 1:
        raise SystemExit(main(["tray", "--open"]))
    raise SystemExit(main(sys.argv[1:]))
