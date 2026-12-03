"""Entry point executed inside a job process (no Qt). Long conversions and
translations run here so the interface never freezes; progress is reported
through a multiprocessing queue."""
from __future__ import annotations

import traceback


def _task(name: str):
    from . import convert, ocr, pdf_translate
    table = {
        "pdf_to_docx": convert.pdf_to_docx,
        "pdf_to_xlsx": convert.pdf_to_xlsx,
        "pdf_to_vsdx": convert.pdf_to_vsdx,
        "pdf_to_images": convert.pdf_to_images,
        "pdf_to_text": convert.pdf_to_text,
        "djvu_to_pdf": convert.djvu_to_pdf,
        "djvu_convert": convert.djvu_convert,
        "images_to_pdf": convert.images_to_pdf,
        "merge_pdfs": convert.merge_pdfs,
        "split_pdf": convert.split_pdf,
        "compress_pdf": convert.compress_pdf,
        "ocr_pdf": ocr.ocr_pdf,
        "translate_pdf": pdf_translate.translate_pdf,
        "translate_text_document": pdf_translate.translate_text_document,
    }
    return table[name]


def run_job(name: str, kwargs: dict, queue) -> None:
    import al_haitham  # noqa: F401  (applies the optional-module guard)

    def progress(done, total, message=""):
        try:
            queue.put(("progress", int(done), int(total), str(message)))
        except Exception:
            pass

    try:
        result = _task(name)(progress=progress, **kwargs)
        queue.put(("done", result))
    except Exception as exc:
        queue.put(("error", str(exc) or exc.__class__.__name__, traceback.format_exc()))
