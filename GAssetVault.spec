# -*- mode: python ; coding: utf-8 -*-
"""Single cross-platform PyInstaller spec for GAssetVault (onedir).

Builds two executables sharing one runtime bundle:
  - GAssetVault(.exe)       : System tray launcher (windowed / no console)
  - gasset-vault-cli(.exe)  : Console CLI & MCP stdio server
"""

from pathlib import Path
import sys

ROOT = Path(SPECPATH).resolve()

DATAS = [
    (str(ROOT / "src" / "gasset_vault" / "web" / "index.html"), "gasset_vault/web"),
    (str(ROOT / "scripts" / "blender_convert.py"), "scripts"),
]

HIDDEN_IMPORTS = [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "pystray",
    "pystray._win32" if sys.platform == "win32" else "pystray._xorg",
    "PIL._tkinter_finder",
    "mcp.server.mcpserver",
    "googleapiclient.discovery",
    "googleapiclient.http",
    "google_auth_oauthlib.flow",
]

a_tray = Analysis(
    [str(ROOT / "scripts" / "entry_tray.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=DATAS,
    hiddenimports=HIDDEN_IMPORTS,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "pytest_asyncio"],
    noarchive=False,
)

a_cli = Analysis(
    [str(ROOT / "scripts" / "entry_cli.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=DATAS,
    hiddenimports=HIDDEN_IMPORTS,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "pytest_asyncio"],
    noarchive=False,
)

MERGE(
    (a_tray, "entry_tray", "GAssetVault"),
    (a_cli, "entry_cli", "gasset-vault-cli"),
)

pyz_tray = PYZ(a_tray.pure)
pyz_cli = PYZ(a_cli.pure)

exe_tray = EXE(
    pyz_tray,
    a_tray.scripts,
    [],
    exclude_binaries=True,
    name="GAssetVault",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
)

exe_cli = EXE(
    pyz_cli,
    a_cli.scripts,
    [],
    exclude_binaries=True,
    name="gasset-vault-cli",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
)

coll = COLLECT(
    exe_tray,
    a_tray.binaries,
    a_tray.datas,
    exe_cli,
    a_cli.binaries,
    a_cli.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="GAssetVault",
)
