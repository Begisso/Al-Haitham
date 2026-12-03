"""Code that runs inside the render worker processes (no Qt here).

PyMuPDF keeps the GIL while it renders, so rendering in threads would freeze
the UI. Each worker process keeps its own open documents and display lists,
which makes re-rendering at a new zoom level cheap.
"""
from __future__ import annotations

import os
import sys
from collections import OrderedDict

_docs: OrderedDict = OrderedDict()


def init_worker() -> None:
    # Keep the GUI responsive: workers run at below-normal priority.
    if sys.platform == "win32":
        try:
            import ctypes
            BELOW_NORMAL = 0x00004000
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), BELOW_NORMAL)
        except Exception:
            pass
    else:  # pragma: no cover
        try:
            os.nice(5)
        except Exception:
            pass


def _backend(kind: str, path: str, token: int, password: str | None):
    from .backends import open_backend
    key = (kind, path, token)
    b = _docs.get(key)
    if b is not None:
        _docs.move_to_end(key)
        return b
    # A new token means the file was rewritten: release the stale handles first.
    for old_key in [k for k in _docs if k[1] == path]:
        try:
            _docs.pop(old_key).close()
        except Exception:
            pass
    b = open_backend(kind, path=path, password=password)
    _docs[key] = b
    while len(_docs) > 6:
        _, old = _docs.popitem(last=False)
        try:
            old.close()
        except Exception:
            pass
    return b


def render(kind: str, path: str, token: int, password: str | None, page: int, zoom: float, rotation: int, clip):
    b = _backend(kind, path, token, password)
    return b.render(page, zoom, rotation, clip)


def search(kind: str, path: str, token: int, password: str | None, pages: list[int], needle: str):
    b = _backend(kind, path, token, password)
    out = []
    for p in pages:
        try:
            rects = b.search(p, needle)
        except Exception:
            rects = []
        if rects:
            out.append((p, rects))
    return out


def forget(path: str) -> bool:
    for key in [k for k in _docs if k[1] == path]:
        try:
            _docs.pop(key).close()
        except Exception:
            pass
    return True


def ping() -> int:
    return os.getpid()
