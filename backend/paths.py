from __future__ import annotations

import sys
from pathlib import Path

if getattr(sys, "frozen", False):
    # Read-only bundled resources (static/, templates/, etc.)
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    # Writable user data folder right next to DocTranslateFR.exe
    APP_DIR = Path(sys.executable).resolve().parent
else:
    BUNDLE_DIR = Path(__file__).resolve().parent.parent
    APP_DIR = BUNDLE_DIR

STATIC_DIR = BUNDLE_DIR / "static"
DATA_DIR = APP_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
