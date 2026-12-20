from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

import httpx
import uvicorn

# Ensure backend package is importable when frozen or run directly
if getattr(sys, "frozen", False):
    sys.path.insert(0, str(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent)))
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend.main import app  # noqa: E402
from backend.native_llm import stop_llm_server  # noqa: E402


def find_free_port(preferred: int = 8765) -> int:
    for port in [preferred] + list(range(8766, 8799)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return preferred


def open_app_window(url: str) -> None:
    """Open DocTranslateFR in a dedicated Edge/Chrome app window (fallback to default browser)."""
    browser_candidates = [
        shutil.which("msedge"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for exe in browser_candidates:
        if exe and Path(exe).exists():
            try:
                subprocess.Popen(
                    [exe, f"--app={url}", "--window-size=1420,900"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return
            except Exception:
                pass
    webbrowser.open(url)


def main() -> None:
    port = find_free_port(8765)
    url = f"http://127.0.0.1:{port}/"

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)

    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    # Wait until local server is healthy before opening window
    deadline = time.monotonic() + 15.0
    with httpx.Client(trust_env=False, timeout=1.0) as client:
        while time.monotonic() < deadline:
            try:
                r = client.get(f"{url}api/health")
                if r.status_code == 200:
                    break
            except Exception:
                pass
            time.sleep(0.2)

    print("==============================================")
    print("  DocTranslateFR Desktop est pret !")
    print(f"  Fenetre ouverte sur : {url}")
    print("  Fermez cette fenetre pour quitter.")
    print("==============================================")

    open_app_window(url)

    try:
        while thread.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.should_exit = True
        stop_llm_server()


if __name__ == "__main__":
    main()
