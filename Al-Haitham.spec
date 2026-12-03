# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec: one portable, windowed Al-Haitham.exe.  Build with  .\build.ps1
import os
import re
import sys

sys.path.insert(0, os.path.abspath("."))
from al_haitham import APP_NAME, COPYRIGHT, VERSION  # noqa: E402

from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable,  # noqa: E402
                                                 VarFileInfo, VarStruct, VSVersionInfo)

ver = tuple(int(x) for x in (VERSION.split(".") + ["0", "0", "0"])[:4])
version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=ver, prodvers=ver, mask=0x3F, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0),
    kids=[
        StringFileInfo([StringTable("040904B0", [
            StringStruct("CompanyName", APP_NAME),
            StringStruct("FileDescription", f"{APP_NAME} - PDF and DjVu viewer and editor"),
            StringStruct("FileVersion", VERSION),
            StringStruct("InternalName", APP_NAME),
            StringStruct("LegalCopyright", f"{COPYRIGHT}. Licensed under AGPL-3.0."),
            StringStruct("OriginalFilename", f"{APP_NAME}.exe"),
            StringStruct("ProductName", APP_NAME),
            StringStruct("ProductVersion", VERSION),
        ])]),
        VarFileInfo([VarStruct("Translation", [1033, 1200])]),
    ],
)

datas = [("assets/icon.ico", "assets"), ("assets/icon.png", "assets")]
if os.path.isdir("vendor/djvulibre"):
    datas.append(("vendor/djvulibre", "djvulibre"))

excludes = [
    # never used, and large
    "tkinter", "_tkinter", "unittest", "pydoc", "doctest", "lib2to3", "pdb", "test",
    "numpy", "pandas", "matplotlib", "scipy", "IPython", "pytest", "setuptools", "pkg_resources",
    "PIL", "onnxruntime", "pymupdf.layout", "pymupdf_layout", "pymupdf4llm", "fitz_old",
    # pulled in only through optional PyMuPDF extras; the app uses urllib and httpx
    "requests", "urllib3", "cryptography", "OpenSSL",
    # Qt modules the app does not import
    "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets", "PySide6.QtQuickControls2",
    "PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets", "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtXml",
    "PySide6.QtDBus", "PySide6.QtDesigner", "PySide6.QtHelp", "PySide6.QtUiTools", "PySide6.QtConcurrent",
    "PySide6.QtMultimedia", "PySide6.QtWebEngineCore", "PySide6.QtPdf", "PySide6.QtCharts",
    # optional cloud back-ends of the anthropic SDK
    "boto3", "botocore", "google.auth", "google.cloud",
]

a = Analysis(
    ["main.py"],
    pathex=[os.path.abspath(".")],
    binaries=[],
    datas=datas,
    hiddenimports=["al_haitham.core.render_worker", "al_haitham.core.job_entry"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=1,
)

# Trim what the Qt hook drags in but a widgets-only app never loads.
_drop = re.compile(
    r"(opengl32sw\.dll|d3dcompiler_\d+\.dll|Qt6(Qml|Quick|Lottie|Labs|Designer|Help|Test|Sql|Pdf|VirtualKeyboard|"
    r"ShaderTools|OpenGL|DBus|Concurrent)\w*\.dll|pyside6qml|[\\/]qml[\\/]|[\\/]translations[\\/]|"
    r"qtvirtualkeyboard|qminimal|qoffscreen|qdirect2d|networkinformation|qtuiotouch|"
    r"plugins[\\/](tls|generic|sqldrivers|multimedia|position|sensors|webview|scenegraph|qmltooling)[\\/])",
    re.IGNORECASE)
# PyMuPDF's optional ONNX layout analyser: ~30 MB of models the app never loads.
_drop_data = re.compile(r"pymupdf[\\/]layout[\\/]|pymupdf4llm", re.IGNORECASE)
# Dependencies PyInstaller resolved from tools on PATH (Git's MinGW runtime, etc.) are never shipped:
# the DjVuLibre runtime travels in its own folder, next to libdjvulibre.
_foreign = re.compile(r"[\\/](Git|msys64|mingw64|ucrt64|cygwin64)[\\/]", re.IGNORECASE)
a.binaries = [b for b in a.binaries
              if not _drop.search(b[0]) and not _drop.search(b[1]) and not _foreign.search(b[1])]
# Dependency analysis also copies the DjVuLibre runtime to the bundle root; it belongs only in djvulibre/.
_vendor = os.path.normcase(os.path.abspath("vendor/djvulibre"))
a.binaries = [b for b in a.binaries
              if not (os.path.dirname(b[0]) == "" and os.path.normcase(os.path.dirname(b[1])) == _vendor)]
a.datas = [d for d in a.datas if not _drop.search(d[0]) and not _drop_data.search(d[0])]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name=APP_NAME,
    icon="assets/icon.ico",
    version=version_info,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,            # UPX slows start-up and trips antivirus heuristics
    console=False,
    disable_windowed_traceback=False,
    runtime_tmpdir=None,
)
