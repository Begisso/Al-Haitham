"""Run long tasks in a separate process with a cancellable progress dialog."""
from __future__ import annotations

import multiprocessing as mp
import queue as _queue

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QProgressDialog, QWidget

from . import job_entry


class Job(QObject):
    progress = Signal(int, int, str)
    finished = Signal(object)
    failed = Signal(str, str)

    def __init__(self, name: str, kwargs: dict, parent=None):
        super().__init__(parent)
        self.name = name
        self.kwargs = kwargs
        self._ctx = mp.get_context("spawn")
        self._q = self._ctx.Queue()
        self._proc = None
        self._timer = QTimer(self)
        self._timer.setInterval(80)
        self._timer.timeout.connect(self._poll)
        self._done = False

    def start(self) -> None:
        self._proc = self._ctx.Process(target=job_entry.run_job, args=(self.name, self.kwargs, self._q), daemon=True)
        self._proc.start()
        self._timer.start()

    def cancel(self) -> None:
        self._done = True
        self._timer.stop()
        if self._proc and self._proc.is_alive():
            self._proc.terminate()

    def _poll(self) -> None:
        try:
            while True:
                msg = self._q.get_nowait()
                kind = msg[0]
                if kind == "progress":
                    self.progress.emit(msg[1], msg[2], msg[3])
                elif kind == "done":
                    self._finish()
                    self.finished.emit(msg[1])
                    return
                elif kind == "error":
                    self._finish()
                    self.failed.emit(msg[1], msg[2])
                    return
        except _queue.Empty:
            pass
        if self._proc and not self._proc.is_alive() and not self._done:
            # the process died without reporting (crash or out of memory)
            try:
                msg = self._q.get(timeout=0.3)
                if msg[0] == "done":
                    self._finish()
                    self.finished.emit(msg[1])
                    return
                if msg[0] == "error":
                    self._finish()
                    self.failed.emit(msg[1], msg[2])
                    return
            except _queue.Empty:
                pass
            self._finish()
            self.failed.emit("The background task stopped unexpectedly.", "")

    def _finish(self) -> None:
        self._done = True
        self._timer.stop()


def run_with_progress(parent: QWidget, title: str, name: str, kwargs: dict, on_done, on_error=None) -> Job:
    """Start a job and show a non-blocking progress dialog for it."""
    dlg = QProgressDialog(title, "Cancel", 0, 100, parent)
    dlg.setWindowTitle(title)
    dlg.setWindowModality(Qt.WindowModality.WindowModal)
    dlg.setMinimumDuration(250)
    dlg.setAutoClose(False)
    dlg.setAutoReset(False)
    dlg.setMinimumWidth(380)
    dlg.setValue(0)
    job = Job(name, kwargs, parent)

    def prog(done, total, msg):
        dlg.setMaximum(max(1, total))
        dlg.setValue(min(done, total))
        if msg:
            dlg.setLabelText(f"{title}\n{msg}")

    def finished(result):
        dlg.close()
        on_done(result)
        job.deleteLater()

    def failed(message, tb):
        dlg.close()
        if on_error:
            on_error(message, tb)
        else:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.warning(parent, title, message)
        job.deleteLater()

    job.progress.connect(prog)
    job.finished.connect(finished)
    job.failed.connect(failed)
    dlg.canceled.connect(job.cancel)
    job.start()
    return job
