"""PDF tools for the document tab, in the spirit of PDF-XChange Viewer: OCR and
editing text in scans, callouts, clouds, polygons, stamps, file attachments,
measuring, header & footer with Bates numbers, watermarks, cropping, password
security, attachments, flattening, document properties, links and the magnifier.

PdfToolsMixin is mixed into DocTab and uses its editing core (_edit, _snapshot,
providers, settings). Coordinates arriving from the canvas are in *display*
space (the page as shown, after its /Rotate); PyMuPDF works in unrotated page
space, so every edit converts with _unrot_* and every provider with _disp_rect.
"""
from __future__ import annotations

import datetime
import html
import math
import os
import re
import statistics

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QFileDialog, QMenu, QMessageBox

from .. import settings
from ..core.jobs import run_with_progress
from ..core.ocr import font_size_for
from ..core.render_service import to_qimage
from ..paths import temp_dir
from . import icons
from .dialogs import TextInputDialog, save_file_dialog
from .pdf_dialogs import (CropDialog, HeaderFooterDialog, LinkDialog, MeasureDialog, MetadataDialog, OcrDialog,
                          SecurityDialog, TextStampDialog, UNIT_FACTOR, WatermarkDialog)

STAMPS = [(0, "Approved"), (9, "Not approved"), (13, "Draft"), (6, "Final"), (2, "Confidential"),
          (7, "For comment"), (8, "For public release"), (10, "Not for public release"), (5, "Expired"),
          (1, "As is"), (3, "Departmental"), (4, "Experimental"), (11, "Sold"), (12, "Top secret")]

NO_OCR = ("Text recognition uses the OCR engine built into Windows 10 and 11, and no OCR language is "
          "installed.\n\nAdd one in Windows Settings → Time & language → Language & region: pick a language, "
          "open its options and install “Optical character recognition”.")

OPENABLE_EXT = {".pdf", ".djvu", ".djv", ".xps", ".oxps", ".epub", ".cbz", ".fb2", ".mobi", ".png", ".jpg",
                ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp", ".docx", ".md", ".html", ".htm", ".txt",
                ".xlsx", ".xlsm", ".csv", ".tsv", ".vsdx"}
RISKY_EXT = {".exe", ".com", ".bat", ".cmd", ".scr", ".pif", ".msi", ".msp", ".js", ".jse", ".vbs", ".vbe",
             ".wsf", ".wsh", ".ps1", ".psm1", ".hta", ".jar", ".lnk", ".reg", ".cpl", ".dll", ".sys", ".inf",
             ".application", ".appref-ms", ".gadget", ".msc", ".url", ".chm", ".docm", ".xlsm", ".pptm",
             ".iso", ".img", ".vhd", ".vhdx"}

_UNSAFE_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_file_name(name: str) -> str:
    """A name from inside a PDF, made safe to use as a Windows file name."""
    base = _UNSAFE_NAME.sub("_", os.path.basename((name or "").replace("\\", "/"))).strip(" .")
    return base[:150] or "attachment"


def fz():
    import pymupdf
    return pymupdf


def rgb(hexcolor: str | None):
    if not hexcolor:
        return None
    h = hexcolor.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


def lighter(hexcolor: str, amount: float = 0.82):
    r, g, b = rgb(hexcolor)
    return (r + (1 - r) * amount, g + (1 - g) * amount, b + (1 - b) * amount)


def fmt_size(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024.0
    return str(n)


def windows_font(*names: str) -> str | None:
    folder = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    for n in names:
        p = os.path.join(folder, n)
        if os.path.exists(p):
            return p
    return None


def write_display_text(page, items, color=(0, 0, 0), opacity=1.0, overlay=True, angle=0.0, center=None):
    """Write text laid out in display coordinates (the page as shown, after /Rotate).
    items: [(font, (x, y) baseline start, text, size)]. angle rotates everything counter-clockwise
    about center (display coordinates)."""
    fitz = fz()
    rot = page.rotation
    derot = page.derotation_matrix
    if rot:
        page.set_rotation(0)
    try:
        H = page.rect.height
        tw = fitz.TextWriter(page.rect)
        for font, pos, text, size in items:
            tw.append(pos, text, font=font, fontsize=size)
        m = fitz.Matrix(1, 0, 0, 1, 0, 0)
        if angle and center is not None:
            cx, cy = center[0], H - center[1]          # TextWriter's matrix acts in PDF (y-up) space
            m = fitz.Matrix(1, 0, 0, 1, -cx, -cy) * fitz.Matrix(angle) * fitz.Matrix(1, 0, 0, 1, cx, cy)
        if rot:
            flip = fitz.Matrix(1, 0, 0, -1, 0, H)
            m = m * (flip * derot * flip)
        tw.write_text(page, color=color, opacity=opacity, overlay=overlay,
                      matrix=m if (rot or angle) else None)
    finally:
        if rot:
            page.set_rotation(rot)


class PdfToolsMixin:
    # ------------------------------------------------------- coordinate bridge
    def _rot(self, page: int):
        """(rotation_matrix, derotation_matrix) of a page with /Rotate, else None."""
        if self.kind != "pdf":
            return None
        pid = self.src.page_id(page)
        hit = self._rcache.get(page)
        if hit and hit[0] == pid:
            return hit[1]
        val = None
        try:
            pg = self.doc[page]
            if pg.rotation % 360:
                val = (pg.rotation_matrix, pg.derotation_matrix)
        except Exception:
            pass
        self._rcache[page] = (pid, val)
        return val

    def _disp_rect(self, page: int, r) -> tuple:
        m = self._rot(page)
        if not m:
            return tuple(r[:4])
        q = fz().Rect(r[:4]) * m[0]
        q.normalize()
        return (q.x0, q.y0, q.x1, q.y1)

    def _unrot_rect(self, page: int, r):
        q = fz().Rect(r[:4])
        m = self._rot(page)
        if m:
            q = q * m[1]
            q.normalize()
        return q

    def _unrot_pt(self, page: int, x: float, y: float) -> tuple[float, float]:
        m = self._rot(page)
        if not m:
            return (x, y)
        p = fz().Point(x, y) * m[1]
        return (p.x, p.y)

    def _unrot_vec(self, page: int, dx: float, dy: float) -> tuple[float, float]:
        m = self._rot(page)
        if not m:
            return (dx, dy)
        d = m[1]
        return (dx * d.a + dy * d.c, dx * d.b + dy * d.d)

    def _page_rot(self, page: int) -> int:
        return self.doc[page].rotation if self._rot(page) else 0

    # ------------------------------------------------------------- magnifier
    def _loupe_image(self, page, scale, rotation, clip):
        w, h, stride, data = self.backend.render(page, scale, rotation, clip)
        return to_qimage(w, h, stride, data)

    def _history_changed(self, back: bool, fwd: bool) -> None:
        for name, on in (("a_back", back), ("a_fwd", fwd), ("b_back", back), ("b_fwd", fwd)):
            w = getattr(self, name, None)
            if w is not None:
                w.setEnabled(on)

    # ------------------------------------------------------------------- OCR
    def _ocr_langs(self) -> list[str]:
        from ..core import ocr
        have = [t for t, _n in ocr.languages()]
        chosen = [t for t in (settings.get("ocr/languages", "") or "").split(",") if t in have]
        return chosen or have

    def ocr_document(self) -> None:
        from ..core import ocr
        if not self._ensure_editable():
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            langs = ocr.languages()
        finally:
            QApplication.restoreOverrideCursor()
        if not langs:
            QMessageBox.information(self, "Recognize text", NO_OCR)
            return
        dlg = OcrDialog(self.page_count, self.canvas.current_page, langs, self)
        if not dlg.exec():
            return
        pages = dlg.pages_box.pages()
        if not pages:
            return
        try:
            src, pw = self._export_source()
        except Exception as e:
            QMessageBox.warning(self, "Recognize text", str(e))
            return
        kw = {"src": src, "pages": pages, "langs": dlg.languages(), "dpi": dlg.dpi.value(),
              "skip_text": dlg.skip.isChecked(), "password": pw}

        def done(res):
            got = {int(p): w for p, w in (res.get("pages") or {}).items()}
            skipped = res.get("skipped", 0)
            note = f"\n\n{skipped} page(s) already had text and were skipped." if skipped else ""
            if not got:
                QMessageBox.information(self, "Recognize text", "No text was found." + note)
                return

            def fn(d):
                from ..core.ocr import write_text_layer
                return sum(write_text_layer(d[p], words) for p, words in got.items())
            n = self._edit(fn, list(got))
            if n is not None:
                self._ocr_cache.clear()
                self.statusMessage.emit(f"Recognized {n} words on {len(got)} page(s)")
                QMessageBox.information(self, "Recognize text",
                                        f"Recognized {n} words on {len(got)} page(s). The pages can now be "
                                        f"searched, selected and copied." + note)
        run_with_progress(self, "Recognizing text", "ocr_pdf", kw, done)

    def _ocr_lines(self, page: int):
        """OCR lines of a page (cached), or None when OCR is not available."""
        from ..core import ocr
        pid = self.src.page_id(page)
        hit = self._ocr_cache.get(page)
        if hit and hit[0] == pid:
            return hit[1]
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            if not ocr.available():
                QApplication.restoreOverrideCursor()
                QMessageBox.information(self, "Edit text", NO_OCR)
                return None
            self.statusMessage.emit("Recognizing the text on this page…")
            QApplication.processEvents()
            lines = ocr.recognize_page(self.doc[page], self._ocr_langs(), int(settings.get("ocr/dpi", 300) or 300))
            self.statusMessage.emit(f"Recognized {len(lines)} lines of text on page {page + 1}")
        except Exception as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Edit text", f"Text recognition failed:\n{e}")
            return None
        QApplication.restoreOverrideCursor()
        self._ocr_cache[page] = (pid, lines)
        return lines

    def _hidden_lines(self, page: int) -> list:
        """Lines of invisible text on a page (an OCR layer): [(display rect, text)]."""
        out = []
        try:
            d = self.doc[page].get_text("dict")
        except Exception:
            return out
        for b in d.get("blocks", []):
            for ln in b.get("lines", []):
                spans = [s for s in ln.get("spans", []) if s.get("text", "").strip()]
                if spans and all(s.get("alpha", 255) == 0 for s in spans):
                    text = " ".join(" ".join(s["text"] for s in ln["spans"]).split())
                    size = statistics.median(s["size"] for s in spans)
                    r = self._disp_rect(page, ln["bbox"])
                    ox, oy = self._disp_rect(page, (*spans[0]["origin"], *spans[0]["origin"]))[:2]
                    # font boxes are taller than the printed letters: use the glyph extent around the baseline
                    _s, depth = font_size_for(1.0, text)
                    below = size * (0.21 if depth > 0.1 else 0.015)
                    out.append(((r[0], oy - size * 0.74, r[2], oy + below), text, size))
        out.sort(key=lambda t: (round(t[0][1] / 3), t[0][0]))
        return out

    @staticmethod
    def _block_hidden(block) -> bool:
        spans = [s for ln in block.get("lines", []) for s in ln.get("spans", []) if s.get("text", "").strip()]
        return bool(spans) and all(s.get("alpha", 255) == 0 for s in spans)

    def _paragraph(self, lines: list, idx: int) -> list:
        """Neighbouring lines that read as one paragraph with lines[idx] (display rects)."""
        def similar(a, b):
            ha, hb = a[0][3] - a[0][1], b[0][3] - b[0][1]
            if hb <= 0 or not (0.7 < ha / hb < 1.45):
                return False
            gap = b[0][1] - a[0][3]
            if gap < -0.3 * ha or gap > 0.95 * max(ha, hb):
                return False
            ov = min(a[0][2], b[0][2]) - max(a[0][0], b[0][0])
            return ov > 0.25 * min(a[0][2] - a[0][0], b[0][2] - b[0][0]) or abs(a[0][0] - b[0][0]) < ha

        def below(cur, up=False):
            best = None
            for j, ln in enumerate(lines):
                if j in taken:
                    continue
                dy = (cur[0][1] - ln[0][1]) if up else (ln[0][1] - cur[0][1])
                if dy <= 0.5 * (cur[0][3] - cur[0][1]):
                    continue
                if min(cur[0][2], ln[0][2]) - max(cur[0][0], ln[0][0]) <= 0:
                    continue
                if best is None or dy < best[0]:
                    best = (dy, j)
            return best[1] if best else None
        taken = {idx}
        group = [lines[idx]]
        cur = lines[idx]
        while True:
            j = below(cur)
            if j is None or not similar(cur, lines[j]):
                break
            taken.add(j)
            group.append(lines[j])
            cur = lines[j]
        cur = lines[idx]
        while True:
            j = below(cur, up=True)
            if j is None or not similar(lines[j], cur):
                break
            taken.add(j)
            group.insert(0, lines[j])
            cur = lines[j]
        return group

    def _sample_colors(self, page: int, rect) -> tuple[str, str]:
        """(background, text) colours inside a display rect, read from the rendered page."""
        zoom = 3.0
        x0, y0, x1, y1 = rect
        pad = 2.0
        clip = ((x0 - pad) * zoom, (y0 - pad) * zoom, (x1 + pad) * zoom, (y1 + pad) * zoom)
        try:
            w, h, stride, data = self.backend.render(page, zoom, 0, clip)
        except Exception:
            return "#ffffff", "#000000"
        if w < 4 or h < 4:
            return "#ffffff", "#000000"
        n = 3

        def px(x, y):
            o = y * stride + x * n
            return data[o], data[o + 1], data[o + 2]
        border = []
        step = max(1, (w + h) // 400)
        for x in range(0, w, step):
            border.append(px(x, 0))
            border.append(px(x, h - 1))
        for y in range(0, h, step):
            border.append(px(0, y))
            border.append(px(w - 1, y))
        buckets: dict = {}
        for c in border:
            k = (c[0] >> 4, c[1] >> 4, c[2] >> 4)
            buckets.setdefault(k, []).append(c)
        bg_list = max(buckets.values(), key=len)
        bg = tuple(int(statistics.median(c[i] for c in bg_list)) for i in range(3))
        ink = []
        step = max(1, int(math.sqrt(w * h / 40000)))
        for y in range(int(pad * zoom), h - int(pad * zoom), step):
            for x in range(int(pad * zoom), w - int(pad * zoom), step):
                c = px(x, y)
                d = abs(c[0] - bg[0]) + abs(c[1] - bg[1]) + abs(c[2] - bg[2])
                if d > 90:
                    ink.append((d, c))
        fg = (0, 0, 0)
        if ink:
            ink.sort(reverse=True)
            core = [c for _d, c in ink[:max(1, len(ink) // 3)]]
            fg = tuple(int(statistics.median(c[i] for c in core)) for i in range(3))
            if max(fg) < 70:
                fg = (0, 0, 0)
        if min(bg) > 235:
            bg = (255, 255, 255)
        return "#%02x%02x%02x" % bg, "#%02x%02x%02x" % fg

    def _edit_scanned_text(self, page: int, x: float, y: float, block=None) -> None:
        """Edit text that is part of a picture: recognise it, cover it and typeset the new text."""
        from .doc_tab import insert_text_box
        fitz = fz()
        if block is not None:
            # a hidden text layer (from OCR or a DjVu conversion) already knows the words
            lines = self._hidden_lines(page)
        else:
            found = self._ocr_lines(page)
            if found is None:
                return
            lines = [(self._disp_rect(page, ln["bbox"]), ln["text"], None) for ln in found if ln["text"].strip()]
        idx = None
        for j, (r, _t, _s) in enumerate(lines):
            if r[0] - 3 <= x <= r[2] + 3 and r[1] - 3 <= y <= r[3] + 3:
                idx = j
                break
        if idx is None:
            best = None
            for j, (r, _t, _s) in enumerate(lines):
                h = r[3] - r[1]
                dy = 0 if r[1] <= y <= r[3] else min(abs(y - r[1]), abs(y - r[3]))
                dx = 0 if r[0] <= x <= r[2] else min(abs(x - r[0]), abs(x - r[2]))
                if dy < h * 0.8 and dx < h * 2 and (best is None or dy + dx < best[0]):
                    best = (dy + dx, j)
            idx = best[1] if best else None
        if idx is None:
            r = QMessageBox.question(self, "Edit text", "No text was found here, in the page text or in the "
                                     "picture. Add new text at this position?")
            if r == QMessageBox.StandardButton.Yes:
                self._add_text_at(page, x, y)
            return
        group = self._paragraph(lines, idx)
        if not group:
            return
        D = fitz.Rect(group[0][0])
        for r, _t, _s in group[1:]:
            D |= fitz.Rect(r)
        text = "\n".join(t for _r, t, _s in group)
        sizes = [s if s else font_size_for(r[3] - r[1], t)[0] for r, t, s in group]
        size = max(4.0, round(statistics.median(sizes) * 2) / 2)
        pitch = None
        if len(group) > 1:
            pitch = statistics.median(group[i + 1][0][1] - group[i][0][1] for i in range(len(group) - 1))
        line_h = min(2.5, max(1.0, pitch / size)) if pitch else 1.15
        bg, fg = self._sample_colors(page, tuple(D))
        dlg = TextInputDialog("Edit scanned text", text, size, fg, True, self, False,
                              family=settings.get("annot/scan_family", "sans-serif") or "sans-serif")
        dlg.setToolTip("Text recognized in the picture: check it, then change it")
        if not dlg.exec():
            return
        new_text, new_size, new_color, new_bold = dlg.values()
        family = dlg.family()
        settings.set("annot/scan_family", family)
        if new_text == text and new_size == size and new_color == fg and not new_bold:
            return
        W, H = self.src.sizes[page]
        avg_h = statistics.median(r[3] - r[1] for r, _t, _s in group)
        pad = max(1.0, avg_h * 0.12)
        cover = fitz.Rect(D.x0 - pad, D.y0 - pad, D.x1 + pad, D.y1 + pad)
        top_gap = new_size * (line_h - 1.0) / 2 + new_size * 0.20
        target = fitz.Rect(D.x0, D.y0 - top_gap, min(W - 2, D.x1 + max(24.0, D.width * 0.15)),
                           min(H - 2, D.y1 + new_size * 2))
        U_cover = self._unrot_rect(page, cover)
        U_target = self._unrot_rect(page, target)

        def fn(d):
            pg = d[page]
            rot = pg.rotation
            if pg.get_text("words", clip=U_cover):
                pg.add_redact_annot(U_cover, fill=False)
                kw = {}
                if hasattr(fitz, "PDF_REDACT_IMAGE_NONE"):
                    kw["images"] = fitz.PDF_REDACT_IMAGE_NONE
                if hasattr(fitz, "PDF_REDACT_LINE_ART_NONE"):
                    kw["graphics"] = fitz.PDF_REDACT_LINE_ART_NONE
                pg.apply_redactions(**kw)
            pg.draw_rect(U_cover, color=None, fill=rgb(bg), width=0, overlay=True)
            if new_text.strip():
                spare, _s = insert_text_box(pg, U_target, new_text, new_size, new_color, new_bold, family,
                                            shrink=False, rotate=rot, line_height=line_h)
                if spare < 0:
                    more = fitz.Rect(target.x0, target.y0, target.x1, min(H - 2, target.y1 + target.height * 2))
                    insert_text_box(pg, self._unrot_rect(page, more), new_text, new_size, new_color, new_bold,
                                    family, shrink=True, rotate=rot, line_height=line_h)
        self._edit(fn, [page])

    # ---------------------------------------------------------------- measuring
    def _measure_scale(self) -> tuple[str, float]:
        unit = settings.get("measure/unit", "mm") or "mm"
        scale = float(settings.get("measure/scale", 1.0) or 1.0)
        return unit, UNIT_FACTOR.get(unit, 25.4 / 72) * scale

    @staticmethod
    def _num(v: float) -> str:
        if v >= 1000:
            return f"{v:,.1f}"
        if v >= 10:
            return f"{v:.2f}"
        return f"{v:.3f}"

    def _measure_values(self, tool: str, pts) -> str:
        unit, f = self._measure_scale()
        seg = [math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
        if tool == "distance":
            return f"{self._num(sum(seg) * f)} {unit}"
        if tool == "perimeter":
            return f"Perimeter {self._num(sum(seg) * f)} {unit}"
        if len(pts) < 3:
            return ""
        area = abs(sum(pts[i][0] * pts[i - 1][1] - pts[i - 1][0] * pts[i][1] for i in range(len(pts)))) / 2
        per = sum(seg) + math.dist(pts[-1], pts[0])
        return f"Area {self._num(area * f * f)} {unit}²   ·   perimeter {self._num(per * f)} {unit}"

    def _measure_label(self, tool: str, page: int, pts) -> str:
        return self._measure_values(tool, pts)

    def measure_settings(self) -> None:
        if MeasureDialog(self).exec():
            unit, f = self._measure_scale()
            self.statusMessage.emit(f"Measuring in {unit}; 1 pt on the page = {self._num(f)} {unit}")

    def _label_annot(self, d, pg, parent, center_disp, text: str, color: str, page: int):
        """A small text label grouped with a measurement (moves and deletes with it)."""
        fitz = fz()
        size = 9.0
        rows = text.split(chr(10))
        w = max(40.0, max(len(t) for t in rows) * size * 0.52 + 10)
        h = size * 1.3 * len(rows) + 5
        D = fitz.Rect(center_disp[0] - w / 2, center_disp[1] - h / 2, center_disp[0] + w / 2, center_disp[1] + h / 2)
        lab = pg.add_freetext_annot(self._unrot_rect(page, D), text, fontsize=size, text_color=rgb(color),
                                    fill_color=(1, 1, 1), align=1, rotate=pg.rotation, opacity=0.92)
        lab.set_info(title=self.author, subject="Measurement")
        lab.update()
        d.xref_set_key(lab.xref, "IRT", f"{parent.xref} 0 R")
        d.xref_set_key(lab.xref, "RT", "/Group")
        return lab

    def _add_distance(self, page: int, p1, p2) -> None:
        fitz = fz()
        if math.dist(p1, p2) < 1:
            return
        label = self._measure_values("distance", [p1, p2])
        color = self._tool_color("distance")
        a_, b_ = self._unrot_pt(page, *p1), self._unrot_pt(page, *p2)

        def fn(d):
            pg = d[page]
            a = pg.add_line_annot(a_, b_)
            a.set_colors(stroke=rgb(color))
            a.set_border(width=max(0.5, min(self._width, 2.0)))
            a.set_line_ends(fitz.PDF_ANNOT_LE_BUTT, fitz.PDF_ANNOT_LE_BUTT)
            a.set_info(content=label, title=self.author, subject="Distance")
            a.update()
            d.xref_set_key(a.xref, "Cap", "true")
            d.xref_set_key(a.xref, "IT", "/LineDimension")
            pg.load_annot(a.xref).update()
        self._edit(fn, [page])
        self.statusMessage.emit(f"Distance: {label}")

    def _on_poly(self, tool: str, page: int, pts) -> None:
        upts = [self._unrot_pt(page, *p) for p in pts]
        color = self._tool_color(tool)
        if tool in ("perimeter", "areameasure"):
            label = self._measure_values("perimeter" if tool == "perimeter" else "area", pts)
            label = label.replace("   ·   p", chr(10) + "P")
            if tool == "perimeter":
                mid = len(pts) // 2
                at = ((pts[mid - 1][0] + pts[mid][0]) / 2, (pts[mid - 1][1] + pts[mid][1]) / 2 - 12)
            else:
                at = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))

            def fn(d):
                pg = d[page]
                if tool == "perimeter":
                    a = pg.add_polyline_annot(upts)
                    a.set_colors(stroke=rgb(color))
                else:
                    a = pg.add_polygon_annot(upts)
                    a.set_colors(stroke=rgb(color), fill=lighter(color))
                a.set_border(width=max(0.5, min(self._width, 2.0)))
                a.set_info(content=label, title=self.author,
                           subject="Perimeter" if tool == "perimeter" else "Area")
                a.update()
                d.xref_set_key(a.xref, "IT", "/PolyLineDimension" if tool == "perimeter" else "/PolygonDimension")
                self._label_annot(d, pg, a, at, label, color, page)
            self._edit(fn, [page])
            self.statusMessage.emit(label)
            return

        def fn(d):
            pg = d[page]
            a = pg.add_polyline_annot(upts) if tool == "polyline" else pg.add_polygon_annot(upts)
            self._style(a, tool, fill=tool != "polyline")
            if tool == "cloud":
                a.set_border(width=self._width, clouds=2)
                a.update()
        self._edit(fn, [page])

    # --------------------------------------------------------- callout / cloud
    def _add_callout(self, page: int, tip, knee) -> None:
        fitz = fz()
        dlg = TextInputDialog("Callout", "", float(settings.get("annot/font_size", 12) or 12),
                              self._tool_color("callout"), False, self)
        if not dlg.exec():
            return
        text, size, color, _bold = dlg.values()
        if not text.strip():
            return
        settings.set("annot/font_size", size)
        lines = text.split("\n")
        width = min(320.0, max(60.0, max(len(t) for t in lines) * size * 0.55 + 12))
        cpl = max(1, int((width - 8) / (size * 0.52)))
        n = sum(max(1, math.ceil(len(t) / cpl)) for t in lines)
        height = n * size * 1.3 + 8
        W, H = self.src.sizes[page]
        right = knee[0] >= tip[0]
        x0 = knee[0] if right else knee[0] - width
        x0 = max(2.0, min(x0, W - width - 2))
        y0 = max(2.0, min(knee[1] - height / 2, H - height - 2))
        box = fitz.Rect(x0, y0, x0 + width, y0 + height)
        edge = (box.x0 if right else box.x1, min(max(knee[1], box.y0 + 4), box.y1 - 4))
        pts = [self._unrot_pt(page, *p) for p in (tip, knee, edge)]
        U = self._unrot_rect(page, box)
        fill = rgb(self._fill) if self._fill else (1, 1, 0.88)

        def fn(d):
            pg = d[page]
            a = pg.add_freetext_annot(U, text, fontsize=size, text_color=rgb(color), fill_color=fill,
                                      callout=pts, line_end=fitz.PDF_ANNOT_LE_OPEN_ARROW, border_width=1,
                                      rotate=pg.rotation, align=0)
            a.set_info(title=self.author, subject="Callout")
            a.update()
        self._edit(fn, [page])

    # ------------------------------------------------------------------ stamps
    def _stamp_menu(self) -> QMenu:
        m = QMenu(self)
        for idx, name in STAMPS:
            m.addAction(name, lambda i=idx, n=name: self._choose_stamp(("std", i), n))
        m.addSeparator()
        m.addAction(icons.icon("text"), "Custom text stamp…", self._custom_stamp)
        m.addAction(icons.icon("image"), "Stamp from a picture…", self._image_stamp)
        return m

    def _choose_stamp(self, stamp, name: str) -> None:
        self._stamp = stamp
        self._stamp_name = name
        self.set_tool("stamp")
        self.statusMessage.emit(f"Click or drag on the page to place the “{name}” stamp.")

    def _custom_stamp(self) -> None:
        dlg = TextStampDialog(self)
        if not dlg.exec():
            return
        text = dlg.text.text().strip()
        sub = ""
        if dlg.date.isChecked():
            sub = f"{self.author}, {datetime.date.today().isoformat()}"
        png = self._text_stamp_png(text, dlg.color.color().name(), sub)
        self._choose_stamp(("image", png), text)

    def _image_stamp(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Stamp picture", "",
                                              "Images (*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff *.webp)")
        if not path:
            return
        with open(path, "rb") as f:
            self._choose_stamp(("image", f.read()), os.path.basename(path))

    @staticmethod
    def _text_stamp_png(text: str, color: str, sub: str = "") -> bytes:
        fitz = fz()
        size = 26.0
        font_path = windows_font("arialbd.ttf", "arial.ttf")
        font = fitz.Font(fontfile=font_path) if font_path else fitz.Font("hebo")
        w = font.text_length(text, fontsize=size) + 36
        if sub:
            w = max(w, fitz.Font("helv").text_length(sub, fontsize=10) * 1.05 + 36)
        h = size * 1.5 + (16 if sub else 0) + 12
        doc = fitz.open()
        pg = doc.new_page(width=w, height=h)
        c = rgb(color)
        pg.draw_rect(fitz.Rect(3, 3, w - 3, h - 3), color=c, width=3, radius=0.12)
        items = [(font, (18, 6 + size * 1.12), text, size)]
        if sub:
            small = fitz.Font(fontfile=windows_font("arial.ttf")) if windows_font("arial.ttf") else fitz.Font("helv")
            items.append((small, (18, h - 12), sub, 10))
        write_display_text(pg, items, color=c)
        pix = pg.get_pixmap(dpi=220, alpha=True)
        return pix.tobytes("png")

    def _place_stamp(self, page: int, rect) -> None:
        fitz = fz()
        stamp = getattr(self, "_stamp", ("std", 0))
        R = fitz.Rect(rect)
        if stamp[0] == "std" and R.width / max(R.height, 1) > 6:
            R.y1 = R.y0 + R.width / 4
        U = self._unrot_rect(page, R)

        def fn(d):
            pg = d[page]
            a = pg.add_stamp_annot(U, stamp=stamp[1])
            a.set_info(title=self.author)
            a.update()
        self._edit(fn, [page])

    # --------------------------------------------------------- file attachment
    def _attach_file_annot(self, page: int, x: float, y: float) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Attach a file to this spot", "", "All files (*.*)")
        if not path:
            return
        data = self._read_attachment(path)
        if data is None:
            return
        pt = self._unrot_pt(page, x, y)
        name = os.path.basename(path)

        def fn(d):
            a = d[page].add_file_annot(pt, data, name, desc=name, icon="Paperclip")
            a.set_colors(stroke=rgb(self._tool_color("attach")))
            a.set_info(title=self.author)
            a.update()
        self._edit(fn, [page])

    def _read_attachment(self, path: str) -> bytes | None:
        size = os.path.getsize(path)
        if size > 200 * 1024 * 1024:
            QMessageBox.warning(self, "Attach", "Files larger than 200 MB cannot be attached.")
            return None
        with open(path, "rb") as f:
            return f.read()

    # ---------------------------------------------------------------- links
    def _add_link(self, page: int, rect) -> None:
        fitz = fz()
        dlg = LinkDialog(self.page_count, self.canvas.current_page, self)
        if not dlg.exec():
            return
        v = dlg.values()
        U = self._unrot_rect(page, rect)
        if "uri" in v:
            link = {"kind": fitz.LINK_URI, "from": U, "uri": v["uri"]}
        else:
            link = {"kind": fitz.LINK_GOTO, "from": U, "page": v["page"], "to": fitz.Point(0, 0), "zoom": 0}
        self._edit(lambda d: d[page].insert_link(link), [page])
        self.statusMessage.emit("Link added. Use the Select tool to click it.")

    # ---------------------------------------------------------------- crop
    def _crop_from_rect(self, page: int, rect) -> None:
        W, H = self.src.sizes[page]
        x0, y0, x1, y1 = rect
        mm = 25.4 / 72
        dlg = CropDialog(self.page_count, page, (x0 * mm, y0 * mm, (W - x1) * mm, (H - y1) * mm), self)
        if not dlg.exec():
            return
        margins, pages = dlg.values()
        self._apply_crop(margins, pages)

    def crop_pages(self) -> None:
        if not self._ensure_editable():
            return
        dlg = CropDialog(self.page_count, self.canvas.current_page, (10, 10, 10, 10), self)
        if dlg.exec():
            self._apply_crop(*dlg.values())

    def _apply_crop(self, margins, pages) -> None:
        fitz = fz()
        left, top, right, bottom = margins
        if not pages:
            return

        def fn(d):
            done = 0
            for p in pages:
                pg = d[p]
                W, H = pg.rect.width, pg.rect.height
                D = fitz.Rect(left, top, W - right, H - bottom)
                if D.width < 18 or D.height < 18:
                    continue
                U = D * pg.derotation_matrix
                U.normalize()
                cb = pg.cropbox
                new = fitz.Rect(U.x0 + cb.x0, U.y0 + cb.y0, U.x1 + cb.x0, U.y1 + cb.y0) & pg.mediabox
                pg.set_cropbox(new)
                done += 1
            if not done:
                raise ValueError("The margins leave nothing of the page.")
        self._edit(fn, layout=True)

    def remove_crop(self) -> None:
        pages = self._target_pages()

        def fn(d):
            for p in pages:
                pg = d[p]
                pg.set_cropbox(pg.mediabox)
        self._edit(fn, layout=True)

    # ------------------------------------------------------- header and footer
    def header_footer(self) -> None:
        if not self._ensure_editable():
            return
        dlg = HeaderFooterDialog(self.page_count, self.canvas.current_page, self)
        if not dlg.exec():
            return
        v = dlg.values()
        pages = v["pages"]
        if not pages:
            return
        name = os.path.basename(self.path or self.suggested_name)
        today = datetime.date.today().strftime("%d.%m.%Y")
        uses_bates = any("<<bates>>" in t for t in v["fields"].values())
        size, color = v["size"], v["color"]

        def fn(d):
            total = d.page_count
            for k, p in enumerate(pages):
                pg = d[p]
                W, H = pg.rect.width, pg.rect.height
                tokens = {"<<page>>": str(v["start"] + p), "<<pages>>": str(total + v["start"] - 1),
                          "<<date>>": today, "<<file>>": name,
                          "<<bates>>": f"{v['bates_prefix']}{str(v['bates_start'] + k).zfill(v['bates_digits'])}"}
                for key, raw in v["fields"].items():
                    if not raw.strip():
                        continue
                    t = raw
                    for a, b in tokens.items():
                        t = t.replace(a, b)
                    band = size * 1.7
                    if key[0] == "h":
                        D = fz().Rect(v["mh"], v["mv"], W - v["mh"], v["mv"] + band)
                    else:
                        D = fz().Rect(v["mh"], H - v["mv"] - band, W - v["mh"], H - v["mv"])
                    align = {"l": "left", "c": "center", "r": "right"}[key[1]]
                    U = D * pg.derotation_matrix
                    U.normalize()
                    css = (f"* {{font-family: sans-serif; font-size: {size:.1f}pt; color: {color}; "
                           f"text-align: {align}; line-height: 1.1;}}")
                    pg.insert_htmlbox(U, html.escape(t), css=css, rotate=pg.rotation)
            return True
        if self._edit(fn, pages) and uses_bates:
            settings.set("headfoot/bates_next", v["bates_start"] + len(pages))

    # ------------------------------------------------------------------ watermark
    def watermark(self) -> None:
        if not self._ensure_editable():
            return
        dlg = WatermarkDialog(self.page_count, self.canvas.current_page, self)
        if not dlg.exec():
            return
        v = dlg.values()
        pages = v["pages"]
        if not pages:
            return
        fitz = fz()
        if v["kind"] == "image":
            try:
                pix = fitz.Pixmap(v["image"])
                if pix.colorspace and pix.colorspace.n not in (1, 3):
                    pix = fitz.Pixmap(fitz.csRGB, pix)
                if not pix.alpha:
                    pix = fitz.Pixmap(pix, 1)
                alpha = bytes(pix.samples[pix.n - 1::pix.n])
                table = bytes(int(i * v["opacity"]) for i in range(256))
                pix.set_alpha(alpha.translate(table))
            except Exception as e:
                QMessageBox.warning(self, "Watermark", f"The picture could not be read:\n{e}")
                return

            def fn(d):
                xref = 0
                for p in pages:
                    pg = d[p]
                    W, H = pg.rect.width, pg.rect.height
                    w = W * v["scale"]
                    h = w * pix.height / max(1, pix.width)
                    D = fitz.Rect((W - w) / 2, (H - h) / 2, (W + w) / 2, (H + h) / 2)
                    U = D * pg.derotation_matrix
                    U.normalize()
                    if xref:
                        pg.insert_image(U, xref=xref, overlay=not v["behind"], rotate=pg.rotation)
                    else:
                        xref = pg.insert_image(U, pixmap=pix, overlay=not v["behind"], rotate=pg.rotation)
            self._edit(fn, pages)
            return
        font_path = windows_font("arialbd.ttf" if v["bold"] else "arial.ttf", "arial.ttf")
        font = fitz.Font(fontfile=font_path) if font_path else fitz.Font("hebo" if v["bold"] else "helv")

        def fn(d):
            for p in pages:
                pg = d[p]
                W, H = pg.rect.width, pg.rect.height
                size = float(v["size"])
                length = font.text_length(v["text"], fontsize=size)
                # shrink to keep the turned text on the page
                c, s_ = abs(math.cos(math.radians(v["angle"]))), abs(math.sin(math.radians(v["angle"])))
                bw, bh = length * c + size * s_, length * s_ + size * c
                fit = min(1.0, 0.9 * W / max(bw, 1e-6), 0.9 * H / max(bh, 1e-6))
                if fit < 1.0:
                    size *= fit
                    length = font.text_length(v["text"], fontsize=size)
                pos = (W / 2 - length / 2, H / 2 + size * 0.35)
                write_display_text(pg, [(font, pos, v["text"], size)], color=rgb(v["color"]), opacity=v["opacity"],
                                   overlay=not v["behind"], angle=v["angle"], center=(W / 2, H / 2))
        self._edit(fn, pages)

    # ------------------------------------------------------------------ security
    def security(self) -> None:
        if not self._ensure_editable():
            return
        encrypted = bool((self.doc.metadata or {}).get("encryption")) or self.password is not None
        dlg = SecurityDialog(encrypted, self)
        if not dlg.exec():
            return
        self._security = dlg.values()
        self.set_modified(True)
        if self._security.get("remove"):
            self.statusMessage.emit("The password protection will be removed when you save.")
        else:
            self.statusMessage.emit("The password protection will be applied when you save.")

    def _encryption_kw(self) -> dict | None:
        """save() arguments for a pending security change, else None (keep the current encryption)."""
        sec = getattr(self, "_security", None)
        if not sec:
            return None
        fitz = fz()
        if sec.get("remove"):
            return {"encryption": fitz.PDF_ENCRYPT_NONE}
        all_perms = (fitz.PDF_PERM_PRINT | fitz.PDF_PERM_MODIFY | fitz.PDF_PERM_COPY | fitz.PDF_PERM_ANNOTATE |
                     fitz.PDF_PERM_FORM | fitz.PDF_PERM_ACCESSIBILITY | fitz.PDF_PERM_ASSEMBLE |
                     fitz.PDF_PERM_PRINT_HQ)
        if sec["perms"] is None:
            perms = all_perms
        else:
            flags = {"print": fitz.PDF_PERM_PRINT, "print_hq": fitz.PDF_PERM_PRINT_HQ, "copy": fitz.PDF_PERM_COPY,
                     "modify": fitz.PDF_PERM_MODIFY, "annotate": fitz.PDF_PERM_ANNOTATE, "form": fitz.PDF_PERM_FORM,
                     "assemble": fitz.PDF_PERM_ASSEMBLE}
            perms = fitz.PDF_PERM_ACCESSIBILITY
            for k in sec["perms"]:
                perms |= flags[k]
        owner = sec["owner"] or sec["user"]
        return {"encryption": fitz.PDF_ENCRYPT_AES_256, "owner_pw": owner, "user_pw": sec["user"] or None,
                "permissions": perms}

    def _security_saved(self) -> None:
        sec = getattr(self, "_security", None)
        if not sec:
            return
        if sec.get("remove"):
            self.password = None
        else:
            self.password = sec["owner"] or sec["user"] or None
        self._security = None

    # ----------------------------------------------------------- properties
    def edit_properties(self) -> None:
        if self.kind != "pdf":
            self.show_properties()
            return
        meta = dict(self.doc.metadata or {})
        facts = [("File", self.path or self.suggested_name), ("Pages", str(self.page_count))]
        if self.path and os.path.exists(self.path):
            facts.append(("Size", fmt_size(os.path.getsize(self.path))))
        if self.page_count:
            w, h = self.src.sizes[self.canvas.current_page]
            facts.append(("Page size", f"{w / 72 * 25.4:.0f} × {h / 72 * 25.4:.0f} mm  ({w:.0f} × {h:.0f} pt)"))
        for key, label in (("format", "Format"), ("encryption", "Encryption"), ("creationDate", "Created"),
                           ("modDate", "Modified")):
            if meta.get(key):
                facts.append((label, self._pdf_date(meta[key]) if key.endswith("Date") else meta[key]))
        dlg = MetadataDialog(meta, facts, self)
        if not dlg.exec() or not dlg.changed():
            return
        new = dict(meta)
        new.update(dlg.values())
        new["modDate"] = fz().get_pdf_now()
        if not self._ensure_editable():
            return
        self._edit(lambda d: d.set_metadata({k: v for k, v in new.items() if k not in ("format", "encryption")}), [])
        self.statusMessage.emit("Document properties updated")

    @staticmethod
    def _pdf_date(s: str) -> str:
        s = s[2:] if s.startswith("D:") else s
        try:
            return datetime.datetime.strptime(s[:14], "%Y%m%d%H%M%S").strftime("%d.%m.%Y %H:%M")
        except Exception:
            return s

    # ------------------------------------------------------------------ flatten
    def flatten(self) -> None:
        if not self._ensure_editable():
            return
        n = sum(len(self._annots_on(p)) for p in range(self.page_count))
        fields = self.doc.is_form_pdf
        if not n and not fields:
            QMessageBox.information(self, "Flatten", "This document has no comments or form fields to flatten.")
            return
        r = QMessageBox.question(self, "Flatten", "Make all comments, stamps, drawings and form fields part of the "
                                 "page content?\n\nThey will look the same but can no longer be edited, moved "
                                 "or filled in. (You can undo this before saving.)")
        if r != QMessageBox.StandardButton.Yes:
            return
        self._edit(lambda d: d.bake(annots=True, widgets=True), layout=True)
        self.canvas.selected_annot = None
        self.statusMessage.emit("Comments and form fields flattened")

    # -------------------------------------------------------------- attachments
    def _fill_attachments(self) -> None:
        items = []
        if self.kind == "pdf" and self.doc.is_pdf:
            try:
                for name in self.doc.embfile_names():
                    info = self.doc.embfile_info(name)
                    size = info.get("size") or info.get("length") or 0
                    fname = info.get("filename") or name
                    desc = info.get("description") or ""
                    tip = f"{fname}\n{fmt_size(size)}" + (f"\n{desc}" if desc and desc != fname else "")
                    items.append((f"{fname}\n{fmt_size(size)}", tip, name))
            except Exception:
                pass
        self.sidebar.attachments.set_items(items)
        self.sidebar.attachments.set_editable(self.editable)

    def show_attachments(self) -> None:
        self.sidebar.setVisible(True)
        self.sidebar.setCurrentWidget(self.sidebar.attachments)
        self._attach_dirty = True
        self._refresh_lists()

    def _attach_add(self) -> None:
        if not self._ensure_editable():
            return
        paths, _ = QFileDialog.getOpenFileNames(self, "Attach files", "", "All files (*.*)")
        if not paths:
            return
        blobs = []
        for p in paths:
            data = self._read_attachment(p)
            if data is not None:
                blobs.append((os.path.basename(p), data))
        if not blobs:
            return

        def fn(d):
            names = set(d.embfile_names())
            for base, data in blobs:
                name, n = base, 2
                while name in names:
                    stem, ext = os.path.splitext(base)
                    name = f"{stem} ({n}){ext}"
                    n += 1
                names.add(name)
                d.embfile_add(name, data, filename=name, desc=name)
        self._edit(fn, [])
        self.show_attachments()

    def _attachment_bytes(self, name: str):
        try:
            info = self.doc.embfile_info(name)
            return info.get("filename") or name, self.doc.embfile_get(name)
        except Exception as e:
            QMessageBox.warning(self, "Attachment", str(e))
            return None, None

    def _attach_save(self, name) -> None:
        if not name:
            return
        fname, data = self._attachment_bytes(name)
        if data is None:
            return
        self._save_blob(fname, data)

    def _attach_open(self, name) -> None:
        if not name:
            return
        fname, data = self._attachment_bytes(name)
        if data is None:
            return
        self._open_blob(fname, data)

    def _attach_delete(self, name) -> None:
        if not name or not self._ensure_editable():
            return
        r = QMessageBox.question(self, "Attachment", f"Delete the attachment “{name}”?")
        if r == QMessageBox.StandardButton.Yes:
            self._edit(lambda d: d.embfile_del(name), [])
            self._attach_dirty = True
            self._refresh_lists()

    def _file_annot_activated(self, page: int, xref: int) -> bool:
        """Double-click on a file attachment comment: open or save the file."""
        try:
            pg = self.doc[page]             # keep the page alive while its annotation is used
            a = pg.load_annot(xref)
            if a.type[1] != "FileAttachment":
                return False
            info = a.file_info
            data = a.get_file()
        except Exception:
            return False
        fname = safe_file_name(info.get("filename") or "attachment")
        m = QMenu(self)
        m.addAction(icons.icon("open"), f"Open “{fname}”", lambda: self._open_blob(fname, data))
        m.addAction(icons.icon("save"), "Save as…", lambda: self._save_blob(fname, data))
        from PySide6.QtGui import QCursor
        m.exec(QCursor.pos())
        return True

    def _open_blob(self, fname, data) -> None:
        """Documents open in Al-Haitham itself (nothing in them runs); programs and scripts are
        never started; anything else opens with its program after a warning."""
        fname = safe_file_name(fname)
        ext = os.path.splitext(fname)[1].lower()
        if ext in RISKY_EXT and ext not in OPENABLE_EXT:
            QMessageBox.warning(self, "Attachment", f"“{fname}” can run programs or scripts, so Al-Haitham will not "
                                "open it. Save it to a folder and check it first if you trust it.")
            return
        folder = os.path.join(temp_dir(), f"attach-{os.getpid()}-{self.src.id}")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, fname)
        with open(path, "wb") as f:
            f.write(data)
        if ext in OPENABLE_EXT:
            self.openRequested.emit(path)
        elif QMessageBox.question(self, "Attachment", f"Open “{fname}” with its default program?\n\n"
                                  "Only open attachments from people you trust.") == QMessageBox.StandardButton.Yes:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _save_blob(self, fname, data) -> None:
        path = save_file_dialog(self, "Save attachment", os.path.join(self._default_dir(), safe_file_name(fname)),
                                "All files (*.*)")
        if path:
            with open(path, "wb") as f:
                f.write(data)

    # ------------------------------------------------------- grouped labels
    @staticmethod
    def _raise_annots(d, pg, xrefs) -> None:
        """Move annotations to the end of the page's /Annots list, so they are drawn on top."""
        import re
        try:
            kind, val = d.xref_get_key(pg.xref, "Annots")
        except Exception:
            return
        if kind != "array":
            return
        refs = [int(x) for x in re.findall(r"(\d+) 0 R", val)]
        top = [r for r in refs if r in set(xrefs)]
        if not top:
            return
        order = [r for r in refs if r not in set(xrefs)] + top
        d.xref_set_key(pg.xref, "Annots", "[" + " ".join(f"{r} 0 R" for r in order) + "]")

    @staticmethod
    def _group_children(d, pg, xref: int) -> list:
        out = []
        for a in pg.annots():
            try:
                irt = d.xref_get_key(a.xref, "IRT")
                rt = d.xref_get_key(a.xref, "RT")
            except Exception:
                continue
            if irt[0] == "xref" and int(irt[1].split()[0]) == xref and rt[1] == "/Group":
                out.append(a.xref)
        return out
