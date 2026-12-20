from __future__ import annotations

import socket
import sys
import threading
import time
from pathlib import Path

import httpx
import uvicorn

# Ensure backend package is importable both in dev and when frozen by PyInstaller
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


def main() -> None:
    port = find_free_port(8765)
    url = f"http://127.0.0.1:{port}/"

    # In --windowed mode sys.stdout/sys.stderr can be None; guard Uvicorn log config cleanly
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

    # Wait until local FastAPI server responds before displaying the native window
    deadline = time.monotonic() + 15.0
    with httpx.Client(trust_env=False, timeout=1.0) as client:
        while time.monotonic() < deadline:
            try:
                r = client.get(f"{url}api/health")
                if r.status_code == 200:
                    break
            except Exception:
                pass
            time.sleep(0.15)

    try:
        import webview

        # Allow native Save dialog when exporting translated PDF / DOCX files
        webview.settings["ALLOW_DOWNLOADS"] = True

        window = webview.create_window(
            title="DocTranslateFR",
            url=url,
            width=1440,
            height=920,
            min_size=(1024, 680),
            resizable=True,
            text_select=True,
            background_color="#0f1117",
        )
        # Blocks until the user closes the standalone window
        from backend.paths import STATIC_DIR
        icon_path = STATIC_DIR / "logo.ico"
        webview.start(gui="edgechromium", private_mode=False, icon=str(icon_path) if icon_path.exists() else None)
    finally:
        server.should_exit = True
        stop_llm_server()


if __name__ == "__main__":
    main()
