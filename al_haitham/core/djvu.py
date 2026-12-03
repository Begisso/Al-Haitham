"""Minimal ctypes binding to DjVuLibre (libdjvulibre-21.dll).

Only what the viewer needs: page count and sizes, rendering to RGB, the
hidden text layer (with word boxes) and the outline. ctypes releases the
GIL during foreign calls, so decoding does not block other Python threads.
One ``DjvuDocument`` must only be used from one thread at a time.
"""
from __future__ import annotations

import ctypes
import os
import threading
from ctypes import POINTER, Structure, c_char_p, c_int, c_uint, c_ulong, c_void_p

from ..paths import djvulibre_dir

_lock = threading.Lock()
_lib = None

DDJVU_JOB_OK = 2
DDJVU_JOB_FAILED = 3
DDJVU_ERROR = 0
DDJVU_FORMAT_RGB24 = 1
DDJVU_RENDER_COLOR = 0
MINIEXP_DUMMY = 2


class _Rect(Structure):
    _fields_ = [("x", c_int), ("y", c_int), ("w", c_uint), ("h", c_uint)]


class _PageInfo(Structure):
    _fields_ = [("width", c_int), ("height", c_int), ("dpi", c_int),
                ("rotation", c_int), ("version", c_int)]


class _MsgAny(Structure):
    _fields_ = [("tag", c_int), ("context", c_void_p), ("document", c_void_p),
                ("page", c_void_p), ("job", c_void_p)]


class _MsgError(Structure):
    _fields_ = [("any", _MsgAny), ("message", c_char_p), ("function", c_char_p),
                ("filename", c_char_p), ("lineno", c_int)]


class DjvuError(RuntimeError):
    pass


def _bind(lib, name, restype, *argtypes):
    fn = getattr(lib, name)
    fn.restype = restype
    fn.argtypes = list(argtypes)
    return fn


def load_library():
    """Load the DLL once per process; raises DjvuError if unavailable."""
    global _lib
    with _lock:
        if _lib is not None:
            return _lib
        folder = djvulibre_dir()
        if hasattr(os, "add_dll_directory") and os.path.isdir(folder):
            os.add_dll_directory(folder)
        path = os.path.join(folder, "libdjvulibre-21.dll")
        try:
            lib = ctypes.CDLL(path)
        except OSError as exc:  # pragma: no cover - depends on bundle
            raise DjvuError(f"DjVuLibre could not be loaded: {exc}") from exc
        B = _bind
        B(lib, "ddjvu_context_create", c_void_p, c_char_p)
        B(lib, "ddjvu_context_release", None, c_void_p)
        B(lib, "ddjvu_cache_set_size", None, c_void_p, c_ulong)
        B(lib, "ddjvu_message_wait", c_void_p, c_void_p)
        B(lib, "ddjvu_message_peek", c_void_p, c_void_p)
        B(lib, "ddjvu_message_pop", None, c_void_p)
        B(lib, "ddjvu_document_create_by_filename_utf8", c_void_p, c_void_p, c_char_p, c_int)
        B(lib, "ddjvu_document_job", c_void_p, c_void_p)
        B(lib, "ddjvu_job_status", c_int, c_void_p)
        B(lib, "ddjvu_job_release", None, c_void_p)
        B(lib, "ddjvu_document_get_pagenum", c_int, c_void_p)
        B(lib, "ddjvu_document_get_pageinfo_imp", c_int, c_void_p, c_int, POINTER(_PageInfo), c_uint)
        B(lib, "ddjvu_page_create_by_pageno", c_void_p, c_void_p, c_int)
        B(lib, "ddjvu_page_job", c_void_p, c_void_p)
        B(lib, "ddjvu_page_get_width", c_int, c_void_p)
        B(lib, "ddjvu_page_get_height", c_int, c_void_p)
        B(lib, "ddjvu_page_set_rotation", None, c_void_p, c_int)
        B(lib, "ddjvu_page_render", c_int, c_void_p, c_int, POINTER(_Rect), POINTER(_Rect),
          c_void_p, c_ulong, c_void_p)
        B(lib, "ddjvu_format_create", c_void_p, c_int, c_int, POINTER(c_uint))
        B(lib, "ddjvu_format_set_row_order", None, c_void_p, c_int)
        B(lib, "ddjvu_format_set_y_direction", None, c_void_p, c_int)
        B(lib, "ddjvu_format_release", None, c_void_p)
        B(lib, "ddjvu_document_get_pagetext", c_void_p, c_void_p, c_int, c_char_p)
        B(lib, "ddjvu_document_get_outline", c_void_p, c_void_p)
        B(lib, "ddjvu_miniexp_release", None, c_void_p, c_void_p)
        B(lib, "miniexp_pname", c_void_p, c_void_p, c_int)
        B(lib, "miniexp_to_str", c_char_p, c_void_p)
        B(lib, "minilisp_acquire_gc_lock", c_void_p, c_void_p)
        B(lib, "minilisp_release_gc_lock", c_void_p, c_void_p)
        _lib = lib
        return lib


def available() -> bool:
    try:
        load_library()
        return True
    except DjvuError:
        return False


# --------------------------------------------------------------------------
# S-expression parsing (DjVu text layer and outline are Lisp-like lists)
# --------------------------------------------------------------------------

def parse_sexpr(src: str):
    """Parse a miniexp printout into nested Python lists / str / int."""
    pos = 0
    n = len(src)

    def skip():
        nonlocal pos
        while pos < n and src[pos].isspace():
            pos += 1

    def parse():
        nonlocal pos
        skip()
        if pos >= n:
            return None
        ch = src[pos]
        if ch == "(":
            pos += 1
            items = []
            while True:
                skip()
                if pos >= n:
                    return items
                if src[pos] == ")":
                    pos += 1
                    return items
                items.append(parse())
        if ch == '"':
            pos += 1
            buf = bytearray()
            while pos < n:
                c = src[pos]
                if c == '"':
                    pos += 1
                    break
                if c == "\\" and pos + 1 < n:
                    nxt = src[pos + 1]
                    if nxt in "01234567":
                        j = pos + 1
                        while j < n and j < pos + 4 and src[j] in "01234567":
                            j += 1
                        buf.append(int(src[pos + 1:j], 8) & 0xFF)
                        pos = j
                        continue
                    if nxt == "x":
                        j = pos + 2
                        while j < n and j < pos + 4 and src[j] in "0123456789abcdefABCDEF":
                            j += 1
                        buf.append(int(src[pos + 2:j] or "0", 16) & 0xFF)
                        pos = j
                        continue
                    mapping = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f",
                               "a": "\a", "v": "\v"}
                    buf.extend(mapping.get(nxt, nxt).encode("utf-8"))
                    pos += 2
                    continue
                buf.extend(c.encode("utf-8"))
                pos += 1
            return buf.decode("utf-8", errors="replace")
        start = pos
        while pos < n and not src[pos].isspace() and src[pos] not in "()":
            pos += 1
        tok = src[start:pos]
        try:
            return int(tok)
        except ValueError:
            return tok

    return parse()


class DjvuDocument:
    """A DjVu document opened through DjVuLibre's ddjvuapi."""

    def __init__(self, path: str):
        self.lib = load_library()
        self.path = path
        self.ctx = self.lib.ddjvu_context_create(b"al-haitham")
        if not self.ctx:
            raise DjvuError("could not create DjVu context")
        self.lib.ddjvu_cache_set_size(self.ctx, 64 * 1024 * 1024)
        self.doc = self.lib.ddjvu_document_create_by_filename_utf8(
            self.ctx, path.encode("utf-8"), 1)
        if not self.doc:
            self._release_ctx()
            raise DjvuError(f"cannot open {path}")
        self._errors: list[str] = []
        job = self.lib.ddjvu_document_job(self.doc)
        while self.lib.ddjvu_job_status(job) < DDJVU_JOB_OK:
            self._pump(True)
        if self.lib.ddjvu_job_status(job) >= DDJVU_JOB_FAILED:
            msg = "; ".join(self._errors) or "decoding failed"
            self.close()
            raise DjvuError(f"cannot open {os.path.basename(path)}: {msg}")
        self.page_count = max(0, self.lib.ddjvu_document_get_pagenum(self.doc))
        self._info: dict[int, tuple[int, int, int, int]] = {}
        self._fmt = self.lib.ddjvu_format_create(DDJVU_FORMAT_RGB24, 0, None)
        self.lib.ddjvu_format_set_row_order(self._fmt, 1)
        self.lib.ddjvu_format_set_y_direction(self._fmt, 1)

    # -- message pump ------------------------------------------------------
    def _pump(self, wait: bool) -> None:
        lib = self.lib
        if wait:
            lib.ddjvu_message_wait(self.ctx)
        while True:
            msg = lib.ddjvu_message_peek(self.ctx)
            if not msg:
                break
            tag = ctypes.cast(msg, POINTER(_MsgAny)).contents.tag
            if tag == DDJVU_ERROR:
                err = ctypes.cast(msg, POINTER(_MsgError)).contents
                if err.message:
                    self._errors.append(err.message.decode("utf-8", "replace"))
            lib.ddjvu_message_pop(self.ctx)

    # -- page geometry -----------------------------------------------------
    def page_info(self, index: int) -> tuple[int, int, int, int]:
        """(width_px, height_px, dpi, rotation_quarters) as stored in the file."""
        info = self._info.get(index)
        if info is not None:
            return info
        pi = _PageInfo()
        while True:
            r = self.lib.ddjvu_document_get_pageinfo_imp(self.doc, index, ctypes.byref(pi),
                                                         ctypes.sizeof(_PageInfo))
            if r >= DDJVU_JOB_OK:
                break
            self._pump(True)
        if r >= DDJVU_JOB_FAILED or pi.width <= 0:
            info = (2550, 3300, 300, 0)
        else:
            info = (pi.width, pi.height, pi.dpi or 300, pi.rotation & 3)
        self._info[index] = info
        return info

    def page_size(self, index: int) -> tuple[float, float]:
        """Page size in PDF points (1/72 inch), honouring the stored rotation."""
        w, h, dpi, rot = self.page_info(index)
        if rot in (1, 3):
            w, h = h, w
        return w * 72.0 / dpi, h * 72.0 / dpi

    # -- rendering ---------------------------------------------------------
    def render(self, index: int, zoom: float, rotation: int = 0,
               clip: tuple[float, float, float, float] | None = None):
        """Render to RGB24. zoom is relative to 72 dpi; rotation is clockwise degrees.

        clip, if given, is (x0, y0, x1, y1) in *output pixel* coordinates of the
        full rendered page. Returns (width, height, stride, bytes).
        """
        lib = self.lib
        w_px, h_px, dpi, stored = self.page_info(index)
        page = lib.ddjvu_page_create_by_pageno(self.doc, index)
        if not page:
            raise DjvuError(f"page {index + 1} not available")
        try:
            job = lib.ddjvu_page_job(page)
            while lib.ddjvu_job_status(job) < DDJVU_JOB_OK:
                self._pump(True)
            ccw_user = (4 - (rotation // 90) % 4) % 4
            total = (stored + ccw_user) % 4
            lib.ddjvu_page_set_rotation(page, total)
            scale = zoom * dpi / 72.0
            full_w = max(1, round(w_px * scale))
            full_h = max(1, round(h_px * scale))
            if total in (1, 3):
                full_w, full_h = full_h, full_w
            pagerect = _Rect(0, 0, full_w, full_h)
            if clip:
                x0 = max(0, int(clip[0])); y0 = max(0, int(clip[1]))
                x1 = min(full_w, int(round(clip[2]))); y1 = min(full_h, int(round(clip[3])))
            else:
                x0, y0, x1, y1 = 0, 0, full_w, full_h
            rw, rh = max(1, x1 - x0), max(1, y1 - y0)
            renderrect = _Rect(x0, y0, rw, rh)
            stride = rw * 3
            buf = ctypes.create_string_buffer(stride * rh)
            ok = lib.ddjvu_page_render(page, DDJVU_RENDER_COLOR, ctypes.byref(pagerect),
                                       ctypes.byref(renderrect), self._fmt, stride, buf)
            if not ok:
                ctypes.memset(buf, 0xFF, stride * rh)
            return rw, rh, stride, buf.raw
        finally:
            lib.ddjvu_job_release(lib.ddjvu_page_job(page))

    # -- text layer --------------------------------------------------------
    def _sexpr(self, getter) -> object:
        lib = self.lib
        while True:
            expr = getter()
            if expr != MINIEXP_DUMMY:
                break
            self._pump(True)
        if not expr:
            return None
        try:
            lib.minilisp_acquire_gc_lock(None)
            try:
                text = lib.miniexp_to_str(lib.miniexp_pname(expr, 0))
            finally:
                lib.minilisp_release_gc_lock(None)
            return parse_sexpr(text.decode("utf-8", "replace")) if text else None
        finally:
            lib.ddjvu_miniexp_release(self.doc, expr)

    def words(self, index: int) -> list[tuple[float, float, float, float, str, int, int, int]]:
        """Words like PyMuPDF's get_text('words'): (x0, y0, x1, y1, text, block, line, n)
        in points with a top-left origin."""
        tree = self._sexpr(lambda: self.lib.ddjvu_document_get_pagetext(self.doc, index, b"word"))
        if not tree:
            return []
        w_px, h_px, dpi, _ = self.page_info(index)
        k = 72.0 / dpi
        out: list = []
        counters = {"block": 0, "line": 0}

        def walk(node, block, line):
            if not isinstance(node, list) or len(node) < 5:
                return
            kind = node[0]
            if kind == "word":
                x0, y0, x1, y1 = node[1:5]
                text = node[5] if len(node) > 5 and isinstance(node[5], str) else ""
                if text.strip():
                    out.append((x0 * k, (h_px - y1) * k, x1 * k, (h_px - y0) * k, text,
                                block, line, len(out)))
                return
            if kind in ("para", "region", "column"):
                counters["block"] += 1
                block = counters["block"]
            if kind == "line":
                counters["line"] += 1
                line = counters["line"]
            for child in node[5:]:
                if isinstance(child, list):
                    walk(child, block, line)
                elif isinstance(child, str) and kind in ("line", "para", "region", "column", "page"):
                    # coarse text without word boxes: treat the whole zone as one word
                    x0, y0, x1, y1 = node[1:5]
                    if child.strip():
                        out.append((x0 * k, (h_px - y1) * k, x1 * k, (h_px - y0) * k, child,
                                    block, line, len(out)))

        walk(tree, 0, 0)
        return out

    def text(self, index: int) -> str:
        lines: dict[tuple[int, int], list[str]] = {}
        order: list[tuple[int, int]] = []
        for w in self.words(index):
            key = (w[5], w[6])
            if key not in lines:
                lines[key] = []
                order.append(key)
            lines[key].append(w[4])
        out, last_block = [], None
        for key in order:
            if last_block is not None and key[0] != last_block:
                out.append("")
            out.append(" ".join(lines[key]))
            last_block = key[0]
        return "\n".join(out)

    def outline(self) -> list[tuple[int, str, int]]:
        tree = self._sexpr(lambda: self.lib.ddjvu_document_get_outline(self.doc))
        result: list[tuple[int, str, int]] = []
        if not isinstance(tree, list) or not tree or tree[0] != "bookmarks":
            return result

        def walk(items, level):
            for it in items:
                if not isinstance(it, list) or len(it) < 2:
                    continue
                title, target = it[0], it[1]
                page = 1
                if isinstance(target, str) and target.startswith("#"):
                    try:
                        page = int(target[1:])
                    except ValueError:
                        page = 1
                result.append((level, str(title), page))
                walk(it[2:], level + 1)

        walk(tree[1:], 1)
        return result

    # -- cleanup -----------------------------------------------------------
    def _release_ctx(self):
        if getattr(self, "ctx", None):
            self.lib.ddjvu_context_release(self.ctx)
            self.ctx = None

    def close(self) -> None:
        if getattr(self, "_fmt", None):
            self.lib.ddjvu_format_release(self._fmt)
            self._fmt = None
        if getattr(self, "doc", None):
            self.lib.ddjvu_job_release(self.lib.ddjvu_document_job(self.doc))
            self.doc = None
        self._release_ctx()

    def __del__(self):  # pragma: no cover
        try:
            self.close()
        except Exception:
            pass
