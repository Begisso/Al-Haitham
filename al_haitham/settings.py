"""Persistent settings in an INI file (portable), with API keys encrypted by Windows DPAPI."""
from __future__ import annotations

import base64
import json
import sys

from PySide6.QtCore import QSettings

from .paths import settings_file

_settings: QSettings | None = None


def store() -> QSettings:
    global _settings
    if _settings is None:
        _settings = QSettings(settings_file(), QSettings.Format.IniFormat)
    return _settings


def get(key: str, default=None, type_=None):
    s = store()
    if type_ is not None:
        return s.value(key, default, type=type_)
    v = s.value(key, default)
    return default if v is None else v


def set(key: str, value) -> None:  # noqa: A001 - mirrors QSettings
    store().setValue(key, value)


def get_bool(key: str, default: bool = False) -> bool:
    v = store().value(key, default)
    if isinstance(v, str):
        return v.lower() in ("1", "true", "yes", "on")
    return bool(v)


def get_json(key: str, default):
    raw = store().value(key)
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def set_json(key: str, value) -> None:
    store().setValue(key, json.dumps(value))


# -- secrets ----------------------------------------------------------------

def _dpapi(data: bytes, encrypt: bool) -> bytes | None:
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = BLOB()
    fn = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
    ok = fn(ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out))
    if not ok:
        return None
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def set_secret(key: str, value: str) -> None:
    if not value:
        store().remove(key)
        return
    enc = _dpapi(value.encode("utf-8"), True)
    if enc is not None:
        store().setValue(key, "dpapi:" + base64.b64encode(enc).decode())
    else:
        store().setValue(key, "b64:" + base64.b64encode(value.encode()).decode())


def get_secret(key: str) -> str:
    raw = store().value(key)
    if not raw or not isinstance(raw, str):
        return ""
    try:
        if raw.startswith("dpapi:"):
            dec = _dpapi(base64.b64decode(raw[6:]), False)
            return dec.decode("utf-8") if dec else ""
        if raw.startswith("b64:"):
            return base64.b64decode(raw[4:]).decode("utf-8")
    except Exception:
        return ""
    return ""


# -- recent files -------------------------------------------------------------

def recent_files() -> list[str]:
    return get_json("recent", [])


def add_recent(path: str) -> None:
    items = [p for p in recent_files() if p.lower() != path.lower()]
    items.insert(0, path)
    set_json("recent", items[:15])


def remove_recent(path: str) -> None:
    set_json("recent", [p for p in recent_files() if p != path])
