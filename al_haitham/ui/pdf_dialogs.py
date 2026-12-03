"""Dialogs for the PDF tools: OCR, header & footer, watermark, crop, security,
document properties, links, measurement scale and custom stamps."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QPushButton, QRadioButton, QSpinBox, QVBoxLayout)

from .. import settings
from .dialogs import ColorButton, parse_ranges

UNITS = [("mm", "Millimetres", 25.4 / 72), ("cm", "Centimetres", 2.54 / 72), ("m", "Metres", 0.0254 / 72),
         ("in", "Inches", 1 / 72), ("ft", "Feet", 1 / 864), ("pt", "Points", 1.0)]
UNIT_FACTOR = {u: f for u, _n, f in UNITS}


def _buttons(dlg: QDialog, ok_text: str = "OK") -> QDialogButtonBox:
    bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    bb.button(QDialogButtonBox.StandardButton.Ok).setText(ok_text)
    bb.accepted.connect(dlg.accept)
    bb.rejected.connect(dlg.reject)
    return bb


class PagesBox(QGroupBox):
    """All pages / current page / a range."""

    def __init__(self, page_count: int, current: int = 0, title: str = "Pages", default: str = "all", parent=None):
        super().__init__(title, parent)
        self.count, self.current = page_count, current
        g = QGridLayout(self)
        self.all = QRadioButton(f"All pages ({page_count})")
        self.cur = QRadioButton(f"Current page ({current + 1})")
        self.some = QRadioButton("Pages")
        self.range = QLineEdit()
        self.range.setPlaceholderText("e.g. 1-3, 5, 8-")
        self.range.textEdited.connect(lambda: self.some.setChecked(True))
        g.addWidget(self.all, 0, 0, 1, 2)
        g.addWidget(self.cur, 1, 0, 1, 2)
        g.addWidget(self.some, 2, 0)
        g.addWidget(self.range, 2, 1)
        {"all": self.all, "current": self.cur}.get(default, self.all).setChecked(True)

    def pages(self) -> list[int]:
        if self.all.isChecked():
            return list(range(self.count))
        if self.cur.isChecked():
            return [self.current]
        return parse_ranges(self.range.text(), self.count)


# ------------------------------------------------------------------------- OCR
class OcrDialog(QDialog):
    def __init__(self, page_count: int, current: int, languages: list[tuple[str, str]], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Recognize text (OCR)")
        self.setMinimumWidth(440)
        lay = QVBoxLayout(self)
        info = QLabel("Finds the text in scanned pages and pictures and adds an invisible text layer, so the "
                      "pages can be searched, selected, copied, translated and edited. Runs offline with the "
                      "recognizer built into Windows.")
        info.setWordWrap(True)
        info.setObjectName("muted")
        lay.addWidget(info)
        box = QGroupBox("Languages on the pages")
        bl = QVBoxLayout(box)
        self.langs = QListWidget()
        self.langs.setMaximumHeight(120)
        chosen = settings.get("ocr/languages", "") or ""
        chosen = [t for t in chosen.split(",") if t] or [t for t, _n in languages]
        for tag, name in languages:
            it = QListWidgetItem(f"{name}  ({tag})")
            it.setData(Qt.ItemDataRole.UserRole, tag)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if tag in chosen else Qt.CheckState.Unchecked)
            self.langs.addItem(it)
        bl.addWidget(self.langs)
        more = QLabel("More languages: Windows Settings → Time & language → Language & region → add a "
                      "language with “Optical character recognition”.")
        more.setWordWrap(True)
        more.setObjectName("muted")
        bl.addWidget(more)
        lay.addWidget(box)
        self.pages_box = PagesBox(page_count, current)
        lay.addWidget(self.pages_box)
        form = QFormLayout()
        self.dpi = QSpinBox()
        self.dpi.setRange(150, 600)
        self.dpi.setSingleStep(50)
        self.dpi.setValue(int(settings.get("ocr/dpi", 300) or 300))
        self.dpi.setSuffix(" dpi")
        form.addRow("Resolution", self.dpi)
        self.skip = QCheckBox("Skip pages that already have text")
        self.skip.setChecked(True)
        form.addRow("", self.skip)
        lay.addLayout(form)
        lay.addWidget(_buttons(self, "Recognize"))

    def languages(self) -> list[str]:
        out = []
        for i in range(self.langs.count()):
            it = self.langs.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                out.append(it.data(Qt.ItemDataRole.UserRole))
        return out

    def accept(self):
        if not self.languages():
            self.langs.setFocus()
            return
        settings.set("ocr/languages", ",".join(self.languages()))
        settings.set("ocr/dpi", self.dpi.value())
        super().accept()


# ------------------------------------------------------------- header / footer
TOKENS_HELP = ("Fields: <<page>> page number, <<pages>> page count, <<date>> today, <<file>> file name, "
               "<<bates>> Bates number.")


class HeaderFooterDialog(QDialog):
    KEYS = ("hl", "hc", "hr", "fl", "fc", "fr")

    def __init__(self, page_count: int, current: int, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Header and footer")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        grid = QGridLayout()
        for col, name in enumerate(("Left", "Centre", "Right")):
            lab = QLabel(name)
            lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
            grid.addWidget(lab, 0, col + 1)
        self.fields: dict[str, QLineEdit] = {}
        defaults = {"fc": "Page <<page>> of <<pages>>"}
        for row, (label, prefix) in enumerate((("Header", "h"), ("Footer", "f"))):
            grid.addWidget(QLabel(label), row + 1, 0)
            for col, side in enumerate("lcr"):
                key = prefix + side
                e = QLineEdit(settings.get(f"headfoot/{key}", defaults.get(key, "")) or "")
                self.fields[key] = e
                grid.addWidget(e, row + 1, col + 1)
        lay.addLayout(grid)
        tip = QLabel(TOKENS_HELP)
        tip.setWordWrap(True)
        tip.setObjectName("muted")
        lay.addWidget(tip)
        form = QFormLayout()
        self.size = QDoubleSpinBox()
        self.size.setRange(4, 48)
        self.size.setValue(float(settings.get("headfoot/size", 9) or 9))
        self.size.setSuffix(" pt")
        self.color = ColorButton(settings.get("headfoot/color", "#000000") or "#000000")
        style = QHBoxLayout()
        style.addWidget(self.size)
        style.addSpacing(10)
        style.addWidget(QLabel("Colour"))
        style.addWidget(self.color)
        style.addStretch(1)
        form.addRow("Font size", style)
        self.margin_v = QDoubleSpinBox()
        self.margin_v.setRange(0, 200)
        self.margin_v.setValue(float(settings.get("headfoot/mv", 10) or 10))
        self.margin_v.setSuffix(" mm")
        self.margin_h = QDoubleSpinBox()
        self.margin_h.setRange(0, 200)
        self.margin_h.setValue(float(settings.get("headfoot/mh", 15) or 15))
        self.margin_h.setSuffix(" mm")
        m = QHBoxLayout()
        m.addWidget(QLabel("Top / bottom"))
        m.addWidget(self.margin_v)
        m.addSpacing(10)
        m.addWidget(QLabel("Left / right"))
        m.addWidget(self.margin_h)
        m.addStretch(1)
        form.addRow("Margins", m)
        self.start = QSpinBox()
        self.start.setRange(-9999, 999999)
        self.start.setValue(1)
        form.addRow("First page number", self.start)
        bates = QHBoxLayout()
        self.bates_prefix = QLineEdit(settings.get("headfoot/bates_prefix", "") or "")
        self.bates_prefix.setPlaceholderText("Prefix, e.g. ABC")
        self.bates_start = QSpinBox()
        self.bates_start.setRange(0, 99999999)
        self.bates_start.setValue(int(settings.get("headfoot/bates_next", 1) or 1))
        self.bates_digits = QSpinBox()
        self.bates_digits.setRange(1, 12)
        self.bates_digits.setValue(6)
        bates.addWidget(self.bates_prefix)
        bates.addWidget(QLabel("Start"))
        bates.addWidget(self.bates_start)
        bates.addWidget(QLabel("Digits"))
        bates.addWidget(self.bates_digits)
        form.addRow("Bates numbering", bates)
        lay.addLayout(form)
        self.pages_box = PagesBox(page_count, current)
        lay.addWidget(self.pages_box)
        lay.addWidget(_buttons(self, "Add"))

    def values(self) -> dict:
        return {"fields": {k: e.text() for k, e in self.fields.items()}, "size": self.size.value(),
                "color": self.color.color().name(), "mv": self.margin_v.value() * 72 / 25.4,
                "mh": self.margin_h.value() * 72 / 25.4, "start": self.start.value(),
                "bates_prefix": self.bates_prefix.text(), "bates_start": self.bates_start.value(),
                "bates_digits": self.bates_digits.value(), "pages": self.pages_box.pages()}

    def accept(self):
        if not any(e.text().strip() for e in self.fields.values()):
            return
        for k, e in self.fields.items():
            settings.set(f"headfoot/{k}", e.text())
        settings.set("headfoot/size", self.size.value())
        settings.set("headfoot/color", self.color.color().name())
        settings.set("headfoot/mv", self.margin_v.value())
        settings.set("headfoot/mh", self.margin_h.value())
        settings.set("headfoot/bates_prefix", self.bates_prefix.text())
        super().accept()


# ------------------------------------------------------------------- watermark
class WatermarkDialog(QDialog):
    def __init__(self, page_count: int, current: int, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Watermark")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        kind = QHBoxLayout()
        self.is_text = QRadioButton("Text")
        self.is_image = QRadioButton("Picture")
        self.is_text.setChecked(True)
        grp = QButtonGroup(self)
        grp.addButton(self.is_text)
        grp.addButton(self.is_image)
        kind.addWidget(self.is_text)
        kind.addWidget(self.is_image)
        kind.addStretch(1)
        lay.addLayout(kind)
        form = QFormLayout()
        self.text = QLineEdit(settings.get("watermark/text", "CONFIDENTIAL") or "CONFIDENTIAL")
        form.addRow("Text", self.text)
        self.size = QSpinBox()
        self.size.setRange(6, 400)
        self.size.setValue(int(settings.get("watermark/size", 72) or 72))
        self.size.setSuffix(" pt")
        self.color = ColorButton(settings.get("watermark/color", "#c0392b") or "#c0392b")
        self.bold = QCheckBox("Bold")
        self.bold.setChecked(True)
        row = QHBoxLayout()
        row.addWidget(self.size)
        row.addSpacing(8)
        row.addWidget(self.color)
        row.addSpacing(8)
        row.addWidget(self.bold)
        row.addStretch(1)
        form.addRow("Font", row)
        img = QHBoxLayout()
        self.image = QLineEdit()
        self.image.setPlaceholderText("Picture file")
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        img.addWidget(self.image)
        img.addWidget(browse)
        form.addRow("Picture", img)
        self.scale = QSpinBox()
        self.scale.setRange(5, 100)
        self.scale.setValue(50)
        self.scale.setSuffix(" % of page width")
        form.addRow("Picture size", self.scale)
        self.angle = QSpinBox()
        self.angle.setRange(-180, 180)
        self.angle.setValue(int(settings.get("watermark/angle", 45) or 0))
        self.angle.setSuffix("°")
        form.addRow("Rotation", self.angle)
        self.opacity = QSpinBox()
        self.opacity.setRange(5, 100)
        self.opacity.setValue(int(settings.get("watermark/opacity", 25) or 25))
        self.opacity.setSuffix(" %")
        form.addRow("Opacity", self.opacity)
        self.behind = QCheckBox("Behind the page content")
        form.addRow("", self.behind)
        lay.addLayout(form)
        self.pages_box = PagesBox(page_count, current)
        lay.addWidget(self.pages_box)
        lay.addWidget(_buttons(self, "Add"))
        self.is_text.toggled.connect(self._sync)
        self._sync()

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "Watermark picture", "",
                                              "Images (*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff *.webp)")
        if path:
            self.image.setText(path)
            self.is_image.setChecked(True)

    def _sync(self):
        t = self.is_text.isChecked()
        for w in (self.text, self.size, self.color, self.bold):
            w.setEnabled(t)
        self.image.setEnabled(not t)
        self.scale.setEnabled(not t)
        self.angle.setEnabled(t)

    def accept(self):
        if self.is_text.isChecked() and not self.text.text().strip():
            return
        if self.is_image.isChecked() and not os.path.isfile(self.image.text()):
            self.image.setFocus()
            return
        settings.set("watermark/text", self.text.text())
        settings.set("watermark/size", self.size.value())
        settings.set("watermark/color", self.color.color().name())
        settings.set("watermark/angle", self.angle.value())
        settings.set("watermark/opacity", self.opacity.value())
        super().accept()

    def values(self) -> dict:
        return {"kind": "text" if self.is_text.isChecked() else "image", "text": self.text.text(),
                "size": self.size.value(), "color": self.color.color().name(), "bold": self.bold.isChecked(),
                "image": self.image.text(), "scale": self.scale.value() / 100.0, "angle": self.angle.value(),
                "opacity": self.opacity.value() / 100.0, "behind": self.behind.isChecked(),
                "pages": self.pages_box.pages()}


# ------------------------------------------------------------------------ crop
class CropDialog(QDialog):
    def __init__(self, page_count: int, current: int, margins_mm: tuple, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Crop pages")
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.m = []
        for label, v in zip(("Left", "Top", "Right", "Bottom"), margins_mm):
            sp = QDoubleSpinBox()
            sp.setRange(0, 2000)
            sp.setDecimals(1)
            sp.setValue(max(0.0, v))
            sp.setSuffix(" mm")
            form.addRow(f"{label} margin", sp)
            self.m.append(sp)
        lay.addLayout(form)
        note = QLabel("Cropping hides the area outside the margins; nothing is deleted, and “Remove crop” "
                      "shows the whole page again.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        lay.addWidget(note)
        self.pages_box = PagesBox(page_count, current, default="current")
        lay.addWidget(self.pages_box)
        lay.addWidget(_buttons(self, "Crop"))

    def values(self):
        return [sp.value() * 72 / 25.4 for sp in self.m], self.pages_box.pages()


# -------------------------------------------------------------------- security
class SecurityDialog(QDialog):
    PERMS = [("print", "Printing"), ("print_hq", "High-quality printing"), ("copy", "Copying text and pictures"),
             ("modify", "Changing the document"), ("annotate", "Adding comments"), ("form", "Filling in forms"),
             ("assemble", "Inserting, deleting and rotating pages")]

    def __init__(self, encrypted: bool, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Password security")
        self.setMinimumWidth(440)
        self.remove = False
        lay = QVBoxLayout(self)
        self.open_box = QGroupBox("Require a password to open the document")
        self.open_box.setCheckable(True)
        self.open_box.setChecked(True)
        f1 = QFormLayout(self.open_box)
        self.user_pw = QLineEdit()
        self.user_pw.setEchoMode(QLineEdit.EchoMode.Password)
        self.user_pw2 = QLineEdit()
        self.user_pw2.setEchoMode(QLineEdit.EchoMode.Password)
        f1.addRow("Password", self.user_pw)
        f1.addRow("Confirm", self.user_pw2)
        lay.addWidget(self.open_box)
        self.perm_box = QGroupBox("Restrict what others can do (permissions password)")
        self.perm_box.setCheckable(True)
        self.perm_box.setChecked(False)
        f2 = QFormLayout(self.perm_box)
        self.owner_pw = QLineEdit()
        self.owner_pw.setEchoMode(QLineEdit.EchoMode.Password)
        self.owner_pw2 = QLineEdit()
        self.owner_pw2.setEchoMode(QLineEdit.EchoMode.Password)
        f2.addRow("Password", self.owner_pw)
        f2.addRow("Confirm", self.owner_pw2)
        self.perm_checks = {}
        for key, label in self.PERMS:
            cb = QCheckBox(f"Allow {label.lower()}")
            cb.setChecked(key in ("print", "print_hq", "copy", "form"))
            self.perm_checks[key] = cb
            f2.addRow("", cb)
        lay.addWidget(self.perm_box)
        self.msg = QLabel("The document is encrypted with AES-256 when you save it.")
        self.msg.setObjectName("muted")
        self.msg.setWordWrap(True)
        lay.addWidget(self.msg)
        bb = _buttons(self, "Apply")
        if encrypted:
            rm = bb.addButton("Remove security", QDialogButtonBox.ButtonRole.DestructiveRole)
            rm.clicked.connect(self._remove)
        lay.addWidget(bb)

    def _remove(self):
        self.remove = True
        super().accept()

    def accept(self):
        if not self.open_box.isChecked() and not self.perm_box.isChecked():
            self.msg.setText("Choose an open password, permissions, or both.")
            return
        if self.open_box.isChecked():
            if not self.user_pw.text() or self.user_pw.text() != self.user_pw2.text():
                self.msg.setText("The open passwords are empty or do not match.")
                return
        if self.perm_box.isChecked():
            if not self.owner_pw.text() or self.owner_pw.text() != self.owner_pw2.text():
                self.msg.setText("The permissions passwords are empty or do not match.")
                return
            if self.open_box.isChecked() and self.owner_pw.text() == self.user_pw.text():
                self.msg.setText("Use a different password for permissions, or anyone who can open the file "
                                 "could change them.")
                return
        super().accept()

    def values(self) -> dict:
        if self.remove:
            return {"remove": True}
        user = self.user_pw.text() if self.open_box.isChecked() else ""
        owner = self.owner_pw.text() if self.perm_box.isChecked() else ""
        perms = None
        if self.perm_box.isChecked():
            perms = {k for k, cb in self.perm_checks.items() if cb.isChecked()}
        return {"user": user, "owner": owner, "perms": perms}


# ------------------------------------------------------------------ properties
class MetadataDialog(QDialog):
    FIELDS = [("title", "Title"), ("author", "Author"), ("subject", "Subject"), ("keywords", "Keywords"),
              ("creator", "Application"), ("producer", "PDF producer")]

    def __init__(self, meta: dict, facts: list[tuple[str, str]], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Document properties")
        self.setMinimumWidth(480)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.edits = {}
        for key, label in self.FIELDS:
            e = QLineEdit(meta.get(key) or "")
            self.edits[key] = e
            form.addRow(label, e)
        lay.addLayout(form)
        box = QGroupBox("File")
        fl = QFormLayout(box)
        for label, value in facts:
            v = QLabel(value)
            v.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            v.setWordWrap(True)
            fl.addRow(label, v)
        lay.addWidget(box)
        lay.addWidget(_buttons(self, "Save properties"))
        self.original = {k: meta.get(k) or "" for k, _l in self.FIELDS}

    def values(self) -> dict:
        return {k: e.text() for k, e in self.edits.items()}

    def changed(self) -> bool:
        return self.values() != self.original


# ------------------------------------------------------------------------ link
class LinkDialog(QDialog):
    def __init__(self, page_count: int, current: int, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add link")
        lay = QVBoxLayout(self)
        self.to_page = QRadioButton("Go to a page in this document")
        self.to_url = QRadioButton("Open a web address")
        self.to_page.setChecked(True)
        self.page = QSpinBox()
        self.page.setRange(1, max(1, page_count))
        self.page.setValue(current + 1)
        self.url = QLineEdit("https://")
        g = QGridLayout()
        g.addWidget(self.to_page, 0, 0)
        g.addWidget(self.page, 0, 1)
        g.addWidget(self.to_url, 1, 0)
        g.addWidget(self.url, 1, 1)
        self.url.textEdited.connect(lambda: self.to_url.setChecked(True))
        self.page.valueChanged.connect(lambda: self.to_page.setChecked(True))
        lay.addLayout(g)
        lay.addWidget(_buttons(self, "Add link"))

    def accept(self):
        if self.to_url.isChecked() and len(self.url.text().strip()) < 9:
            self.url.setFocus()
            return
        super().accept()

    def values(self) -> dict:
        if self.to_url.isChecked():
            return {"uri": self.url.text().strip()}
        return {"page": self.page.value() - 1}


# ------------------------------------------------------------------ measuring
class MeasureDialog(QDialog):
    """Units and drawing scale for the measuring tools."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Measurement scale")
        lay = QFormLayout(self)
        self.unit = QComboBox()
        for code, name, _f in UNITS:
            self.unit.addItem(f"{name} ({code})", code)
        self.unit.setCurrentIndex(max(0, self.unit.findData(settings.get("measure/unit", "mm") or "mm")))
        lay.addRow("Units", self.unit)
        row = QHBoxLayout()
        self.paper = QDoubleSpinBox()
        self.paper.setRange(0.001, 1e6)
        self.paper.setDecimals(3)
        self.paper.setValue(1.0)
        self.real = QDoubleSpinBox()
        self.real.setRange(0.001, 1e9)
        self.real.setDecimals(3)
        self.real.setValue(float(settings.get("measure/scale", 1.0) or 1.0))
        row.addWidget(self.paper)
        row.addWidget(QLabel("on paper  ="))
        row.addWidget(self.real)
        row.addWidget(QLabel("in reality"))
        lay.addRow("Scale", row)
        note = QLabel("For a 1:100 drawing enter 1 = 100.")
        note.setObjectName("muted")
        lay.addRow("", note)
        lay.addRow(_buttons(self))

    def accept(self):
        settings.set("measure/unit", self.unit.currentData())
        settings.set("measure/scale", self.real.value() / max(self.paper.value(), 1e-9))
        super().accept()


# -------------------------------------------------------------------- stamps
class TextStampDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Custom stamp")
        lay = QFormLayout(self)
        self.text = QLineEdit(settings.get("stamp/text", "CHECKED") or "CHECKED")
        self.color = ColorButton(settings.get("stamp/color", "#1e6fd9") or "#1e6fd9")
        self.date = QCheckBox("Add today's date and my name")
        self.date.setChecked(settings.get_bool("stamp/date", True))
        lay.addRow("Text", self.text)
        lay.addRow("Colour", self.color)
        lay.addRow("", self.date)
        lay.addRow(_buttons(self, "Use stamp"))

    def accept(self):
        if not self.text.text().strip():
            return
        settings.set("stamp/text", self.text.text())
        settings.set("stamp/color", self.color.color().name())
        settings.set("stamp/date", self.date.isChecked())
        super().accept()
