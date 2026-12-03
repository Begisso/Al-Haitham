"""Read and write .docx files to and from a QTextDocument.

Covers what a QTextDocument can show: paragraphs and headings, run formatting
(font, size, bold, italic, underline, strike, colour, highlight, super/subscript),
alignment, indents and spacing, bullet and numbered lists, tables (with merged
cells and cell shading), inline pictures and page breaks.
"""
from __future__ import annotations

import io

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt, QUrl
from PySide6.QtGui import (QBrush, QColor, QFont, QImage, QTextBlockFormat, QTextCharFormat, QTextCursor,
                           QTextDocument, QTextFormat, QTextImageFormat, QTextLength, QTextListFormat,
                           QTextFrameFormat, QTextTable, QTextTableFormat)

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
V_NS = "urn:schemas-microsoft-com:vml"


def w(tag: str) -> str:
    return f"{{{W_NS}}}{tag}"


EMU_PER_PX = 9525  # 914400 EMU per inch / 96 px per inch
PX_PER_PT = 96 / 72

HIGHLIGHT = {  # WD_COLOR_INDEX names -> colours
    "yellow": "#ffff00", "green": "#00ff00", "cyan": "#00ffff", "magenta": "#ff00ff", "blue": "#0000ff",
    "red": "#ff0000", "darkBlue": "#000080", "darkCyan": "#008080", "darkGreen": "#008000",
    "darkMagenta": "#800080", "darkRed": "#800000", "darkYellow": "#808000", "darkGray": "#808080",
    "lightGray": "#c0c0c0", "black": "#000000", "white": "#ffffff",
}

ALIGN_IN = {"center": Qt.AlignmentFlag.AlignHCenter, "right": Qt.AlignmentFlag.AlignRight,
            "end": Qt.AlignmentFlag.AlignRight, "both": Qt.AlignmentFlag.AlignJustify,
            "distribute": Qt.AlignmentFlag.AlignJustify, "left": Qt.AlignmentFlag.AlignLeft,
            "start": Qt.AlignmentFlag.AlignLeft}

LIST_FMT = {"bullet": QTextListFormat.Style.ListDisc, "decimal": QTextListFormat.Style.ListDecimal,
            "lowerLetter": QTextListFormat.Style.ListLowerAlpha, "upperLetter": QTextListFormat.Style.ListUpperAlpha,
            "lowerRoman": QTextListFormat.Style.ListLowerRoman, "upperRoman": QTextListFormat.Style.ListUpperRoman}

HEADING_SIZES = {0: 26, 1: 20, 2: 16, 3: 14, 4: 12, 5: 11, 6: 11}


class PageSetup:
    def __init__(self, width_mm=210.0, height_mm=297.0, margins_mm=(25.4, 25.4, 25.4, 25.4)):
        self.width_mm = width_mm
        self.height_mm = height_mm
        self.margins_mm = margins_mm  # left, top, right, bottom


# ==========================================================================
# reading
# ==========================================================================

class _Reader:
    def __init__(self, path_or_file, doc: QTextDocument):
        from docx import Document
        self.d = Document(path_or_file)
        self.doc = doc
        self.page = PageSetup()
        self.img_n = 0
        self.lists: dict = {}
        self.num_formats = self._numbering()
        self.default_size, self.default_font = self._doc_defaults()

    # -- styles --------------------------------------------------------------
    def _doc_defaults(self):
        size, font = 11.0, "Calibri"
        try:
            st = self.d.styles.element
            sz = st.xpath("w:docDefaults/w:rPrDefault/w:rPr/w:sz/@w:val")
            if sz:
                size = int(sz[0]) / 2
            rf = st.xpath("w:docDefaults/w:rPrDefault/w:rPr/w:rFonts/@w:ascii")
            if rf:
                font = rf[0]
            normal = self.d.styles["Normal"]
            if normal.font.size:
                size = normal.font.size.pt
            if normal.font.name:
                font = normal.font.name
        except Exception:
            pass
        return size, font

    @staticmethod
    def _style_attr(style, getter):
        s = style
        for _ in range(12):
            if s is None:
                return None
            try:
                v = getter(s)
            except Exception:
                v = None
            if v is not None:
                return v
            s = getattr(s, "base_style", None)
        return None

    def _numbering(self) -> dict:
        """numId -> {ilvl: numFmt}"""
        out = {}
        try:
            numbering = self.d.part.numbering_part.element
        except Exception:
            return out
        abstract = {}
        for an in numbering.findall(w("abstractNum")):
            aid = an.get(w("abstractNumId"))
            lv = {}
            for lvl in an.findall(w("lvl")):
                fmt = lvl.find(w("numFmt"))
                lv[int(lvl.get(w("ilvl"), "0"))] = fmt.get(w("val")) if fmt is not None else "decimal"
            abstract[aid] = lv
        for num in numbering.findall(w("num")):
            nid = num.get(w("numId"))
            ref = num.find(w("abstractNumId"))
            if ref is not None:
                out[nid] = abstract.get(ref.get(w("val")), {})
        return out

    # -- document --------------------------------------------------------------
    def read(self) -> PageSetup:
        from docx.table import Table
        from docx.text.paragraph import Paragraph
        self.doc.clear()
        cur = QTextCursor(self.doc)
        self.fresh = True  # the cursor sits in an empty block that can be reused
        self.pending_break = False
        body = self.d.element.body
        for child in body.iterchildren():
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "p":
                self._paragraph(cur, Paragraph(child, self.d))
            elif tag == "tbl":
                self._table(cur, Table(child, self.d))
            elif tag == "sectPr":
                self._section(child)
        return self.page

    def _section(self, sect) -> None:
        try:
            s = self.d.sections[-1]
            self.page = PageSetup(s.page_width.mm if s.page_width else 210, s.page_height.mm if s.page_height else 297,
                                  tuple((m.mm if m is not None else 25.4) for m in
                                        (s.left_margin, s.top_margin, s.right_margin, s.bottom_margin)))
        except Exception:
            pass

    def _block_format(self, para) -> tuple[QTextBlockFormat, int, tuple | None]:
        bf = QTextBlockFormat()
        style = para.style
        name = (style.name if style is not None else "") or ""
        heading = 0
        lname = name.lower()
        if lname.startswith("heading"):
            try:
                heading = int(lname.split()[-1])
            except ValueError:
                heading = 1
        elif lname == "title":
            heading = 1
        if heading:
            bf.setHeadingLevel(min(6, heading))
        pf = para.paragraph_format
        al = para._p.pPr.jc.val if (para._p.pPr is not None and para._p.pPr.jc is not None) else None
        align_name = None
        if al is not None:
            align_name = str(al).split(".")[-1].split()[0].lower()
            align_name = {"justify": "both"}.get(align_name, align_name)
        else:
            sa = self._style_attr(style, lambda s: s.paragraph_format.alignment)
            if sa is not None:
                align_name = {"CENTER": "center", "RIGHT": "right", "JUSTIFY": "both", "LEFT": "left"}.get(
                    str(sa).split(".")[-1].split()[0].upper())
        if align_name in ALIGN_IN:
            bf.setAlignment(ALIGN_IN[align_name])
        li = pf.left_indent if pf.left_indent is not None else self._style_attr(style, lambda s: s.paragraph_format.left_indent)
        if li:
            bf.setLeftMargin(li.pt * PX_PER_PT)
        ri = pf.right_indent
        if ri:
            bf.setRightMargin(ri.pt * PX_PER_PT)
        fi = pf.first_line_indent
        if fi:
            bf.setTextIndent(fi.pt * PX_PER_PT)
        sb = pf.space_before if pf.space_before is not None else self._style_attr(style, lambda s: s.paragraph_format.space_before)
        sa_ = pf.space_after if pf.space_after is not None else self._style_attr(style, lambda s: s.paragraph_format.space_after)
        bf.setTopMargin((sb.pt if sb is not None else (12 if heading else 0)) * PX_PER_PT)
        bf.setBottomMargin((sa_.pt if sa_ is not None else 6) * PX_PER_PT)
        ls = pf.line_spacing
        if isinstance(ls, float) and 0.5 < ls < 5:
            bf.setLineHeight(ls * 100, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
        if pf.page_break_before:
            bf.setPageBreakPolicy(QTextFormat.PageBreakFlag.PageBreak_AlwaysBefore)
        # list membership
        listinfo = None
        numpr = para._p.pPr.numPr if para._p.pPr is not None else None
        if numpr is None:
            numpr = self._style_attr(style, lambda s: s.element.pPr.numPr if s.element.pPr is not None else None)
        if numpr is not None and numpr.numId is not None:
            nid = str(numpr.numId.val)
            if nid != "0":
                ilvl = int(numpr.ilvl.val) if numpr.ilvl is not None else 0
                fmt = self.num_formats.get(nid, {}).get(ilvl, "bullet" if "bullet" in lname else "decimal")
                listinfo = (nid, ilvl, fmt)
        elif "list bullet" in lname or "list number" in lname:
            lvl = 0
            if lname[-1].isdigit():
                lvl = int(lname[-1]) - 1
            listinfo = ("style-" + lname.rstrip("0123456789 "), lvl, "bullet" if "bullet" in lname else "decimal")
        return bf, heading, listinfo

    def _char_format(self, run, para_style, heading: int) -> QTextCharFormat:
        cf = QTextCharFormat()
        f = run.font
        rstyle = run.style if run.style is not None and run.style.name != "Default Paragraph Font" else None

        def eff(getter):
            v = getter(f)
            if v is None and rstyle is not None:
                v = self._style_attr(rstyle, lambda s: getter(s.font))
            if v is None:
                v = self._style_attr(para_style, lambda s: getter(s.font))
            return v
        name = eff(lambda x: x.name)
        try:  # east-asian / complex-script font fallbacks
            rpr = run._r.rPr
            if not name and rpr is not None and rpr.rFonts is not None:
                name = rpr.rFonts.get(w("hAnsi")) or rpr.rFonts.get(w("eastAsia")) or rpr.rFonts.get(w("cs"))
        except Exception:
            pass
        cf.setFontFamilies([name or self.default_font])
        size = eff(lambda x: x.size)
        pt = size.pt if size is not None else (HEADING_SIZES.get(heading, self.default_size) if heading else self.default_size)
        cf.setFontPointSize(pt)
        bold = eff(lambda x: x.bold)
        if bold or (bold is None and heading):
            cf.setFontWeight(QFont.Weight.Bold)
        if eff(lambda x: x.italic):
            cf.setFontItalic(True)
        u = eff(lambda x: x.underline)
        if u:
            cf.setFontUnderline(True)
        if eff(lambda x: x.strike) or eff(lambda x: x.double_strike):
            cf.setFontStrikeOut(True)
        if eff(lambda x: x.superscript):
            cf.setVerticalAlignment(QTextCharFormat.VerticalAlignment.AlignSuperScript)
        elif eff(lambda x: x.subscript):
            cf.setVerticalAlignment(QTextCharFormat.VerticalAlignment.AlignSubScript)
        try:
            col = eff(lambda x: x.color.rgb if x.color is not None and x.color.type is not None else None)
            if col is not None:
                cf.setForeground(QBrush(QColor("#" + str(col))))
            elif heading:
                cf.setForeground(QBrush(QColor("#1f3864")))
        except Exception:
            pass
        try:
            rpr = run._r.rPr
            if rpr is not None:
                hl = rpr.find(w("highlight"))
                if hl is not None and hl.get(w("val")) in HIGHLIGHT:
                    cf.setBackground(QBrush(QColor(HIGHLIGHT[hl.get(w("val"))])))
                shd = rpr.find(w("shd"))
                if shd is not None and shd.get(w("fill")) not in (None, "auto", "FFFFFF", "ffffff"):
                    cf.setBackground(QBrush(QColor("#" + shd.get(w("fill")))))
        except Exception:
            pass
        return cf

    def _paragraph(self, cur: QTextCursor, para, in_cell: bool = False) -> None:
        bf, heading, listinfo = self._block_format(para)
        if self.pending_break and not in_cell:
            bf.setPageBreakPolicy(QTextFormat.PageBreakFlag.PageBreak_AlwaysBefore)
            self.pending_break = False
        style = para.style
        pcf = QTextCharFormat()
        pcf.setFontFamilies([self.default_font])
        pcf.setFontPointSize(HEADING_SIZES.get(heading, self.default_size) if heading else self.default_size)
        if self.fresh:
            cur.setBlockFormat(bf)
            cur.setBlockCharFormat(pcf)
            self.fresh = False
        else:
            cur.insertBlock(bf, pcf)
        if listinfo and not in_cell:
            key = (listinfo[0], listinfo[1])
            lst = self.lists.get(key)
            if lst is not None and lst.count() and \
                    lst.item(lst.count() - 1).blockNumber() >= cur.block().blockNumber() - 3:
                lst.add(cur.block())
            else:
                lf = QTextListFormat()
                lf.setStyle(LIST_FMT.get(listinfo[2], QTextListFormat.Style.ListDecimal))
                lf.setIndent(listinfo[1] + 1)
                self.lists[key] = cur.createList(lf)
        elif not in_cell:
            self.lists = {k: v for k, v in self.lists.items() if not k[0].startswith("style-")}
        items = para.iter_inner_content() if hasattr(para, "iter_inner_content") else para.runs
        for item in items:
            runs = getattr(item, "runs", None)
            if runs is not None:  # hyperlink
                for r in runs:
                    cf = self._char_format(r, style, heading)
                    cf.setAnchor(True)
                    try:
                        cf.setAnchorHref(item.url or "")
                    except Exception:
                        pass
                    cf.setForeground(QBrush(QColor("#0563c1")))
                    cf.setFontUnderline(True)
                    self._run(cur, r, cf)
            else:
                self._run(cur, item, self._char_format(item, style, heading))
        ppr = para._p.pPr
        if ppr is not None and ppr.find(w("sectPr")) is not None and not in_cell:
            self.pending_break = True  # a section break: the next section starts on a new page

    def _flush_break(self, cur: QTextCursor) -> None:
        if self.pending_break:
            self.pending_break = False
            if cur.block().length() > 1:
                cur.insertBlock(cur.blockFormat(), cur.charFormat())
            bf = cur.blockFormat()
            bf.setPageBreakPolicy(QTextFormat.PageBreakFlag.PageBreak_AlwaysBefore)
            cur.setBlockFormat(bf)

    def _run(self, cur: QTextCursor, run, cf: QTextCharFormat) -> None:
        r = run._r
        for el in r.iterchildren():
            tag = el.tag.rsplit("}", 1)[-1]
            if tag in ("t", "tab", "drawing", "pict", "object", "sym", "noBreakHyphen"):
                self._flush_break(cur)
            if tag == "t":
                if el.text:
                    cur.insertText(el.text, cf)
            elif tag == "tab":
                cur.insertText("\t", cf)
            elif tag in ("br", "cr"):
                if el.get(w("type")) == "page":
                    self.pending_break = True
                else:
                    cur.insertText("\u2028", cf)
            elif tag in ("drawing", "pict", "object"):
                self._image(cur, el)
            elif tag == "noBreakHyphen":
                cur.insertText("‑", cf)
            elif tag == "sym":
                ch = el.get(w("char"))
                if ch:
                    try:
                        cur.insertText(chr(int(ch, 16) & 0xFFFF if int(ch, 16) < 0xF000 else int(ch, 16) - 0xF000), cf)
                    except ValueError:
                        pass

    def _image(self, cur: QTextCursor, el) -> None:
        blips = el.findall(f".//{{{A_NS}}}blip")
        rid = blips[0].get(f"{{{R_NS}}}embed") if blips else None
        if rid is None:
            im = el.findall(f".//{{{V_NS}}}imagedata")
            rid = im[0].get(f"{{{R_NS}}}id") if im else None
        if not rid:
            return
        try:
            blob = self.d.part.related_parts[rid].blob
        except Exception:
            return
        img = QImage.fromData(blob)
        if img.isNull():
            return
        self.img_n += 1
        name = f"docx-image-{self.img_n}"
        self.doc.addResource(QTextDocument.ResourceType.ImageResource.value, QUrl(name), img)
        fmt = QTextImageFormat()
        fmt.setName(name)
        ext = el.findall(f".//{{{WP_NS}}}extent")
        if ext:
            try:
                fmt.setWidth(int(ext[0].get("cx")) / EMU_PER_PX)
                fmt.setHeight(int(ext[0].get("cy")) / EMU_PER_PX)
            except (TypeError, ValueError):
                pass
        else:
            fmt.setWidth(img.width())
            fmt.setHeight(img.height())
        cur.insertImage(fmt)

    def _table(self, cur: QTextCursor, table) -> None:
        from docx.table import _Cell
        rows = table._tbl.findall(w("tr"))
        if not rows:
            return
        grid = []   # per row: list of (col, colspan, tc, vmerge)
        ncols = 0
        for tr in rows:
            col, cells = 0, []
            for tc in tr.findall(w("tc")):
                tcpr = tc.find(w("tcPr"))
                span, vm = 1, None
                if tcpr is not None:
                    gs = tcpr.find(w("gridSpan"))
                    if gs is not None:
                        span = int(gs.get(w("val"), "1"))
                    v = tcpr.find(w("vMerge"))
                    if v is not None:
                        vm = v.get(w("val"), "continue")
                cells.append((col, span, tc, vm))
                col += span
            ncols = max(ncols, col)
            grid.append(cells)
        tf = QTextTableFormat()
        tf.setCellPadding(4)
        tf.setCellSpacing(0)
        tf.setBorder(1)
        tf.setBorderBrush(QBrush(QColor("#7f7f7f")))
        tf.setBorderStyle(QTextFrameFormat.BorderStyle.BorderStyle_Solid)
        tf.setWidth(QTextLength(QTextLength.Type.PercentageLength, 100))
        self.fresh = False
        qt_table = cur.insertTable(len(rows), max(1, ncols), tf)
        merges = []
        spans_down: dict[int, list] = {}
        for r, cells in enumerate(grid):
            for col, span, tc, vm in cells:
                if vm == "continue" and col in spans_down:
                    spans_down[col][2] += 1
                    continue
                entry = [r, col, 1, span]
                if vm == "restart":
                    spans_down[col] = entry
                else:
                    spans_down.pop(col, None)
                merges.append(entry)
                cell = qt_table.cellAt(r, col)
                tcpr = tc.find(w("tcPr"))
                if tcpr is not None:
                    shd = tcpr.find(w("shd"))
                    if shd is not None and shd.get(w("fill")) not in (None, "auto"):
                        cfmt = cell.format()
                        cfmt.setBackground(QBrush(QColor("#" + shd.get(w("fill")))))
                        cell.setFormat(cfmt)
                ccur = cell.firstCursorPosition()
                saved_fresh, self.fresh = self.fresh, True
                saved_lists, self.lists = self.lists, {}
                pcell = _Cell(tc, table)
                for p in pcell.paragraphs:
                    self._paragraph(ccur, p, in_cell=True)
                self.fresh, self.lists = saved_fresh, saved_lists
        for r, c, rs, cs in merges:
            if rs > 1 or cs > 1:
                try:
                    qt_table.mergeCells(r, c, rs, cs)
                except Exception:
                    pass
        cur.setPosition(qt_table.lastPosition() + 1)
        self.fresh = True


def load_docx(path_or_file, doc: QTextDocument) -> PageSetup:
    return _Reader(path_or_file, doc).read()


# ==========================================================================
# writing
# ==========================================================================

def _qimage_png(img) -> bytes:
    if not isinstance(img, QImage):
        try:
            img = img.toImage()
        except Exception:
            return b""
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(ba.data())


class _Writer:
    def __init__(self, doc: QTextDocument, page: PageSetup):
        from docx import Document
        self.qdoc = doc
        self.page = page
        self.d = Document()
        self.default_pt = doc.defaultFont().pointSizeF() if doc.defaultFont().pointSizeF() > 0 else 11.0

    def write(self, path_or_file) -> None:
        from docx.shared import Mm
        s = self.d.sections[0]
        s.page_width, s.page_height = Mm(self.page.width_mm), Mm(self.page.height_mm)
        ml, mt, mr, mb = self.page.margins_mm
        s.left_margin, s.top_margin, s.right_margin, s.bottom_margin = Mm(ml), Mm(mt), Mm(mr), Mm(mb)
        normal = self.d.styles["Normal"]
        f = self.qdoc.defaultFont()
        normal.font.name = f.family()
        from docx.shared import Pt
        normal.font.size = Pt(self.default_pt)
        block = self.qdoc.begin()
        done_tables = set()
        while block.isValid():
            table = QTextCursor(block).currentTable()
            if table is not None:
                # tables nested in tables are flattened into the outer cell's text
                outer = table
                while isinstance(outer.parentFrame(), QTextTable):
                    outer = outer.parentFrame()
                key = outer.firstPosition()
                if key not in done_tables:
                    done_tables.add(key)
                    self._table(outer)
                end = outer.lastPosition()
                block = self.qdoc.findBlock(end + 1)
                if block.isValid() and block.position() <= end:
                    block = block.next()
                continue
            self._paragraph(self.d, block)
            block = block.next()
        self.d.save(path_or_file)

    # -- paragraphs --------------------------------------------------------------
    def _paragraph(self, container, block, para=None):
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Pt
        bf = block.blockFormat()
        style = None
        lvl = bf.headingLevel()
        lst = block.textList()
        if lvl:
            style = f"Heading {min(lvl, 9)}"
        elif lst is not None:
            numbered = lst.format().style() not in (QTextListFormat.Style.ListDisc, QTextListFormat.Style.ListCircle,
                                                   QTextListFormat.Style.ListSquare)
            depth = max(1, min(3, lst.format().indent()))
            style = ("List Number" if numbered else "List Bullet") + (f" {depth}" if depth > 1 else "")
        if para is None:
            try:
                para = container.add_paragraph(style=style)
            except KeyError:
                para = container.add_paragraph()
        elif style:
            try:
                para.style = self.d.styles[style]
            except KeyError:
                pass
        pf = para.paragraph_format
        al = bf.alignment()
        if al & Qt.AlignmentFlag.AlignHCenter:
            para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        elif al & Qt.AlignmentFlag.AlignRight and not al & Qt.AlignmentFlag.AlignLeft:
            para.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        elif (al & Qt.AlignmentFlag.AlignJustify) == Qt.AlignmentFlag.AlignJustify:
            para.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        left = bf.leftMargin() + (bf.indent() * self.qdoc.indentWidth() if lst is None else 0)
        if left > 0.5:
            pf.left_indent = Pt(left / PX_PER_PT)
        if bf.rightMargin() > 0.5:
            pf.right_indent = Pt(bf.rightMargin() / PX_PER_PT)
        if abs(bf.textIndent()) > 0.5:
            pf.first_line_indent = Pt(bf.textIndent() / PX_PER_PT)
        pf.space_before = Pt(max(0.0, bf.topMargin()) / PX_PER_PT)
        pf.space_after = Pt(max(0.0, bf.bottomMargin()) / PX_PER_PT)
        if bf.lineHeightType() == QTextBlockFormat.LineHeightTypes.ProportionalHeight.value and bf.lineHeight() > 0:
            pf.line_spacing = bf.lineHeight() / 100.0
        if bf.pageBreakPolicy() & QTextFormat.PageBreakFlag.PageBreak_AlwaysBefore:
            pf.page_break_before = True
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            if frag.isValid():
                self._fragment(para, frag, bool(lvl))
            it += 1
        return para

    def _fragment(self, para, frag, heading: bool) -> None:
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Pt, RGBColor
        cf = frag.charFormat()
        if cf.isImageFormat():
            imf = cf.toImageFormat()
            res = self.qdoc.resource(QTextDocument.ResourceType.ImageResource.value, QUrl(imf.name()))
            data = _qimage_png(res) if res is not None else b""
            if data:
                run = para.add_run()
                width = imf.width() if imf.width() > 0 else (res.width() if hasattr(res, "width") else 200)
                run.add_picture(io.BytesIO(data), width=Pt(width / PX_PER_PT))
            return
        text = frag.text()
        parts = text.split("\u2028")
        for i, part in enumerate(parts):
            if i:
                para.add_run().add_break()
            if not part:
                continue
            run = para.add_run(part.replace("￼", ""))
            f = run.font
            fams = cf.fontFamilies()
            fam = (fams[0] if fams else None) or cf.fontFamily()
            if fam:
                f.name = fam
            if cf.fontPointSize() > 0:
                f.size = Pt(cf.fontPointSize())
            weight = cf.fontWeight()
            if weight >= 600:
                f.bold = True
            elif heading and 0 < weight < 600:
                f.bold = False
            if cf.fontItalic():
                f.italic = True
            if cf.fontUnderline():
                f.underline = True
            if cf.fontStrikeOut():
                f.strike = True
            va = cf.verticalAlignment()
            if va == QTextCharFormat.VerticalAlignment.AlignSuperScript:
                f.superscript = True
            elif va == QTextCharFormat.VerticalAlignment.AlignSubScript:
                f.subscript = True
            fg = cf.foreground()
            if fg.style() != Qt.BrushStyle.NoBrush:
                c = fg.color()
                f.color.rgb = RGBColor(c.red(), c.green(), c.blue())
            bg = cf.background()
            if bg.style() != Qt.BrushStyle.NoBrush and bg.color().alpha() > 0:
                c = bg.color()
                rpr = run._r.get_or_add_rPr()
                shd = OxmlElement("w:shd")
                shd.set(qn("w:val"), "clear")
                shd.set(qn("w:color"), "auto")
                shd.set(qn("w:fill"), "%02X%02X%02X" % (c.red(), c.green(), c.blue()))
                rpr.append(shd)

    # -- tables ------------------------------------------------------------------
    def _table(self, table) -> None:
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        rows, cols = table.rows(), table.columns()
        t = self.d.add_table(rows=rows, cols=cols)
        try:
            t.style = self.d.styles["Table Grid"]
        except KeyError:
            pass
        done = set()
        for r in range(rows):
            for c in range(cols):
                cell = table.cellAt(r, c)
                key = (cell.row(), cell.column())
                if key in done:
                    continue
                done.add(key)
                rs, cs = cell.rowSpan(), cell.columnSpan()
                dcell = t.cell(cell.row(), cell.column())
                if rs > 1 or cs > 1:
                    dcell = dcell.merge(t.cell(cell.row() + rs - 1, cell.column() + cs - 1))
                bg = cell.format().background()
                if bg.style() != Qt.BrushStyle.NoBrush:
                    col = bg.color()
                    tcpr = dcell._tc.get_or_add_tcPr()
                    shd = OxmlElement("w:shd")
                    shd.set(qn("w:val"), "clear")
                    shd.set(qn("w:color"), "auto")
                    shd.set(qn("w:fill"), "%02X%02X%02X" % (col.red(), col.green(), col.blue()))
                    tcpr.append(shd)
                first = True
                block = self.qdoc.findBlock(cell.firstPosition())
                while block.isValid() and block.position() <= cell.lastPosition():
                    if first:
                        self._paragraph(dcell, block, para=dcell.paragraphs[0])
                        first = False
                    else:
                        self._paragraph(dcell, block)
                    block = block.next()


def save_docx(doc: QTextDocument, path_or_file, page: PageSetup | None = None) -> None:
    _Writer(doc, page or PageSetup()).write(path_or_file)
