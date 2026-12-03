"""Uniform read access to PDF (PyMuPDF) and DjVu (DjVuLibre) documents.

Used both inside the render worker processes and in the GUI process, so this
module must not import Qt.
"""
from __future__ import annotations

import os
from collections import OrderedDict

PDF_EXT = {".pdf", ".xps", ".oxps", ".epub", ".cbz", ".fb2", ".mobi", ".svg"}
DJVU_EXT = {".djvu", ".djv"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp", ".jxr", ".pnm", ".pbm", ".pgm", ".ppm"}


def kind_for_path(path: str) -> str | None:
    ext = os.path.splitext(path)[1].lower()
    if ext in DJVU_EXT:
        return "djvu"
    if ext in PDF_EXT or ext in IMAGE_EXT:
        return "pdf"
    return None


def _pymupdf():
    import pymupdf  # imported lazily: it is the slowest import in the app
    pymupdf.TOOLS.mupdf_display_errors(False)
    return pymupdf


class PdfBackend:
    kind = "pdf"

    def __init__(self, path: str | None = None, data: bytes | None = None, password: str | None = None,
                 doc=None):
        fitz = _pymupdf()
        self.fitz = fitz
        if doc is not None:
            self.doc = doc
        elif data is not None:
            self.doc = fitz.open("pdf", data)
        else:
            self.doc = fitz.open(path)
        if self.doc.needs_pass and password:
            self.doc.authenticate(password)
        self._dl: OrderedDict[int, object] = OrderedDict()

    @property
    def page_count(self) -> int:
        return self.doc.page_count

    def page_size(self, i: int) -> tuple[float, float]:
        r = self.doc[i].rect
        return r.width, r.height

    def page_sizes(self) -> list[tuple[float, float]]:
        out = []
        for i in range(self.doc.page_count):
            r = self.doc[i].rect
            out.append((r.width, r.height))
        return out

    def _display_list(self, i: int):
        dl = self._dl.get(i)
        if dl is not None:
            self._dl.move_to_end(i)
            return dl
        dl = self.doc[i].get_displaylist()
        self._dl[i] = dl
        while len(self._dl) > 12:
            self._dl.popitem(last=False)
        return dl

    def drop_cache(self, i: int | None = None) -> None:
        if i is None:
            self._dl.clear()
        else:
            self._dl.pop(i, None)

    def render(self, i: int, zoom: float, rotation: int = 0, clip=None, use_display_list=True):
        """clip = (x0, y0, x1, y1) in output pixels of the full page at this zoom."""
        fitz = self.fitz
        mat = fitz.Matrix(zoom, zoom).prerotate(rotation)
        clip_rect = None
        if clip is not None:
            clip_rect = fitz.Rect(*clip) * ~mat
        if use_display_list:
            pix = self._display_list(i).get_pixmap(matrix=mat, alpha=False, clip=clip_rect)
        else:
            pix = self.doc[i].get_pixmap(matrix=mat, alpha=False, clip=clip_rect)
        return pix.width, pix.height, pix.stride, bytes(pix.samples)

    def words(self, i: int):
        return self.doc[i].get_text("words", sort=False)

    def text(self, i: int) -> str:
        return self.doc[i].get_text("text", sort=True)

    def toc(self) -> list[tuple[int, str, int]]:
        try:
            return [(lvl, title, page) for lvl, title, page, *_ in self.doc.get_toc(simple=True)]
        except Exception:
            return []

    def search(self, i: int, needle: str) -> list[tuple[float, float, float, float]]:
        return [tuple(r) for r in self.doc[i].search_for(needle)]

    def close(self) -> None:
        self._dl.clear()
        try:
            self.doc.close()
        except Exception:
            pass


class DjvuBackend:
    kind = "djvu"

    def __init__(self, path: str, **_):
        from .djvu import DjvuDocument
        self.d = DjvuDocument(path)
        self._words: OrderedDict[int, list] = OrderedDict()

    @property
    def page_count(self) -> int:
        return self.d.page_count

    def page_size(self, i: int):
        return self.d.page_size(i)

    def page_sizes(self):
        return [self.d.page_size(i) for i in range(self.d.page_count)]

    def render(self, i: int, zoom: float, rotation: int = 0, clip=None, **_):
        return self.d.render(i, zoom, rotation, clip)

    def words(self, i: int):
        w = self._words.get(i)
        if w is None:
            w = self.d.words(i)
            self._words[i] = w
            while len(self._words) > 64:
                self._words.popitem(last=False)
        return w

    def text(self, i: int) -> str:
        return self.d.text(i)

    def toc(self):
        return self.d.outline()

    def search(self, i: int, needle: str):
        return search_words(self.words(i), needle)

    def drop_cache(self, i=None):
        pass

    def close(self) -> None:
        self.d.close()


def search_words(words, needle: str):
    """Case-insensitive phrase search over a word list; returns one rect per word hit."""
    needle = " ".join(needle.lower().split())
    if not needle or not words:
        return []
    # Join words into one string, remembering which character belongs to which word.
    parts, owners = [], []
    for idx, w in enumerate(words):
        t = w[4].lower()
        if parts:
            parts.append(" ")
            owners.append(-1)
        parts.append(t)
        owners.extend([idx] * len(t))
    hay = "".join(parts)
    rects = []
    start = 0
    while True:
        pos = hay.find(needle, start)
        if pos < 0:
            break
        hit = sorted({owners[k] for k in range(pos, pos + len(needle)) if owners[k] >= 0})
        for idx in hit:
            w = words[idx]
            rects.append((w[0], w[1], w[2], w[3]))
        start = pos + max(1, len(needle))
    return rects


def open_backend(kind: str, path: str | None = None, data: bytes | None = None, password: str | None = None):
    if kind == "djvu":
        return DjvuBackend(path)
    return PdfBackend(path=path, data=data, password=password)
