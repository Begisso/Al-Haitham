"""The page canvas: a custom-painted, continuously scrolling view of a document.

Only the visible pages are painted and requested from the RenderService; while
zooming, already-rendered images are scaled for instant feedback and the sharp
render follows once the zoom settles. Oversized pages are rendered in tiles.
"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QCursor, QGuiApplication, QImage, QKeySequence, QPainter, QPainterPath,
                           QPen)
from PySide6.QtWidgets import QAbstractScrollArea, QApplication

from ..core.render_service import TILE, TILE_THRESHOLD, RenderService, RenderSource
from . import theme

MARGIN = 16
GAP = 12
PX_PER_PT = 96.0 / 72.0
ZOOM_MIN, ZOOM_MAX = 0.1, 16.0

DRAG_TOOLS = {"rect", "ellipse", "line", "arrow", "textbox", "image", "whiteout", "redact", "signature",
              "zoomrect", "area", "callout", "distance", "crop", "link", "stamp", "cloudrect"}
TWO_POINT_TOOLS = {"line", "arrow", "callout", "distance"}
CLICK_TOOLS = {"note", "text", "edittext", "eraser", "attach"}
MARKUP_TOOLS = {"highlight", "underline", "strike", "squiggly"}
POLY_TOOLS = {"polygon", "polyline", "cloud", "perimeter", "areameasure"}   # click per vertex, double-click ends
CLOSED_POLY = {"polygon", "cloud", "areameasure"}
HISTORY_MAX = 100


class PageCanvas(QAbstractScrollArea):
    pageChanged = Signal(int)
    zoomChanged = Signal(float)
    selectionChanged = Signal(str)
    shapeDrawn = Signal(str, int, object)       # tool, page, (x0, y0, x1, y1) or ((x0,y0),(x1,y1))
    inkDrawn = Signal(int, object)              # page, [[(x, y), ...]]
    markupRequested = Signal(str, int, object)  # tool, page, [word rects]
    clicked = Signal(str, int, float, float)    # tool, page, x, y
    annotSelected = Signal(object)              # (page, xref) or None
    annotMoved = Signal(int, int, float, float)  # page, xref, dx, dy
    annotActivated = Signal(int, int)           # double click: page, xref
    contextMenu = Signal(object, object)        # global pos, (page, x, y) or None
    linkActivated = Signal(object)              # link dict
    polyDrawn = Signal(str, int, object)        # tool, page, [(x, y), ...]
    historyChanged = Signal(bool, bool)         # can go back, can go forward

    def __init__(self, service: RenderService, parent=None):
        super().__init__(parent)
        self.service = service
        self.src: RenderSource | None = None
        self.zoom = 1.0
        self.fit = "width"
        self.rotation = 0
        self.two_page = False
        self.night = False
        self.tool = "select"
        self._rects: list[QRectF] = []
        self._content_w = 0.0
        self._content_h = 0.0
        self._current = 0
        self._zooming = False
        self._zoom_timer = QTimer(self)
        self._zoom_timer.setSingleShot(True)
        self._zoom_timer.setInterval(140)
        self._zoom_timer.timeout.connect(self._zoom_settled)
        self._update_timer = QTimer(self)
        self._update_timer.setSingleShot(True)
        self._update_timer.setInterval(0)
        self._update_timer.timeout.connect(self.viewport().update)
        # providers set by the owning tab
        self.words_provider = None      # page -> list of words
        self.annot_hit_provider = None  # (page, x, y) -> (xref, rect) | None
        self.links_provider = None      # page -> list of link dicts
        # overlays
        self.search_hits: dict[int, list] = {}
        self.current_hit: tuple[int, int] | None = None
        self.selected_annot: tuple[int, int, tuple] | None = None  # page, xref, rect
        self._sel_page = -1
        self._sel_range: tuple[int, int] | None = None
        self._press = None
        self._drag_rect = None
        self._ink: list = []
        self._pan_origin = None
        self._annot_drag = None
        self._space_pan = False
        self._poly = None               # (page, [(x, y), ...]) while drawing a polygon
        self._hover = None              # last mouse position in the viewport
        self.measure_label = None       # (tool, page, [(x, y), ...]) -> str, live measurement text
        # magnifier
        self.loupe_provider = None      # (page, scale, rotation, clip) -> QImage
        self.loupe_mag = 3.0
        self._loupe_img = None
        self._loupe_at = None
        self._loupe_timer = QTimer(self)
        self._loupe_timer.setSingleShot(True)
        self._loupe_timer.setInterval(12)
        self._loupe_timer.timeout.connect(self._render_loupe)
        # back / forward
        self._back: list = []
        self._fwd: list = []
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFrameShape(QAbstractScrollArea.Shape.NoFrame)
        self.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self.horizontalScrollBar().valueChanged.connect(self._on_scroll)
        self.verticalScrollBar().setSingleStep(40)
        self.horizontalScrollBar().setSingleStep(40)
        service.imageReady.connect(self._on_image)
        self.grabGesture(Qt.GestureType.PinchGesture)

    # ------------------------------------------------------------------ setup
    def set_source(self, src: RenderSource | None, keep_position: bool = False) -> None:
        page = self._current if keep_position else 0
        frac = self._page_fraction() if keep_position else 0.0
        self.src = src
        self._sel_range = None
        self._sel_page = -1
        self.selected_annot = None
        self._poly = None
        if not keep_position:
            self._back.clear()
            self._fwd.clear()
            self.historyChanged.emit(False, False)
        self.relayout()
        if src:
            self._go(min(page, max(0, src.page_count - 1)), frac)
        self.viewport().update()

    def refresh(self, keep_position: bool = True) -> None:
        """Re-read page sizes (after edits) and repaint."""
        if not self.src:
            return
        page, frac = self._current, self._page_fraction()
        self.relayout()
        if keep_position:
            self._go(min(page, self.src.page_count - 1), frac)
        self._back = [h for h in self._back if h[0] < self.src.page_count]
        self._fwd = [h for h in self._fwd if h[0] < self.src.page_count]
        self._loupe_img = None
        self.viewport().update()

    # ----------------------------------------------------------------- layout
    @property
    def k(self) -> float:
        return self.zoom * PX_PER_PT

    def _page_dims(self, i: int) -> tuple[float, float]:
        w, h = self.src.sizes[i]
        if self.rotation in (90, 270):
            w, h = h, w
        return w, h

    def relayout(self) -> None:
        self._rects = []
        if not self.src or self.src.page_count == 0:
            self._content_w = self._content_h = 0
            self._update_scrollbars()
            return
        if self.fit:
            self._apply_fit()
        k = self.k
        vw = self.viewport().width()
        y = MARGIN
        maxw = 0.0
        n = self.src.page_count
        rows: list[list[int]] = []
        if self.two_page:
            rows = [[i, i + 1] if i + 1 < n else [i] for i in range(0, n, 2)]
        else:
            rows = [[i] for i in range(n)]
        row_geo = []
        for row in rows:
            dims = [self._page_dims(i) for i in row]
            rw = sum(d[0] * k for d in dims) + GAP * (len(row) - 1)
            rh = max(d[1] * k for d in dims)
            row_geo.append((row, dims, rw, rh, y))
            y += rh + GAP
            maxw = max(maxw, rw)
        self._content_w = maxw + 2 * MARGIN
        self._content_h = y - GAP + MARGIN
        total_w = max(self._content_w, vw)
        self._rects = [QRectF() for _ in range(n)]
        for row, dims, rw, rh, ry in row_geo:
            x = (total_w - rw) / 2
            for i, (w, h) in zip(row, dims):
                self._rects[i] = QRectF(x, ry + (rh - h * k) / 2, w * k, h * k)
                x += w * k + GAP
        self._update_scrollbars()

    def _apply_fit(self) -> None:
        if not self.src or not self.src.page_count:
            return
        vw = max(50, self.viewport().width() - 2 * MARGIN - 12)
        vh = max(50, self.viewport().height() - 2 * MARGIN)
        i = min(self._current, self.src.page_count - 1)
        w, h = self._page_dims(i)
        if self.two_page:
            w2 = self._page_dims(i + 1)[0] if i + 1 < self.src.page_count else w
            w = w + w2 + GAP / PX_PER_PT
        if self.fit == "width":
            z = vw / (w * PX_PER_PT)
        else:
            z = min(vw / (w * PX_PER_PT), vh / (h * PX_PER_PT))
        self.zoom = max(ZOOM_MIN, min(ZOOM_MAX, z))

    def _update_scrollbars(self) -> None:
        vs, hs = self.verticalScrollBar(), self.horizontalScrollBar()
        vs.setPageStep(self.viewport().height())
        hs.setPageStep(self.viewport().width())
        vs.setRange(0, max(0, int(self._content_h - self.viewport().height())))
        hs.setRange(0, max(0, int(self._content_w - self.viewport().width())))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.src:
            page, frac = self._current, self._page_fraction()
            self.relayout()
            self.go_to_page(page, frac)
            if self.fit:
                self.zoomChanged.emit(self.zoom)

    # --------------------------------------------------------------- geometry
    def _offset(self) -> QPointF:
        return QPointF(self.horizontalScrollBar().value(), self.verticalScrollBar().value())

    def view_rect(self, i: int) -> QRectF:
        return self._rects[i].translated(-self._offset())

    def visible_pages(self) -> list[int]:
        if not self._rects:
            return []
        top = self.verticalScrollBar().value()
        bottom = top + self.viewport().height()
        lo, hi = 0, len(self._rects) - 1
        while lo < hi:  # first page whose bottom is below the top edge
            mid = (lo + hi) // 2
            if self._rects[mid].bottom() < top:
                lo = mid + 1
            else:
                hi = mid
        out = []
        i = max(0, lo - 1)
        while i < len(self._rects) and self._rects[i].top() <= bottom:
            if self._rects[i].bottom() >= top:
                out.append(i)
            i += 1
        return out

    def _to_display(self, i: int, x: float, y: float) -> tuple[float, float]:
        W, H = self.src.sizes[i]
        r = self.rotation
        if r == 90:
            return H - y, x
        if r == 180:
            return W - x, H - y
        if r == 270:
            return y, W - x
        return x, y

    def _from_display(self, i: int, dx: float, dy: float) -> tuple[float, float]:
        W, H = self.src.sizes[i]
        r = self.rotation
        if r == 90:
            return dy, H - dx
        if r == 180:
            return W - dx, H - dy
        if r == 270:
            return W - dy, dx
        return dx, dy

    def page_to_view(self, i: int, x: float, y: float) -> QPointF:
        dx, dy = self._to_display(i, x, y)
        r = self.view_rect(i)
        return QPointF(r.x() + dx * self.k, r.y() + dy * self.k)

    def page_rect_to_view(self, i: int, rect) -> QRectF:
        a = self.page_to_view(i, rect[0], rect[1])
        b = self.page_to_view(i, rect[2], rect[3])
        return QRectF(a, b).normalized()

    def view_to_page(self, pos: QPointF, clamp: bool = False):
        if not self._rects:
            return None
        cy = pos.y() + self.verticalScrollBar().value()
        cx = pos.x() + self.horizontalScrollBar().value()
        best, best_d = None, None
        for i in self.visible_pages() or range(len(self._rects)):
            r = self._rects[i]
            if r.contains(cx, cy):
                best = i
                break
            d = abs(cy - r.center().y()) + abs(cx - r.center().x()) * 0.2
            if best_d is None or d < best_d:
                best, best_d = i, d
        if best is None:
            return None
        r = self._rects[best]
        if not clamp and not r.adjusted(-2, -2, 2, 2).contains(cx, cy):
            return None
        dx = (min(max(cx, r.left()), r.right()) - r.left()) / self.k
        dy = (min(max(cy, r.top()), r.bottom()) - r.top()) / self.k
        x, y = self._from_display(best, dx, dy)
        return best, x, y

    # ------------------------------------------------------------- navigation
    def _page_fraction(self) -> float:
        if not self._rects or self._current >= len(self._rects):
            return 0.0
        r = self._rects[self._current]
        return (self.verticalScrollBar().value() - r.top()) / max(1.0, r.height())

    def go_to_page(self, i: int, frac: float = 0.0, y_pt: float | None = None, record: bool = True) -> None:
        """Jump to a page. Jumps of more than one page (and jumps to a spot) are kept in the
        back / forward history."""
        if not self._rects:
            return
        i = max(0, min(i, len(self._rects) - 1))
        if record and (y_pt is not None or abs(i - self._current) > 1):
            here = (self._current, self._page_fraction())
            if not self._back or self._back[-1] != here:
                self._back.append(here)
                del self._back[:-HISTORY_MAX]
            self._fwd.clear()
            self.historyChanged.emit(True, False)
        self._go(i, frac, y_pt)

    def can_go_back(self) -> bool:
        return bool(self._back)

    def can_go_forward(self) -> bool:
        return bool(self._fwd)

    def go_back(self) -> None:
        self._step_history(self._back, self._fwd)

    def go_forward(self) -> None:
        self._step_history(self._fwd, self._back)

    def _step_history(self, src: list, dst: list) -> None:
        if not src or not self._rects:
            return
        page, frac = src.pop()
        dst.append((self._current, self._page_fraction()))
        self._go(min(page, len(self._rects) - 1), frac)
        self.historyChanged.emit(bool(self._back), bool(self._fwd))

    def _go(self, i: int, frac: float = 0.0, y_pt: float | None = None) -> None:
        if not self._rects:
            return
        i = max(0, min(i, len(self._rects) - 1))
        r = self._rects[i]
        if y_pt is not None:
            target = r.top() + y_pt * self.k - 40
        else:
            target = r.top() + frac * r.height() - (MARGIN if frac == 0 else 0)
        self.verticalScrollBar().setValue(int(target))
        self._set_current(i)
        self.viewport().update()

    def ensure_visible(self, i: int, rect) -> None:
        vr = self.page_rect_to_view(i, rect)
        vp = self.viewport().rect()
        vs, hs = self.verticalScrollBar(), self.horizontalScrollBar()
        if vr.top() < 0 or vr.bottom() > vp.height():
            vs.setValue(int(vs.value() + vr.center().y() - vp.height() / 2))
        if vr.left() < 0 or vr.right() > vp.width():
            hs.setValue(int(hs.value() + vr.center().x() - vp.width() / 2))

    @property
    def current_page(self) -> int:
        return self._current

    def _set_current(self, i: int) -> None:
        if i != self._current:
            self._current = i
            self.pageChanged.emit(i)

    def _on_scroll(self, *_):
        vis = self.visible_pages()
        if vis:
            mid = self.verticalScrollBar().value() + self.viewport().height() * 0.35
            cur = vis[0]
            for i in vis:
                if self._rects[i].top() <= mid:
                    cur = i
            self._set_current(cur)
        self.viewport().update()

    # ------------------------------------------------------------------- zoom
    def set_zoom(self, z: float, anchor: QPointF | None = None, fit: str | None = None) -> None:
        if not self.src:
            self.zoom = z
            return
        z = max(ZOOM_MIN, min(ZOOM_MAX, z))
        if anchor is None:
            anchor = QPointF(self.viewport().width() / 2, self.viewport().height() / 2)
        hit = self.view_to_page(anchor, clamp=True)
        self.fit = fit
        self.zoom = z
        self._zooming = True
        self._zoom_timer.start()
        self.relayout()
        if hit:
            i, x, y = hit
            p = self.page_to_view(i, x, y)
            self.verticalScrollBar().setValue(int(self.verticalScrollBar().value() + p.y() - anchor.y()))
            self.horizontalScrollBar().setValue(int(self.horizontalScrollBar().value() + p.x() - anchor.x()))
        self.zoomChanged.emit(self.zoom)
        self.viewport().update()

    def set_fit(self, fit: str | None) -> None:
        self.fit = fit
        page, frac = self._current, self._page_fraction()
        self.relayout()
        self.go_to_page(page, frac if fit != "page" else 0.0)
        self.zoomChanged.emit(self.zoom)

    def zoom_by(self, factor: float, anchor: QPointF | None = None) -> None:
        self.set_zoom(self.zoom * factor, anchor)

    def _zoom_settled(self) -> None:
        self._zooming = False
        self.viewport().update()

    def set_rotation(self, deg: int) -> None:
        page = self._current
        self.rotation = deg % 360
        self.relayout()
        self.go_to_page(page)

    def set_two_page(self, on: bool) -> None:
        page = self._current
        self.two_page = on
        self.relayout()
        self.go_to_page(page)

    # -------------------------------------------------------------- painting
    def _on_image(self, key) -> None:
        if self.src and key[0] == self.src.id and not self._update_timer.isActive():
            self._update_timer.start()

    def paintEvent(self, _e):
        c = theme.colors()
        p = QPainter(self.viewport())
        p.fillRect(self.viewport().rect(), QColor(c["canvas"]))
        if not self.src:
            p.end()
            return
        dpr = self.devicePixelRatioF()
        scale = self.k * dpr
        vis = self.visible_pages()
        wanted = set()
        center_y = self.viewport().height() / 2
        vp_rect = QRectF(self.viewport().rect())
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        for i in vis:
            r = self.view_rect(i)
            # shadow + paper
            p.fillRect(r.adjusted(1, 2, 3, 4), QColor(0, 0, 0, 60))
            p.fillRect(r, QColor("white"))
            prio = abs(r.center().y() - center_y) / 1000.0
            self._paint_page(p, i, r, scale, dpr, vp_rect, prio, wanted)
            if self.night:
                p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Difference)
                p.fillRect(r, QColor("white"))
                p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            self._paint_overlays(p, i, r)
        # prefetch neighbours at lower priority
        if vis and not self._zooming:
            for i in (vis[0] - 1, vis[-1] + 1, vis[-1] + 2):
                if 0 <= i < self.src.page_count:
                    w, h = self._page_dims(i)
                    if w * h * scale * scale <= TILE_THRESHOLD:
                        wanted.add(self.service.request(self.src, i, scale, self.rotation, None, 5.0 + i * 1e-4))
        if not self._zooming:
            self.service.retain(self.src.id, "view", lambda key: key in wanted)
        self._paint_tool_preview(p)
        p.end()

    def _paint_page(self, p: QPainter, i, r: QRectF, scale, dpr, vp_rect, prio, wanted) -> None:
        src = self.src
        svc = self.service
        page_id = src.page_id(i)
        w_px = r.width() * dpr
        h_px = r.height() * dpr
        tiled = w_px * h_px > TILE_THRESHOLD
        full_key = svc.make_key(src, i, scale, self.rotation, None)
        img = None if tiled else svc.cache.get(full_key)
        if img is not None:
            p.drawImage(r, img)
            return
        fb, fb_scale = svc.cache.best(page_id, self.rotation, scale)
        if fb is not None:
            p.drawImage(r, fb)
        if self._zooming and fb is not None:
            return
        if not tiled:
            wanted.add(svc.request(src, i, scale, self.rotation, None, prio))
            return
        # low resolution full page for fallback
        lo = scale * math.sqrt(2_000_000 / (w_px * h_px))
        if fb is None or fb_scale < lo * 0.9:
            wanted.add(svc.request(src, i, lo, self.rotation, None, prio + 0.5))
        vis = r.intersected(vp_rect)
        if vis.isEmpty():
            return
        x0 = int((vis.left() - r.left()) * dpr // TILE)
        x1 = int((vis.right() - r.left()) * dpr // TILE)
        y0 = int((vis.top() - r.top()) * dpr // TILE)
        y1 = int((vis.bottom() - r.top()) * dpr // TILE)
        for ty in range(y0, y1 + 1):
            for tx in range(x0, x1 + 1):
                key = svc.make_key(src, i, scale, self.rotation, (tx, ty))
                timg = svc.cache.get(key)
                if timg is not None:
                    target = QRectF(r.left() + tx * TILE / dpr, r.top() + ty * TILE / dpr,
                                    timg.width() / dpr, timg.height() / dpr)
                    p.drawImage(target, timg)
                else:
                    wanted.add(svc.request(src, i, scale, self.rotation, (tx, ty), prio))

    def _paint_overlays(self, p: QPainter, i: int, r: QRectF) -> None:
        c = theme.colors()
        hits = self.search_hits.get(i)
        if hits:
            p.setPen(Qt.PenStyle.NoPen)
            for n, rect in enumerate(hits):
                cur = self.current_hit == (i, n)
                p.setBrush(QColor(255, 140, 0, 150) if cur else QColor(255, 220, 0, 95))
                p.drawRect(self.page_rect_to_view(i, rect))
        if self._sel_range and self._sel_page == i:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(c["selection"]))
            for rect in self.selection_rects():
                p.drawRect(self.page_rect_to_view(i, rect))
        if self.selected_annot and self.selected_annot[0] == i:
            vr = self.page_rect_to_view(i, self.selected_annot[2]).adjusted(-3, -3, 3, 3)
            if self._annot_drag and self._annot_drag.get("moved"):
                d = self._annot_drag["delta"]
                vr = vr.translated(d)
            pen = QPen(QColor(c["accent"]), 1.5, Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(vr)

    def _label(self, p: QPainter, at: QPointF, text: str) -> None:
        """A small tag with measurement text next to the pointer."""
        if not text:
            return
        fm = p.fontMetrics()
        w, h = fm.horizontalAdvance(text) + 12, fm.height() + 6
        r = QRectF(at.x() + 14, at.y() + 10, w, h)
        vp = QRectF(self.viewport().rect())
        if r.right() > vp.right():
            r.moveRight(at.x() - 10)
        if r.bottom() > vp.bottom():
            r.moveBottom(at.y() - 10)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(20, 24, 30, 225))
        p.drawRoundedRect(r, 4, 4)
        p.setPen(QColor("white"))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)

    def _measure_text(self, tool: str, page: int, pts) -> str:
        if self.measure_label is None:
            return ""
        try:
            return self.measure_label(tool, page, pts) or ""
        except Exception:
            return ""

    def _point_on_page(self, i: int, pos: QPointF) -> tuple[float, float]:
        r = self.view_rect(i)
        dx = (min(max(pos.x(), r.left()), r.right()) - r.left()) / self.k
        dy = (min(max(pos.y(), r.top()), r.bottom()) - r.top()) / self.k
        return self._from_display(i, dx, dy)

    def _paint_poly(self, p: QPainter) -> None:
        c = theme.colors()
        page, pts = self._poly
        if page >= len(self._rects):
            return
        view = [self.page_to_view(page, x, y) for x, y in pts]
        hover = None
        if self._hover is not None:
            hover = self.page_to_view(page, *self._point_on_page(page, self._hover))
        path = QPainterPath(view[0])
        for v in view[1:]:
            path.lineTo(v)
        if hover is not None:
            path.lineTo(hover)
        closed = self.tool in CLOSED_POLY
        if closed and len(view) + (hover is not None) >= 3:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(19, 223, 168, 28))
            p.drawPath(path)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(c["accent"]), 1.6))
        p.drawPath(path)
        if closed and hover is not None and len(view) >= 2:
            p.setPen(QPen(QColor(c["accent"]), 1.0, Qt.PenStyle.DashLine))
            p.drawLine(hover, view[0])
        p.setPen(QPen(QColor(c["accent"]), 1.2))
        p.setBrush(QColor("white"))
        for v in view:
            p.drawEllipse(v, 3.0, 3.0)
        if hover is not None and self.tool in ("perimeter", "areameasure"):
            cur = list(pts) + [self._point_on_page(page, self._hover)]
            self._label(p, hover, self._measure_text(self.tool, page, cur))

    def _paint_loupe(self, p: QPainter) -> None:
        if self._loupe_at is None:
            return
        pos = self._loupe_at
        w, h = 340.0, 210.0
        r = QRectF(pos.x() - w / 2, pos.y() - h / 2, w, h)
        p.save()
        path = QPainterPath()
        path.addRoundedRect(r, 10, 10)
        p.setClipPath(path)
        p.fillRect(r, QColor(theme.colors()["canvas"]))
        if self._loupe_img is not None:
            p.drawImage(r, self._loupe_img[1])
            if self.night:
                p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Difference)
                p.fillRect(r, QColor("white"))
                p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        p.setClipping(False)
        p.setPen(QPen(QColor(theme.colors()["accent"]), 2.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r, 10, 10)
        p.setPen(QPen(QColor(theme.colors()["accent"]), 1.0))
        p.drawLine(QPointF(pos.x() - 6, pos.y()), QPointF(pos.x() + 6, pos.y()))
        p.drawLine(QPointF(pos.x(), pos.y() - 6), QPointF(pos.x(), pos.y() + 6))
        tag = f"{self.loupe_mag:g}×"
        p.setPen(QColor(theme.colors()["accent"]))
        p.drawText(r.adjusted(8, 4, -8, -4), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom, tag)
        p.restore()

    def _render_loupe(self) -> None:
        pos = self._loupe_at
        if pos is None or self.loupe_provider is None or not self._rects:
            return
        hit = self.view_to_page(pos, clamp=True)
        if not hit:
            return
        i = hit[0]
        dpr = self.devicePixelRatioF()
        r = self.view_rect(i)
        scale = self.k * self.loupe_mag * dpr
        dx, dy = (pos.x() - r.left()) / self.k, (pos.y() - r.top()) / self.k
        w, h = 340.0 * dpr, 210.0 * dpr
        cx, cy = dx * scale, dy * scale
        clip = (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
        try:
            img = self.loupe_provider(i, scale, self.rotation, clip)
        except Exception:
            img = None
        if img is None:
            return
        # the clip may have been cut at the page edge: place the image where it belongs
        full = QImage(int(w), int(h), QImage.Format.Format_RGB32)
        full.fill(QColor(theme.colors()["canvas"]))
        page_w, page_h = r.width() / self.k * scale, r.height() / self.k * scale
        ox = max(0.0, -clip[0])
        oy = max(0.0, -clip[1])
        qp = QPainter(full)
        qp.fillRect(QRectF(-clip[0], -clip[1], page_w, page_h), QColor("white"))
        qp.drawImage(QPointF(ox, oy), img)
        qp.end()
        full.setDevicePixelRatio(dpr)
        self._loupe_img = (pos, full)
        self.viewport().update()

    def _paint_tool_preview(self, p: QPainter) -> None:
        c = theme.colors()
        if self._poly is not None:
            self._paint_poly(p)
        if self.tool == "loupe":
            self._paint_loupe(p)
        if self._drag_rect is not None:
            a, b = self._drag_rect
            pen = QPen(QColor(c["accent"]), 1.5, Qt.PenStyle.DashLine)
            p.setPen(pen)
            if self.tool in TWO_POINT_TOOLS:
                p.drawLine(a, b)
                if self.tool == "callout":
                    p.setBrush(QColor(19, 223, 168, 30))
                    p.drawRect(QRectF(b.x(), b.y() - 20 * self.k, 150 * self.k, 40 * self.k))
                elif self.tool == "distance":
                    ha = self.view_to_page(a, clamp=True)
                    if ha:
                        pb = self._point_on_page(ha[0], b)
                        self._label(p, b, self._measure_text("distance", ha[0], [(ha[1], ha[2]), pb]))
            else:
                p.setBrush(QColor(19, 223, 168, 30))
                if self.tool == "ellipse":
                    p.drawEllipse(QRectF(a, b).normalized())
                else:
                    p.drawRect(QRectF(a, b).normalized())
        if self._ink and len(self._ink[-1][1]) > 1:
            page, pts = self._ink[-1]
            path = QPainterPath()
            first = True
            for x, y in pts:
                v = self.page_to_view(page, x, y)
                if first:
                    path.moveTo(v)
                    first = False
                else:
                    path.lineTo(v)
            p.setPen(QPen(QColor("#e5484d"), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                          Qt.PenJoinStyle.RoundJoin))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)

    # --------------------------------------------------------- text selection
    def _words(self, i: int):
        if self.words_provider is None:
            return []
        try:
            return self.words_provider(i)
        except Exception:
            return []

    def _nearest_word(self, i: int, x: float, y: float) -> int | None:
        words = self._words(i)
        if not words:
            return None
        best, best_d = None, None
        for n, w in enumerate(words):
            dx = 0 if w[0] <= x <= w[2] else min(abs(x - w[0]), abs(x - w[2]))
            dy = 0 if w[1] <= y <= w[3] else min(abs(y - w[1]), abs(y - w[3]))
            d = dy * 3 + dx
            if best_d is None or d < best_d:
                best, best_d = n, d
                if d == 0:
                    break
        return best

    def selection_rects(self) -> list:
        if not self._sel_range or self._sel_page < 0:
            return []
        words = self._words(self._sel_page)
        a, b = self._sel_range
        lines: dict = {}
        order = []
        for w in words[a:b + 1]:
            key = (w[5], w[6])
            if key not in lines:
                lines[key] = list(w[:4])
                order.append(key)
            else:
                L = lines[key]
                L[0], L[1], L[2], L[3] = min(L[0], w[0]), min(L[1], w[1]), max(L[2], w[2]), max(L[3], w[3])
        return [tuple(lines[k]) for k in order]

    def selected_text(self) -> str:
        if not self._sel_range or self._sel_page < 0:
            return ""
        words = self._words(self._sel_page)
        a, b = self._sel_range
        out, last = [], None
        for w in words[a:b + 1]:
            key = (w[5], w[6])
            if last is not None:
                out.append(" " if key == last else ("\n" if key[0] == last[0] else "\n\n"))
            out.append(w[4])
            last = key
        return "".join(out)

    def select_all_on_page(self) -> None:
        i = self._current
        words = self._words(i)
        if words:
            self._sel_page = i
            self._sel_range = (0, len(words) - 1)
            self.selectionChanged.emit(self.selected_text())
            self.viewport().update()

    def clear_selection(self) -> None:
        if self._sel_range:
            self._sel_range = None
            self._sel_page = -1
            self.selectionChanged.emit("")
            self.viewport().update()

    def copy_selection(self) -> bool:
        t = self.selected_text()
        if t:
            QGuiApplication.clipboard().setText(t)
            return True
        return False

    # ------------------------------------------------------------------ input
    def set_tool(self, tool: str) -> None:
        self.tool = tool
        self._drag_rect = None
        self._ink = []
        self._poly = None
        self._loupe_at = None
        self._loupe_img = None
        self.viewport().update()
        if tool not in ("select",) and tool not in MARKUP_TOOLS:
            self.clear_selection()
        self._update_cursor()

    def _update_cursor(self, over_link: bool = False, over_annot: bool = False) -> None:
        vp = self.viewport()
        if over_link:
            vp.setCursor(Qt.CursorShape.PointingHandCursor)
        elif self.tool == "hand" or self._space_pan:
            vp.setCursor(Qt.CursorShape.ClosedHandCursor if self._pan_origin else Qt.CursorShape.OpenHandCursor)
        elif over_annot:
            vp.setCursor(Qt.CursorShape.SizeAllCursor)
        elif self.tool in ("select",) or self.tool in MARKUP_TOOLS:
            vp.setCursor(Qt.CursorShape.IBeamCursor)
        elif self.tool in ("edittext", "text"):
            vp.setCursor(Qt.CursorShape.IBeamCursor)
        elif self.tool == "eraser":
            vp.setCursor(Qt.CursorShape.ForbiddenCursor)
        else:
            vp.setCursor(Qt.CursorShape.CrossCursor)

    def _link_at(self, hit):
        if not hit or self.links_provider is None:
            return None
        i, x, y = hit
        try:
            for ln in self.links_provider(i):
                r = ln.get("from")
                if r and r[0] <= x <= r[2] and r[1] <= y <= r[3]:
                    return ln
        except Exception:
            return None
        return None

    def _annot_at(self, hit):
        if not hit or self.annot_hit_provider is None:
            return None
        try:
            return self.annot_hit_provider(*hit)
        except Exception:
            return None

    def mousePressEvent(self, e):
        self.setFocus()
        pos = e.position()
        if e.button() == Qt.MouseButton.BackButton:
            self.go_back()
            return
        if e.button() == Qt.MouseButton.ForwardButton:
            self.go_forward()
            return
        if e.button() == Qt.MouseButton.MiddleButton or (e.button() == Qt.MouseButton.LeftButton and
                                                         (self.tool == "hand" or self._space_pan)):
            self._pan_origin = (pos, self.horizontalScrollBar().value(), self.verticalScrollBar().value())
            self._update_cursor()
            return
        if e.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(e)
        hit = self.view_to_page(pos)
        self._press = (pos, hit)
        if self.tool == "select":
            ln = self._link_at(hit)
            if ln is not None:
                self._press = (pos, hit, ln)
                return
            ah = self._annot_at(hit)
            if ah is not None:
                xref, rect = ah
                self.selected_annot = (hit[0], xref, tuple(rect))
                self._annot_drag = {"start": pos, "delta": QPointF(0, 0), "moved": False}
                self.annotSelected.emit((hit[0], xref))
                self.clear_selection()
                self.viewport().update()
                return
            if self.selected_annot:
                self.selected_annot = None
                self.annotSelected.emit(None)
        if self.tool == "select" or self.tool in MARKUP_TOOLS:
            if hit:
                n = self._nearest_word(*hit)
                if n is not None:
                    self._sel_page = hit[0]
                    self._sel_anchor = n
                    self._sel_range = None
                    self.viewport().update()
            return
        if self.tool in POLY_TOOLS:
            if self._poly is None:
                if hit:
                    self._poly = (hit[0], [(hit[1], hit[2])])
            else:
                self._poly[1].append(self._point_on_page(self._poly[0], pos))
            self.viewport().update()
            return
        if self.tool in DRAG_TOOLS and hit:
            self._drag_rect = (pos, pos)
        elif self.tool == "ink" and hit:
            self._ink.append((hit[0], [(hit[1], hit[2])]))

    def mouseMoveEvent(self, e):
        pos = e.position()
        self._hover = pos
        if self._poly is not None:
            self.viewport().update()
        if self.tool == "loupe" and not self._pan_origin:
            self._loupe_at = pos
            self.viewport().update()
            self._loupe_timer.start()
        if self._pan_origin:
            p0, hx, vy = self._pan_origin
            d = pos - p0
            self.horizontalScrollBar().setValue(int(hx - d.x()))
            self.verticalScrollBar().setValue(int(vy - d.y()))
            return
        buttons = e.buttons()
        if not (buttons & Qt.MouseButton.LeftButton):
            hit = self.view_to_page(pos)
            if self.tool == "select":
                over_link = self._link_at(hit) is not None
                over_annot = not over_link and self._annot_at(hit) is not None
                self._update_cursor(over_link, over_annot)
            return
        if self._annot_drag is not None:
            d = pos - self._annot_drag["start"]
            if abs(d.x()) + abs(d.y()) > 3:
                self._annot_drag["moved"] = True
            self._annot_drag["delta"] = d
            self.viewport().update()
            return
        if (self.tool == "select" or self.tool in MARKUP_TOOLS) and self._sel_page >= 0 and hasattr(self, "_sel_anchor"):
            hit = self.view_to_page(pos, clamp=True)
            if hit and hit[0] == self._sel_page:
                n = self._nearest_word(*hit)
                if n is not None:
                    a = self._sel_anchor
                    self._sel_range = (min(a, n), max(a, n))
                    self.viewport().update()
            self._autoscroll(pos)
            return
        if self._drag_rect is not None:
            self._drag_rect = (self._drag_rect[0], pos)
            self.viewport().update()
            return
        if self._ink:
            page, pts = self._ink[-1]
            hit = self.view_to_page(pos, clamp=True)
            if hit and hit[0] == page:
                pts.append((hit[1], hit[2]))
                self.viewport().update()

    def _autoscroll(self, pos: QPointF) -> None:
        h = self.viewport().height()
        vs = self.verticalScrollBar()
        if pos.y() < 10:
            vs.setValue(vs.value() - 20)
        elif pos.y() > h - 10:
            vs.setValue(vs.value() + 20)

    def mouseReleaseEvent(self, e):
        pos = e.position()
        if self._pan_origin:
            self._pan_origin = None
            self._update_cursor()
            return
        if e.button() != Qt.MouseButton.LeftButton:
            return super().mouseReleaseEvent(e)
        press = self._press
        self._press = None
        if self.tool in POLY_TOOLS:
            return
        if press and len(press) == 3:  # link click
            if (pos - press[0]).manhattanLength() < 5:
                self.linkActivated.emit(press[2])
            return
        if self._annot_drag is not None:
            drag = self._annot_drag
            self._annot_drag = None
            if drag["moved"] and self.selected_annot:
                page, xref, rect = self.selected_annot
                d = drag["delta"]
                dx, dy = d.x() / self.k, d.y() / self.k
                # translate the display delta into page coordinates
                if self.rotation == 90:
                    dx, dy = dy, -dx
                elif self.rotation == 180:
                    dx, dy = -dx, -dy
                elif self.rotation == 270:
                    dx, dy = -dy, dx
                self.annotMoved.emit(page, xref, dx, dy)
            self.viewport().update()
            return
        if self.tool == "select" or self.tool in MARKUP_TOOLS:
            if self._sel_range is None and press and press[1] and self.tool == "select":
                self.clear_selection()
            if self._sel_range is not None:
                if self.tool in MARKUP_TOOLS:
                    rects = self.selection_rects()
                    page = self._sel_page
                    self.clear_selection()
                    if rects:
                        self.markupRequested.emit(self.tool, page, rects)
                else:
                    self.selectionChanged.emit(self.selected_text())
            return
        if self._drag_rect is not None:
            a, b = self._drag_rect
            self._drag_rect = None
            self.viewport().update()
            ha = self.view_to_page(a, clamp=True)
            hb = self.view_to_page(b, clamp=True)
            if not ha or not hb:
                return
            page = ha[0]
            if hb[0] != page:
                hb = self.view_to_page(QPointF(b.x(), min(max(b.y(), self.view_rect(page).top()),
                                                         self.view_rect(page).bottom())), clamp=True)
            small = (b - a).manhattanLength() < 6
            if self.tool == "zoomrect":
                self._zoom_to_rect(QRectF(a, b).normalized())
                return
            if self.tool in TWO_POINT_TOOLS:
                if small:
                    if self.tool == "callout":   # a click: put the box up and to the right
                        self.shapeDrawn.emit("callout", page, ((ha[1], ha[2]), (ha[1] + 40, max(0.0, ha[2] - 50))))
                    return
                self.shapeDrawn.emit(self.tool, page, ((ha[1], ha[2]), self._point_on_page(page, b)))
                return
            if small and self.tool in ("crop", "link", "cloudrect"):
                return
            x0, x1 = sorted((ha[1], hb[1]))
            y0, y1 = sorted((ha[2], hb[2]))
            if small:
                # a click: use a default size box at the click position
                x1, y1 = x0 + 160, y0 + (60 if self.tool != "signature" else 50)
                if self.tool == "image":
                    x1, y1 = x0 + 200, y0 + 150
            self.shapeDrawn.emit(self.tool, page, (x0, y0, x1, y1))
            return
        if self._ink:
            page, pts = self._ink[-1]
            if len(pts) > 1:
                self.inkDrawn.emit(page, [pts])
            self._ink = []
            self.viewport().update()
            return
        if self.tool in CLICK_TOOLS and press and press[1]:
            hit = press[1]
            self.clicked.emit(self.tool, hit[0], hit[1], hit[2])

    def mouseDoubleClickEvent(self, e):
        if self.tool in POLY_TOOLS and self._poly is not None and e.button() == Qt.MouseButton.LeftButton:
            self.finish_poly()
            return
        hit = self.view_to_page(e.position())
        if not hit:
            return
        if self.tool == "select":
            ah = self._annot_at(hit)
            if ah is not None:
                self.annotActivated.emit(hit[0], ah[0])
                return
            n = self._nearest_word(*hit)
            if n is not None:
                self._sel_page = hit[0]
                self._sel_anchor = n
                self._sel_range = (n, n)
                self.selectionChanged.emit(self.selected_text())
                self.viewport().update()

    def finish_poly(self) -> None:
        if self._poly is None:
            return
        page, pts = self._poly
        self._poly = None
        clean = []
        for pt in pts:
            if not clean or abs(pt[0] - clean[-1][0]) + abs(pt[1] - clean[-1][1]) > 0.8:
                clean.append(pt)
        need = 3 if self.tool in CLOSED_POLY else 2
        self.viewport().update()
        if len(clean) >= need:
            self.polyDrawn.emit(self.tool, page, clean)

    def leaveEvent(self, e):
        self._hover = None
        if self._loupe_at is not None:
            self._loupe_at = None
            self.viewport().update()
        super().leaveEvent(e)

    def _zoom_to_rect(self, vr: QRectF) -> None:
        if vr.width() < 8 or vr.height() < 8:
            self.zoom_by(2.0, vr.center())
            return
        factor = min(self.viewport().width() / vr.width(), self.viewport().height() / vr.height())
        center = vr.center()
        hit = self.view_to_page(center, clamp=True)
        self.set_zoom(self.zoom * factor, center)
        if hit:
            p = self.page_to_view(*hit)
            self.horizontalScrollBar().setValue(int(self.horizontalScrollBar().value() + p.x() - self.viewport().width() / 2))
            self.verticalScrollBar().setValue(int(self.verticalScrollBar().value() + p.y() - self.viewport().height() / 2))

    def contextMenuEvent(self, e):
        hit = self.view_to_page(QPointF(e.pos()))
        self.contextMenu.emit(e.globalPos(), hit)

    def wheelEvent(self, e):
        if self.tool == "loupe" and e.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            steps = (e.angleDelta().y() or e.angleDelta().x()) / 120.0
            if steps:
                self.loupe_mag = max(1.5, min(8.0, round(self.loupe_mag * (1.25 ** steps) * 4) / 4))
                self._loupe_at = e.position()
                self._render_loupe()
            e.accept()
            return
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            steps = e.angleDelta().y() / 120.0
            if steps:
                self.zoom_by(1.12 ** steps, e.position())
            e.accept()
            return
        super().wheelEvent(e)

    def event(self, e):
        if e.type() == e.Type.Gesture:
            pinch = e.gesture(Qt.GestureType.PinchGesture)
            if pinch is not None:
                f = pinch.scaleFactor()
                if f and abs(f - 1) > 0.001:
                    self.zoom_by(f, QPointF(self.mapFromGlobal(pinch.centerPoint().toPoint())))
                return True
        return super().event(e)

    def keyPressEvent(self, e):
        key = e.key()
        mods = e.modifiers()
        vs = self.verticalScrollBar()
        if self._poly is not None:
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.finish_poly()
                return
            if key == Qt.Key.Key_Backspace:
                if len(self._poly[1]) > 1:
                    self._poly[1].pop()
                else:
                    self._poly = None
                self.viewport().update()
                return
            if key == Qt.Key.Key_Escape:
                self._poly = None
                self.viewport().update()
                return
        if e.matches(QKeySequence.StandardKey.Copy):
            self.copy_selection()
            return
        if e.matches(QKeySequence.StandardKey.SelectAll):
            self.select_all_on_page()
            return
        if key == Qt.Key.Key_Space and not e.isAutoRepeat() and self.tool != "hand":
            self._space_pan = True
            self._update_cursor()
            return
        if key in (Qt.Key.Key_PageDown,) or (key == Qt.Key.Key_Space and mods == Qt.KeyboardModifier.NoModifier):
            vs.setValue(vs.value() + int(self.viewport().height() * 0.9))
            return
        if key == Qt.Key.Key_PageUp:
            vs.setValue(vs.value() - int(self.viewport().height() * 0.9))
            return
        if key == Qt.Key.Key_Home and mods & Qt.KeyboardModifier.ControlModifier or key == Qt.Key.Key_Home:
            self.go_to_page(0)
            return
        if key == Qt.Key.Key_End:
            self.go_to_page(self.src.page_count - 1 if self.src else 0)
            return
        if key == Qt.Key.Key_Right and self.horizontalScrollBar().maximum() == 0:
            self.go_to_page(self._current + (2 if self.two_page else 1))
            return
        if key == Qt.Key.Key_Left and self.horizontalScrollBar().maximum() == 0:
            self.go_to_page(self._current - (2 if self.two_page else 1))
            return
        if key == Qt.Key.Key_Escape:
            self.clear_selection()
            if self.selected_annot:
                self.selected_annot = None
                self.annotSelected.emit(None)
                self.viewport().update()
            return
        super().keyPressEvent(e)

    def keyReleaseEvent(self, e):
        if e.key() == Qt.Key.Key_Space and not e.isAutoRepeat() and self._space_pan:
            self._space_pan = False
            self._update_cursor()
            return
        super().keyReleaseEvent(e)

    # --------------------------------------------------------------- helpers
    def set_search_hits(self, hits: dict[int, list], current: tuple[int, int] | None = None) -> None:
        self.search_hits = hits
        self.current_hit = current
        self.viewport().update()

    def grab_cursor_page_point(self):
        return self.view_to_page(QPointF(self.viewport().mapFromGlobal(QCursor.pos())))


def app_dpr() -> float:
    app = QApplication.instance()
    screen = app.primaryScreen() if app else None
    return screen.devicePixelRatio() if screen else 1.0
