"""Dialogs: settings, text/annotation input, signature pad, page ranges, convert options."""
from __future__ import annotations

import re

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
                               QPlainTextEdit, QPushButton, QRadioButton, QSpinBox, QTabWidget, QVBoxLayout,
                               QWidget)

from .. import settings
from ..core.translate import CLAUDE_MODELS, DEFAULT_CLAUDE_MODEL, ENGINES, LANGUAGES


def parse_ranges(text: str, count: int) -> list[int]:
    """'1-3, 5, 8-' -> zero-based page indices."""
    text = (text or "").strip()
    if not text or text.lower() in ("all", "*"):
        return list(range(count))
    out = []
    for part in re.split(r"[,;\s]+", text):
        if not part:
            continue
        m = re.fullmatch(r"(\d*)\s*-\s*(\d*)", part)
        if m:
            a = int(m.group(1)) if m.group(1) else 1
            b = int(m.group(2)) if m.group(2) else count
            rng = range(a, b + 1) if a <= b else range(a, b - 1, -1)
            out.extend(p - 1 for p in rng if 1 <= p <= count)
        elif part.isdigit() and 1 <= int(part) <= count:
            out.append(int(part) - 1)
    seen, uniq = set(), []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


class ColorButton(QPushButton):
    colorChanged = Signal(QColor)

    def __init__(self, color="#e5484d", parent=None, allow_none=False):
        super().__init__(parent)
        self._color = QColor(color) if color else None
        self.allow_none = allow_none
        self.setFixedSize(34, 24)
        self.clicked.connect(self._pick)
        self._refresh()

    def color(self) -> QColor | None:
        return self._color

    def set_color(self, c) -> None:
        self._color = QColor(c) if c else None
        self._refresh()

    def _refresh(self):
        if self._color is None:
            self.setStyleSheet("QPushButton { background: transparent; border: 1px dashed #888; border-radius: 4px; }")
            self.setToolTip("No colour")
        else:
            self.setStyleSheet(f"QPushButton {{ background: {self._color.name()}; border: 1px solid #888; border-radius: 4px; }}")
            self.setToolTip(self._color.name())

    def _pick(self):
        if self.allow_none:
            from PySide6.QtGui import QCursor
            from PySide6.QtWidgets import QMenu
            m = QMenu(self)
            m.addAction("Choose colour…", self._dialog)
            m.addAction("No colour", self._clear)
            m.exec(QCursor.pos())
            return
        self._dialog()

    def _dialog(self):
        c = QColorDialog.getColor(self._color or QColor("white"), self, "Choose colour")
        if c.isValid():
            self._color = c
            self._refresh()
            self.colorChanged.emit(c)

    def _clear(self):
        self._color = None
        self._refresh()
        self.colorChanged.emit(QColor())  # an invalid colour means "none"


def lang_combo(include_auto=True, current="en") -> QComboBox:
    cb = QComboBox()
    cb.setEditable(False)
    cb.setMaxVisibleItems(20)
    for code, name in LANGUAGES:
        if code == "auto" and not include_auto:
            continue
        cb.addItem(name, code)
    i = cb.findData(current)
    cb.setCurrentIndex(max(0, i))
    return cb


def engine_config() -> dict:
    return {
        "engine": settings.get("translate/engine", "google"),
        "claude_key": settings.get_secret("translate/claude_key"),
        "claude_model": settings.get("translate/claude_model", DEFAULT_CLAUDE_MODEL),
        "claude_effort": settings.get("translate/claude_effort", "low"),
        "deepl_key": settings.get_secret("translate/deepl_key"),
    }


class SettingsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(520)
        tabs = QTabWidget()
        # -- general
        gen = QWidget()
        f = QFormLayout(gen)
        self.theme = QComboBox()
        self.theme.addItem("Dark", "dark")
        self.theme.addItem("Light", "light")
        self.theme.setCurrentIndex(max(0, self.theme.findData(settings.get("theme", "dark"))))
        f.addRow("Theme", self.theme)
        self.open_zoom = QComboBox()
        for code, name in (("page", "Whole page (fit page)"), ("width", "Page width (fit width)"),
                           ("100", "Actual size (100%)")):
            self.open_zoom.addItem(name, code)
        self.open_zoom.setCurrentIndex(max(0, self.open_zoom.findData(settings.get("view/open_zoom", "page"))))
        f.addRow("Open documents at", self.open_zoom)
        self.restore = QCheckBox("Reopen documents from the last session")
        self.restore.setChecked(settings.get_bool("restore_session", False))
        f.addRow("", self.restore)
        self.author = QLineEdit(settings.get("annot/author", ""))
        self.author.setPlaceholderText("Shown on comments and annotations")
        f.addRow("Annotation author", self.author)
        tabs.addTab(gen, "General")
        # -- performance
        perf = QWidget()
        f = QFormLayout(perf)
        self.workers = QSpinBox()
        self.workers.setRange(0, 8)
        self.workers.setSpecialValueText("Automatic")
        self.workers.setValue(int(settings.get("render/workers", 0)))
        f.addRow("Render processes", self.workers)
        self.cache = QSpinBox()
        self.cache.setRange(128, 4096)
        self.cache.setSingleStep(128)
        self.cache.setSuffix(" MB")
        self.cache.setValue(int(settings.get("render/cache_mb", 512)))
        f.addRow("Page image cache", self.cache)
        note = QLabel("Pages render in separate low-priority processes so scrolling stays smooth. "
                      "Changes apply after restarting the app.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        f.addRow(note)
        tabs.addTab(perf, "Performance")
        # -- translation
        tr = QWidget()
        f = QFormLayout(tr)
        self.engine = QComboBox()
        for code, name in ENGINES:
            self.engine.addItem(name, code)
        self.engine.setCurrentIndex(max(0, self.engine.findData(settings.get("translate/engine", "google"))))
        f.addRow("Translation engine", self.engine)
        self.target = lang_combo(False, settings.get("translate/target", "en"))
        f.addRow("Default target language", self.target)
        box = QGroupBox("Claude AI")
        bf = QFormLayout(box)
        self.claude_key = QLineEdit(settings.get_secret("translate/claude_key"))
        self.claude_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.claude_key.setPlaceholderText("sk-ant-...")
        bf.addRow("API key", self.claude_key)
        self.claude_model = QComboBox()
        self.claude_model.setEditable(True)
        self.claude_model.addItems(CLAUDE_MODELS)
        self.claude_model.setCurrentText(settings.get("translate/claude_model", DEFAULT_CLAUDE_MODEL))
        bf.addRow("Model", self.claude_model)
        self.claude_effort = QComboBox()
        self.claude_effort.addItems(["low", "medium", "high"])
        self.claude_effort.setCurrentText(settings.get("translate/claude_effort", "low"))
        bf.addRow("Effort", self.claude_effort)
        f.addRow(box)
        box2 = QGroupBox("DeepL")
        bf2 = QFormLayout(box2)
        self.deepl_key = QLineEdit(settings.get_secret("translate/deepl_key"))
        self.deepl_key.setEchoMode(QLineEdit.EchoMode.Password)
        bf2.addRow("API key", self.deepl_key)
        f.addRow(box2)
        note2 = QLabel("API keys are stored encrypted for your Windows account (DPAPI). "
                       "Translation always needs an internet connection.")
        note2.setWordWrap(True)
        note2.setObjectName("muted")
        f.addRow(note2)
        tabs.addTab(tr, "Translation")
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(tabs)
        lay.addWidget(bb)

    def _save(self):
        settings.set("theme", self.theme.currentData())
        settings.set("restore_session", self.restore.isChecked())
        settings.set("view/open_zoom", self.open_zoom.currentData())
        settings.set("annot/author", self.author.text().strip())
        settings.set("render/workers", self.workers.value())
        settings.set("render/cache_mb", self.cache.value())
        settings.set("translate/engine", self.engine.currentData())
        settings.set("translate/target", self.target.currentData())
        settings.set("translate/claude_model", self.claude_model.currentText().strip() or DEFAULT_CLAUDE_MODEL)
        settings.set("translate/claude_effort", self.claude_effort.currentText())
        settings.set_secret("translate/claude_key", self.claude_key.text().strip())
        settings.set_secret("translate/deepl_key", self.deepl_key.text().strip())
        self.accept()


class TextInputDialog(QDialog):
    """Multi-line text with font size and colour (for text boxes, notes, added text)."""

    FAMILIES = [("sans-serif", "Sans serif"), ("serif", "Serif"), ("monospace", "Monospace")]

    def __init__(self, title: str, text: str = "", size: float = 12.0, color: str = "#000000",
                 show_style: bool = True, parent=None, bold: bool = False, family: str | None = None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(420)
        lay = QVBoxLayout(self)
        self.edit = QPlainTextEdit(text)
        self.edit.setMinimumHeight(120)
        lay.addWidget(self.edit)
        self.size = QDoubleSpinBox()
        self.size.setRange(4, 144)
        self.size.setValue(size)
        self.size.setSuffix(" pt")
        self.color = ColorButton(color)
        self.bold = QCheckBox("Bold")
        self.bold.setChecked(bold)
        self.family_box = None
        if family is not None:
            self.family_box = QComboBox()
            for code, name in self.FAMILIES:
                self.family_box.addItem(name, code)
            self.family_box.setCurrentIndex(max(0, self.family_box.findData(family)))
        if show_style:
            row = QHBoxLayout()
            if self.family_box is not None:
                row.addWidget(QLabel("Font"))
                row.addWidget(self.family_box)
                row.addSpacing(12)
            row.addWidget(QLabel("Size"))
            row.addWidget(self.size)
            row.addSpacing(12)
            row.addWidget(QLabel("Colour"))
            row.addWidget(self.color)
            row.addSpacing(12)
            row.addWidget(self.bold)
            row.addStretch(1)
            lay.addLayout(row)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.edit.setFocus()

    def values(self):
        return self.edit.toPlainText(), self.size.value(), self.color.color().name(), self.bold.isChecked()

    def family(self, default: str = "sans-serif") -> str:
        return self.family_box.currentData() if self.family_box is not None else default


class SignaturePad(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(460, 180)
        self.strokes: list[list[QPointF]] = []
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.pen_color = QColor("#1a237e")

    def clear(self):
        self.strokes = []
        self.update()

    def mousePressEvent(self, e):
        self.strokes.append([e.position()])
        self.update()

    def mouseMoveEvent(self, e):
        if self.strokes and e.buttons() & Qt.MouseButton.LeftButton:
            self.strokes[-1].append(e.position())
            self.update()

    def _path(self):
        path = QPainterPath()
        for s in self.strokes:
            if not s:
                continue
            path.moveTo(s[0])
            for i in range(1, len(s)):
                mid = (s[i - 1] + s[i]) / 2
                path.quadTo(s[i - 1], mid)
            path.lineTo(s[-1])
        return path

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("white"))
        p.setPen(QPen(QColor("#c7cdd4"), 1, Qt.PenStyle.DashLine))
        p.drawLine(20, self.height() - 40, self.width() - 20, self.height() - 40)
        p.setPen(QPen(self.pen_color, 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPath(self._path())

    def to_png(self) -> bytes | None:
        path = self._path()
        if path.isEmpty():
            return None
        br = path.boundingRect().adjusted(-6, -6, 6, 6)
        scale = 3.0
        img = QImage(int(br.width() * scale), int(br.height() * scale), QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(scale, scale)
        p.translate(-br.topLeft())
        p.setPen(QPen(self.pen_color, 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPath(path)
        p.end()
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        return bytes(ba.data())


class SignatureDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Signature")
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Draw your signature, then click where it should go on the page."))
        self.pad = SignaturePad()
        lay.addWidget(self.pad)
        row = QHBoxLayout()
        clear = QPushButton("Clear")
        clear.clicked.connect(self.pad.clear)
        imp = QPushButton("Use image…")
        imp.clicked.connect(self._image)
        self.color = ColorButton("#1a237e")
        self.color.colorChanged.connect(lambda c: (setattr(self.pad, "pen_color", c), self.pad.update()))
        row.addWidget(clear)
        row.addWidget(imp)
        row.addWidget(QLabel("Ink"))
        row.addWidget(self.color)
        row.addStretch(1)
        self.remember = QCheckBox("Remember")
        self.remember.setChecked(True)
        row.addWidget(self.remember)
        lay.addLayout(row)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.image_bytes: bytes | None = None

    def _image(self):
        path, _ = QFileDialog.getOpenFileName(self, "Signature image", "", "Images (*.png *.jpg *.jpeg *.bmp)")
        if path:
            with open(path, "rb") as f:
                self.image_bytes = f.read()
            self.accept()

    def png(self) -> bytes | None:
        return self.image_bytes or self.pad.to_png()


class ConvertDialog(QDialog):
    """Pick target format, page range and options for a conversion."""

    FORMATS = [("docx", "Word document (.docx)", "word"), ("xlsx", "Excel workbook (.xlsx)", "excel"),
               ("vsdx", "Visio drawing (.vsdx)", "visio"), ("png", "Images (.png)", "image"),
               ("jpg", "Images (.jpg)", "image"), ("txt", "Plain text (.txt)", "text"),
               ("pdf", "PDF (.pdf)", "pdf")]

    def __init__(self, page_count: int, kind: str = "pdf", preset: str = "docx", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Convert")
        self.setMinimumWidth(420)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.fmt = QComboBox()
        for code, name, _ic in self.FORMATS:
            if code == "pdf" and kind == "pdf":
                continue
            self.fmt.addItem(name, code)
        self.fmt.setCurrentIndex(max(0, self.fmt.findData(preset)))
        form.addRow("Convert to", self.fmt)
        self.all_pages = QRadioButton(f"All pages ({page_count})")
        self.some_pages = QRadioButton("Pages")
        self.all_pages.setChecked(True)
        self.range = QLineEdit()
        self.range.setPlaceholderText("e.g. 1-3, 5, 8-")
        self.range.textEdited.connect(lambda: self.some_pages.setChecked(True))
        pr = QHBoxLayout()
        pr.addWidget(self.some_pages)
        pr.addWidget(self.range)
        form.addRow("Range", self.all_pages)
        form.addRow("", pr)
        self.dpi = QSpinBox()
        self.dpi.setRange(36, 1200)
        self.dpi.setValue(150)
        self.dpi.setSuffix(" dpi")
        form.addRow("Image resolution", self.dpi)
        self.one_sheet = QCheckBox("Put all tables on one sheet")
        form.addRow("Excel", self.one_sheet)
        self.open_after = QCheckBox("Open the result in Al-Haitham")
        self.open_after.setChecked(True)
        form.addRow("", self.open_after)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Convert")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.page_count = page_count
        self.fmt.currentIndexChanged.connect(self._sync)
        self._sync()

    def _sync(self):
        f = self.fmt.currentData()
        self.dpi.setEnabled(f in ("png", "jpg", "pdf"))
        self.one_sheet.setEnabled(f == "xlsx")
        self.open_after.setEnabled(f not in ("png", "jpg"))

    def pages(self) -> list[int] | None:
        if self.all_pages.isChecked():
            return None
        return parse_ranges(self.range.text(), self.page_count)


class PageRangeDialog(QDialog):
    def __init__(self, title: str, page_count: int, label: str = "Pages", default: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        lay = QFormLayout(self)
        self.edit = QLineEdit(default)
        self.edit.setPlaceholderText("e.g. 1-3, 5, 8-")
        lay.addRow(label, self.edit)
        lay.addRow(QLabel(f"The document has {page_count} pages."))
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addRow(bb)
        self.count = page_count

    def pages(self):
        return parse_ranges(self.edit.text(), self.count)


class AnnotPropsDialog(QDialog):
    def __init__(self, info: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"{info.get('type', 'Annotation')} properties")
        lay = QFormLayout(self)
        self.stroke = ColorButton(info.get("stroke"), allow_none=True)
        self.fill = ColorButton(info.get("fill"), allow_none=True)
        self.width = QDoubleSpinBox()
        self.width.setRange(0, 50)
        self.width.setValue(info.get("width", 1.0))
        self.opacity = QSpinBox()
        self.opacity.setRange(5, 100)
        self.opacity.setSuffix(" %")
        self.opacity.setValue(int(round(info.get("opacity", 1.0) * 100)))
        self.content = QPlainTextEdit(info.get("content", ""))
        self.content.setMaximumHeight(110)
        self.author = QLineEdit(info.get("author", ""))
        lay.addRow("Colour", self.stroke)
        lay.addRow("Fill", self.fill)
        lay.addRow("Line width", self.width)
        lay.addRow("Opacity", self.opacity)
        lay.addRow("Author", self.author)
        lay.addRow("Comment", self.content)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addRow(bb)

    def values(self) -> dict:
        s, f = self.stroke.color(), self.fill.color()
        return {"stroke": s.name() if s else None, "fill": f.name() if f else None, "width": self.width.value(),
                "opacity": self.opacity.value() / 100.0, "content": self.content.toPlainText(),
                "author": self.author.text()}


def save_file_dialog(parent, title: str, suggested: str, filters: str) -> str:
    path, _ = QFileDialog.getSaveFileName(parent, title, suggested, filters)
    return path


def rect_area(r: QRectF) -> float:
    return abs(r.width() * r.height())
