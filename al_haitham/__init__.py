"""Al-Haitham: portable PDF / DjVu viewer and editor with Word, Excel and Visio tools."""
import os as _os
import sys as _sys

APP_NAME = "Al-Haitham"
APP_ID = "AlHaitham"
VERSION = "1.1.0"
ORG = "Al-Haitham"
COPYRIGHT = "Copyright (C) 2026 Begisso"
SOURCE_URL = "https://github.com/Begisso/Al-Haitham"

# PyMuPDF auto-imports the optional ONNX-based "pymupdf.layout" analyser when it
# is installed. It is slow to start and very large, so the app always uses the
# classic (fast) table finder instead - identical behaviour in dev and frozen builds.
_os.environ.setdefault("PYMUPDF_SUGGEST_LAYOUT_ANALYZER", "0")


class _BlockOptional:
    _blocked = ("pymupdf.layout", "pymupdf_layout", "onnxruntime")

    def find_spec(self, name, path=None, target=None):
        if any(name == b or name.startswith(b + ".") for b in self._blocked):
            raise ImportError(f"{name} is disabled in Al-Haitham")
        return None


if not any(isinstance(f, _BlockOptional) for f in _sys.meta_path):
    _sys.meta_path.insert(0, _BlockOptional())
