"""AI translator side panel and the 'translate document' dialog."""
from __future__ import annotations

from PySide6.QtCore import QThread, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPlainTextEdit, QPushButton, QRadioButton, QToolButton, QVBoxLayout,
                               QWidget)

from .. import settings
from ..core.translate import ENGINES, LANG_NAMES, OfflineError, TranslationError, is_online, make_engine
from . import icons
from .dialogs import engine_config, lang_combo


class _TranslateThread(QThread):
    done = Signal(str, str)
    failed = Signal(str, bool)

    def __init__(self, text, target, source, cfg, parent=None):
        super().__init__(parent)
        self.text, self.target, self.source, self.cfg = text, target, source, cfg

    def run(self):
        try:
            eng = make_engine(self.cfg)
            res = eng.translate(self.text, self.target, self.source)
            self.done.emit(res, eng.detect_last() or "")
        except OfflineError as e:
            self.failed.emit(str(e), True)
        except TranslationError as e:
            self.failed.emit(str(e), False)
        except Exception as e:  # pragma: no cover - unexpected
            self.failed.emit(f"Translation failed: {e}", False)


class _OnlineThread(QThread):
    result = Signal(bool)

    def run(self):
        self.result.emit(is_online(2.5))


class TranslatePanel(QWidget):
    insertRequested = Signal(str)
    noteRequested = Signal(str)
    documentRequested = Signal()
    selectionRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("panel")
        self._thread = None
        self._online_thread = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(8)
        top = QHBoxLayout()
        self.engine = QComboBox()
        for code, name in ENGINES:
            self.engine.addItem(name, code)
        self.engine.setCurrentIndex(max(0, self.engine.findData(settings.get("translate/engine", "google"))))
        self.engine.currentIndexChanged.connect(lambda: settings.set("translate/engine", self.engine.currentData()))
        self.status_dot = QLabel()
        self.status_dot.setFixedWidth(90)
        top.addWidget(self.engine, 1)
        top.addWidget(self.status_dot)
        lay.addLayout(top)
        langs = QHBoxLayout()
        self.src = lang_combo(True, "auto")
        self.dst = lang_combo(False, settings.get("translate/target", "en"))
        self.dst.currentIndexChanged.connect(lambda: settings.set("translate/target", self.dst.currentData()))
        swap = QToolButton()
        swap.setIcon(icons.icon("convert"))
        swap.setToolTip("Swap languages")
        swap.clicked.connect(self._swap)
        langs.addWidget(self.src, 1)
        langs.addWidget(swap)
        langs.addWidget(self.dst, 1)
        lay.addLayout(langs)
        self.input = QPlainTextEdit()
        self.input.setPlaceholderText("Select text in a document, or type or paste here…")
        lay.addWidget(self.input, 2)
        row = QHBoxLayout()
        self.go = QPushButton("Translate")
        self.go.setProperty("accent", True)
        self.go.setIcon(icons.icon("translate"))
        self.go.clicked.connect(self.translate)
        use_sel = QPushButton("Use selection")
        use_sel.clicked.connect(self.selectionRequested.emit)
        self.live = QCheckBox("Live")
        self.live.setToolTip("Translate automatically when you select text")
        self.live.setChecked(settings.get_bool("translate/live", True))
        self.live.toggled.connect(lambda v: settings.set("translate/live", v))
        row.addWidget(self.go)
        row.addWidget(use_sel)
        row.addStretch(1)
        row.addWidget(self.live)
        lay.addLayout(row)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText("Translation")
        lay.addWidget(self.output, 3)
        row2 = QHBoxLayout()
        copy = QPushButton("Copy")
        copy.setIcon(icons.icon("copy"))
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.output.toPlainText()))
        ins = QPushButton("Insert")
        ins.setToolTip("Replace the selection in the editor / add as text box in a PDF")
        ins.clicked.connect(lambda: self.output.toPlainText() and self.insertRequested.emit(self.output.toPlainText()))
        note = QPushButton("Add note")
        note.setToolTip("Attach the translation to the PDF as a comment")
        note.clicked.connect(lambda: self.output.toPlainText() and self.noteRequested.emit(self.output.toPlainText()))
        row2.addWidget(copy)
        row2.addWidget(ins)
        row2.addWidget(note)
        row2.addStretch(1)
        lay.addLayout(row2)
        doc = QPushButton("Translate whole document…")
        doc.setIcon(icons.icon("page"))
        doc.clicked.connect(self.documentRequested.emit)
        lay.addWidget(doc)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setObjectName("muted")
        lay.addWidget(self.info)
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(600)
        self._debounce.timeout.connect(self.translate)

    def showEvent(self, e):
        super().showEvent(e)
        self.check_online()

    def check_online(self):
        if self._online_thread and self._online_thread.isRunning():
            return
        self._online_thread = _OnlineThread(self)
        self._online_thread.result.connect(self._set_online)
        self._online_thread.start()

    def _set_online(self, ok: bool):
        self.status_dot.setText("● Online" if ok else "● Offline")
        self.status_dot.setStyleSheet(f"color: {'#13DFA8' if ok else '#e5484d'};")
        self.status_dot.setToolTip("" if ok else "Translation needs an internet connection")

    def _swap(self):
        s, d = self.src.currentData(), self.dst.currentData()
        if s == "auto":
            return
        self.src.setCurrentIndex(self.src.findData(d))
        self.dst.setCurrentIndex(self.dst.findData(s))
        if self.output.toPlainText():
            self.input.setPlainText(self.output.toPlainText())
            self.output.clear()

    def set_source_text(self, text: str, auto: bool = True):
        text = (text or "").strip()
        if not text:
            return
        self.input.setPlainText(text)
        if auto and self.live.isChecked() and self.isVisible():
            self._debounce.start()

    def translate(self):
        text = self.input.toPlainText().strip()
        if not text:
            return
        if self._thread and self._thread.isRunning():
            self._debounce.start()
            return
        cfg = engine_config()
        cfg["engine"] = self.engine.currentData()
        self.go.setEnabled(False)
        self.info.setText("Translating…")
        self._thread = _TranslateThread(text, self.dst.currentData(), self.src.currentData(), cfg, self)
        self._thread.done.connect(self._done)
        self._thread.failed.connect(self._failed)
        self._thread.finished.connect(lambda: self.go.setEnabled(True))
        self._thread.start()

    def _done(self, text, detected):
        self.output.setPlainText(text)
        self._set_online(True)
        if detected and self.src.currentData() == "auto":
            self.info.setText(f"Detected: {LANG_NAMES.get(detected, detected)}")
        else:
            self.info.setText("")

    def _failed(self, msg, offline):
        self.info.setText(msg)
        if offline:
            self._set_online(False)


class TranslateDocDialog(QDialog):
    def __init__(self, page_count: int, kind: str = "pdf", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Translate document")
        self.setMinimumWidth(440)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.engine = QComboBox()
        for code, name in ENGINES:
            self.engine.addItem(name, code)
        self.engine.setCurrentIndex(max(0, self.engine.findData(settings.get("translate/engine", "google"))))
        form.addRow("Engine", self.engine)
        self.src = lang_combo(True, "auto")
        self.dst = lang_combo(False, settings.get("translate/target", "en"))
        form.addRow("From", self.src)
        form.addRow("To", self.dst)
        self.range = QLineEdit()
        self.range.setPlaceholderText(f"All {page_count} pages, or e.g. 1-3, 5")
        form.addRow("Pages", self.range)
        self.out_pdf = QRadioButton("PDF with the same layout")
        self.out_docx = QRadioButton("Word document (.docx)")
        self.out_txt = QRadioButton("Plain text (.txt)")
        self.out_pdf.setChecked(True)
        form.addRow("Output", self.out_pdf)
        form.addRow("", self.out_docx)
        form.addRow("", self.out_txt)
        self.cover = QComboBox()
        self.cover.addItem("Automatic", None)
        self.cover.addItem("Scanned pages: cover original text", True)
        self.cover.addItem("Digital text: replace original text", False)
        if kind == "djvu":
            self.cover.setCurrentIndex(1)
        form.addRow("Page type", self.cover)
        lay.addLayout(form)
        note = QLabel("Needs an internet connection. The original file is not changed; the translation "
                      "opens as a new document.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        lay.addWidget(note)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Translate")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.page_count = page_count

    def output(self) -> str:
        return "pdf" if self.out_pdf.isChecked() else ("docx" if self.out_docx.isChecked() else "txt")
