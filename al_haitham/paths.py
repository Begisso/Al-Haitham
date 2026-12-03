"""Locations of bundled resources, settings and temporary files.

The app is portable: if the folder that holds the executable is writable,
settings live next to it (``Al-Haitham.ini``); otherwise they fall back to
``%APPDATA%\\Al-Haitham``.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)


def resource_root() -> Path:
    if FROZEN:
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent.parent


def asset(name: str) -> str:
    return str(resource_root() / "assets" / name)


def djvulibre_dir() -> str:
    root = resource_root()
    for cand in (root / "djvulibre", root / "vendor" / "djvulibre"):
        if cand.is_dir():
            return str(cand)
    return str(root / "vendor" / "djvulibre")


def app_dir() -> Path:
    if FROZEN:
        return Path(sys.executable).resolve().parent
    return resource_root()


def _writable(folder: Path) -> bool:
    try:
        probe = folder / ".al-haitham-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def settings_file() -> str:
    portable = app_dir() / "Al-Haitham.ini"
    if portable.exists() or (FROZEN and _writable(app_dir())):
        return str(portable)
    base = Path(os.environ.get("APPDATA") or Path.home()) / "Al-Haitham"
    base.mkdir(parents=True, exist_ok=True)
    return str(base / "Al-Haitham.ini")


def temp_dir() -> Path:
    d = Path(tempfile.gettempdir()) / "al-haitham"
    d.mkdir(parents=True, exist_ok=True)
    return d
