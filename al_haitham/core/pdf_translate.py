"""Translate a PDF while keeping its layout (runs in a job process, no Qt).

Each text block is translated, the original text is removed with a redaction
that keeps images and vector graphics, and the translation is typeset back into
the same box (shrinking the font when the translation is longer). For scanned
documents (text only in an invisible OCR layer) the block is covered with a
white box instead, so the translation is readable over the picture.
"""
from __future__ import annotations

import html
import os

from .translate import RTL, make_engine


def _noop(*_a, **_k):
    pass


def _block_style(block):
    sizes, colors, bold = [], [], 0
    chars = 0
    for ln in block["lines"]:
        for s in ln["spans"]:
            n = len(s["text"].strip())
            if not n:
                continue
            chars += n
            sizes.append((s["size"], n))
            colors.append((s.get("color", 0), n))
            if s.get("flags", 0) & 16 or "bold" in (s.get("font") or "").lower():
                bold += n
    if not chars:
        return 11.0, "#000000", False
    size = max(sizes, key=lambda x: x[1])[0]
    col = max(colors, key=lambda x: x[1])[0]
    return size, "#%06x" % col, bold > chars / 2


def _block_text(block) -> str:
    lines = []
    for ln in block["lines"]:
        t = "".join(s["text"] for s in ln["spans"]).strip()
        if t:
            lines.append(t)
    out = ""
    for t in lines:
        if out.endswith("-") and t[:1].islower():
            out = out[:-1] + t
        elif out:
            out += " " + t
        else:
            out = t
    return out


def translate_pdf(src, out_path, target: str, source: str = "auto", engine_cfg: dict | None = None,
                  pages=None, password=None, cover: bool | None = None, progress=_noop):
    import pymupdf
    from .convert import open_pdf

    if isinstance(src, str) and src.lower().endswith((".djvu", ".djv")):
        # DjVu: make a searchable PDF first, then translate it as a scan.
        import shutil
        import tempfile
        from .convert import djvu_to_pdf
        tmp = tempfile.mkdtemp(prefix="alh-tr-")
        try:
            pdf = os.path.join(tmp, "source.pdf")
            djvu_to_pdf(src, pdf, dpi=200, pages=pages,
                        progress=lambda d, t, m="": progress(int(5 * d / max(1, t)), 100, "Converting DjVu"))
            return translate_pdf(pdf, out_path, target, source, engine_cfg, None, None,
                                 True if cover is None else cover, progress)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    doc = open_pdf(src, password)
    plist = pages or list(range(doc.page_count))
    engine = make_engine(engine_cfg or {})
    progress(0, 100, "Reading text")
    jobs = []  # (page_no, bbox, text, size, color, bold, invisible)
    for p in plist:
        page = doc[p]
        d = page.get_text("dict", flags=pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_MEDIABOX_CLIP)
        for b in d["blocks"]:
            if b["type"] != 0:
                continue
            text = _block_text(b)
            if not text or not any(ch.isalpha() for ch in text):
                continue
            size, color, bold = _block_style(b)
            jobs.append((p, tuple(b["bbox"]), text, size, color, bold))
    if not jobs:
        raise ValueError("No translatable text found (scanned pages without a text layer?).")

    texts = [j[2] for j in jobs]
    results = engine.translate_batch(texts, target, source,
                                     progress=lambda d, t: progress(5 + int(80 * d / max(1, t)), 100,
                                                                    f"Translating {d}/{t} blocks"))
    progress(86, 100, "Typesetting")
    rtl = target.split("-")[0] in RTL
    scanned_pages = set()
    if cover is None:
        # A page whose images cover most of it is a scan: its text is an invisible OCR layer.
        for p in plist:
            page = doc[p]
            area = 0.0
            for info in page.get_image_info():
                r = pymupdf.Rect(info["bbox"]) & page.rect
                if r.is_valid:
                    area += r.width * r.height
            if area > page.rect.width * page.rect.height * 0.7:
                scanned_pages.add(p)
    by_page: dict[int, list] = {}
    for j, tr in zip(jobs, results):
        by_page.setdefault(j[0], []).append((j, tr))
    for n, (p, items) in enumerate(by_page.items()):
        page = doc[p]
        is_scan = (p in scanned_pages) if cover is None else cover
        if not is_scan:
            for (job, _tr) in items:
                page.add_redact_annot(pymupdf.Rect(job[1]))
            kw = {}
            for name, const in (("images", "PDF_REDACT_IMAGE_NONE"), ("graphics", "PDF_REDACT_LINE_ART_NONE")):
                if hasattr(pymupdf, const):
                    kw[name] = getattr(pymupdf, const)
            try:
                page.apply_redactions(**kw)
            except TypeError:
                page.apply_redactions(images=getattr(pymupdf, "PDF_REDACT_IMAGE_NONE", 0))
        for (job, tr) in items:
            _, bbox, _text, size, color, bold = job
            rect = pymupdf.Rect(bbox)
            if is_scan:
                page.draw_rect(rect + (-1, -1, 1, 1), color=None, fill=(1, 1, 1), overlay=True)
            css = (f"* {{font-family: sans-serif; font-size: {size:.1f}pt; color: {color};"
                   f"{' font-weight: bold;' if bold else ''}{' direction: rtl; text-align: right;' if rtl else ''}"
                   f" line-height: 1.1;}}")
            try:
                page.insert_htmlbox(rect, html.escape(tr or ""), css=css, scale_low=0)
            except Exception:
                try:
                    page.insert_textbox(rect, tr or "", fontsize=size * 0.8, fontname="helv")
                except Exception:
                    pass
        progress(86 + int(12 * (n + 1) / max(1, len(by_page))), 100, f"Page {p + 1}")
    progress(99, 100, "Saving")
    doc.save(out_path, garbage=3, deflate=True)
    return out_path


def translate_text_document(pages_text: list[str], target: str, source: str, engine_cfg: dict,
                            progress=_noop) -> list[str]:
    """Translate page texts paragraph by paragraph (used for DjVu text export and Word documents)."""
    engine = make_engine(engine_cfg or {})
    paras, owners = [], []
    for pi, txt in enumerate(pages_text):
        for para in txt.split("\n\n"):
            if para.strip():
                paras.append(" ".join(para.split("\n")))
                owners.append(pi)
    res = engine.translate_batch(paras, target, source,
                                 progress=lambda d, t: progress(int(95 * d / max(1, t)), 100, f"{d}/{t}"))
    out = [[] for _ in pages_text]
    for o, r in zip(owners, res):
        out[o].append(r)
    return ["\n\n".join(x) for x in out]
