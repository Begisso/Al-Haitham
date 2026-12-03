"""Diagram editor tab (Visio-style): shapes, glued connectors, text, pages; opens and saves .vsdx."""
from __future__ import annotations

import copy
import math
import os

from PySide6.QtCore import (QByteArray, QBuffer, QIODevice, QLineF, QMarginsF, QPointF, QRectF, QSize, QSizeF, Qt,
                            QTimer, Signal)
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QGuiApplication, QIcon, QImage, QKeySequence,
                           QPageSize, QPainter, QPainterPath, QPainterPathStroker, QPdfWriter, QPen, QPixmap,
                           QPolygonF, QUndoCommand, QUndoStack)
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame,
                               QGraphicsItem, QGraphicsPathItem, QGraphicsScene, QGraphicsTextItem, QGraphicsView,
                               QHBoxLayout, QInputDialog, QLabel, QListWidget, QListWidgetItem, QMenu, QMessageBox,
                               QSplitter, QTabBar, QToolButton, QVBoxLayout, QWidget)

from .. import settings
from ..core import vsdx
from ..core.jobs import run_with_progress
from ..ui import icons, theme
from ..ui.base_tab import BaseTab
from ..ui.dialogs import ColorButton, engine_config
from ..ui.ribbon import Ribbon, make_action

GRID = 9.0
PX_PER_PT = 96 / 72
KIND_LABELS = {"rect": "Rectangle", "roundrect": "Rounded", "ellipse": "Ellipse", "circle": "Circle",
               "diamond": "Decision", "parallelogram": "Data", "triangle": "Triangle", "hexagon": "Preparation",
               "pentagon": "Pentagon", "octagon": "Octagon", "star": "Star", "cylinder": "Database",
               "document": "Document", "blockarrow": "Arrow", "cloud": "Cloud", "text": "Text"}
PAGE_SIZES = {"Letter landscape": (792, 612), "Letter portrait": (612, 792), "A4 landscape": (842, 595),
              "A4 portrait": (595, 842), "A3 landscape": (1191, 842), "Tabloid": (1224, 792)}


def build_paths(s: vsdx.Shape) -> list[tuple[QPainterPath, bool, bool]]:
    out = []
    for sp in vsdx.shape_geometry(s):
        p = QPainterPath()
        w, h = s.w, s.h
        for cmd in sp.get("cmds", []):
            op = cmd[0]
            if op == "M":
                p.moveTo(cmd[1] * w, cmd[2] * h)
            elif op == "L":
                p.lineTo(cmd[1] * w, cmd[2] * h)
            elif op == "C":
                p.cubicTo(cmd[1] * w, cmd[2] * h, cmd[3] * w, cmd[4] * h, cmd[5] * w, cmd[6] * h)
            elif op == "Q":
                p.quadTo(cmd[1] * w, cmd[2] * h, cmd[3] * w, cmd[4] * h)
            elif op == "Z":
                p.closeSubpath()
        out.append((p, sp.get("fill", True), sp.get("line", True)))
    return out


def kind_icon(kind: str) -> QIcon:
    s = vsdx.Shape(id=0, kind=kind, w=40, h=28 if kind not in ("circle", "star", "octagon", "pentagon") else 34)
    pm = QPixmap(96, 80)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(2, 2)
    p.translate((48 - s.w) / 2, (40 - s.h) / 2)
    for path, fill, line in build_paths(s):
        p.setBrush(QColor("#d7f7ee") if fill else Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(theme.ACCENT).darker(140), 1.2) if line else Qt.PenStyle.NoPen)
        p.drawPath(path)
    if kind == "text":
        p.setPen(QColor("#888"))
        p.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        p.drawText(QRectF(0, 0, s.w, s.h), Qt.AlignmentFlag.AlignCenter, "Abc")
    p.end()
    return QIcon(pm)


def scene_font(family: str, size: float, bold=False, italic=False, device=None) -> QFont:
    """A font whose em is `size` scene units (points) on any paint device.

    Qt scales point sizes by the device DPI (96 on screen, 72 in PDF, 600+ on printers); the
    scene is measured in points, so the size is divided back out."""
    f = QFont(family or "Calibri")
    if device is not None:
        dpi = device.logicalDpiY()
    else:
        scr = QGuiApplication.primaryScreen()
        dpi = scr.logicalDotsPerInchY() if scr else 96.0
    f.setPointSizeF(max(0.5, size) * 72.0 / max(1.0, dpi))
    f.setBold(bold)
    f.setItalic(italic)
    return f


TEXT_FLAGS = {"left": Qt.AlignmentFlag.AlignLeft, "right": Qt.AlignmentFlag.AlignRight}
VTEXT_FLAGS = {"top": Qt.AlignmentFlag.AlignTop, "bottom": Qt.AlignmentFlag.AlignBottom}


def _pen(color, width, dash=False):
    if not color:
        return QPen(Qt.PenStyle.NoPen)
    pen = QPen(QColor(color), max(0.1, width))
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    if dash:
        pen.setStyle(Qt.PenStyle.DashLine)
    return pen


# ==========================================================================
# items
# ==========================================================================

class InlineText(QGraphicsTextItem):
    def __init__(self, parent, text, width, font, color, on_done):
        super().__init__(parent)
        self.on_done = on_done
        self.setPlainText(text)
        self.setFont(font)
        self.setDefaultTextColor(QColor(color))
        self.setTextWidth(max(30, width))
        opt = self.document().defaultTextOption()
        opt.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.document().setDefaultTextOption(opt)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextEditorInteraction)
        self._done = False

    def finish(self, text):
        if not self._done:
            self._done = True
            QTimer.singleShot(0, lambda: self.on_done(text))  # never remove the item inside its own handler

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self.finish(self.toPlainText())

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.finish(None)
            return
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.finish(self.toPlainText())
            return
        super().keyPressEvent(e)


class ShapeItem(QGraphicsItem):
    H = 5.0

    def __init__(self, shape: vsdx.Shape, ed: "DiagramEditor"):
        super().__init__()
        self.s = shape
        self.ed = ed
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsMovable | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable |
                      QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setAcceptHoverEvents(True)
        self._resize = None
        self._editing = None
        self._img = None
        self._text_br = QRectF()
        self.sync()

    def _text_flags(self) -> int:
        s = self.s
        return int(TEXT_FLAGS.get(s.align, Qt.AlignmentFlag.AlignHCenter) |
                   VTEXT_FLAGS.get(s.valign, Qt.AlignmentFlag.AlignVCenter) | Qt.TextFlag.TextWordWrap)

    def _text_box(self) -> QRectF:
        return QRectF(4, 2, max(1.0, self.s.w - 8), max(1.0, self.s.h - 4))

    def layout(self):
        """Recompute geometry that depends on size and text (text may overflow the shape, as in Visio)."""
        self.prepareGeometryChange()
        self.paths = build_paths(self.s)
        self._text_br = QRectF()
        if self.s.text:
            fm = QFontMetricsF(self.font())
            self._text_br = fm.boundingRect(self._text_box(), self._text_flags(), self.s.text)

    def sync(self):
        s = self.s
        self.layout()
        if s.image is not None:
            self._img = QImage.fromData(s.image)
        self.setPos(s.x, s.y)
        self.setTransformOriginPoint(s.w / 2, s.h / 2)
        self.setRotation(s.angle)
        self.setOpacity(s.opacity if s.opacity else 1.0)
        self.update()

    def boundingRect(self):
        m = max(self.H, self._handle_size() if self.scene() else self.H) + self.s.line_width
        r = QRectF(-m, -m, self.s.w + 2 * m, self.s.h + 2 * m)
        return r.united(self._text_br.adjusted(-2, -2, 2, 2)) if not self._text_br.isNull() else r

    def shape(self):
        p = QPainterPath()
        p.addRect(QRectF(0, 0, self.s.w, self.s.h))
        return p

    def font(self, device=None) -> QFont:
        s = self.s
        return scene_font(s.font, s.font_size, s.bold, s.italic, device)

    def paint(self, p: QPainter, _opt, _w=None):
        s = self.s
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._img is not None and not self._img.isNull():
            p.drawImage(QRectF(0, 0, s.w, s.h), self._img)
        else:
            for path, fill, line in self.paths:
                p.setBrush(QColor(s.fill) if (fill and s.fill) else Qt.BrushStyle.NoBrush)
                p.setPen(_pen(s.line, s.line_width, s.dash) if line else QPen(Qt.PenStyle.NoPen))
                p.drawPath(path)
        if s.text and self._editing is None:
            p.setFont(self.font(p.device()))
            p.setPen(QColor(s.font_color or "#000000"))
            p.drawText(self._text_box(), self._text_flags(), s.text)
        if self.isSelected():
            pen = QPen(QColor(theme.ACCENT), 0)
            pen.setStyle(Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(0, 0, s.w, s.h))
            if len(self.scene().selectedItems()) == 1:
                p.setPen(QPen(QColor(theme.ACCENT).darker(150), 0))
                p.setBrush(QColor("white"))
                k = self._handle_size()
                for pt in self._handles().values():
                    p.drawRect(QRectF(pt.x() - k / 2, pt.y() - k / 2, k, k))

    def _handle_size(self) -> float:
        v = self.scene().views()[0] if self.scene() and self.scene().views() else None
        scale = v.transform().m11() if v else 1.0
        return 7.0 / max(0.05, scale)

    def _handles(self) -> dict:
        w, h = self.s.w, self.s.h
        return {"tl": QPointF(0, 0), "t": QPointF(w / 2, 0), "tr": QPointF(w, 0), "r": QPointF(w, h / 2),
                "br": QPointF(w, h), "b": QPointF(w / 2, h), "bl": QPointF(0, h), "l": QPointF(0, h / 2)}

    def handle_at(self, pos: QPointF):
        if not self.isSelected() or len(self.scene().selectedItems()) != 1:
            return None
        k = self._handle_size()
        for name, pt in self._handles().items():
            if abs(pos.x() - pt.x()) <= k and abs(pos.y() - pt.y()) <= k:
                return name
        return None

    def hoverMoveEvent(self, e):
        h = self.handle_at(e.pos())
        cur = {"tl": Qt.CursorShape.SizeFDiagCursor, "br": Qt.CursorShape.SizeFDiagCursor,
               "tr": Qt.CursorShape.SizeBDiagCursor, "bl": Qt.CursorShape.SizeBDiagCursor,
               "t": Qt.CursorShape.SizeVerCursor, "b": Qt.CursorShape.SizeVerCursor,
               "l": Qt.CursorShape.SizeHorCursor, "r": Qt.CursorShape.SizeHorCursor}.get(h, Qt.CursorShape.SizeAllCursor)
        self.setCursor(cur)
        super().hoverMoveEvent(e)

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.ed.snap and self.ed.dragging:
            return QPointF(round(value.x() / GRID) * GRID, round(value.y() / GRID) * GRID)
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self.s.x, self.s.y = self.pos().x(), self.pos().y()
            self.ed.update_connectors(self.s.id)
        if change == QGraphicsItem.GraphicsItemChange.ItemSelectedHasChanged:
            self.update()
        return super().itemChange(change, value)

    def mousePressEvent(self, e):
        h = self.handle_at(e.pos()) if e.button() == Qt.MouseButton.LeftButton else None
        if h:
            self._resize = (h, QRectF(0, 0, self.s.w, self.s.h))
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._resize:
            h, r0 = self._resize
            r = QRectF(r0)
            pos = e.pos()
            if self.ed.snap:
                sp = self.mapToScene(pos)
                pos = self.mapFromScene(QPointF(round(sp.x() / GRID) * GRID, round(sp.y() / GRID) * GRID))
            if "l" in h:
                r.setLeft(min(pos.x(), r.right() - 4))
            if "r" in h:
                r.setRight(max(pos.x(), r.left() + 4))
            if "t" in h:
                r.setTop(min(pos.y(), r.bottom() - 4))
            if "b" in h:
                r.setBottom(max(pos.y(), r.top() + 4))
            if e.modifiers() & Qt.KeyboardModifier.ShiftModifier and r0.height() > 0:
                ratio = r0.width() / r0.height()
                if h in ("l", "r"):
                    r.setHeight(r.width() / ratio)
                else:
                    r.setWidth(r.height() * ratio)
            delta = self.mapToParent(r.topLeft()) - self.mapToParent(QPointF(0, 0))
            self.prepareGeometryChange()
            self.s.w, self.s.h = r.width(), r.height()
            self._resize = (h, r0.translated(-r.left(), -r.top()))  # the local origin moves with the top-left
            self.setPos(self.pos() + delta)
            self.layout()
            self.setTransformOriginPoint(self.s.w / 2, self.s.h / 2)
            self.ed.update_connectors(self.s.id)
            self.ed.selection_props()
            self.update()
            return
        self.ed.dragging = True
        try:
            super().mouseMoveEvent(e)
        finally:
            self.ed.dragging = False

    def mouseReleaseEvent(self, e):
        if self._resize:
            self._resize = None
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def mouseDoubleClickEvent(self, e):
        self.ed.edit_text(self)

    def start_edit(self):
        s = self.s
        self._editing = InlineText(self, s.text, s.w - 8, self.font(), s.font_color or "#000000", self._end_edit)
        br = self._editing.boundingRect()
        self._editing.setPos(4, max(0, (s.h - br.height()) / 2))
        self._editing.setFocus()
        cur = self._editing.textCursor()
        cur.select(cur.SelectionType.Document)
        self._editing.setTextCursor(cur)
        self.update()

    def _end_edit(self, text):
        ed = self._editing
        self._editing = None
        if ed is not None and ed.scene():
            ed.scene().removeItem(ed)
        if text is not None and text != self.s.text:
            self.ed.record("Edit text", lambda: setattr(self.s, "text", text))
        self.layout()
        self.update()


class ConnectorItem(QGraphicsPathItem):
    def __init__(self, conn: vsdx.Connector, ed: "DiagramEditor", reroute: bool = False):
        super().__init__()
        self.c = conn
        self.ed = ed
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setZValue(10000)
        self._drag_end = None
        self.pts: list = []
        self.update_geometry(reroute)

    def update_geometry(self, reroute: bool = True):
        """Rebuild the path. With reroute, glued ends move to the nearest side of their shapes."""
        c = self.c
        a = self.ed.items_by_id.get(c.begin) if c.begin is not None else None
        b = self.ed.items_by_id.get(c.end) if c.end is not None else None
        if not reroute or (a is None and b is None):
            self._build_path()
            return
        c.points = None
        ta = QPointF(c.x2, c.y2) if b is None else b.sceneBoundingRect().center()
        tb = QPointF(c.x1, c.y1) if a is None else a.sceneBoundingRect().center()
        if a is not None:
            p = glue_point(a, ta)
            c.x1, c.y1 = p.x(), p.y()
        if b is not None:
            p = glue_point(b, tb)
            c.x2, c.y2 = p.x(), p.y()
        self._build_path()

    def _build_path(self):
        c = self.c
        self.pts = [QPointF(*pt) for pt in vsdx.connector_points(c)]
        path = QPainterPath(self.pts[0])
        if c.style == "curved" and len(self.pts) == 2:
            p1, p2 = self.pts
            dx, dy = p2.x() - p1.x(), p2.y() - p1.y()
            if abs(dx) >= abs(dy):
                path.cubicTo(QPointF(p1.x() + dx / 2, p1.y()), QPointF(p1.x() + dx / 2, p2.y()), p2)
            else:
                path.cubicTo(QPointF(p1.x(), p1.y() + dy / 2), QPointF(p2.x(), p1.y() + dy / 2), p2)
        else:
            for pt in self.pts[1:]:
                path.lineTo(pt)
        self.prepareGeometryChange()
        self.setPath(path)

    def boundingRect(self):
        return super().boundingRect().adjusted(-12, -12, 12, 12)

    def shape(self):
        st = QPainterPathStroker()
        st.setWidth(max(8.0, self.c.line_width + 6))
        return st.createStroke(self.path())

    def _arrow(self, p: QPainter, tip: QPointF, frm: QPointF):
        ang = math.atan2(tip.y() - frm.y(), tip.x() - frm.x())
        size = 6 + self.c.line_width * 2
        left = QPointF(tip.x() - size * math.cos(ang - 0.42), tip.y() - size * math.sin(ang - 0.42))
        right = QPointF(tip.x() - size * math.cos(ang + 0.42), tip.y() - size * math.sin(ang + 0.42))
        p.setBrush(QColor(self.c.line or "#000000"))
        p.setPen(QPen(QColor(self.c.line or "#000000"), 0.8))
        p.drawPolygon(QPolygonF([tip, left, right]))

    def paint(self, p: QPainter, _opt, _w=None):
        c = self.c
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if self.isSelected():
            hl = QPen(QColor(19, 223, 168, 90), c.line_width + 6)
            hl.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(hl)
            p.drawPath(self.path())
        p.setPen(_pen(c.line or "#000000", c.line_width, c.dash))
        p.drawPath(self.path())
        path = self.path()
        if len(self.pts) >= 2:
            if c.arrow_end:
                frm = path.pointAtPercent(max(0.0, 1 - 8 / max(1, path.length()))) if c.style == "curved" else self.pts[-2]
                self._arrow(p, self.pts[-1], frm)
            if c.arrow_start:
                frm = path.pointAtPercent(min(1.0, 8 / max(1, path.length()))) if c.style == "curved" else self.pts[1]
                self._arrow(p, self.pts[0], frm)
        if c.text:
            mid = path.pointAtPercent(0.5)
            fm = QFontMetricsF(scene_font("Calibri", 10))
            f = scene_font("Calibri", 10, device=p.device())
            w = fm.horizontalAdvance(c.text) + 8
            r = QRectF(mid.x() - w / 2, mid.y() - fm.height() / 2 - 1, w, fm.height() + 2)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("white"))
            p.drawRect(r)
            p.setPen(QColor("#1a1a1a"))
            p.setFont(f)
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, c.text)
        if self.isSelected():
            p.setPen(QPen(QColor(theme.ACCENT).darker(150), 0))
            for pt, glued in ((self.pts[0], c.begin is not None), (self.pts[-1], c.end is not None)):
                p.setBrush(QColor(theme.ACCENT) if glued else QColor("white"))
                p.drawEllipse(pt, 4, 4)

    def mousePressEvent(self, e):
        if self.isSelected() and e.button() == Qt.MouseButton.LeftButton:
            for which, pt in (("begin", self.pts[0]), ("end", self.pts[-1])):
                if QLineF(pt, e.scenePos()).length() < 8:
                    self._drag_end = which
                    e.accept()
                    return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._drag_end:
            pos = e.scenePos()
            self.c.points = None
            if self._drag_end == "begin":
                self.c.begin, self.c.x1, self.c.y1 = None, pos.x(), pos.y()
            else:
                self.c.end, self.c.x2, self.c.y2 = None, pos.x(), pos.y()
            self.update_geometry()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._drag_end:
            target = self.ed.shape_at(e.scenePos())
            if target is not None:
                if self._drag_end == "begin":
                    self.c.begin = target.s.id
                else:
                    self.c.end = target.s.id
            self._drag_end = None
            self.update_geometry()
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def mouseDoubleClickEvent(self, e):
        text, ok = QInputDialog.getText(self.ed, "Connector label", "Text:", text=self.c.text)
        if ok:
            self.ed.record("Edit label", lambda: setattr(self.c, "text", text))
            self.update()


def glue_point(item: ShapeItem, toward: QPointF) -> QPointF:
    s = item.s
    cands = [QPointF(s.w / 2, 0), QPointF(s.w, s.h / 2), QPointF(s.w / 2, s.h), QPointF(0, s.h / 2)]
    pts = [item.mapToScene(c) for c in cands]
    return min(pts, key=lambda p: (p.x() - toward.x()) ** 2 + (p.y() - toward.y()) ** 2)


# ==========================================================================
# scene / view
# ==========================================================================

class DiagramView(QGraphicsView):
    zoomChanged = Signal(float)

    def __init__(self, ed: "DiagramEditor"):
        super().__init__(ed.scene)
        self.ed = ed
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing |
                            QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.SmartViewportUpdate)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAcceptDrops(True)
        self._press = None
        self._temp = None
        self.auto_fit = True   # keep fitting the page to the window until the user zooms
        self.scale(PX_PER_PT, PX_PER_PT)

    @property
    def zoom(self) -> float:
        return self.transform().m11() / PX_PER_PT

    def set_zoom(self, z: float):
        z = max(0.1, min(8.0, z))
        self.auto_fit = False
        f = z / self.zoom
        self.scale(f, f)
        self.ed.zoom_changed()
        self.zoomChanged.emit(z)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.auto_fit:
            self.fit_page()

    def fit_page(self):
        self.auto_fit = True
        pg = self.ed.page
        self.fitInView(QRectF(-20, -20, pg.width + 40, pg.height + 40), Qt.AspectRatioMode.KeepAspectRatio)
        self.ed.zoom_changed()
        self.zoomChanged.emit(self.zoom)

    def drawBackground(self, p: QPainter, rect: QRectF):
        c = theme.colors()
        p.fillRect(rect, QColor(c["canvas"]))
        pg = self.ed.page
        page = QRectF(0, 0, pg.width, pg.height)
        p.fillRect(page.translated(2, 3), QColor(0, 0, 0, 60))
        p.fillRect(page, QColor("white"))
        if self.ed.show_grid:
            pen = QPen(QColor("#e7eaee"), 0)
            p.setPen(pen)
            step = GRID * 2
            x = 0.0
            while x <= pg.width:
                p.drawLine(QPointF(x, 0), QPointF(x, pg.height))
                x += step
            y = 0.0
            while y <= pg.height:
                p.drawLine(QPointF(0, y), QPointF(pg.width, y))
                y += step

    def wheelEvent(self, e):
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.set_zoom(self.zoom * (1.15 ** (e.angleDelta().y() / 120)))
            return
        super().wheelEvent(e)

    def _snap(self, p: QPointF) -> QPointF:
        if self.ed.snap:
            return QPointF(round(p.x() / GRID) * GRID, round(p.y() / GRID) * GRID)
        return p

    def mousePressEvent(self, e):
        tool = self.ed.tool
        sp = self.mapToScene(e.position().toPoint())
        if e.button() == Qt.MouseButton.MiddleButton:
            self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
            fake = e.__class__(e.type(), e.position(), e.globalPosition(), Qt.MouseButton.LeftButton,
                               Qt.MouseButton.LeftButton, e.modifiers())
            super().mousePressEvent(fake)
            return
        if e.button() == Qt.MouseButton.LeftButton and tool != "pointer":
            self.ed.begin_change()
            if tool == "connector":
                start = self.ed.shape_at(sp)
                self._press = ("connector", sp, start)
            else:
                self._press = (tool, self._snap(sp), None)
            return
        if e.button() == Qt.MouseButton.LeftButton:
            self.ed.begin_change()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._press:
            sp = self.mapToScene(e.position().toPoint())
            kind, start, _ = self._press
            if self._temp is None:
                self._temp = QGraphicsPathItem()
                pen = QPen(QColor(theme.ACCENT), 0, Qt.PenStyle.DashLine)
                pen.setCosmetic(True)
                self._temp.setPen(pen)
                self._temp.setZValue(1e6)
                self.scene().addItem(self._temp)
            path = QPainterPath()
            if kind == "connector":
                path.moveTo(start)
                path.lineTo(sp)
            else:
                path.addRect(QRectF(start, self._snap(sp)).normalized())
            self._temp.setPath(path)
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self.dragMode() == QGraphicsView.DragMode.ScrollHandDrag and e.button() == Qt.MouseButton.MiddleButton:
            super().mouseReleaseEvent(e)
            self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
            return
        if self._press:
            sp = self.mapToScene(e.position().toPoint())
            kind, start, start_item = self._press
            self._press = None
            if self._temp is not None:
                self.scene().removeItem(self._temp)
                self._temp = None
            if kind == "connector":
                end_item = self.ed.shape_at(sp)
                if QLineF(start, sp).length() > 6 or (start_item and end_item and start_item is not end_item):
                    self.ed.add_connector(start, sp, start_item, end_item)
            elif kind.startswith("place:"):
                r = QRectF(start, self._snap(sp)).normalized()
                self.ed.add_shape(kind.split(":", 1)[1], r if r.width() > 8 and r.height() > 8 else None, start)
            elif kind == "text":
                self.ed.add_shape("text", None, start, edit=True)
            self.ed.end_change("Add")
            if not self.ed.sticky:
                self.ed.set_tool("pointer")
            return
        super().mouseReleaseEvent(e)
        if e.button() == Qt.MouseButton.LeftButton:
            self.ed.end_change("Move")

    def contextMenuEvent(self, e):
        sp = self.mapToScene(e.pos())
        it = self.itemAt(e.pos())
        if it is not None and not it.isSelected():
            self.scene().clearSelection()
            it.setSelected(True)
        self.ed.context_menu(e.globalPos(), sp)

    def keyPressEvent(self, e):
        if self.scene().focusItem() is not None and isinstance(self.scene().focusItem(), QGraphicsTextItem):
            return super().keyPressEvent(e)
        k = e.key()
        step = 10.0 if e.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1.0
        moves = {Qt.Key.Key_Left: (-step, 0), Qt.Key.Key_Right: (step, 0), Qt.Key.Key_Up: (0, -step),
                 Qt.Key.Key_Down: (0, step)}
        if k in moves and self.scene().selectedItems():
            self.ed.nudge(*moves[k])
            return
        if k in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.ed.delete_selected()
            return
        if k == Qt.Key.Key_Escape:
            self.ed.set_tool("pointer")
            self.scene().clearSelection()
            return
        if k == Qt.Key.Key_F2:
            sel = [i for i in self.scene().selectedItems() if isinstance(i, ShapeItem)]
            if sel:
                self.ed.edit_text(sel[0])
            return
        super().keyPressEvent(e)


# ==========================================================================
# undo
# ==========================================================================

class PageCommand(QUndoCommand):
    def __init__(self, ed, page: vsdx.Page, before: dict, after: dict, text: str):
        super().__init__(text)
        self.ed, self.page, self.before, self.after = ed, page, before, after
        self._first = True

    def redo(self):
        if self._first:
            self._first = False
            return
        self.ed.restore_page(self.page, self.after)

    def undo(self):
        self.ed.restore_page(self.page, self.before)


# ==========================================================================
# the editor tab
# ==========================================================================

class DiagramEditor(BaseTab):
    kind = "diagram"
    file_filter = "Visio drawing (*.vsdx)"
    default_ext = ".vsdx"

    def __init__(self, path: str | None = None, parent=None, suggested_name: str = "Drawing.vsdx"):
        super().__init__(parent)
        self.suggested_name = suggested_name
        self.diagram = vsdx.Diagram()
        self.page_index = 0
        self.items_by_id: dict[int, ShapeItem] = {}
        self.conn_items: list[ConnectorItem] = []
        self.snap = settings.get_bool("diagram/snap", True)
        self.show_grid = settings.get_bool("diagram/grid", True)
        self.tool = "pointer"
        self.sticky = False
        self._before = None
        self._clip = None
        self.undo_stack = QUndoStack(self)
        self._struct_dirty = False
        self.dragging = False
        self.undo_stack.cleanChanged.connect(lambda clean: self.set_modified(not clean or self._struct_dirty))
        self.scene = QGraphicsScene(self)
        self.scene.selectionChanged.connect(self.selection_props)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.addWidget(self._build_palette())
        self.view = DiagramView(self)
        split.addWidget(self.view)
        split.addWidget(self._build_props())
        split.setStretchFactor(1, 1)
        split.setSizes([150, 900, 230])
        lay.addWidget(split, 1)
        bottom = QFrame()
        bottom.setObjectName("panel")
        bl = QHBoxLayout(bottom)
        bl.setContentsMargins(4, 0, 4, 0)
        add = QToolButton()
        add.setIcon(icons.icon("plus"))
        add.setProperty("iconName", "plus")
        add.setToolTip("New page")
        add.clicked.connect(self.add_page)
        bl.addWidget(add)
        self.tabs = QTabBar()
        self.tabs.setDocumentMode(True)
        self.tabs.setExpanding(False)
        self.tabs.currentChanged.connect(lambda i: i >= 0 and self.show_page(i))
        self.tabs.tabBarDoubleClicked.connect(self.rename_page)
        self.tabs.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tabs.customContextMenuRequested.connect(self._tab_menu)
        bl.addWidget(self.tabs, 1)
        self.zoom_lbl = QLabel("100%")
        self.zoom_lbl.setObjectName("muted")
        bl.addWidget(self.zoom_lbl)
        self.view.zoomChanged.connect(lambda z: self.zoom_lbl.setText(f"{round(z * 100)}%"))
        lay.addWidget(bottom)
        self._build_ribbon()
        if path:
            self.load(path)
        self._rebuild_tabs()
        self.show_page(0)

    @property
    def page(self) -> vsdx.Page:
        return self.diagram.pages[self.page_index]

    # ------------------------------------------------------------------ IO
    def load(self, path: str):
        try:
            self.diagram = vsdx.read(path)
        except Exception as e:
            QMessageBox.critical(self, "Open drawing", f"This drawing could not be read:\n{e}")
            self.diagram = vsdx.Diagram()
            return
        if not self.diagram.pages:
            self.diagram.pages = [vsdx.Page()]
        self.path = path
        self.titleChanged.emit()

    def save_to(self, path: str) -> bool:
        ext = os.path.splitext(path)[1].lower()
        try:
            if ext == ".vsdx":
                vsdx.write(self.diagram, path)
            elif ext == ".png":
                self._export_png(path)
                return True
            elif ext == ".svg":
                self._export_svg(path)
                return True
            elif ext == ".pdf":
                self._export_pdf(path)
                return True
            else:
                vsdx.write(self.diagram, path)
        except PermissionError:
            QMessageBox.critical(self, "Save", "The file is open in another program or read-only.")
            return False
        except Exception as e:
            QMessageBox.critical(self, "Save", f"Could not save the drawing:\n{e}")
            return False
        self._struct_dirty = False
        self.undo_stack.setClean()
        self.set_modified(False)
        self.statusMessage.emit(f"Saved {os.path.basename(path)}")
        return True

    # --------------------------------------------------------------- pages
    def _rebuild_tabs(self):
        self.tabs.blockSignals(True)
        while self.tabs.count():
            self.tabs.removeTab(0)
        for p in self.diagram.pages:
            self.tabs.addTab(p.name)
        self.tabs.setCurrentIndex(self.page_index)
        self.tabs.blockSignals(False)

    def show_page(self, i: int):
        self.page_index = max(0, min(i, len(self.diagram.pages) - 1))
        self._rebuild_scene()
        if self.tabs.currentIndex() != self.page_index:
            self.tabs.blockSignals(True)
            self.tabs.setCurrentIndex(self.page_index)
            self.tabs.blockSignals(False)
        self.view.fit_page()

    def _rebuild_scene(self):
        self.scene.blockSignals(True)
        self.scene.clear()
        self.scene.blockSignals(False)
        self.items_by_id = {}
        self.conn_items = []
        pg = self.page
        self.scene.setSceneRect(QRectF(-400, -400, pg.width + 800, pg.height + 800))
        for z, s in enumerate(pg.shapes):
            it = ShapeItem(s, self)
            it.setZValue(z)
            self.scene.addItem(it)
            self.items_by_id[s.id] = it
        for c in pg.connectors:
            ci = ConnectorItem(c, self)
            self.scene.addItem(ci)
            self.conn_items.append(ci)
        self.selection_props()

    def restore_page(self, page: vsdx.Page, data: dict):
        idx = next((i for i, p in enumerate(self.diagram.pages) if p is page), None)
        if idx is None:
            return
        new = vsdx.page_from_dict(copy.deepcopy(data))
        page.name, page.width, page.height = new.name, new.width, new.height
        page.shapes, page.connectors = new.shapes, new.connectors
        if idx != self.page_index:
            self.page_index = idx
            self._rebuild_tabs()
        else:
            self.tabs.setTabText(idx, page.name)
        self._rebuild_scene()
        self.view.viewport().update()

    def add_page(self):
        n = len(self.diagram.pages) + 1
        names = {p.name for p in self.diagram.pages}
        while f"Page-{n}" in names:
            n += 1
        self.diagram.pages.append(vsdx.Page(name=f"Page-{n}", width=self.page.width, height=self.page.height))
        self.page_index = len(self.diagram.pages) - 1
        self._rebuild_tabs()
        self.show_page(self.page_index)
        self._struct_dirty = True
        self.set_modified(True)

    def rename_page(self, i=None):
        i = self.tabs.currentIndex() if i is None or i < 0 else i
        pg = self.diagram.pages[i]
        name, ok = QInputDialog.getText(self, "Rename page", "Name:", text=pg.name)
        if ok and name.strip():
            pg.name = name.strip()
            self.tabs.setTabText(i, pg.name)
            self._struct_dirty = True
        self.set_modified(True)

    def _tab_menu(self, pos):
        i = self.tabs.tabAt(pos)
        if i < 0:
            return
        m = QMenu(self)
        m.addAction("Rename…", lambda: self.rename_page(i))
        m.addAction("Duplicate", lambda: self._dup_page(i))
        a = m.addAction("Delete", lambda: self._del_page(i))
        a.setEnabled(len(self.diagram.pages) > 1)
        m.exec(self.tabs.mapToGlobal(pos))

    def _dup_page(self, i):
        d = copy.deepcopy(vsdx.page_to_dict(self.diagram.pages[i]))
        d["name"] = d["name"] + " (copy)"
        self.diagram.pages.insert(i + 1, vsdx.page_from_dict(d))
        self.page_index = i + 1
        self._rebuild_tabs()
        self.show_page(i + 1)
        self._struct_dirty = True
        self.set_modified(True)

    def _del_page(self, i):
        if len(self.diagram.pages) <= 1:
            return
        if QMessageBox.question(self, "Delete page", f"Delete “{self.diagram.pages[i].name}”? This cannot be undone.") \
                != QMessageBox.StandardButton.Yes:
            return
        self.diagram.pages.pop(i)
        self.undo_stack.clear()
        self.page_index = max(0, i - 1)
        self._rebuild_tabs()
        self.show_page(self.page_index)
        self._struct_dirty = True
        self.set_modified(True)

    def _page_size(self, w, h):
        self.begin_change()
        self.page.width, self.page.height = w, h
        self.end_change("Page size")
        self.scene.setSceneRect(QRectF(-400, -400, w + 800, h + 800))
        self.view.viewport().update()
        self.view.fit_page()

    # -------------------------------------------------------------- changes
    def begin_change(self):
        self._before = vsdx.page_to_dict(self.page)

    def end_change(self, text: str):
        if self._before is None:
            return
        after = vsdx.page_to_dict(self.page)
        if after != self._before:
            self.undo_stack.push(PageCommand(self, self.page, self._before, copy.deepcopy(after), text))
        self._before = None
        self.selection_props()

    def record(self, text: str, fn):
        """Apply fn as one undo step without disturbing a change that is already being recorded."""
        before = vsdx.page_to_dict(self.page)
        fn()
        after = vsdx.page_to_dict(self.page)
        if after != before:
            self.undo_stack.push(PageCommand(self, self.page, before, copy.deepcopy(after), text))
            if self._before is not None:
                self._before = copy.deepcopy(after)

    def zoom_changed(self):
        for it in self.selected_shapes():
            it.prepareGeometryChange()

    def update_connectors(self, shape_id):
        for ci in self.conn_items:
            if ci.c.begin == shape_id or ci.c.end == shape_id:
                ci.update_geometry()

    def shape_at(self, sp: QPointF):
        for it in self.scene.items(sp):
            if isinstance(it, ShapeItem):
                return it
        return None

    # ---------------------------------------------------------------- tools
    def set_tool(self, tool: str, sticky: bool = False):
        self.tool = tool
        self.sticky = sticky
        self.view.setDragMode(QGraphicsView.DragMode.RubberBandDrag if tool == "pointer"
                              else QGraphicsView.DragMode.NoDrag)
        self.view.viewport().setCursor(Qt.CursorShape.ArrowCursor if tool == "pointer" else Qt.CursorShape.CrossCursor)
        for t, a in self._tool_actions.items():
            a.blockSignals(True)
            a.setChecked(t == tool)
            a.blockSignals(False)
        if tool.startswith("place:"):
            self.statusMessage.emit("Click on the page to place the shape, or drag to size it.")
        elif tool == "connector":
            self.statusMessage.emit("Drag from one shape to another to connect them.")
        elif tool == "text":
            self.statusMessage.emit("Click where the text should go.")
        self.view.setFocus()

    def add_shape(self, kind: str, rect: QRectF | None, at: QPointF, edit: bool = False, text: str = ""):
        pg = self.page
        if rect is None:
            w, h = (100.0, 60.0) if kind not in ("circle", "star", "octagon", "pentagon") else (72.0, 72.0)
            if kind == "text":
                w, h = 120.0, 30.0
            rect = QRectF(at.x() - w / 2, at.y() - h / 2, w, h)
            if self.snap:
                rect.moveTo(round(rect.x() / GRID) * GRID, round(rect.y() / GRID) * GRID)
        s = vsdx.Shape(id=pg.next_id(), kind=kind, x=rect.x(), y=rect.y(), w=rect.width(), h=rect.height(), text=text)
        if kind == "text":
            s.fill, s.line = None, None
        else:
            s.fill, s.line = "#DDF5EE", "#1E6B57"
        pg.shapes.append(s)
        it = ShapeItem(s, self)
        it.setZValue(len(pg.shapes))
        self.scene.addItem(it)
        self.items_by_id[s.id] = it
        self.scene.clearSelection()
        it.setSelected(True)
        if edit:
            it.start_edit()
        return it

    def add_image(self, img: QImage, at: QPointF | None = None):
        if img.isNull():
            return
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        pg = self.page
        scale = min(1.0, (pg.width * 0.6) / max(1, img.width()), (pg.height * 0.6) / max(1, img.height()))
        w, h = img.width() * scale * 0.75, img.height() * scale * 0.75
        c = at or self.view.mapToScene(self.view.viewport().rect().center())
        self.begin_change()
        s = vsdx.Shape(id=pg.next_id(), kind="rect", x=c.x() - w / 2, y=c.y() - h / 2, w=w, h=h, fill=None, line=None,
                       image=bytes(ba.data()), image_ext="png")
        pg.shapes.append(s)
        it = ShapeItem(s, self)
        it.setZValue(len(pg.shapes))
        self.scene.addItem(it)
        self.items_by_id[s.id] = it
        self.end_change("Insert picture")

    def add_connector(self, p1: QPointF, p2: QPointF, a: ShapeItem | None, b: ShapeItem | None):
        pg = self.page
        style = self.conn_style.currentData() if hasattr(self, "conn_style") else "elbow"
        c = vsdx.Connector(id=pg.next_id(), begin=a.s.id if a else None, end=b.s.id if b else None,
                           x1=p1.x(), y1=p1.y(), x2=p2.x(), y2=p2.y(), style=style or "elbow")
        pg.connectors.append(c)
        ci = ConnectorItem(c, self, reroute=True)
        self.scene.addItem(ci)
        self.conn_items.append(ci)
        self.scene.clearSelection()
        ci.setSelected(True)

    def edit_text(self, item: ShapeItem):
        item.start_edit()

    def selected_shapes(self) -> list[ShapeItem]:
        return [i for i in self.scene.selectedItems() if isinstance(i, ShapeItem)]

    def selected_connectors(self) -> list[ConnectorItem]:
        return [i for i in self.scene.selectedItems() if isinstance(i, ConnectorItem)]

    def delete_selected(self):
        shapes = self.selected_shapes()
        conns = self.selected_connectors()
        if not shapes and not conns:
            return
        self.begin_change()
        ids = {s.s.id for s in shapes}
        pg = self.page
        pg.shapes = [s for s in pg.shapes if s.id not in ids]
        cids = {c.c.id for c in conns}
        for c in pg.connectors:  # connectors glued to deleted shapes stay, unglued
            if c.begin in ids:
                c.begin = None
            if c.end in ids:
                c.end = None
        pg.connectors = [c for c in pg.connectors if c.id not in cids]
        self.end_change("Delete")
        self._rebuild_scene()

    def nudge(self, dx, dy):
        self.begin_change()
        for it in self.selected_shapes():
            it.setPos(it.pos() + QPointF(dx, dy))
        self.end_change("Move")

    def _text_focus(self):
        it = self.scene.focusItem()
        return it if isinstance(it, InlineText) else None

    def _text_clip(self, op: str) -> bool:
        """Route clipboard keys to the inline text editor while a shape's text is being edited."""
        t = self._text_focus()
        if t is None:
            return False
        cur = t.textCursor()
        cb = QGuiApplication.clipboard()
        if op in ("copy", "cut") and cur.hasSelection():
            cb.setText(cur.selectedText().replace(chr(0x2029), chr(10)))
            if op == "cut":
                cur.removeSelectedText()
        elif op == "paste":
            cur.insertText(cb.text())
        elif op == "all":
            cur.select(cur.SelectionType.Document)
        t.setTextCursor(cur)
        return True

    def select_all(self):
        if self._text_clip("all"):
            return
        for it in self.scene.items():
            if isinstance(it, (ShapeItem, ConnectorItem)):
                it.setSelected(True)

    def copy(self, cut=False):
        if self._text_clip("cut" if cut else "copy"):
            return
        shapes = [copy.deepcopy(vsdx.page_to_dict(vsdx.Page(shapes=[i.s]))["shapes"][0]) for i in self.selected_shapes()]
        ids = {d["id"] for d in shapes}
        conns = [copy.deepcopy(vsdx.page_to_dict(vsdx.Page(connectors=[c.c]))["connectors"][0])
                 for c in self.selected_connectors()]
        for c in self.page.connectors:  # include connectors between copied shapes
            if c.begin in ids and c.end in ids and all(d["id"] != c.id for d in conns):
                conns.append(copy.deepcopy(vsdx.page_to_dict(vsdx.Page(connectors=[c]))["connectors"][0]))
        if not shapes and not conns:
            return
        self._clip = (shapes, conns)
        QGuiApplication.clipboard().setText("\n".join(d.get("text", "") for d in shapes if d.get("text")))
        if cut:
            self.delete_selected()

    def paste(self, offset=18.0):
        if self._text_clip("paste"):
            return
        cb = QGuiApplication.clipboard()
        if cb.mimeData().hasImage() and not self._clip:
            self.add_image(QImage(cb.image()))
            return
        if not self._clip:
            text = cb.text()
            if text:
                self.begin_change()
                c = self.view.mapToScene(self.view.viewport().rect().center())
                self.add_shape("text", None, c, text=text)
                self.end_change("Paste")
            return
        shapes, conns = copy.deepcopy(self._clip)
        pg = self.page
        self.begin_change()
        idmap = {}
        nid = pg.next_id()
        for d in shapes:
            idmap[d["id"]] = nid
            d["id"] = nid
            d["x"] += offset
            d["y"] += offset
            nid += 1
            pg.shapes.append(vsdx.Shape(**d))
        for d in conns:
            d["id"] = nid
            nid += 1
            d["begin"] = idmap.get(d["begin"])
            d["end"] = idmap.get(d["end"])
            d["x1"] += offset
            d["y1"] += offset
            d["x2"] += offset
            d["y2"] += offset
            pg.connectors.append(vsdx.Connector(**d))
        self.end_change("Paste")
        self._rebuild_scene()
        for old, new in idmap.items():
            if new in self.items_by_id:
                self.items_by_id[new].setSelected(True)
        self._clip = (shapes, conns)  # already offset and re-numbered: the next paste cascades

    def duplicate(self):
        self.copy()
        self.paste()

    def order(self, front: bool):
        sel = {i.s.id for i in self.selected_shapes()}
        if not sel:
            return
        self.begin_change()
        pg = self.page
        picked = [s for s in pg.shapes if s.id in sel]
        rest = [s for s in pg.shapes if s.id not in sel]
        pg.shapes = rest + picked if front else picked + rest
        self.end_change("Bring to front" if front else "Send to back")
        self._rebuild_scene()
        for i in sel:
            self.items_by_id[i].setSelected(True)

    def align(self, how: str):
        items = self.selected_shapes()
        if len(items) < 2:
            self.statusMessage.emit("Select two or more shapes to align.")
            return
        self.begin_change()
        rects = [QRectF(i.s.x, i.s.y, i.s.w, i.s.h) for i in items]
        left = min(r.left() for r in rects)
        right = max(r.right() for r in rects)
        top = min(r.top() for r in rects)
        bottom = max(r.bottom() for r in rects)
        if how in ("hdist", "vdist") and len(items) > 2:
            horizontal = how == "hdist"
            items.sort(key=lambda i: i.s.x if horizontal else i.s.y)
            total = sum(i.s.w if horizontal else i.s.h for i in items)
            span = (right - left) if horizontal else (bottom - top)
            gap = (span - total) / (len(items) - 1)
            pos = left if horizontal else top
            for i in items:
                if horizontal:
                    i.setPos(pos, i.s.y)
                    pos += i.s.w + gap
                else:
                    i.setPos(i.s.x, pos)
                    pos += i.s.h + gap
        else:
            for i in items:
                x, y = i.s.x, i.s.y
                if how == "left":
                    x = left
                elif how == "center":
                    x = (left + right) / 2 - i.s.w / 2
                elif how == "right":
                    x = right - i.s.w
                elif how == "top":
                    y = top
                elif how == "middle":
                    y = (top + bottom) / 2 - i.s.h / 2
                elif how == "bottom":
                    y = bottom - i.s.h
                i.setPos(x, y)
        self.end_change("Align")

    def context_menu(self, gpos, sp):
        m = QMenu(self)
        has = bool(self.scene.selectedItems())
        shapes = self.selected_shapes()
        if shapes:
            m.addAction(icons.icon("edittext"), "Edit text", lambda: self.edit_text(shapes[0]))
        for text, ic, slot, en in (("Cut", "cut", lambda: self.copy(True), has), ("Copy", "copy", self.copy, has),
                                   ("Paste", "paste", self.paste, True), ("Duplicate", "duplicate", self.duplicate, has),
                                   ("Delete", "trash", self.delete_selected, has)):
            a = m.addAction(icons.icon(ic), text, slot)
            a.setEnabled(en)
        if shapes:
            m.addSeparator()
            m.addAction(icons.icon("front"), "Bring to front", lambda: self.order(True))
            m.addAction(icons.icon("back"), "Send to back", lambda: self.order(False))
        m.addSeparator()
        m.addAction(icons.icon("select"), "Select all", self.select_all)
        m.exec(gpos)

    # --------------------------------------------------------------- palette
    def _build_palette(self) -> QWidget:
        w = QWidget()
        w.setObjectName("panel")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        cap = QLabel("SHAPES")
        cap.setObjectName("sectionTitle")
        lay.addWidget(cap)
        self.palette = QListWidget()
        self.palette.setViewMode(QListWidget.ViewMode.IconMode)
        self.palette.setIconSize(QSize(48, 40))
        self.palette.setGridSize(QSize(64, 66))
        self.palette.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.palette.setMovement(QListWidget.Movement.Static)
        self.palette.setWordWrap(True)
        for kind in vsdx.SHAPE_KINDS:
            it = QListWidgetItem(kind_icon(kind), KIND_LABELS.get(kind, kind))
            it.setData(Qt.ItemDataRole.UserRole, kind)
            it.setToolTip(f"{KIND_LABELS.get(kind, kind)} – click, then click on the page (double-click adds it)")
            self.palette.addItem(it)
        self.palette.itemClicked.connect(lambda it: self.set_tool("place:" + it.data(Qt.ItemDataRole.UserRole)))
        self.palette.itemDoubleClicked.connect(self._palette_add)
        lay.addWidget(self.palette)
        return w

    def _palette_add(self, it):
        self.begin_change()
        c = self.view.mapToScene(self.view.viewport().rect().center())
        self.add_shape(it.data(Qt.ItemDataRole.UserRole), None, c)
        self.end_change("Add shape")
        self.set_tool("pointer")

    # ------------------------------------------------------------ properties
    def _build_props(self) -> QWidget:
        w = QWidget()
        w.setObjectName("panel")
        w.setMinimumWidth(210)
        lay = QVBoxLayout(w)
        lay.setContentsMargins(8, 6, 8, 6)
        cap = QLabel("PROPERTIES")
        cap.setObjectName("sectionTitle")
        lay.addWidget(cap)
        self.props_hint = QLabel("Select a shape or connector.")
        self.props_hint.setObjectName("muted")
        self.props_hint.setWordWrap(True)
        lay.addWidget(self.props_hint)
        self.props = QWidget()
        f = QFormLayout(self.props)
        f.setContentsMargins(0, 0, 0, 0)
        self.p_fill = ColorButton("#DDF5EE", allow_none=True)
        self.p_line = ColorButton("#1E6B57", allow_none=True)
        self.p_width = QDoubleSpinBox()
        self.p_width.setRange(0, 20)
        self.p_width.setSingleStep(0.25)
        self.p_dash = QCheckBox("Dashed")
        self.p_text = ColorButton("#1A1A1A")
        self.p_size = QDoubleSpinBox()
        self.p_size.setRange(4, 144)
        self.p_bold = QCheckBox("Bold")
        self.p_italic = QCheckBox("Italic")
        self.p_align = QComboBox()
        for a in ("left", "center", "right"):
            self.p_align.addItem(a.capitalize(), a)
        self.p_x, self.p_y, self.p_w, self.p_h, self.p_angle = (QDoubleSpinBox() for _ in range(5))
        for sb in (self.p_x, self.p_y):
            sb.setRange(-10000, 10000)
        for sb in (self.p_w, self.p_h):
            sb.setRange(1, 10000)
        self.p_angle.setRange(-360, 360)
        for sb in (self.p_x, self.p_y, self.p_w, self.p_h, self.p_angle):
            sb.setDecimals(1)
            sb.setSuffix(" pt" if sb is not self.p_angle else "°")
        self.p_style = QComboBox()
        for code, name in (("straight", "Straight"), ("elbow", "Right angle"), ("curved", "Curved")):
            self.p_style.addItem(name, code)
        self.p_arrow_s = QCheckBox("Arrow at start")
        self.p_arrow_e = QCheckBox("Arrow at end")
        self._rows = {}
        for label, wdg, key in (("Fill", self.p_fill, "shape"), ("Line", self.p_line, "both"),
                                ("Line width", self.p_width, "both"), ("", self.p_dash, "both"),
                                ("Text colour", self.p_text, "shape"), ("Font size", self.p_size, "shape"),
                                ("", self.p_bold, "shape"), ("", self.p_italic, "shape"), ("Align", self.p_align, "shape"),
                                ("X", self.p_x, "shape"), ("Y", self.p_y, "shape"), ("Width", self.p_w, "shape"),
                                ("Height", self.p_h, "shape"), ("Rotation", self.p_angle, "shape"),
                                ("Route", self.p_style, "conn"), ("", self.p_arrow_s, "conn"), ("", self.p_arrow_e, "conn")):
            f.addRow(label, wdg)
            self._rows[wdg] = key
        lay.addWidget(self.props)
        lay.addStretch(1)
        self.p_fill.colorChanged.connect(lambda c: self._set_prop("fill", c.name().upper() if c.isValid() else None))
        self.p_line.colorChanged.connect(lambda c: self._set_prop("line", c.name().upper() if c.isValid() else None))
        self.p_text.colorChanged.connect(lambda c: self._set_prop("font_color", c.name().upper() if c.isValid() else "#000000"))
        self.p_width.valueChanged.connect(lambda v: self._set_prop("line_width", v))
        self.p_dash.toggled.connect(lambda v: self._set_prop("dash", v))
        self.p_size.valueChanged.connect(lambda v: self._set_prop("font_size", v))
        self.p_bold.toggled.connect(lambda v: self._set_prop("bold", v))
        self.p_italic.toggled.connect(lambda v: self._set_prop("italic", v))
        self.p_align.activated.connect(lambda _i: self._set_prop("align", self.p_align.currentData()))
        for sb, key in ((self.p_x, "x"), (self.p_y, "y"), (self.p_w, "w"), (self.p_h, "h"), (self.p_angle, "angle")):
            sb.editingFinished.connect(lambda sb=sb, key=key: self._set_prop(key, sb.value()))
        self.p_style.activated.connect(lambda _i: self._set_prop("style", self.p_style.currentData()))
        self.p_arrow_s.toggled.connect(lambda v: self._set_prop("arrow_start", v))
        self.p_arrow_e.toggled.connect(lambda v: self._set_prop("arrow_end", v))
        self._loading = False
        return w

    def selection_props(self):
        if not hasattr(self, "props"):
            return
        shapes = self.selected_shapes()
        conns = self.selected_connectors()
        self._loading = True
        form = self.props.layout()
        for wdg, key in self._rows.items():
            vis = (key == "shape" and bool(shapes)) or (key == "conn" and bool(conns) and not shapes) or \
                  (key == "both" and bool(shapes or conns))
            form.setRowVisible(wdg, vis)
        self.props.setVisible(bool(shapes or conns))
        self.props_hint.setVisible(not (shapes or conns))
        if shapes:
            s = shapes[0].s
            self.p_fill.set_color(s.fill)
            self.p_line.set_color(s.line)
            self.p_width.setValue(s.line_width)
            self.p_dash.setChecked(s.dash)
            self.p_text.set_color(s.font_color or "#000000")
            self.p_size.setValue(s.font_size)
            self.p_bold.setChecked(s.bold)
            self.p_italic.setChecked(s.italic)
            self.p_align.setCurrentIndex(max(0, self.p_align.findData(s.align)))
            self.p_x.setValue(s.x)
            self.p_y.setValue(s.y)
            self.p_w.setValue(s.w)
            self.p_h.setValue(s.h)
            self.p_angle.setValue(s.angle)
        elif conns:
            c = conns[0].c
            self.p_line.set_color(c.line)
            self.p_width.setValue(c.line_width)
            self.p_dash.setChecked(c.dash)
            self.p_style.setCurrentIndex(max(0, self.p_style.findData(c.style)))
            self.p_arrow_s.setChecked(c.arrow_start)
            self.p_arrow_e.setChecked(c.arrow_end)
        self._loading = False

    def _set_prop(self, key: str, value):
        if self._loading:
            return
        shapes = self.selected_shapes()
        conns = self.selected_connectors()
        if not shapes and not conns:
            return
        self.begin_change()
        for it in shapes:
            if hasattr(it.s, key):
                setattr(it.s, key, value)
                it.sync()
        for it in shapes:
            self.update_connectors(it.s.id)
        for ci in conns:
            if key in ("line", "line_width", "dash", "style", "arrow_start", "arrow_end"):
                setattr(ci.c, key, value if not (key == "line" and value is None) else "#000000")
                if key == "style":
                    ci.c.points = None
            ci.update_geometry()
            ci.update()
        self.end_change("Format")

    # ---------------------------------------------------------------- ribbon
    def _act(self, text, icon_name=None, slot=None, shortcut=None, checkable=False, tip=None):
        a = make_action(self, text, icon_name, slot, shortcut, checkable, tip)
        if shortcut:
            self.addAction(a)
        return a

    def _build_ribbon(self):
        r = Ribbon()
        self.ribbon_widget = r
        self._tool_actions = {}
        home = r.page("Home")
        g = home.group("Clipboard")
        g.big(self._act("Paste", "paste", self.paste))
        g.small(self._act("Cut", "cut", lambda: self.copy(True)))
        g.small(self._act("Copy", "copy", self.copy))
        g.small(self._act("Duplicate", "duplicate", self.duplicate, "Ctrl+D"))
        g = home.group("Tools")
        for tool, text, ic, sc in (("pointer", "Pointer", "pointer", None), ("connector", "Connector", "connector", None),
                                   ("text", "Text", "text", None)):
            a = self._act(text, ic, None, sc, True)
            a.triggered.connect(lambda _=False, t=tool: self.set_tool(t, sticky=(t == "connector")))
            self._tool_actions[tool] = a
            g.big(a)
        g = home.group("Connector")
        self.conn_style = QComboBox()
        for code, name in (("elbow", "Right angle"), ("straight", "Straight"), ("curved", "Curved")):
            self.conn_style.addItem(name, code)
        g.widget(self.conn_style)
        g = home.group("Arrange")
        g.small(self._act("Bring to front", "front", lambda: self.order(True)))
        g.small(self._act("Send to back", "back", lambda: self.order(False)))
        g.small(self._act("Delete", "trash", self.delete_selected))
        align = QMenu(self)
        for how, label in (("left", "Align left"), ("center", "Align center"), ("right", "Align right"),
                           ("top", "Align top"), ("middle", "Align middle"), ("bottom", "Align bottom"),
                           ("hdist", "Distribute horizontally"), ("vdist", "Distribute vertically")):
            align.addAction(label, lambda h=how: self.align(h))
        g.big(self._act("Align", "align-shapes"), align, split=False)
        g = home.group("View")
        a_grid = self._act("Grid", "grid", self._toggle_grid, checkable=True)
        a_grid.setChecked(self.show_grid)
        a_snap = self._act("Snap", "grid", self._toggle_snap, checkable=True)
        a_snap.setChecked(self.snap)
        g.small(a_grid)
        g.small(a_snap)
        g.small(self._act("Fit page", "fitpage", self.view.fit_page))

        ins = r.page("Insert")
        g = ins.group("Illustrations")
        g.big(self._act("Picture", "image", self._insert_picture))
        g.big(self._act("Text box", "textbox", lambda: self.set_tool("text")))
        g = ins.group("Pages")
        g.big(self._act("New page", "pageadd", self.add_page))
        sizes = QMenu(self)
        for name, (w, h) in PAGE_SIZES.items():
            sizes.addAction(name, lambda w=w, h=h: self._page_size(w, h))
        g.big(self._act("Page size", "page"), sizes, split=False)

        rv = r.page("Review")
        g = rv.group("AI translator (online)")
        g.big(self._act("Translate page", "translate", self.translate_document,
                        tip="Translate all text into a new page"))
        g.big(self._act("Translator panel", "globe", self.translatorRequested.emit))
        g = rv.group("Export")
        g.big(self._act("PDF", "pdf", lambda: self._export("pdf")))
        g.big(self._act("PNG", "image", lambda: self._export("png")))
        g.big(self._act("SVG", "export", lambda: self._export("svg")))
        self._tool_actions["pointer"].setChecked(True)
        for seq, fn in ((QKeySequence.StandardKey.Copy, self.copy), (QKeySequence.StandardKey.Paste, self.paste),
                        (QKeySequence.StandardKey.Cut, lambda: self.copy(True)),
                        (QKeySequence.StandardKey.SelectAll, self.select_all)):
            a = make_action(self, "", None, fn)
            a.setShortcut(QKeySequence(seq))
            a.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            self.view.addAction(a)

    def _toggle_grid(self, on):
        self.show_grid = on
        settings.set("diagram/grid", on)
        self.view.viewport().update()

    def _toggle_snap(self, on):
        self.snap = on
        settings.set("diagram/snap", on)

    def _insert_picture(self):
        path, _ = QFileDialog.getOpenFileName(self, "Insert picture", "",
                                              "Images (*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff *.webp)")
        if path:
            self.add_image(QImage(path))

    # ---------------------------------------------------------------- export
    def _render(self, painter: QPainter, target: QRectF):
        sel = self.scene.selectedItems()
        self.scene.clearSelection()
        pg = self.page
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.scene.render(painter, target, QRectF(0, 0, pg.width, pg.height))
        for it in sel:
            it.setSelected(True)

    def _export_png(self, path: str, scale: float = 3.0):
        pg = self.page
        img = QImage(int(pg.width * scale), int(pg.height * scale), QImage.Format.Format_ARGB32)
        img.fill(QColor("white"))
        p = QPainter(img)
        self._render(p, QRectF(0, 0, img.width(), img.height()))
        p.end()
        img.save(path)

    def _export_svg(self, path: str):
        from PySide6.QtSvg import QSvgGenerator
        pg = self.page
        gen = QSvgGenerator()
        gen.setFileName(path)
        gen.setSize(QSize(int(pg.width), int(pg.height)))
        gen.setViewBox(QRectF(0, 0, pg.width, pg.height))
        gen.setTitle(pg.name)
        p = QPainter(gen)
        self._render(p, QRectF(0, 0, pg.width, pg.height))
        p.end()

    def _export_pdf(self, path: str, pages=None):
        w = QPdfWriter(path)
        w.setResolution(72)
        first = True
        p = None
        current = self.page_index
        for i in (pages if pages is not None else range(len(self.diagram.pages))):
            pg = self.diagram.pages[i]
            w.setPageSize(QPageSize(QSizeF(pg.width, pg.height), QPageSize.Unit.Point))
            w.setPageMargins(QMarginsF(0, 0, 0, 0))
            if first:
                p = QPainter(w)
                first = False
            else:
                w.newPage()
            if i != self.page_index:
                self.page_index = i
                self._rebuild_scene()
            self._render(p, QRectF(0, 0, pg.width, pg.height))
        if p is not None:
            p.end()
        if self.page_index != current:
            self.page_index = current
            self._rebuild_scene()

    def _export(self, fmt: str):
        from ..ui.dialogs import save_file_dialog
        base = os.path.splitext(self.path or os.path.join(os.path.expanduser("~"), "Documents", self.suggested_name))[0]
        filters = {"pdf": "PDF document (*.pdf)", "png": "PNG image (*.png)", "svg": "SVG image (*.svg)"}
        path = save_file_dialog(self, f"Export as {fmt.upper()}", f"{base}.{fmt}", filters[fmt])
        if not path:
            return
        try:
            {"pdf": self._export_pdf, "png": self._export_png, "svg": self._export_svg}[fmt](path)
        except Exception as e:
            QMessageBox.critical(self, "Export", str(e))
            return
        self.statusMessage.emit(f"Exported {os.path.basename(path)}")
        if fmt == "pdf" and QMessageBox.question(self, "Export", "Exported. Open the PDF?") == QMessageBox.StandardButton.Yes:
            self.openRequested.emit(path)

    def print_document(self):
        from PySide6.QtPrintSupport import QPrintDialog, QPrinter
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        from PySide6.QtGui import QPageLayout
        if self.page.width > self.page.height:
            printer.setPageOrientation(QPageLayout.Orientation.Landscape)
        if QPrintDialog(printer, self).exec() != QPrintDialog.DialogCode.Accepted:
            return
        current = self.page_index
        p = QPainter(printer)
        for i, pg in enumerate(self.diagram.pages):
            if i:
                printer.newPage()
            if i != self.page_index:
                self.page_index = i
                self._rebuild_scene()
            vp = p.viewport()
            s = min(vp.width() / pg.width, vp.height() / pg.height)
            self._render(p, QRectF(0, 0, pg.width * s, pg.height * s))
        p.end()
        if self.page_index != current:
            self.page_index = current
            self._rebuild_scene()

    # ---------------------------------------------------------------- common
    def undo(self):
        t = self._text_focus()
        if t is not None:
            t.document().undo()
        else:
            self.undo_stack.undo()

    def redo(self):
        t = self._text_focus()
        if t is not None:
            t.document().redo()
        else:
            self.undo_stack.redo()

    def selected_text(self) -> str:
        return "\n".join(i.s.text for i in self.selected_shapes() if i.s.text)

    def insert_text(self, text: str):
        shapes = self.selected_shapes()
        self.begin_change()
        if shapes:
            shapes[0].s.text = text
            shapes[0].sync()
        else:
            c = self.view.mapToScene(self.view.viewport().rect().center())
            self.add_shape("text", None, c, text=text)
        self.end_change("Insert text")

    def shutdown(self):
        # QUndoStack's destructor clears the stack and emits cleanChanged into a half-destroyed tab.
        try:
            self.undo_stack.cleanChanged.disconnect()
        except (RuntimeError, TypeError):
            pass
        super().shutdown()

    def activated(self):
        self.view.setFocus()

    def translate_document(self):
        from ..core.translate import LANG_NAMES, is_online
        from ..ui.translate_panel import TranslateDocDialog
        dlg = TranslateDocDialog(1, "vsdx", self)
        dlg.range.setEnabled(False)
        dlg.out_pdf.setText("A translated copy of this page")
        dlg.out_docx.hide()
        dlg.out_txt.hide()
        dlg.cover.setEnabled(False)
        if not dlg.exec():
            return
        if not is_online(3.0):
            QMessageBox.warning(self, "Translate", "The translator needs an internet connection.")
            return
        cfg = engine_config()
        cfg["engine"] = dlg.engine.currentData()
        target, source = dlg.dst.currentData(), dlg.src.currentData()
        settings.set("translate/target", target)
        pg = self.page
        refs, texts = [], []
        for s in pg.shapes:
            if s.text.strip():
                refs.append(("s", s.id))
                texts.append(s.text.replace("\n", " "))
        for c in pg.connectors:
            if c.text.strip():
                refs.append(("c", c.id))
                texts.append(c.text)
        if not texts:
            QMessageBox.information(self, "Translate", "There is no text on this page.")
            return
        lang = LANG_NAMES.get(target, target)

        def done(result):
            d = copy.deepcopy(vsdx.page_to_dict(pg))
            d["name"] = f"{pg.name} ({lang})"
            tr = dict(zip(refs, result))
            for s in d["shapes"]:
                if ("s", s["id"]) in tr and tr[("s", s["id"])]:
                    s["text"] = tr[("s", s["id"])]
            for c in d["connectors"]:
                if ("c", c["id"]) in tr and tr[("c", c["id"])]:
                    c["text"] = tr[("c", c["id"])]
            self.diagram.pages.append(vsdx.page_from_dict(d))
            self.page_index = len(self.diagram.pages) - 1
            self._rebuild_tabs()
            self.show_page(self.page_index)
            self._struct_dirty = True
        self.set_modified(True)
        run_with_progress(self, "Translating", "translate_text_document",
                          {"pages_text": texts, "target": target, "source": source, "engine_cfg": cfg}, done)
