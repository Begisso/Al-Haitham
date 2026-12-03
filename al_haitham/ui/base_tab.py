"""Common interface of every document tab (PDF/DjVu viewer, Word, Excel and diagram editors)."""
from __future__ import annotations

import os

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QMessageBox, QWidget


class BaseTab(QWidget):
    titleChanged = Signal()
    modifiedChanged = Signal(bool)
    statusMessage = Signal(str)
    openRequested = Signal(str)          # open a file in a new tab
    selectionTextChanged = Signal(str)   # feeds the live translator
    translatorRequested = Signal()       # show the translator panel
    tabRequested = Signal(object)        # add a ready-made tab (e.g. a translated copy)

    kind = "doc"
    file_filter = "All files (*.*)"
    default_ext = ""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.path: str | None = None
        self.suggested_name = "Untitled"
        self._modified = False
        self.ribbon_widget = None

    # -- identity --------------------------------------------------------
    def title(self) -> str:
        return os.path.basename(self.path) if self.path else self.suggested_name

    def tooltip(self) -> str:
        return self.path or self.suggested_name

    def is_modified(self) -> bool:
        return self._modified

    def set_modified(self, on: bool = True) -> None:
        if on != self._modified:
            self._modified = on
            self.modifiedChanged.emit(on)
            self.titleChanged.emit()

    # -- to be implemented by subclasses ---------------------------------
    def ribbon(self):
        return self.ribbon_widget

    def can_save(self) -> bool:
        return True

    def save(self) -> bool:
        if not self.path:
            return self.save_as()
        return self.save_to(self.path)

    def save_as(self) -> bool:
        from .dialogs import save_file_dialog
        base = self.path or os.path.join(os.path.expanduser("~"), "Documents", self.suggested_name)
        root = os.path.splitext(base)[0]
        path = save_file_dialog(self, "Save as", root + self.default_ext, self.file_filter)
        if not path:
            return False
        if self.save_to(path):
            self.path = path
            self.titleChanged.emit()
            return True
        return False

    def save_to(self, path: str) -> bool:  # pragma: no cover - abstract
        raise NotImplementedError

    def print_document(self) -> None:
        pass

    def selected_text(self) -> str:
        return ""

    def insert_text(self, text: str) -> None:
        pass

    def add_note(self, text: str) -> None:
        self.insert_text(text)

    def translate_document(self) -> None:
        pass

    def show_find(self) -> None:
        pass

    def undo(self) -> None:
        pass

    def redo(self) -> None:
        pass

    def activated(self) -> None:
        """The tab became the current one."""

    def shutdown(self) -> None:
        """Release resources before the tab is destroyed."""

    def close_request(self) -> bool:
        """Ask about unsaved changes; return True if the tab may close."""
        if not self.is_modified():
            return True
        r = QMessageBox.question(self, "Unsaved changes", f"Save changes to “{self.title()}”?",
                                 QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard |
                                 QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Save)
        if r == QMessageBox.StandardButton.Cancel:
            return False
        if r == QMessageBox.StandardButton.Save:
            return self.save()
        return True
