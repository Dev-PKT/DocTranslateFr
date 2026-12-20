from __future__ import annotations

import ctypes
import logging
import secrets
import socket
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

import httpx
import uvicorn

# Ensure backend package is importable both in dev and when frozen by PyInstaller
if getattr(sys, "frozen", False):
    sys.path.insert(0, str(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent)))
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend.main import app, set_desktop_auth_token  # noqa: E402
from backend.paths import DATA_DIR, STATIC_DIR  # noqa: E402


def _setup_file_logging() -> None:
    log_dir = DATA_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_dir / "desktop.log", maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)


def _acquire_single_instance_mutex(name: str = "Local\\DocTranslateFR_SingleInstance"):
    if sys.platform != "win32":
        return None
    handle = ctypes.windll.kernel32.CreateMutexW(None, False, name)
    if handle and ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        ctypes.windll.user32.MessageBoxW(
            None,
            "DocTranslateFR est déjà ouvert.",
            "DocTranslateFR",
            0x40,  # MB_ICONINFORMATION
        )
        sys.exit(0)
    return handle


def _show_error(message: str) -> None:
    if sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(None, message, "DocTranslateFR — Erreur", 0x10)
    else:
        print(message, file=sys.stderr)


def find_free_port(preferred: int = 8765) -> int:
    for port in [preferred] + list(range(8766, 8799)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def main() -> None:
    _setup_file_logging()
    mutex = _acquire_single_instance_mutex()
    logger = logging.getLogger("doctranslatefr.desktop")

    auth_token = secrets.token_urlsafe(32)
    set_desktop_auth_token(auth_token)

    port = find_free_port(8765)
    base_url = f"http://127.0.0.1:{port}"
    launch_url = f"{base_url}/?auth={auth_token}"

    log_config = None if (sys.stdout is None or sys.stderr is None) else uvicorn.config.LOGGING_CONFIG
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        log_config=log_config,
    )
    server = uvicorn.Server(config)

    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    ready = False
    deadline = time.monotonic() + 15.0
    with httpx.Client(trust_env=False, timeout=1.0) as client:
        while time.monotonic() < deadline:
            if not thread.is_alive():
                break
            try:
                r = client.get(f"{base_url}/api/health")
                if r.status_code == 200:
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(0.1)

    if not ready:
        server.should_exit = True
        thread.join(timeout=2.0)
        logger.error("Le serveur local n'a pas démarré sur %s", base_url)
        _show_error("Impossible de démarrer le moteur local de DocTranslateFR.\nConsultez data\\logs\\desktop.log.")
        sys.exit(1)

    try:
        import webview

        webview.settings["ALLOW_DOWNLOADS"] = True

        webview.create_window(
            title="DocTranslateFR",
            url=launch_url,
            width=1440,
            height=920,
            min_size=(1024, 680),
            resizable=True,
            text_select=True,
            background_color="#0f1117",
        )
        icon_path = STATIC_DIR / "logo.ico"
        webview.start(gui="edgechromium", private_mode=False, icon=str(icon_path) if icon_path.exists() else None)
    except Exception:
        logger.exception("Erreur fatale WebView2")
        _show_error(
            "Impossible d'ouvrir la fenêtre DocTranslateFR.\n"
            "Vérifiez que Microsoft Edge WebView2 Runtime est installé."
        )
    finally:
        server.should_exit = True
        thread.join(timeout=3.0)
        if mutex and sys.platform == "win32":
            ctypes.windll.kernel32.CloseHandle(mutex)


if __name__ == "__main__":
    main()
