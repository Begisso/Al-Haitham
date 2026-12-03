"""Application start-up: single instance, theme, render workers, main window."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import traceback

from PySide6.QtCore import QByteArray, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

from . import APP_ID, APP_NAME, ORG, VERSION, paths, settings


def _server_name() -> str:
    user = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
    return f"{APP_ID}-{hashlib.sha1(user.encode('utf-8', 'replace')).hexdigest()[:10]}"


def forward_to_running(files: list[str]) -> bool:
    """Hand the files to an already running window. True if one answered."""
    sock = QLocalSocket()
    sock.connectToServer(_server_name())
    if not sock.waitForConnected(300):
        return False
    sock.write(QByteArray(json.dumps({"files": files}).encode("utf-8")))
    sock.flush()
    sock.waitForBytesWritten(1500)
    sock.disconnectFromServer()
    return True


def listen(on_files) -> QLocalServer | None:
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    if not server.listen(_server_name()):
        QLocalServer.removeServer(_server_name())   # stale after a crash
        if not server.listen(_server_name()):
            return None

    def accept():
        while server.hasPendingConnections():
            conn = server.nextPendingConnection()
            buf = bytearray()

            def read(conn=conn, buf=buf):
                buf.extend(bytes(conn.readAll().data()))

            def done(conn=conn, buf=buf):
                read()
                try:
                    on_files(json.loads(buf.decode("utf-8") or "{}").get("files", []))
                except ValueError:
                    pass
                conn.deleteLater()
            conn.readyRead.connect(read)
            conn.disconnected.connect(done)
    server.newConnection.connect(accept)
    return server


def _install_excepthook():
    log_path = paths.temp_dir() / "al-haitham-errors.log"
    showing = []

    def hook(etype, value, tb):
        text = "".join(traceback.format_exception(etype, value, tb))
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(text + "\n")
        except OSError:
            pass
        try:
            sys.__stderr__ and sys.__stderr__.write(text)
        except Exception:  # noqa: BLE001
            pass
        if issubclass(etype, KeyboardInterrupt) or showing or QApplication.instance() is None:
            return
        showing.append(1)
        try:
            box = QMessageBox(QMessageBox.Icon.Warning, APP_NAME,
                              f"Something went wrong: {value}\n\nYour documents are still open; you can keep "
                              "working and save them.", QMessageBox.StandardButton.Ok)
            box.setDetailedText(text)
            box.exec()
        finally:
            showing.clear()
    sys.excepthook = hook


def _clean_temp():
    """Remove leftovers of earlier sessions (files still in use are skipped)."""
    root = paths.temp_dir()
    for entry in root.iterdir():
        if entry.name == "al-haitham-errors.log":
            continue
        try:
            shutil.rmtree(entry) if entry.is_dir() else entry.unlink()
        except OSError:
            pass


def main(argv: list[str]) -> int:
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"{ORG}.{APP_ID}")
        except Exception:  # noqa: BLE001 - cosmetic (taskbar grouping and icon)
            pass
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(ORG)
    app.setApplicationVersion(VERSION)
    app.setWindowIcon(QIcon(paths.asset("icon.ico")))

    files = [os.path.abspath(a) for a in argv[1:] if not a.startswith("-")]
    if "--new-instance" not in argv and forward_to_running(files):
        return 0

    from .ui import theme
    theme.apply(app, settings.get("theme", "dark"))
    _install_excepthook()
    _clean_temp()

    from .core.render_service import RenderService
    from .ui.main_window import MainWindow
    service = RenderService(cache_mb=int(settings.get("render/cache_mb", 512) or 512))
    service.start(int(settings.get("render/workers", 0) or 0) or None)

    win = MainWindow(service)

    def receive(paths_in):
        if win.isMinimized():
            win.showNormal()
        win.raise_()
        win.activateWindow()
        win.open_paths([p for p in paths_in if p])
    win.ipc_server = listen(receive)   # kept alive for the whole session

    if settings.get("window/geometry") is None:
        win.showMaximized()
    else:
        win.show()

    def first_files():
        if files:
            win.open_paths(files)
        else:
            win.restore_session()
    QTimer.singleShot(0, first_files)
    try:
        rc = app.exec()
    finally:
        service.shutdown()
        _clean_temp()
    return rc
