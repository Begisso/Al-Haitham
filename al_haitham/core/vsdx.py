"""Diagram model plus a reader and writer for Microsoft Visio .vsdx files (no Qt).

Model units are PDF points (1/72 in) with a top-left origin and y pointing
down, like the editor. VSDX stores inches with a bottom-left origin; the
conversion happens only in read()/write().

The writer emits master-less shapes with explicit geometry (RelMoveTo /
RelLineTo / RelCubBezTo rows), 1-D connectors glued with <Connect> records and
embedded bitmaps as Foreign shapes. The reader understands master
inheritance, groups and the common geometry row types, so drawings made in
Visio open with their shapes, text, colours and connectors.
"""
from __future__ import annotations

import io
import math
import posixpath
import re
import zipfile
from dataclasses import asdict, dataclass, field
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

NS = "http://schemas.microsoft.com/office/visio/2012/main"
RNS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
REL_DOC = "http://schemas.microsoft.com/visio/2010/relationships/document"
REL_PAGES = "http://schemas.microsoft.com/visio/2010/relationships/pages"
REL_PAGE = "http://schemas.microsoft.com/visio/2010/relationships/page"
REL_MASTERS = "http://schemas.microsoft.com/visio/2010/relationships/masters"
REL_MASTER = "http://schemas.microsoft.com/visio/2010/relationships/master"
REL_WINDOWS = "http://schemas.microsoft.com/visio/2010/relationships/windows"
REL_IMAGE = "http://schemas.microsoft.com/visio/2010/relationships/image"
Q = "{%s}" % NS
K = 0.5522847498  # cubic bezier circle constant

SHAPE_KINDS = ["rect", "roundrect", "ellipse", "circle", "diamond", "parallelogram", "triangle", "hexagon",
               "pentagon", "octagon", "star", "cylinder", "document", "blockarrow", "cloud", "text"]

VISIO_COLORS = ["#000000", "#FFFFFF", "#FF0000", "#00FF00", "#0000FF", "#FFFF00", "#FF00FF", "#00FFFF",
                "#800000", "#008000", "#000080", "#808000", "#800080", "#008080", "#C0C0C0", "#E6E6E6",
                "#CDCDCD", "#B3B3B3", "#9A9A9A", "#808080", "#666666", "#4D4D4D", "#333333", "#1A1A1A"]


@dataclass
class Shape:
    id: int
    kind: str = "rect"
    x: float = 0.0
    y: float = 0.0
    w: float = 100.0
    h: float = 60.0
    angle: float = 0.0
    text: str = ""
    fill: str | None = "#FFFFFF"
    line: str | None = "#2B2B2B"
    line_width: float = 1.0
    dash: bool = False
    font: str = "Calibri"
    font_size: float = 11.0
    font_color: str = "#1A1A1A"
    bold: bool = False
    italic: bool = False
    align: str = "center"
    valign: str = "middle"
    path: list | None = None        # [{"cmds": [...], "fill": bool, "line": bool}] normalised 0..1, y down
    image: bytes | None = None
    image_ext: str = "png"
    opacity: float = 1.0


@dataclass
class Connector:
    id: int
    begin: int | None = None
    end: int | None = None
    x1: float = 0.0
    y1: float = 0.0
    x2: float = 100.0
    y2: float = 0.0
    style: str = "straight"          # straight | elbow | curved
    line: str = "#2B2B2B"
    line_width: float = 1.25
    dash: bool = False
    arrow_start: bool = False
    arrow_end: bool = True
    text: str = ""
    points: list | None = None       # intermediate points for polylines read from files


@dataclass
class Page:
    name: str = "Page-1"
    width: float = 792.0
    height: float = 612.0
    shapes: list = field(default_factory=list)
    connectors: list = field(default_factory=list)

    def next_id(self) -> int:
        ids = [s.id for s in self.shapes] + [c.id for c in self.connectors]
        return (max(ids) + 1) if ids else 1


@dataclass
class Diagram:
    pages: list = field(default_factory=lambda: [Page()])


# --------------------------------------------------------------------------
# geometry for built-in kinds: list of subpaths in normalised coordinates
# --------------------------------------------------------------------------

def _poly(points, closed=True):
    cmds = [("M",) + tuple(points[0])] + [("L",) + tuple(p) for p in points[1:]]
    if closed:
        cmds.append(("Z",))
    return cmds


def _ellipse(cx=0.5, cy=0.5, rx=0.5, ry=0.5):
    kx, ky = rx * K, ry * K
    return [("M", cx + rx, cy),
            ("C", cx + rx, cy + ky, cx + kx, cy + ry, cx, cy + ry),
            ("C", cx - kx, cy + ry, cx - rx, cy + ky, cx - rx, cy),
            ("C", cx - rx, cy - ky, cx - kx, cy - ry, cx, cy - ry),
            ("C", cx + kx, cy - ry, cx + rx, cy - ky, cx + rx, cy), ("Z",)]


def kind_geometry(kind: str, w: float = 100, h: float = 60) -> list:
    sub = lambda cmds, fill=True, line=True: {"cmds": cmds, "fill": fill, "line": line}  # noqa: E731
    if kind in ("ellipse", "circle"):
        return [sub(_ellipse())]
    if kind == "roundrect":
        r = min(0.18, 12.0 / max(w, 1))
        ry = min(0.3, 12.0 / max(h, 1))
        kx, ky = r * (1 - K), ry * (1 - K)
        return [sub([("M", r, 0), ("L", 1 - r, 0), ("C", 1 - kx, 0, 1, ky, 1, ry), ("L", 1, 1 - ry),
                     ("C", 1, 1 - ky, 1 - kx, 1, 1 - r, 1), ("L", r, 1), ("C", kx, 1, 0, 1 - ky, 0, 1 - ry),
                     ("L", 0, ry), ("C", 0, ky, kx, 0, r, 0), ("Z",)])]
    if kind == "diamond":
        return [sub(_poly([(0.5, 0), (1, 0.5), (0.5, 1), (0, 0.5)]))]
    if kind == "parallelogram":
        return [sub(_poly([(0.2, 0), (1, 0), (0.8, 1), (0, 1)]))]
    if kind == "triangle":
        return [sub(_poly([(0.5, 0), (1, 1), (0, 1)]))]
    if kind == "hexagon":
        return [sub(_poly([(0.25, 0), (0.75, 0), (1, 0.5), (0.75, 1), (0.25, 1), (0, 0.5)]))]
    if kind == "pentagon":
        return [sub(_poly([(0.5, 0), (1, 0.38), (0.81, 1), (0.19, 1), (0, 0.38)]))]
    if kind == "octagon":
        a = 0.29
        return [sub(_poly([(a, 0), (1 - a, 0), (1, a), (1, 1 - a), (1 - a, 1), (a, 1), (0, 1 - a), (0, a)]))]
    if kind == "star":
        pts = []
        for i in range(10):
            ang = -math.pi / 2 + i * math.pi / 5
            r = 0.5 if i % 2 == 0 else 0.2
            pts.append((0.5 + r * math.cos(ang), 0.5 + r * math.sin(ang) * 1.05 + 0.03))
        return [sub(_poly(pts))]
    if kind == "cylinder":
        e = min(0.2, 14.0 / max(h, 1))
        body = [("M", 0, e), ("C", 0, e - e * K * 2, 1, e - e * K * 2, 1, e), ("L", 1, 1 - e),
                ("C", 1, 1 - e + e * K * 2, 0, 1 - e + e * K * 2, 0, 1 - e), ("Z",)]
        top = [("M", 0, e), ("C", 0, e + e * K * 2, 1, e + e * K * 2, 1, e)]
        return [sub(body), sub(top, fill=False)]
    if kind == "document":
        return [sub([("M", 0, 0), ("L", 1, 0), ("L", 1, 0.85), ("C", 0.75, 0.7, 0.5, 1.05, 0.25, 0.92),
                     ("C", 0.15, 0.87, 0.05, 0.86, 0, 0.88), ("Z",)])]
    if kind == "blockarrow":
        return [sub(_poly([(0, 0.3), (0.65, 0.3), (0.65, 0), (1, 0.5), (0.65, 1), (0.65, 0.7), (0, 0.7)]))]
    if kind == "cloud":
        # one scalloped outline (overlapping ellipses would show their inner outlines in Visio too)
        n, rx, ry = 9, 0.37, 0.33
        bulge = [0.15, 0.13, 0.16, 0.12, 0.15, 0.14, 0.16, 0.12, 0.14]
        pts = [(0.5 + rx * math.cos(-math.pi / 2 + i * 2 * math.pi / n),
                0.5 + ry * math.sin(-math.pi / 2 + i * 2 * math.pi / n)) for i in range(n)]
        cmds = [("M",) + pts[0]]
        for i in range(n):
            a0 = -math.pi / 2 + i * 2 * math.pi / n
            a1 = a0 + 2 * math.pi / n
            (x0, y0), (x1, y1), d = pts[i], pts[(i + 1) % n], bulge[i]
            cmds.append(("C", x0 + d * math.cos(a0 + 0.35), y0 + d * math.sin(a0 + 0.35),
                         x1 + d * math.cos(a1 - 0.35), y1 + d * math.sin(a1 - 0.35), x1, y1))
        cmds.append(("Z",))
        return [sub(cmds)]
    if kind == "text":
        return [sub(_poly([(0, 0), (1, 0), (1, 1), (0, 1)]), fill=False, line=False)]
    return [sub(_poly([(0, 0), (1, 0), (1, 1), (0, 1)]))]


def shape_geometry(s: Shape) -> list:
    if s.kind == "path" and s.path:
        return s.path
    return kind_geometry(s.kind, s.w, s.h)


# --------------------------------------------------------------------------
# writer
# --------------------------------------------------------------------------

def _f(v: float) -> str:
    return f"{v:.6f}".rstrip("0").rstrip(".") if v else "0"


def _cell(n: str, v, u: str | None = None, f: str | None = None) -> str:
    attrs = f' N="{n}" V="{escape(str(v))}"'
    if u:
        attrs += f' U="{u}"'
    if f:
        attrs += f' F="{escape(f)}"'
    return f"<Cell{attrs}/>"


def _hex(c: str | None, default="#000000") -> str:
    if not c:
        return default
    c = c.strip()
    if not c.startswith("#"):
        c = "#" + c
    return c[:7].upper()


def _text_xml(s) -> str:
    return escape(s.text or "").replace("\r\n", "\n")


def _geometry_xml(path: list) -> str:
    out = []
    for ix, sub in enumerate(path):
        rows = [f'<Section N="Geometry" IX="{ix}">',
                _cell("NoFill", 0 if sub.get("fill", True) else 1),
                _cell("NoLine", 0 if sub.get("line", True) else 1),
                _cell("NoShow", 0), _cell("NoSnap", 0), _cell("NoQuickDrag", 0)]
        r = 1
        start = None
        for cmd in sub["cmds"]:
            t = cmd[0]
            if t == "M":
                x, y = cmd[1], 1 - cmd[2]
                start = (x, y)
                rows.append(f'<Row T="RelMoveTo" IX="{r}">{_cell("X", _f(x))}{_cell("Y", _f(y))}</Row>')
            elif t == "L":
                rows.append(f'<Row T="RelLineTo" IX="{r}">{_cell("X", _f(cmd[1]))}{_cell("Y", _f(1 - cmd[2]))}</Row>')
            elif t == "C":
                rows.append(f'<Row T="RelCubBezTo" IX="{r}">{_cell("X", _f(cmd[5]))}{_cell("Y", _f(1 - cmd[6]))}'
                            f'{_cell("A", _f(cmd[1]))}{_cell("B", _f(1 - cmd[2]))}'
                            f'{_cell("C", _f(cmd[3]))}{_cell("D", _f(1 - cmd[4]))}</Row>')
            elif t == "Z" and start is not None:
                rows.append(f'<Row T="RelLineTo" IX="{r}">{_cell("X", _f(start[0]))}{_cell("Y", _f(start[1]))}</Row>')
            else:
                continue
            r += 1
        rows.append("</Section>")
        out.append("".join(rows))
    return "".join(out)


def _char_para(s, size_pt: float, color: str, bold: bool, italic: bool, align: str, font: str) -> str:
    style = (1 if bold else 0) | (2 if italic else 0)
    halign = {"left": 0, "center": 1, "right": 2}.get(align, 1)
    return ('<Section N="Character"><Row IX="0">' + _cell("Font", font or "Calibri") + _cell("Color", _hex(color)) +
            _cell("Style", style) + _cell("Size", _f(size_pt / 72.0), "PT") + "</Row></Section>"
            '<Section N="Paragraph"><Row IX="0">' + _cell("HorzAlign", halign) + "</Row></Section>")


def _shape_xml(s: Shape, page_h: float, rels: list, media: list) -> str:
    w, h = max(s.w, 0.01) / 72.0, max(s.h, 0.01) / 72.0
    pinx = (s.x + s.w / 2) / 72.0
    piny = (page_h - (s.y + s.h / 2)) / 72.0
    parts = []
    is_image = s.image is not None
    typ = "Foreign" if is_image else "Shape"
    name = "Image" if is_image else (s.kind.capitalize() if s.kind != "path" else "Shape")
    parts.append(f'<Shape ID="{s.id}" NameU="{name}.{s.id}" Name="{name}.{s.id}" Type="{typ}" '
                 f'LineStyle="0" FillStyle="0" TextStyle="0">')
    parts.append(_cell("PinX", _f(pinx)) + _cell("PinY", _f(piny)) + _cell("Width", _f(w)) + _cell("Height", _f(h)) +
                 _cell("LocPinX", _f(w / 2), f="Width*0.5") + _cell("LocPinY", _f(h / 2), f="Height*0.5") +
                 _cell("Angle", _f(-math.radians(s.angle))) + _cell("FlipX", 0) + _cell("FlipY", 0) +
                 _cell("ObjType", 1))
    if is_image:
        ext = (s.image_ext or "png").lower().replace("jpg", "jpeg")
        n = len(media) + 1
        fname = f"image{n}.{ext}"
        media.append((fname, s.image))
        rid = f"rId{len(rels) + 1}"
        rels.append((rid, REL_IMAGE, f"../media/{fname}"))
        parts.append(_cell("ImgOffsetX", 0) + _cell("ImgOffsetY", 0) + _cell("ImgWidth", _f(w), f="Width*1") +
                     _cell("ImgHeight", _f(h), f="Height*1") + _cell("LinePattern", 0) + _cell("FillPattern", 0))
        parts.append(_geometry_xml([{"cmds": _poly([(0, 0), (1, 0), (1, 1), (0, 1)]), "fill": False, "line": False}]))
        comp = {"png": "PNG", "jpeg": "JPEG", "gif": "GIF", "bmp": "BMP", "tiff": "TIFF"}.get(ext, "PNG")
        parts.append(f'<ForeignData ForeignType="Bitmap" CompressionType="{comp}"><Rel r:id="{rid}"/></ForeignData>')
        parts.append("</Shape>")
        return "".join(parts)
    parts.append(_cell("FillForegnd", _hex(s.fill, "#FFFFFF")) + _cell("FillBkgnd", "#FFFFFF") +
                 _cell("FillPattern", 1 if s.fill else 0) +
                 _cell("FillForegndTrans", _f(max(0.0, min(1.0, 1 - s.opacity)))) +
                 _cell("LineColor", _hex(s.line)) + _cell("LinePattern", (2 if s.dash else 1) if s.line else 0) +
                 _cell("LineWeight", _f(s.line_width / 72.0), "PT") +
                 _cell("VerticalAlign", {"top": 0, "middle": 1, "bottom": 2}.get(s.valign, 1)) +
                 _cell("LeftMargin", _f(4 / 72.0), "PT") + _cell("RightMargin", _f(4 / 72.0), "PT") +
                 _cell("TopMargin", _f(2 / 72.0), "PT") + _cell("BottomMargin", _f(2 / 72.0), "PT"))
    parts.append('<Section N="User"><Row N="AlHaithamKind">' + _cell("Value", s.kind) + "</Row></Section>")
    parts.append(_char_para(s, s.font_size, s.font_color, s.bold, s.italic, s.align, s.font))
    parts.append('<Section N="Connection">')
    for ix, (cx, cy) in enumerate([(0.5, 1), (1, 0.5), (0.5, 0), (0, 0.5)]):
        parts.append(f'<Row IX="{ix}">' + _cell("X", _f(cx * w), f=f"Width*{cx}") + _cell("Y", _f(cy * h), f=f"Height*{cy}") +
                     _cell("DirX", 0) + _cell("DirY", 0) + _cell("Type", 0) + _cell("AutoGen", 0) + "</Row>")
    parts.append("</Section>")
    parts.append(_geometry_xml(shape_geometry(s)))
    if s.text:
        parts.append(f"<Text>{_text_xml(s)}</Text>")
    parts.append("</Shape>")
    return "".join(parts)


def _connector_xml(c: Connector, page_h: float) -> str:
    bx, by = c.x1 / 72.0, (page_h - c.y1) / 72.0
    ex, ey = c.x2 / 72.0, (page_h - c.y2) / 72.0
    dx, dy = ex - bx, ey - by
    length = max(math.hypot(dx, dy), 1e-4)
    ang = math.atan2(dy, dx)
    parts = [f'<Shape ID="{c.id}" NameU="Dynamic connector.{c.id}" Name="Dynamic connector.{c.id}" Type="Shape" '
             f'LineStyle="0" FillStyle="0" TextStyle="0">',
             _cell("PinX", _f((bx + ex) / 2)) + _cell("PinY", _f((by + ey) / 2)) + _cell("Width", _f(length)) +
             _cell("Height", 0) + _cell("LocPinX", _f(length / 2), f="Width*0.5") + _cell("LocPinY", 0) +
             _cell("Angle", _f(ang)) + _cell("BeginX", _f(bx)) + _cell("BeginY", _f(by)) + _cell("EndX", _f(ex)) +
             _cell("EndY", _f(ey)) + _cell("ObjType", 2) + _cell("OneD", 1) +
             _cell("LineColor", _hex(c.line)) + _cell("LinePattern", 2 if c.dash else 1) +
             _cell("LineWeight", _f(c.line_width / 72.0), "PT") +
             _cell("BeginArrow", 13 if c.arrow_start else 0) + _cell("EndArrow", 13 if c.arrow_end else 0) +
             _cell("BeginArrowSize", 2) + _cell("EndArrowSize", 2) + _cell("FillPattern", 0) +
             _cell("ShapeRouteStyle", 1 if c.style == "elbow" else 2) +
             _cell("ConLineRouteExt", 2 if c.style == "curved" else 1)]
    parts.append('<Section N="User"><Row N="AlHaithamKind">' + _cell("Value", "connector:" + c.style) + "</Row></Section>")
    pts = connector_points(c)
    cos, sin = math.cos(-ang), math.sin(-ang)
    rows = ['<Section N="Geometry" IX="0">' + _cell("NoFill", 1) + _cell("NoLine", 0) + _cell("NoShow", 0) +
            _cell("NoSnap", 0)]
    for i, (px, py) in enumerate(pts):
        vx, vy = px / 72.0 - bx, (page_h - py) / 72.0 - by
        lx, ly = vx * cos - vy * sin, vx * sin + vy * cos
        t = "MoveTo" if i == 0 else "LineTo"
        rows.append(f'<Row T="{t}" IX="{i + 1}">{_cell("X", _f(lx))}{_cell("Y", _f(ly))}</Row>')
    rows.append("</Section>")
    parts.append("".join(rows))
    if c.text:
        parts.append(_char_para(None, 10, "#1A1A1A", False, False, "center", "Calibri"))
        parts.append(f"<Text>{escape(c.text)}</Text>")
    parts.append("</Shape>")
    return "".join(parts)


def connector_points(c: Connector) -> list[tuple[float, float]]:
    """Polyline of a connector in page points (straight, elbow routing, or stored points)."""
    if c.points:
        return [(c.x1, c.y1)] + [tuple(p) for p in c.points] + [(c.x2, c.y2)]
    if c.style == "elbow":
        dx, dy = c.x2 - c.x1, c.y2 - c.y1
        if abs(dx) >= abs(dy):
            mx = c.x1 + dx / 2
            return [(c.x1, c.y1), (mx, c.y1), (mx, c.y2), (c.x2, c.y2)]
        my = c.y1 + dy / 2
        return [(c.x1, c.y1), (c.x1, my), (c.x2, my), (c.x2, c.y2)]
    return [(c.x1, c.y1), (c.x2, c.y2)]


_STYLESHEET = (
    '<StyleSheets><StyleSheet ID="0" NameU="No Style" IsCustomNameU="1" Name="No Style" IsCustomName="1">'
    + "".join(_cell(n, v) for n, v in [
        ("EnableLineProps", 1), ("EnableFillProps", 1), ("EnableTextProps", 1), ("HideForApply", 0),
        ("LineWeight", "0.01388888888888889"), ("LineColor", "#000000"), ("LinePattern", 1), ("Rounding", 0),
        ("EndArrowSize", 2), ("BeginArrow", 0), ("EndArrow", 0), ("LineCap", 0), ("BeginArrowSize", 2),
        ("LineColorTrans", 0), ("CompoundType", 0), ("FillForegnd", "#FFFFFF"), ("FillBkgnd", "#000000"),
        ("FillPattern", 1), ("ShdwForegnd", "#000000"), ("ShdwPattern", 0), ("FillForegndTrans", 0),
        ("FillBkgndTrans", 0), ("ShdwForegndTrans", 0), ("ShapeShdwType", 0), ("ShapeShdwOffsetX", 0),
        ("ShapeShdwOffsetY", 0), ("ShapeShdwObliqueAngle", 0), ("ShapeShdwScaleFactor", 1), ("ShapeShdwBlur", 0),
        ("ShapeShdwShow", 0), ("LeftMargin", 0), ("RightMargin", 0), ("TopMargin", 0), ("BottomMargin", 0),
        ("VerticalAlign", 1), ("TextBkgnd", 0), ("DefaultTabStop", "0.5"), ("TextDirection", 0),
        ("TextBkgndTrans", 0)])
    + '<Section N="Character"><Row IX="0">' + _cell("Font", "Calibri") + _cell("Color", "#000000") + _cell("Style", 0)
    + _cell("Case", 0) + _cell("Pos", 0) + _cell("FontScale", 1) + _cell("Size", "0.1666666666666667") + "</Row></Section>"
    + '<Section N="Paragraph"><Row IX="0">' + _cell("IndFirst", 0) + _cell("IndLeft", 0) + _cell("IndRight", 0)
    + _cell("SpLine", "-1.2") + _cell("SpBefore", 0) + _cell("SpAfter", 0) + _cell("HorzAlign", 1) + _cell("Bullet", 0)
    + "</Row></Section></StyleSheet></StyleSheets>")


def _header(root: str, extra: str = "") -> str:
    return (f'<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n'
            f'<{root} xmlns="{NS}" xmlns:r="{RNS}"{extra} xml:space="preserve">')


def _rels(items) -> str:
    body = "".join(f'<Relationship Id="{i}" Type="{t}" Target="{escape(tg)}"/>' for i, t, tg in items)
    return f'<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n<Relationships xmlns="{PKG_RELS}">{body}</Relationships>'


def write(diagram: Diagram, path_or_file) -> None:
    pages = diagram.pages or [Page()]
    media: list = []
    files: dict[str, str | bytes] = {}
    page_overrides = []
    pages_xml = [_header("Pages")]
    pages_rels = []
    for n, pg in enumerate(pages, 1):
        rels: list = []
        shapes_xml = [_shape_xml(s, pg.height, rels, media) for s in pg.shapes]
        shapes_xml += [_connector_xml(c, pg.height) for c in pg.connectors]
        connects = []
        for c in pg.connectors:
            if c.begin is not None:
                connects.append(f'<Connect FromSheet="{c.id}" FromCell="BeginX" FromPart="9" ToSheet="{c.begin}" ToCell="PinX" ToPart="3"/>')
            if c.end is not None:
                connects.append(f'<Connect FromSheet="{c.id}" FromCell="EndX" FromPart="12" ToSheet="{c.end}" ToCell="PinX" ToPart="3"/>')
        content = _header("PageContents") + "<Shapes>" + "".join(shapes_xml) + "</Shapes>"
        if connects:
            content += "<Connects>" + "".join(connects) + "</Connects>"
        content += "</PageContents>"
        files[f"visio/pages/page{n}.xml"] = content
        if rels:
            files[f"visio/pages/_rels/page{n}.xml.rels"] = _rels(rels)
        page_overrides.append(f"/visio/pages/page{n}.xml")
        pw, ph = pg.width / 72.0, pg.height / 72.0
        pages_xml.append(
            f'<Page ID="{n - 1}" NameU="{escape(pg.name)}" Name="{escape(pg.name)}" ViewScale="-1" '
            f'ViewCenterX="{_f(pw / 2)}" ViewCenterY="{_f(ph / 2)}"><PageSheet LineStyle="0" FillStyle="0" TextStyle="0">'
            + _cell("PageWidth", _f(pw)) + _cell("PageHeight", _f(ph)) + _cell("ShdwOffsetX", "0.125")
            + _cell("ShdwOffsetY", "-0.125") + _cell("PageScale", 1, "IN_F") + _cell("DrawingScale", 1, "IN_F")
            + _cell("DrawingSizeType", 0) + _cell("DrawingScaleType", 0) + _cell("InhibitSnap", 0)
            + _cell("UIVisibility", 0) + _cell("ShdwType", 0) + _cell("ShdwObliqueAngle", 0)
            + _cell("ShdwScaleFactor", 1) + _cell("DrawingResizeType", 1) + _cell("PageShapeSplit", 1)
            + f'</PageSheet><Rel r:id="rId{n}"/></Page>')
        pages_rels.append((f"rId{n}", REL_PAGE, f"page{n}.xml"))
    pages_xml.append("</Pages>")
    files["visio/pages/pages.xml"] = "".join(pages_xml)
    files["visio/pages/_rels/pages.xml.rels"] = _rels(pages_rels)
    files["visio/document.xml"] = (
        _header("VisioDocument") +
        '<DocumentSettings TopPage="0" DefaultTextStyle="0" DefaultLineStyle="0" DefaultFillStyle="0" '
        'DefaultGuideStyle="0"><GlueSettings>9</GlueSettings><SnapSettings>295</SnapSettings>'
        '<SnapExtensions>34</SnapExtensions><SnapAngles/><DynamicGridEnabled>1</DynamicGridEnabled>'
        '<ProtectStyles>0</ProtectStyles><ProtectShapes>0</ProtectShapes><ProtectMasters>0</ProtectMasters>'
        '<ProtectBkgnds>0</ProtectBkgnds></DocumentSettings>'
        '<Colors>' + "".join(f'<ColorEntry IX="{i}" RGB="{c}"/>' for i, c in enumerate(VISIO_COLORS)) + '</Colors>'
        '<FaceNames><FaceName NameU="Calibri" UnicodeRanges="-536859905 -1073732485 9 0" CharSets="536871423 0" '
        'Panose="2 15 5 2 2 2 4 3 2 4" Flags="325"/></FaceNames>'
        + _STYLESHEET + "</VisioDocument>")
    files["visio/_rels/document.xml.rels"] = _rels([("rId1", REL_PAGES, "pages/pages.xml"),
                                                   ("rId2", REL_WINDOWS, "windows.xml")])
    pw0, ph0 = pages[0].width / 72.0, pages[0].height / 72.0
    files["visio/windows.xml"] = (
        f'<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n<Windows ClientWidth="1600" ClientHeight="900" '
        f'xmlns="{NS}" xmlns:r="{RNS}" xml:space="preserve"><Window ID="0" WindowType="Drawing" '
        f'WindowState="1073741824" WindowLeft="-8" WindowTop="-30" WindowWidth="1616" WindowHeight="938" '
        f'ContainerType="Page" Page="0" ViewScale="-1" ViewCenterX="{_f(pw0 / 2)}" ViewCenterY="{_f(ph0 / 2)}">'
        '<ShowRulers>1</ShowRulers><ShowGrid>1</ShowGrid><ShowPageBreaks>0</ShowPageBreaks><ShowGuides>1</ShowGuides>'
        '<ShowConnectionPoints>1</ShowConnectionPoints><GlueSettings>9</GlueSettings><SnapSettings>295</SnapSettings>'
        '<SnapExtensions>34</SnapExtensions><SnapAngles/><DynamicGridEnabled>1</DynamicGridEnabled>'
        '<TabSplitterPos>0.5</TabSplitterPos></Window></Windows>')
    files["_rels/.rels"] = _rels([
        ("rId1", REL_DOC, "visio/document.xml"),
        ("rId2", "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties", "docProps/core.xml"),
        ("rId3", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties", "docProps/app.xml")])
    files["docProps/core.xml"] = (
        '<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n<cp:coreProperties '
        'xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><dc:creator>Al-Haitham</dc:creator>'
        '</cp:coreProperties>')
    files["docProps/app.xml"] = (
        '<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n<Properties '
        'xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" '
        'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
        '<Application>Al-Haitham</Application><DocSecurity>0</DocSecurity></Properties>')
    for fname, data in media:
        files[f"visio/media/{fname}"] = data
    exts = sorted({f.rsplit(".", 1)[1] for f, _ in media})
    ct = ['<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n'
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/>']
    mime = {"png": "image/png", "jpeg": "image/jpeg", "gif": "image/gif", "bmp": "image/bmp", "tiff": "image/tiff"}
    for e in exts:
        ct.append(f'<Default Extension="{e}" ContentType="{mime.get(e, "application/octet-stream")}"/>')
    ct.append('<Override PartName="/visio/document.xml" ContentType="application/vnd.ms-visio.drawing.main+xml"/>')
    ct.append('<Override PartName="/visio/pages/pages.xml" ContentType="application/vnd.ms-visio.pages+xml"/>')
    for p in page_overrides:
        ct.append(f'<Override PartName="{p}" ContentType="application/vnd.ms-visio.page+xml"/>')
    ct.append('<Override PartName="/visio/windows.xml" ContentType="application/vnd.ms-visio.windows+xml"/>')
    ct.append('<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>')
    ct.append('<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>')
    ct.append("</Types>")
    files["[Content_Types].xml"] = "".join(ct)
    order = ["[Content_Types].xml", "_rels/.rels"] + [k for k in files if k not in ("[Content_Types].xml", "_rels/.rels")]
    with zipfile.ZipFile(path_or_file, "w", zipfile.ZIP_DEFLATED) as z:
        for name in order:
            data = files[name]
            z.writestr(name, data.encode("utf-8") if isinstance(data, str) else data)


# --------------------------------------------------------------------------
# reader
# --------------------------------------------------------------------------

def _num(v, default=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _color(v, default=None):
    if v is None:
        return default
    v = str(v).strip()
    if v.startswith("#") and len(v) >= 7:
        return v[:7].upper()
    m = re.match(r"^\d+$", v)
    if m:
        i = int(v)
        if 0 <= i < len(VISIO_COLORS):
            return VISIO_COLORS[i]
    m = re.match(r"RGB\((\d+),\s*(\d+),\s*(\d+)\)", v, re.I)
    if m:
        return "#%02X%02X%02X" % tuple(int(x) for x in m.groups())
    return default


class _Sheet:
    """Cells and sections of a shape, falling back to its master."""

    def __init__(self, el, master: "_Sheet | None" = None):
        self.el = el
        self.master = master
        self.cells = {}
        self.sections: dict[tuple[str, str], ET.Element] = {}
        self.geoms: dict[str, ET.Element] = {}
        if el is None:
            return
        for c in el.findall(Q + "Cell"):
            self.cells[c.get("N")] = c.get("V")
        for sec in el.findall(Q + "Section"):
            n = sec.get("N")
            if n == "Geometry":
                self.geoms[sec.get("IX", str(len(self.geoms)))] = sec
            else:
                self.sections[(n, sec.get("IX", "0"))] = sec

    def cell(self, name, default=None):
        if name in self.cells and self.cells[name] is not None:
            return self.cells[name]
        if self.master is not None:
            return self.master.cell(name, default)
        return default

    def section_cell(self, sec: str, name: str, default=None, row_ix="0"):
        s = self.sections.get((sec, "0"))
        if s is not None:
            for row in s.findall(Q + "Row"):
                if row.get("IX", "0") == row_ix:
                    for c in row.findall(Q + "Cell"):
                        if c.get("N") == name:
                            return c.get("V")
        if self.master is not None:
            return self.master.section_cell(sec, name, default, row_ix)
        return default

    def user(self, name):
        s = self.sections.get(("User", "0"))
        if s is not None:
            for row in s.findall(Q + "Row"):
                if row.get("N") == name:
                    for c in row.findall(Q + "Cell"):
                        if c.get("N") == "Value":
                            return (c.get("V") or "").strip('"')
        return self.master.user(name) if self.master is not None else None

    def geometry(self) -> list:
        """Merged geometry sections as lists of (type, {cell: value}) rows."""
        keys = sorted(set(self.geoms) | (set(self.master._geom_keys()) if self.master else set()), key=lambda k: _num(k))
        out = []
        for k in keys:
            mine = self.geoms.get(k)
            base = self.master._geom_section(k) if self.master else None
            if mine is not None and mine.get("Del") == "1":
                continue
            out.append(_merge_geom(base, mine))
        return out

    def _geom_keys(self):
        ks = set(self.geoms)
        if self.master:
            ks |= set(self.master._geom_keys())
        return ks

    def _geom_section(self, k):
        mine = self.geoms.get(k)
        base = self.master._geom_section(k) if self.master else None
        if mine is None:
            return base
        return _merge_geom(base, mine)

    def text(self):
        t = self.el.find(Q + "Text") if self.el is not None else None
        if t is not None:
            return "".join(t.itertext()).strip("\n")
        return self.master.text() if self.master is not None else ""


def _merge_geom(base, mine):
    """Return {'flags': {...}, 'rows': {ix: (type, {name: v})}} merged from master + local."""
    if isinstance(base, dict):
        merged = {"flags": dict(base["flags"]), "rows": {k: (t, dict(c)) for k, (t, c) in base["rows"].items()}}
    else:
        merged = {"flags": {}, "rows": {}}
        if base is not None:
            merged = _merge_geom(None, base)
    if mine is None:
        return merged
    for c in mine.findall(Q + "Cell"):
        merged["flags"][c.get("N")] = c.get("V")
    for row in mine.findall(Q + "Row"):
        ix = int(row.get("IX", len(merged["rows"]) + 1))
        if row.get("Del") == "1":
            merged["rows"].pop(ix, None)
            continue
        t, cells = merged["rows"].get(ix, (row.get("T"), {}))
        t = row.get("T") or t
        cells = dict(cells)
        for c in row.findall(Q + "Cell"):
            cells[c.get("N")] = c.get("V")
        merged["rows"][ix] = (t, cells)
    return merged


def _arc_points(p0, p1, p2, n=16):
    """Points on the circular arc through p0, p1 (on arc), p2."""
    (ax, ay), (bx, by), (cx, cy) = p0, p1, p2
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-12:
        return [p2]
    ux = ((ax * ax + ay * ay) * (by - cy) + (bx * bx + by * by) * (cy - ay) + (cx * cx + cy * cy) * (ay - by)) / d
    uy = ((ax * ax + ay * ay) * (cx - bx) + (bx * bx + by * by) * (ax - cx) + (cx * cx + cy * cy) * (bx - ax)) / d
    r = math.hypot(ax - ux, ay - uy)
    a0 = math.atan2(ay - uy, ax - ux)
    a1 = math.atan2(by - uy, bx - ux)
    a2 = math.atan2(cy - uy, cx - ux)

    def ccw(a, b):
        return (b - a) % (2 * math.pi)
    if ccw(a0, a1) <= ccw(a0, a2):
        sweep = ccw(a0, a2)
    else:
        sweep = -((a0 - a2) % (2 * math.pi))
    return [(ux + r * math.cos(a0 + sweep * i / n), uy + r * math.sin(a0 + sweep * i / n)) for i in range(1, n + 1)]


def _geom_to_cmds(geom: dict, w: float, h: float):
    """Convert merged geometry rows (inches, y up) into absolute local commands (inches, y up)."""
    cmds = []
    cur = (0.0, 0.0)
    start = None
    for ix in sorted(geom["rows"]):
        t, c = geom["rows"][ix]
        g = lambda n, d=0.0: _num(c.get(n), d)  # noqa: E731
        if t in ("MoveTo", "RelMoveTo"):
            x, y = (g("X"), g("Y")) if t == "MoveTo" else (g("X") * w, g("Y") * h)
            cmds.append(("M", x, y))
            cur = start = (x, y)
        elif t in ("LineTo", "RelLineTo"):
            x, y = (g("X"), g("Y")) if t == "LineTo" else (g("X") * w, g("Y") * h)
            if not cmds:
                cmds.append(("M",) + cur)
            cmds.append(("L", x, y))
            cur = (x, y)
        elif t == "RelCubBezTo":
            x, y = g("X") * w, g("Y") * h
            cmds.append(("C", g("A") * w, g("B") * h, g("C") * w, g("D") * h, x, y))
            cur = (x, y)
        elif t == "RelQuadBezTo":
            x, y = g("X") * w, g("Y") * h
            qx, qy = g("A") * w, g("B") * h
            cmds.append(("C", cur[0] + 2 / 3 * (qx - cur[0]), cur[1] + 2 / 3 * (qy - cur[1]),
                         x + 2 / 3 * (qx - x), y + 2 / 3 * (qy - y), x, y))
            cur = (x, y)
        elif t == "ArcTo":
            x, y, bow = g("X"), g("Y"), g("A")
            mx, my = (cur[0] + x) / 2, (cur[1] + y) / 2
            dx, dy = x - cur[0], y - cur[1]
            L = math.hypot(dx, dy)
            if abs(bow) < 1e-9 or L < 1e-9:
                cmds.append(("L", x, y))
            else:
                nx, ny = dy / L, -dx / L
                mid = (mx + nx * bow, my + ny * bow)
                for px, py in _arc_points(cur, mid, (x, y)):
                    cmds.append(("L", px, py))
            cur = (x, y)
        elif t in ("EllipticalArcTo", "RelEllipticalArcTo"):
            rel = t.startswith("Rel")
            x, y = (g("X") * w, g("Y") * h) if rel else (g("X"), g("Y"))
            ax, ay = (g("A") * w, g("B") * h) if rel else (g("A"), g("B"))
            ang, ratio = g("C"), g("D", 1.0) or 1.0
            ca, sa = math.cos(-ang), math.sin(-ang)

            def fwd(p):
                px, py = p
                rx, ry = px * ca - py * sa, px * sa + py * ca
                return rx / ratio, ry

            def back(p):
                rx, ry = p[0] * ratio, p[1]
                return rx * ca + ry * sa, -rx * sa + ry * ca
            pts = _arc_points(fwd(cur), fwd((ax, ay)), fwd((x, y)))
            for p in pts:
                cmds.append(("L",) + back(p))
            cur = (x, y)
        elif t == "Ellipse":
            cx, cy = g("X"), g("Y")
            rx = math.hypot(g("A") - cx, g("B") - cy)
            ry = math.hypot(g("C") - cx, g("D") - cy)
            kx, ky = rx * K, ry * K
            cmds += [("M", cx + rx, cy), ("C", cx + rx, cy + ky, cx + kx, cy + ry, cx, cy + ry),
                     ("C", cx - kx, cy + ry, cx - rx, cy + ky, cx - rx, cy),
                     ("C", cx - rx, cy - ky, cx - kx, cy - ry, cx, cy - ry),
                     ("C", cx + kx, cy - ry, cx + rx, cy - ky, cx + rx, cy), ("Z",)]
        elif t == "PolylineTo":
            x, y = g("X"), g("Y")
            f = c.get("A") or ""
            nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?(?:[eE]-?\d+)?", f)]
            if len(nums) >= 2:
                xrel, yrel = nums[0], nums[1]
                for i in range(2, len(nums) - 1, 2):
                    px, py = nums[i], nums[i + 1]
                    cmds.append(("L", px * w if xrel else px, py * h if yrel else py))
            cmds.append(("L", x, y))
            cur = (x, y)
        elif t in ("NURBSTo", "SplineKnot", "SplineStart"):
            x, y = g("X"), g("Y")
            cmds.append(("L", x, y))
            cur = (x, y)
    if start is not None and cmds and cmds[-1][0] != "Z":
        last = cmds[-1]
        if last[0] in ("L", "C") and abs(last[-2] - start[0]) < 1e-9 and abs(last[-1] - start[1]) < 1e-9:
            cmds.append(("Z",))
    return cmds


def _mat_mul(a, b):
    return (a[0] * b[0] + a[2] * b[1], a[1] * b[0] + a[3] * b[1],
            a[0] * b[2] + a[2] * b[3], a[1] * b[2] + a[3] * b[3],
            a[0] * b[4] + a[2] * b[5] + a[4], a[1] * b[4] + a[3] * b[5] + a[5])


def _apply(m, x, y):
    return m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]


def _local_matrix(sh: _Sheet):
    pinx, piny = _num(sh.cell("PinX")), _num(sh.cell("PinY"))
    w, h = _num(sh.cell("Width")), _num(sh.cell("Height"))
    lpx = _num(sh.cell("LocPinX"), w / 2)
    lpy = _num(sh.cell("LocPinY"), h / 2)
    ang = _num(sh.cell("Angle"))
    fx = -1 if _num(sh.cell("FlipX")) else 1
    fy = -1 if _num(sh.cell("FlipY")) else 1
    c, s = math.cos(ang), math.sin(ang)
    m = (1, 0, 0, 1, -lpx, -lpy)
    m = _mat_mul((fx, 0, 0, fy, 0, 0), m)
    m = _mat_mul((c, s, -s, c, 0, 0), m)
    return _mat_mul((1, 0, 0, 1, pinx, piny), m)


def read(path_or_file) -> Diagram:
    z = zipfile.ZipFile(path_or_file)
    names = set(z.namelist())

    def xml(name):
        return ET.fromstring(z.read(name))

    def rels_of(part):
        d, b = posixpath.split(part)
        rp = posixpath.join(d, "_rels", b + ".rels")
        out = {}
        if rp in names:
            for r in xml(rp):
                tgt = r.get("Target")
                full = posixpath.normpath(posixpath.join(d, tgt)) if not tgt.startswith("/") else tgt.lstrip("/")
                out[r.get("Id")] = (r.get("Type"), full)
        return out

    root_rels = rels_of("")
    doc_part = next((p for t, p in root_rels.values() if t == REL_DOC), "visio/document.xml")
    doc_rels = rels_of(doc_part)
    pages_part = next((p for t, p in doc_rels.values() if t == REL_PAGES), "visio/pages/pages.xml")
    masters_part = next((p for t, p in doc_rels.values() if t == REL_MASTERS), None)

    masters: dict[str, dict] = {}
    if masters_part and masters_part in names:
        mrels = rels_of(masters_part)
        for m in xml(masters_part).findall(Q + "Master"):
            rel = m.find(Q + "Rel")
            if rel is None:
                continue
            rid = rel.get("{%s}id" % RNS)
            if rid not in mrels:
                continue
            mx = xml(mrels[rid][1])
            shapes = {}
            top = None
            for s in mx.iter(Q + "Shape"):
                shapes[s.get("ID")] = s
                if top is None:
                    top = s
            masters[m.get("ID")] = {"shapes": shapes, "top": top}

    diagram = Diagram(pages=[])
    prels = rels_of(pages_part)
    for pg in xml(pages_part).findall(Q + "Page"):
        if pg.get("Background") == "1":
            continue
        ps = pg.find(Q + "PageSheet")
        pw, ph = 8.5, 11.0
        if ps is not None:
            cells = {c.get("N"): c.get("V") for c in ps.findall(Q + "Cell")}
            pw, ph = _num(cells.get("PageWidth"), 8.5), _num(cells.get("PageHeight"), 11.0)
        page = Page(name=pg.get("NameU") or pg.get("Name") or "Page", width=pw * 72, height=ph * 72)
        rel = pg.find(Q + "Rel")
        if rel is None:
            continue
        rid = rel.get("{%s}id" % RNS)
        if rid not in prels:
            continue
        part = prels[rid][1]
        content = xml(part)
        img_rels = rels_of(part)
        id_map: dict[str, int] = {}
        one_d: dict[str, Connector] = {}
        shapes_el = content.find(Q + "Shapes")
        if shapes_el is not None:
            for s in shapes_el.findall(Q + "Shape"):
                _read_shape(s, None, (1, 0, 0, 1, 0, 0), page, ph, masters, z, img_rels, id_map, one_d)
        con_el = content.find(Q + "Connects")
        if con_el is not None:
            for cn in con_el.findall(Q + "Connect"):
                c = one_d.get(cn.get("FromSheet"))
                target = id_map.get(cn.get("ToSheet"))
                if c is None or target is None:
                    continue
                if cn.get("FromCell") == "BeginX":
                    c.begin = target
                elif cn.get("FromCell") == "EndX":
                    c.end = target
        diagram.pages.append(page)
    if not diagram.pages:
        diagram.pages.append(Page())
    return diagram


def _read_shape(el, parent_master_shapes, parent_m, page: Page, ph_in: float, masters, z, img_rels, id_map, one_d):
    master_el = None
    mid = el.get("Master")
    mshapes = parent_master_shapes
    if mid and mid in masters:
        mshapes = masters[mid]["shapes"]
        ms = el.get("MasterShape")
        master_el = mshapes.get(ms) if ms else masters[mid]["top"]
    elif el.get("MasterShape") and parent_master_shapes:
        master_el = parent_master_shapes.get(el.get("MasterShape"))
    master = _Sheet(master_el) if master_el is not None else None
    sh = _Sheet(el, master)
    w_in, h_in = _num(sh.cell("Width")), _num(sh.cell("Height"))
    m = _mat_mul(parent_m, _local_matrix(sh))
    is_1d = sh.cell("BeginX") is not None and sh.cell("EndX") is not None and el.get("Type") != "Group"
    kind_hint = sh.user("AlHaithamKind") or ""
    line_pat = _num(sh.cell("LinePattern", 1), 1)
    line_col = _color(sh.cell("LineColor"), "#000000") if line_pat else None
    lw_pt = _num(sh.cell("LineWeight"), 0.01) * 72
    text = sh.text()
    new_id = getattr(page, "_ctr", 0) + 1
    page._ctr = new_id
    id_map[el.get("ID")] = new_id

    if is_1d:
        bx, by = _apply(parent_m, _num(sh.cell("BeginX")), _num(sh.cell("BeginY")))
        ex, ey = _apply(parent_m, _num(sh.cell("EndX")), _num(sh.cell("EndY")))
        style = "straight"
        if kind_hint.startswith("connector:"):
            style = kind_hint.split(":", 1)[1]
        points = None
        geoms = sh.geometry()
        if geoms and not kind_hint:
            cmds = _geom_to_cmds(geoms[0], w_in, h_in)
            pts = [(c[1], c[2]) if c[0] in ("M", "L") else (c[-2], c[-1]) for c in cmds if c[0] != "Z"]
            if len(pts) > 2:
                points = []
                for px, py in pts[1:-1]:
                    gx, gy = _apply(m, px, py)
                    points.append((gx * 72, (ph_in - gy) * 72))
        c = Connector(id=new_id, x1=bx * 72, y1=(ph_in - by) * 72, x2=ex * 72, y2=(ph_in - ey) * 72, style=style,
                      line=line_col or "#000000", line_width=max(0.25, lw_pt), dash=line_pat > 1,
                      arrow_start=_num(sh.cell("BeginArrow")) > 0, arrow_end=_num(sh.cell("EndArrow")) > 0,
                      text=text, points=points)
        page.connectors.append(c)
        one_d[el.get("ID")] = c
        return

    if el.get("Type") == "Group":
        sub = el.find(Q + "Shapes")
        geoms = sh.geometry()
        if geoms or text:
            _add_geometry_shape(sh, el, m, w_in, h_in, page, ph_in, new_id, kind_hint, line_col, lw_pt, line_pat, text,
                                z, img_rels)
        if sub is not None:
            for child in sub.findall(Q + "Shape"):
                _read_shape(child, mshapes, m, page, ph_in, masters, z, img_rels, id_map, one_d)
        return

    _add_geometry_shape(sh, el, m, w_in, h_in, page, ph_in, new_id, kind_hint, line_col, lw_pt, line_pat, text,
                        z, img_rels)


def _add_geometry_shape(sh, el, m, w_in, h_in, page, ph_in, new_id, kind_hint, line_col, lw_pt, line_pat, text,
                        z, img_rels):
    fill_pat = _num(sh.cell("FillPattern", 1), 1)
    fill = _color(sh.cell("FillForegnd"), "#FFFFFF") if fill_pat else None
    size_pt = _num(sh.section_cell("Character", "Size"), 0.1667) * 72
    font_color = _color(sh.section_cell("Character", "Color"), "#000000")
    style = int(_num(sh.section_cell("Character", "Style"), 0))
    font = sh.section_cell("Character", "Font", "Calibri")
    if not font or font.isdigit() or font.lower() in ("themed", "inh"):
        font = "Calibri"
    halign = int(_num(sh.section_cell("Paragraph", "HorzAlign"), 1))
    valign = int(_num(sh.cell("VerticalAlign"), 1))
    # axis-aligned bounding box of the local frame in page coordinates
    corners = [_apply(m, x, y) for x, y in ((0, 0), (w_in, 0), (w_in, h_in), (0, h_in))]
    ang = math.atan2(m[1], m[0])
    cx, cy = _apply(m, w_in / 2, h_in / 2)
    sx = math.hypot(m[0], m[1])
    sy = math.hypot(m[2], m[3])
    rot_deg = -math.degrees(ang)
    flipped = (m[0] * m[3] - m[1] * m[2]) < 0
    shape = Shape(id=new_id, kind="rect", text=text, fill=fill, line=line_col, line_width=max(0.25, lw_pt),
                  dash=line_pat > 1, font=font, font_size=max(4.0, size_pt), font_color=font_color,
                  bold=bool(style & 1), italic=bool(style & 2),
                  align={0: "left", 1: "center", 2: "right"}.get(halign, "center"),
                  valign={0: "top", 1: "middle", 2: "bottom"}.get(valign, "middle"))
    fd = el.find(Q + "ForeignData")
    if fd is not None:
        rel = fd.find(Q + "Rel")
        if rel is not None:
            rid = rel.get("{%s}id" % RNS)
            if rid in img_rels:
                try:
                    shape.image = z.read(img_rels[rid][1])
                    shape.image_ext = img_rels[rid][1].rsplit(".", 1)[-1].lower()
                except KeyError:
                    pass
    W, H = w_in * sx * 72, h_in * sy * 72
    shape.w, shape.h = max(W, 0.5), max(H, 0.5)
    shape.x = cx * 72 - shape.w / 2
    shape.y = (ph_in - cy) * 72 - shape.h / 2
    shape.angle = 0.0 if abs(rot_deg) < 1e-6 else rot_deg
    if shape.image is not None:
        page.shapes.append(shape)
        return
    if kind_hint in SHAPE_KINDS and not flipped:
        shape.kind = kind_hint
        page.shapes.append(shape)
        return
    subpaths = []
    for g in sh.geometry():
        flags = g["flags"]
        if _num(flags.get("NoShow")):
            continue
        cmds = _geom_to_cmds(g, w_in, h_in)
        if not cmds:
            continue
        norm = []
        for c in cmds:
            if c[0] == "Z":
                norm.append(("Z",))
                continue
            vals = list(c[1:])
            pts = []
            for i in range(0, len(vals), 2):
                lx, ly = vals[i], vals[i + 1]
                if flipped:
                    gx, gy = _apply(m, lx, ly)
                    # express in the unrotated frame of the bounding box
                    ux = (gx * 72 - shape.x) / shape.w
                    uy = ((ph_in - gy) * 72 - shape.y) / shape.h
                else:
                    ux = lx / w_in if w_in else 0
                    uy = 1 - (ly / h_in if h_in else 0)
                pts += [ux, uy]
            norm.append((c[0],) + tuple(pts))
        subpaths.append({"cmds": norm, "fill": not _num(flags.get("NoFill")),
                         "line": not _num(flags.get("NoLine"))})
    if flipped:
        shape.angle = 0.0
        xs = [p[0] for p in corners]
        ys = [p[1] for p in corners]
        shape.x, shape.w = min(xs) * 72, max(1, (max(xs) - min(xs)) * 72)
        shape.y = (ph_in - max(ys)) * 72
        shape.h = max(1, (max(ys) - min(ys)) * 72)
    if subpaths:
        shape.kind = "path"
        shape.path = subpaths
    else:
        shape.kind = "text"
        shape.fill = None
        shape.line = None
    if shape.kind == "text" and not text:
        return
    page.shapes.append(shape)


# --------------------------------------------------------------------------
# (de)serialisation for undo snapshots and clipboard
# --------------------------------------------------------------------------

def page_to_dict(p: Page) -> dict:
    d = asdict(p)
    for s in d["shapes"]:
        if s.get("image") is not None:
            s["image"] = bytes(s["image"])
    return d


def page_from_dict(d: dict) -> Page:
    return Page(name=d["name"], width=d["width"], height=d["height"],
                shapes=[Shape(**s) for s in d["shapes"]],
                connectors=[Connector(**c) for c in d["connectors"]])


def to_bytes(d: Diagram) -> bytes:
    buf = io.BytesIO()
    write(d, buf)
    return buf.getvalue()
