"""Lightweight system tray launcher running FastAPI in a background thread."""

from __future__ import annotations

import logging
import socket
import sys
import threading
import webbrowser
from typing import Any

import uvicorn
from PIL import Image, ImageDraw

from gasset_vault import __version__
from gasset_vault.api.app import create_app
from gasset_vault.config import VaultConfig

logger = logging.getLogger("gasset_vault.tray")


def create_tray_icon_image(size: int = 64) -> Image.Image:
    """Generate a clean isometric vault-cube tray icon using Pillow."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded dark badge background
    pad = 4
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=12,
        fill=(24, 28, 38, 255),
        outline=(79, 140, 255, 255),
        width=3,
    )

    # Isometric cube inside
    cx, cy = size // 2, size // 2 + 2
    r = size // 4
    top = [(cx, cy - r), (cx + r, cy - r // 2), (cx, cy), (cx - r, cy - r // 2)]
    left = [(cx - r, cy - r // 2), (cx, cy), (cx, cy + r), (cx - r, cy + r // 2)]
    right = [(cx + r, cy - r // 2), (cx, cy), (cx, cy + r), (cx + r, cy + r // 2)]
    draw.polygon(top, fill=(130, 178, 255, 255))
    draw.polygon(left, fill=(79, 140, 255, 255))
    draw.polygon(right, fill=(46, 98, 200, 255))
    return img


def _is_port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((host, port)) == 0


def run_tray(config: VaultConfig | None = None, open_browser: bool = False) -> int:
    """Start the FastAPI server in the background and show a system tray icon.

    Falls back cleanly to foreground HTTP server mode if the tray cannot be initialized
    (e.g. headless or unsupported Linux Wayland sessions).
    """
    cfg = config or VaultConfig.load_with_settings()
    cfg.ensure_dirs()
    base_url = f"http://{cfg.host}:{cfg.port}"

    if _is_port_in_use(cfg.host, cfg.port):
        logger.warning("GAssetVault appears to be already running at %s", base_url)
        if open_browser:
            webbrowser.open(base_url)
        return 0

    app = create_app(cfg)
    uv_config = uvicorn.Config(
        app,
        host=cfg.host,
        port=cfg.port,
        log_level="warning",
        log_config=None,
        access_log=False,
    )
    server = uvicorn.Server(uv_config)

    try:
        import pystray
    except Exception as exc:
        logger.warning("pystray unavailable (%s); falling back to foreground HTTP server.", exc)
        if open_browser:
            webbrowser.open(base_url)
        server.run()
        return 0

    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()

    if open_browser:
        webbrowser.open(base_url)

    def status_label(_: Any = None) -> str:
        try:
            st = app.state.cache_manager.get_status()
            return f"캐시: {st['cached_pack_count']}/{st['max_packs']} · 히트율 {st['hit_rate'] * 100:.0f}%"
        except Exception:
            return "캐시 상태 확인 불가"

    def on_open_browse(icon: Any, item: Any) -> None:
        webbrowser.open(f"{base_url}/#browse")

    def on_open_cache(icon: Any, item: Any) -> None:
        webbrowser.open(f"{base_url}/#cache")

    def on_open_settings(icon: Any, item: Any) -> None:
        webbrowser.open(f"{base_url}/#settings")

    def on_quit(icon: Any, item: Any) -> None:
        server.should_exit = True
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem(f"GAssetVault v{__version__}", None, enabled=False),
        pystray.MenuItem(status_label, None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("에셋 브라우저 열기", on_open_browse, default=True),
        pystray.MenuItem("캐시 관리", on_open_cache),
        pystray.MenuItem("설정 및 저장소", on_open_settings),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("종료", on_quit),
    )

    try:
        icon = pystray.Icon(
            "GAssetVault",
            create_tray_icon_image(),
            f"GAssetVault ({base_url})",
            menu,
        )
        icon.run()
    except Exception as exc:
        logger.warning("System tray initialization failed (%s); keeping HTTP server alive.", exc)
        server_thread.join()
    finally:
        server.should_exit = True
        server_thread.join(timeout=5.0)
    return 0


def run_desktop(cfg: VaultConfig) -> int:
    """Open the local Web UI, starting a foreground server only when necessary."""
    import httpx

    url = f"http://{cfg.host}:{cfg.port}"
    if _is_port_in_use(cfg.host, cfg.port):
        try:
            response = httpx.get(url + "/health", timeout=2, trust_env=False)
            response.raise_for_status()
            info = response.json()
            if info.get("status") == "ok" and info.get("db_path") == str(cfg.db_path):
                webbrowser.open(url)
                return 0
        except (httpx.HTTPError, ValueError, AttributeError):
            pass
        raise RuntimeError(f"Port already in use by another application or vault: {url}")

    server = uvicorn.Server(uvicorn.Config(create_app(cfg), host=cfg.host, port=cfg.port))

    def open_when_ready():
        import time

        while not server.started and not server.should_exit:
            time.sleep(0.1)
        if server.started:
            webbrowser.open(url)

    threading.Thread(target=open_when_ready, daemon=True).start()
    server.run()
    return 0
