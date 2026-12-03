"""Text recognition (OCR) with the engine built into Windows 10 and 11.

It works offline and needs no extra programs: Windows.Media.Ocr is reached
through the `winrt` projection packages. Each selected language runs its own
recogniser over the page, and line by line the reading that looks most
plausible is kept: an English engine reading Cyrillic produces mixed-script
nonsense such as "CBeT pacnpocTpaH9eTC9", and the other way round.

Coordinates returned here are PDF page coordinates of the *unrotated* page,
the same space PyMuPDF's get_text() and insert functions use.
"""
from __future__ import annotations

import asyncio
import os
import statistics
import threading

MAX_SIDE = 6000          # Windows OCR accepts at most 10000 px per side
DEFAULT_DPI = 300
# letters (and marks) that reach below the baseline: a line box with one of them spans about
# 0.93 em, without them about 0.74 em (cap height)
DESCENDERS = set("gjpqy,;()[]{}|@$QрудфщцзДЦЩЁ")


def font_size_for(height: float, text: str) -> tuple[float, float]:
    """(font size, depth of the baseline above the box bottom) for a text line box."""
    if any(c in DESCENDERS for c in text):
        size = height / 0.93
        return size, size * 0.21
    size = height / 0.74
    return size, size * 0.015

_lang_cache: list | None = None
_engines: dict = {}
_lock = threading.Lock()


def _fitz():
    import pymupdf
    return pymupdf


# ------------------------------------------------------------------ engine
def _winrt():
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    import winrt.windows.storage.streams as streams
    return OcrEngine, SoftwareBitmap, BitmapPixelFormat, Language, streams


def _in_thread(fn, *args):
    """Run fn in a fresh thread: WinRT calls must not run on a COM single-threaded
    apartment such as Qt's GUI thread, and asyncio must not meet a running loop."""
    box = {}

    def run():
        try:
            box["result"] = fn(*args)
        except BaseException as e:  # noqa: BLE001 - re-raised in the caller
            box["error"] = e
    t = threading.Thread(target=run, name="ocr", daemon=True)
    t.start()
    t.join()
    if "error" in box:
        raise box["error"]
    return box.get("result")


def languages() -> list[tuple[str, str]]:
    """Installed recogniser languages, in the user's preference order: [(tag, name)]."""
    global _lang_cache
    if _lang_cache is None:
        def query():
            OcrEngine = _winrt()[0]
            return [(lang.language_tag, lang.display_name) for lang in OcrEngine.available_recognizer_languages]
        try:
            _lang_cache = _in_thread(query)
        except Exception:
            _lang_cache = []
    return list(_lang_cache)


def available() -> bool:
    return bool(languages())


def default_languages() -> list[str]:
    return [tag for tag, _n in languages()]


def _engine(tag: str):
    eng = _engines.get(tag)
    if eng is None:
        OcrEngine, _sb, _pf, Language, _s = _winrt()
        eng = OcrEngine.try_create_from_language(Language(tag))
        if eng is None:
            raise ValueError(f"The OCR language {tag} is not installed.")
        _engines[tag] = eng
    return eng


def _bitmap(samples: bytes, width: int, height: int, n: int):
    """Raw RGB / RGBA / gray samples -> SoftwareBitmap (BGRA8)."""
    _oe, SoftwareBitmap, BitmapPixelFormat, _l, streams = _winrt()
    count = width * height
    out = bytearray(count * 4)
    if n >= 3:
        out[0::4] = samples[2::n]
        out[1::4] = samples[1::n]
        out[2::4] = samples[0::n]
    else:
        out[0::4] = samples[0::n]
        out[1::4] = samples[0::n]
        out[2::4] = samples[0::n]
    out[3::4] = b"\xff" * count
    w = streams.DataWriter()
    w.write_bytes(bytes(out))
    return SoftwareBitmap.create_copy_from_buffer(w.detach_buffer(), BitmapPixelFormat.BGRA8, width, height)


def _recognize_raw(samples, width, height, n, tags):
    """{tag: [(text, [(x, y, w, h, word), ...]), ...]} in pixels."""
    with _lock:
        bmp = _bitmap(samples, width, height, n)

        async def run_all():
            res = {}
            for tag in tags:
                r = await _engine(tag).recognize_async(bmp)
                lines = []
                for ln in r.lines:
                    words = []
                    for w in ln.words:
                        b = w.bounding_rect
                        words.append((b.x, b.y, b.width, b.height, w.text))
                    if words:
                        lines.append((ln.text, words))
                res[tag] = lines
            return res
        return asyncio.run(run_all())


# ---------------------------------------------------------------- choosing
def _script(ch: str) -> str | None:
    if not ch.isalpha():
        return None
    o = ord(ch)
    if o < 0x250 or 0x1E00 <= o < 0x1F00:
        return "Latn"
    if 0x370 <= o < 0x400 or 0x1F00 <= o < 0x2000:
        return "Grek"
    if 0x400 <= o < 0x530:
        return "Cyrl"
    if 0x590 <= o < 0x600 or 0xFB1D <= o < 0xFB50:
        return "Hebr"
    if 0x600 <= o < 0x780 or 0xFB50 <= o <= 0xFEFF:
        return "Arab"
    if 0x3040 <= o < 0x3100 or 0x3400 <= o < 0xA000 or 0xAC00 <= o < 0xD7B0 or 0xF900 <= o < 0xFB00:
        return "Hani"
    return "Other"


_TAG_SCRIPT = {"ru": "Cyrl", "uk": "Cyrl", "be": "Cyrl", "bg": "Cyrl", "sr": "Cyrl", "mk": "Cyrl", "kk": "Cyrl",
               "el": "Grek", "he": "Hebr", "ar": "Arab", "fa": "Arab", "ur": "Arab",
               "zh": "Hani", "ja": "Hani", "ko": "Hani"}


def _tag_script(tag: str) -> str:
    return _TAG_SCRIPT.get(tag.split("-")[0].lower(), "Latn")


def _word_penalty(word: str, engine_script: str) -> float:
    letters = [c for c in word if c.isalpha()]
    if not letters:
        return 0.0
    p = 0.0
    scripts = {_script(c) for c in letters}
    if len(scripts) > 1:
        p += 3.0                                  # "Cвет", "Ligнt"
    core = "".join(c for c in word if c.isalnum())
    # letters and digits alternating inside a word: "0ptics", "pacnpocTpaH9eTC9", "1,250.OO"
    p += min(3, sum(1 for a, b in zip(core, core[1:]) if a.isdigit() != b.isdigit()))
    if any(c.isdigit() for c in word) and all(c in "OoIlSsBZz|" for c in letters):
        p += 1.0
    alpha = "".join(letters)
    if len(scripts) == 1 and scripts <= {"Latn", "Cyrl", "Grek"} and len(alpha) > 1:
        if not (alpha.islower() or alpha.isupper() or (alpha[0].isupper() and alpha[1:].islower())):
            p += 1.0                              # odd capitals inside a word: "CBeT", "ВооК", "KHura"
    if scripts and next(iter(scripts)) != engine_script and len(scripts) == 1:
        p += 0.3                                  # prefer the engine made for this script on a tie
    return p


def _line_penalty(words, tag: str) -> float:
    if not words:
        return 99.0
    s = _tag_script(tag)
    return sum(_word_penalty(w[4], s) for w in words) / len(words)


def _overlap(a, b) -> float:
    ix = min(a[2], b[2]) - max(a[0], b[0])
    iy = min(a[3], b[3]) - max(a[1], b[1])
    if ix <= 0 or iy <= 0:
        return 0.0
    area = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return ix * iy / max(area, 1e-6)


def _choose(results: dict, tags: list[str]) -> list[dict]:
    """Merge the readings of several engines: one reading per line."""
    cands = []
    for rank, tag in enumerate(tags):
        for text, words in results.get(tag, []):
            ws = [(x, y, x + w, y + h, t) for x, y, w, h, t in words]
            bbox = (min(w[0] for w in ws), min(w[1] for w in ws), max(w[2] for w in ws), max(w[3] for w in ws))
            cands.append({"text": " ".join(w[4] for w in ws), "bbox": bbox, "words": ws, "lang": tag,
                          "rank": rank, "penalty": _line_penalty(ws, tag)})
    groups: list[list[dict]] = []
    for c in cands:
        for g in groups:
            if _overlap(g[0]["bbox"], c["bbox"]) > 0.5:
                g.append(c)
                break
        else:
            groups.append([c])
    out: list[dict] = []
    for g in groups:
        best = min(g, key=lambda c: (round(c["penalty"], 6), c["rank"]))
        if any(_overlap(best["bbox"], o["bbox"]) > 0.5 for o in out):
            continue
        out.append(best)
    out.sort(key=lambda c: (round(c["bbox"][1] / 4), c["bbox"][0]))
    return out


# --------------------------------------------------------------- recognise
def recognize_page(page, tags: list[str] | None = None, dpi: int = DEFAULT_DPI) -> list[dict]:
    """OCR one PyMuPDF page. Returns lines: {"text", "bbox", "words": [(x0, y0, x1, y1, text)], "lang"}
    with coordinates in unrotated page space."""
    fitz = _fitz()
    tags = [t for t in (tags or default_languages())]
    if not tags:
        raise RuntimeError("No OCR languages are installed in Windows.")
    r = page.rect
    zoom = min(dpi / 72.0, MAX_SIDE / max(r.width, r.height, 1))
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False, colorspace=fitz.csRGB)
    return recognize_pixmap(pix, tags, zoom, page.derotation_matrix)


def recognize_pixmap(pix, tags, zoom: float, derotate=None) -> list[dict]:
    """OCR a PyMuPDF pixmap rendered at `zoom`; derotate maps rotated-page to unrotated-page points."""
    fitz = _fitz()
    raw = _in_thread(_recognize_raw, bytes(pix.samples), pix.width, pix.height, pix.n, list(tags))
    lines = _choose(raw, list(tags))
    m = fitz.Matrix(1 / zoom, 1 / zoom)
    if derotate is not None:
        m = m * derotate

    def tr(b):
        q = fitz.Rect(b) * m
        q.normalize()
        return (q.x0, q.y0, q.x1, q.y1)
    for ln in lines:
        _x0, ly0, _x1, ly1 = ln["bbox"]
        # words span the full line height: steadier font sizes and selection boxes
        ln["words"] = [(*tr((w[0], ly0, w[2], ly1)), w[4]) for w in ln["words"]]
        ln["bbox"] = tr(ln["bbox"])
        ln.pop("rank", None)
        ln.pop("penalty", None)
    return lines


# --------------------------------------------------------------- text layer
_fonts: dict = {}


def _font_for(text: str):
    """Smallest font that has every glyph: built-in Helvetica (Latin, Greek, Cyrillic),
    then Arial from Windows (Hebrew, Arabic), then the built-in CJK font."""
    fitz = _fitz()
    order = ["helv", "arial", "cjk"]
    for name in order:
        f = _fonts.get(name)
        if f is None:
            try:
                if name == "arial":
                    path = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "arial.ttf")
                    f = fitz.Font(fontfile=path) if os.path.exists(path) else False
                else:
                    f = fitz.Font(name)
            except Exception:
                f = False
            _fonts[name] = f
        if f and all(f.has_glyph(ord(c)) or c.isspace() for c in text):
            return f
    return _fonts.get("cjk") or fitz.Font("cjk")


def _lines_of(words):
    """Group words (display space) into lines: consecutive words sharing a baseline."""
    lines, cur = [], []
    for w in words:
        if cur:
            p = cur[-1]
            h = max(p[3] - p[1], 1.0)
            if abs(w[3] - p[3]) > 0.35 * h or w[0] < p[0] - 0.5 * h:
                lines.append(cur)
                cur = []
        cur.append(w)
    if cur:
        lines.append(cur)
    return lines


def write_text_layer(page, words, rotated: bool = True) -> int:
    """Write invisible, searchable text for words [(x0, y0, x1, y1, text), ...] given in
    unrotated page coordinates. Glyphs follow the page's /Rotate so the text reads in the
    same direction as the picture, and every line is stretched to the width of the printed
    words so that selections cover them. Returns the number of words written."""
    fitz = _fitz()
    if not words:
        return 0
    rot = page.rotation if rotated else 0
    rm = page.rotation_matrix if rot else fitz.Identity
    derot = page.derotation_matrix
    disp = []
    for x0, y0, x1, y1, text, *_ in words:
        text = (text or "").strip()
        if text:
            r = fitz.Rect(x0, y0, x1, y1) * rm        # lay out in display (rotated) space
            r.normalize()
            disp.append((r.x0, r.y0, r.x1, r.y1, text))
    if not disp:
        return 0
    jobs = []
    for line in _lines_of(disp):
        h = max(max(w[3] - w[1], 1.0) for w in line)
        joined = " ".join(w[4] for w in line)
        size, depth = font_size_for(h, joined)       # the real type size, as other OCR tools write it
        size = max(1.0, size)
        font = _font_for(joined)
        ratios = []
        for w in line:
            try:
                length = font.text_length(w[4], fontsize=size)
            except Exception:
                length = 0
            if length > 0 and w[2] > w[0]:
                ratios.append((w[2] - w[0]) / length)
        sx = min(2.5, max(0.4, statistics.median(ratios))) if ratios else 1.0
        x_left = line[0][0]
        base = max(w[3] for w in line) - depth
        # positions are pre-shrunk so that stretching the line by sx about its left edge
        # puts every word back over its printed counterpart
        # a real space after each word keeps words apart in copied text however tightly they sit
        items = [(fitz.Point(x_left + (w[0] - x_left) / sx, base), w[4] + (" " if k < len(line) - 1 else ""))
                 for k, w in enumerate(line)]
        jobs.append((font, size, sx, x_left, base, items))
    if rot:
        page.set_rotation(0)
    n = 0
    try:
        H = page.rect.height
        flip = fitz.Matrix(1, 0, 0, -1, 0, H)             # TextWriter's matrix acts in PDF (y-up) space
        tail = flip * derot * flip if rot else fitz.Identity
        for font, size, sx, x_left, base, items in jobs:
            tw = fitz.TextWriter(page.rect)
            for pos, text in items:
                try:
                    tw.append(pos, text, font=font, fontsize=size)
                    n += 1
                except Exception:
                    continue
            py = H - base
            m = fitz.Matrix(1, 0, 0, 1, -x_left, -py) * fitz.Matrix(sx, 0, 0, 1, 0, 0) * fitz.Matrix(1, 0, 0, 1, x_left, py)
            tw.write_text(page, render_mode=3, matrix=m * tail)
    finally:
        if rot:
            page.set_rotation(rot)
    return n


def page_has_text(page) -> bool:
    try:
        return bool(page.get_text("text").strip())
    except Exception:
        return False


# --------------------------------------------------------------------- job
def ocr_pdf(src, pages=None, langs=None, dpi=DEFAULT_DPI, skip_text=True, password=None, progress=None):
    """Recognise pages of a PDF (runs in a job process). Returns {page: [words]} for the
    pages that got text, in unrotated page coordinates."""
    from .convert import open_pdf
    progress = progress or (lambda *a, **k: None)
    if not available():
        raise RuntimeError("Text recognition needs Windows 10 or 11 with at least one OCR language installed.")
    doc = open_pdf(src, password)
    plist = list(pages) if pages else list(range(doc.page_count))
    tags = list(langs or default_languages())
    out = {}
    skipped = 0
    for k, p in enumerate(plist):
        progress(k, len(plist), f"Page {p + 1} of {doc.page_count}")
        page = doc[p]
        if skip_text and page_has_text(page):
            skipped += 1
            continue
        lines = recognize_page(page, tags, dpi)
        words = [w for ln in lines for w in ln["words"]]
        if words:
            out[p] = words
    progress(len(plist), len(plist), "Done")
    doc.close()
    return {"pages": out, "skipped": skipped, "total": len(plist)}
