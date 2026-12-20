from __future__ import annotations

import base64
import ctypes
import sys
from ctypes import wintypes

_DPAPI_PREFIX = "dpapi:"


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def protect_secret(plaintext: str) -> str:
    """Encrypt an API key using Windows DPAPI (bound to current Windows user). Zero extra deps."""
    s = (plaintext or "").strip()
    if not s or s.startswith(_DPAPI_PREFIX):
        return s
    if sys.platform != "win32":
        return s
    try:
        raw = s.encode("utf-8")
        buf = ctypes.create_string_buffer(raw, len(raw))
        blob_in = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob_out = _DATA_BLOB()
        ok = ctypes.windll.crypt32.CryptProtectData(
            ctypes.byref(blob_in), "DocTranslateFR", None, None, None, 0, ctypes.byref(blob_out)
        )
        if not ok:
            return s
        try:
            enc = ctypes.string_at(blob_out.pbData, blob_out.cbData)
            return _DPAPI_PREFIX + base64.b64encode(enc).decode("ascii")
        finally:
            ctypes.windll.kernel32.LocalFree(blob_out.pbData)
    except Exception:
        return s


def unprotect_secret(stored: str) -> str:
    """Decrypt a DPAPI-protected secret (transparently passes legacy plaintext through)."""
    s = (stored or "").strip()
    if not s or not s.startswith(_DPAPI_PREFIX):
        return s
    if sys.platform != "win32":
        return ""
    try:
        enc = base64.b64decode(s[len(_DPAPI_PREFIX) :])
        buf = ctypes.create_string_buffer(enc, len(enc))
        blob_in = _DATA_BLOB(len(enc), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob_out = _DATA_BLOB()
        ok = ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
        )
        if not ok:
            return ""
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData).decode("utf-8")
        finally:
            ctypes.windll.kernel32.LocalFree(blob_out.pbData)
    except Exception:
        return ""
