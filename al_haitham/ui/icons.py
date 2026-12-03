"""Line icons drawn as inline SVG (24x24 grid), tinted for the active theme."""
from __future__ import annotations

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

_P = {
    "open": '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v1"/><path d="M3 7v10a2 2 0 0 0 2 2h12.5a2 2 0 0 0 1.9-1.4L22 11H7.5a2 2 0 0 0-1.9 1.4L3 19"/>',
    "save": '<path d="M5 3h11l5 5v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z"/><path d="M7 3v5h8V3"/><rect x="7" y="13" width="10" height="8" rx="1"/>',
    "saveas": '<path d="M5 3h11l5 5v4"/><path d="M3 5a2 2 0 0 1 2-2"/><path d="M3 5v14a2 2 0 0 0 2 2h6"/><path d="M7 3v5h8V3"/><path d="M18.5 13.5l2 2L15 21h-2v-2z"/>',
    "print": '<path d="M7 9V3h10v6"/><rect x="3" y="9" width="18" height="8" rx="2"/><path d="M7 14h10v7H7z"/>',
    "export": '<path d="M14 3h7v7"/><path d="M21 3l-9 9"/><path d="M19 14v5a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h5"/>',
    "undo": '<path d="M9 14L4 9l5-5"/><path d="M4 9h11a5 5 0 0 1 0 10h-3"/>',
    "redo": '<path d="M15 14l5-5-5-5"/><path d="M20 9H9a5 5 0 0 0 0 10h3"/>',
    "zoomin": '<circle cx="11" cy="11" r="7"/><path d="M21 21l-5-5M11 8v6M8 11h6"/>',
    "zoomout": '<circle cx="11" cy="11" r="7"/><path d="M21 21l-5-5M8 11h6"/>',
    "fitwidth": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 12h10M7 12l2.5-2.5M7 12l2.5 2.5M17 12l-2.5-2.5M17 12l-2.5 2.5"/>',
    "fitpage": '<rect x="5" y="2" width="14" height="20" rx="2"/><path d="M12 7v10M12 7l-2.5 2.5M12 7l2.5 2.5M12 17l-2.5-2.5M12 17l2.5-2.5"/>',
    "rotcw": '<path d="M21 12a9 9 0 1 1-3-6.7"/><path d="M21 3v6h-6"/>',
    "rotccw": '<path d="M3 12a9 9 0 1 0 3-6.7"/><path d="M3 3v6h6"/>',
    "prev": '<path d="M15 18l-6-6 6-6"/>',
    "next": '<path d="M9 18l6-6-6-6"/>',
    "first": '<path d="M17 18l-6-6 6-6M7 6v12"/>',
    "last": '<path d="M7 18l6-6-6-6M17 6v12"/>',
    "up": '<path d="M18 15l-6-6-6 6"/>',
    "down": '<path d="M6 9l6 6 6-6"/>',
    "search": '<circle cx="11" cy="11" r="7"/><path d="M21 21l-5-5"/>',
    "sidebar": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/>',
    "hand": '<path d="M18 11V6.5a1.5 1.5 0 0 0-3 0V11"/><path d="M15 10.5V4.5a1.5 1.5 0 0 0-3 0v6"/><path d="M12 10.5V5.5a1.5 1.5 0 0 0-3 0V14"/><path d="M18 8.5a1.5 1.5 0 0 1 3 0V14a7 7 0 0 1-7 7h-1.5a7 7 0 0 1-5.6-2.8L4.2 15.8a1.6 1.6 0 0 1 2.5-2L9 16"/>',
    "select": '<path d="M9 4h6M9 20h6M12 4v16"/>',
    "pointer": '<path d="M5 3l14 7-6 2-2 6z"/>',
    "highlight": '<path d="M9 11l-5 5v3h8l5-5"/><path d="M14 4l6 6-8 8-6-6z"/>',
    "underline": '<path d="M6 4v6a6 6 0 0 0 12 0V4"/><path d="M4 21h16"/>',
    "strike": '<path d="M16 6.5C15.3 5 13.8 4 12 4c-2.5 0-4.5 1.6-4.5 3.8 0 1.6 1 2.5 2.4 3.2"/><path d="M4 12h16"/><path d="M8 17.5C8.7 19 10.2 20 12 20c2.5 0 4.5-1.6 4.5-3.8 0-.8-.3-1.5-.8-2"/>',
    "pen": '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/>',
    "rect": '<rect x="3" y="5" width="18" height="14" rx="1.5"/>',
    "ellipse": '<ellipse cx="12" cy="12" rx="9" ry="7"/>',
    "line": '<path d="M5 19L19 5"/>',
    "arrow": '<path d="M5 19L19 5M10 5h9v9"/>',
    "text": '<path d="M5 6V4h14v2M12 4v16M9 20h6"/>',
    "textbox": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M8 9h8M12 9v7"/>',
    "note": '<path d="M5 3h14a2 2 0 0 1 2 2v10l-6 6H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z"/><path d="M15 21v-6h6M7 8h10M7 12h6"/>',
    "image": '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/><path d="M21 16l-5-5L5 20"/>',
    "eraser": '<path d="M7 21h10"/><path d="M5.5 15.5l9-9a2 2 0 0 1 2.8 0l2.2 2.2a2 2 0 0 1 0 2.8L13 18H8z"/><path d="M10 10l5 5"/>',
    "signature": '<path d="M3 17c3-1 4-9 6-9s-1 9 1 9 3-5 4-5 1 3 3 3 2-1 4-1"/><path d="M3 21h18"/>',
    "whiteout": '<rect x="3" y="6" width="18" height="12" rx="1.5"/><path d="M7 10h10M7 14h6" stroke-dasharray="2 2"/>',
    "redact": '<rect x="3" y="6" width="18" height="12" rx="1.5" fill="currentColor" fill-opacity=".35"/><path d="M3 6l18 12"/>',
    "edittext": '<path d="M4 7V5h11v2M9.5 5v12M7.5 17h4"/><path d="M17.5 10.5l2 2L14 18h-2v-2z"/>',
    "trash": '<path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14M10 11v5M14 11v5"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "minus": '<path d="M5 12h14"/>',
    "pageadd": '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6M12 12v6M9 15h6"/>',
    "merge": '<path d="M8 3v5a4 4 0 0 0 4 4 4 4 0 0 1 4 4v5"/><path d="M16 3v5a4 4 0 0 1-4 4"/><path d="M5 6l3-3 3 3"/>',
    "split": '<path d="M12 3v6M12 9l-6 6v6M12 9l6 6v6"/><path d="M9 6l3-3 3 3"/>',
    "extract": '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h4"/><path d="M14 3v6h6v3"/><path d="M14 17h7M18 14l3 3-3 3"/>',
    "translate": '<path d="M4 5h9M8.5 3v2M11 5c-1 4-3.5 7-7 8.5"/><path d="M6.5 9c1 2 3 3.5 5 4"/><path d="M13 21l4-10 4 10M14.5 17.5h5"/>',
    "convert": '<path d="M4 9h13l-4-4"/><path d="M20 15H7l4 4"/>',
    "settings": '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
    "moon": '<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    "word": '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/><path d="M7.5 12l1.5 6 3-5 3 5 1.5-6"/>',
    "excel": '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18M3 15h18M9 3v18M15 3v18"/>',
    "visio": '<rect x="3" y="3" width="7" height="6" rx="1"/><rect x="14" y="15" width="7" height="6" rx="1"/><path d="M17.5 15v-3.5a2 2 0 0 0-2-2H10"/><path d="M6.5 9v9.5H14"/>',
    "pdf": '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/><path d="M8 17v-4h1.5a1.25 1.25 0 0 1 0 2.5H8M13 13v4h1a2 2 0 0 0 0-4zM18 13h-2v4M16 15h1.5"/>',
    "djvu": '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/><path d="M8 12v5h1a2.5 2.5 0 0 0 0-5zM14 12v4a1 1 0 0 1-2 0"/>',
    "home": '<path d="M3 11l9-8 9 8"/><path d="M5 10v10h5v-6h4v6h5V10"/>',
    "close": '<path d="M6 6l12 12M18 6L6 18"/>',
    "copy": '<rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1"/>',
    "cut": '<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M20 4L8.1 15.9M14.5 14.5L20 20M8.1 8.1L12 12"/>',
    "paste": '<path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/><rect x="8" y="2" width="8" height="4" rx="1"/>',
    "bold": '<path d="M7 4h6a4 4 0 0 1 0 8H7zM7 12h7a4 4 0 0 1 0 8H7z"/>',
    "italic": '<path d="M19 4h-9M14 20H5M15 4L9 20"/>',
    "uline": '<path d="M6 3v7a6 6 0 0 0 12 0V3M4 21h16"/>',
    "sline": '<path d="M16 4H9a3 3 0 0 0-2.8 4M14 12a4 4 0 0 1 0 8H6M4 12h16"/>',
    "alignleft": '<path d="M4 6h16M4 10h10M4 14h16M4 18h10"/>',
    "aligncenter": '<path d="M4 6h16M7 10h10M4 14h16M7 18h10"/>',
    "alignright": '<path d="M4 6h16M10 10h10M4 14h16M10 18h10"/>',
    "alignjustify": '<path d="M4 6h16M4 10h16M4 14h16M4 18h16"/>',
    "bullets": '<path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4.5" cy="6" r="1" fill="currentColor"/><circle cx="4.5" cy="12" r="1" fill="currentColor"/><circle cx="4.5" cy="18" r="1" fill="currentColor"/>',
    "numbers": '<path d="M10 6h10M10 12h10M10 18h10M4 4h1v4M4 8h2M4 11.5a1 1 0 0 1 2 .5L4 14h2.5M4 16.5h2l-1 1.5a1 1 0 1 1-1 1"/>',
    "indent": '<path d="M3 4h18M11 9h10M11 15h10M3 20h18M3 8l4 4-4 4"/>',
    "outdent": '<path d="M3 4h18M11 9h10M11 15h10M3 20h18M7 8l-4 4 4 4"/>',
    "table": '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18M3 15h18M12 3v18"/>',
    "link": '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
    "pagebreak": '<path d="M6 3v5h12V3M6 21v-5h12v5"/><path d="M3 12h3M9 12h2M13 12h2M18 12h3"/>',
    "sum": '<path d="M18 7V4H6l6 8-6 8h12v-3"/>',
    "sortasc": '<path d="M3 8l4-4 4 4M7 4v16M14 6h3M14 12h5M14 18h7"/>',
    "sortdesc": '<path d="M3 16l4 4 4-4M7 20V4M14 6h7M14 12h5M14 18h3"/>',
    "rowadd": '<rect x="3" y="4" width="18" height="6" rx="1"/><path d="M12 14v6M9 17h6"/>',
    "coladd": '<rect x="4" y="3" width="6" height="18" rx="1"/><path d="M14 12h6M17 9v6"/>',
    "rowdel": '<rect x="3" y="4" width="18" height="6" rx="1"/><path d="M9 17h6"/>',
    "coldel": '<rect x="4" y="3" width="6" height="18" rx="1"/><path d="M14 12h6"/>',
    "connector": '<circle cx="5" cy="19" r="2"/><circle cx="19" cy="5" r="2"/><path d="M7 19h5V5h5"/>',
    "front": '<rect x="9" y="9" width="12" height="12" rx="1" fill="currentColor" fill-opacity=".35"/><path d="M15 9V4a1 1 0 0 0-1-1H4a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h5"/>',
    "back": '<rect x="3" y="3" width="12" height="12" rx="1" fill="currentColor" fill-opacity=".35"/><path d="M9 15v5a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1V10a1 1 0 0 0-1-1h-5"/>',
    "grid": '<path d="M3 3h18v18H3zM3 9h18M3 15h18M9 3v18M15 3v18" stroke-opacity=".6"/>',
    "twopage": '<rect x="2" y="4" width="9" height="16" rx="1"/><rect x="13" y="4" width="9" height="16" rx="1"/>',
    "onepage": '<rect x="6" y="2" width="12" height="20" rx="1"/>',
    "fullscreen": '<path d="M8 3H5a2 2 0 0 0-2 2v3M21 8V5a2 2 0 0 0-2-2h-3M3 16v3a2 2 0 0 0 2 2h3M16 21h3a2 2 0 0 0 2-2v-3"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 16v-5M12 8h.01"/>',
    "globe": '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/>',
    "check": '<path d="M20 6L9 17l-5-5"/>',
    "bookmark": '<path d="M6 3h12v18l-6-4-6 4z"/>',
    "list": '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
    "thumbs": '<rect x="3" y="3" width="7" height="9" rx="1"/><rect x="14" y="3" width="7" height="9" rx="1"/><rect x="3" y="15" width="7" height="6" rx="1"/><rect x="14" y="15" width="7" height="6" rx="1"/>',
    "comment": '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
    "form": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 9h4M7 14h10"/><rect x="13" y="7.5" width="4" height="3" rx=".5"/>',
    "lock": '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
    "compress": '<path d="M4 14h6v6M20 10h-6V4M14 10l7-7M3 21l7-7"/>',
    "attach": '<path d="M21 11l-8.5 8.5a5 5 0 0 1-7-7L14 4a3.5 3.5 0 0 1 5 5l-8.5 8.5a2 2 0 0 1-3-3L15 7"/>',
    "shapes": '<rect x="3" y="13" width="8" height="8" rx="1"/><circle cx="17" cy="17" r="4"/><path d="M12 3l5 8H7z"/>',
    "color": '<path d="M12 3l7 9a7 7 0 1 1-14 0z"/>',
    "fill": '<path d="M11 3l9 9-7 7-9-9z"/><path d="M4 10h14"/><path d="M20 15s2 2.5 2 3.5a2 2 0 0 1-4 0c0-1 2-3.5 2-3.5z"/>',
    "font": '<path d="M4 20l6-16h2l6 16M7 14h10"/>',
    "heading": '<path d="M6 4v16M18 4v16M6 12h12"/>',
    "find": '<circle cx="10" cy="10" r="6"/><path d="M20 20l-5.5-5.5M7 10h6"/>',
    "replace": '<path d="M4 7h12l-3-3M20 17H8l3 3"/>',
    "wrap": '<path d="M3 6h18M3 12h15a3 3 0 0 1 0 6h-4M3 18h7M16 16l-2 2 2 2"/>',
    "freeze": '<path d="M12 2v20M4.9 4.9l14.2 14.2M2 12h20M4.9 19.1L19.1 4.9"/>',
    "percent": '<path d="M19 5L5 19"/><circle cx="6.5" cy="6.5" r="2.5"/><circle cx="17.5" cy="17.5" r="2.5"/>',
    "decimal": '<path d="M3 17h.01M7 7h4v10H7zM15 7h4v10h-4z"/>',
    "merge-cells": '<rect x="3" y="5" width="18" height="14" rx="1"/><path d="M8 12h8M8 12l2-2M8 12l2 2M16 12l-2-2M16 12l-2 2"/>',
    "lineweight": '<path d="M3 6h18" stroke-width="1"/><path d="M3 12h18" stroke-width="2.2"/><path d="M3 18h18" stroke-width="3.6"/>',
    "align-shapes": '<path d="M4 3v18"/><rect x="7" y="5" width="10" height="5" rx="1"/><rect x="7" y="14" width="14" height="5" rx="1"/>',
    "duplicate": '<rect x="8" y="8" width="13" height="13" rx="2"/><path d="M4 16V5a1 1 0 0 1 1-1h11"/><path d="M14.5 11.5v6M11.5 14.5h6"/>',
    "star": '<path d="M12 3l2.8 5.7 6.2.9-4.5 4.4 1 6.2L12 17.3 6.5 20.2l1-6.2L3 9.6l6.2-.9z"/>',
    "diamond": '<path d="M12 3l9 9-9 9-9-9z"/>',
    "parallelogram": '<path d="M7 5h14l-4 14H3z"/>',
    "triangle": '<path d="M12 4l9 16H3z"/>',
    "hexagon": '<path d="M7 4h10l5 8-5 8H7l-5-8z"/>',
    "cylinder": '<ellipse cx="12" cy="6" rx="8" ry="3"/><path d="M4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6"/>',
    "document-shape": '<path d="M4 4h16v13c-3-2-5 3-8 1s-5-1-8 1z"/>',
    "roundrect": '<rect x="3" y="5" width="18" height="14" rx="5"/>',
    "circle": '<circle cx="12" cy="12" r="8"/>',
    "blockarrow": '<path d="M3 9h11V5l7 7-7 7v-4H3z"/>',
    "cloud": '<path d="M7 18a4 4 0 0 1-.6-8 5.5 5.5 0 0 1 10.6-1.5A4.5 4.5 0 0 1 17.5 18z"/>',
    "pentagon": '<path d="M12 3l9 6.5-3.4 10.5H6.4L3 9.5z"/>',
    "octagon": '<path d="M8 3h8l5 5v8l-5 5H8l-5-5V8z"/>',
    "elbow": '<circle cx="5" cy="5" r="2"/><circle cx="19" cy="19" r="2"/><path d="M7 5h6v14h4"/>',
    "curve": '<circle cx="5" cy="19" r="2"/><circle cx="19" cy="5" r="2"/><path d="M7 18C14 17 10 7 17 6"/>',
    "page": '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/>',
    "keyboard": '<rect x="2" y="6" width="20" height="12" rx="2"/><path d="M6 10h.01M10 10h.01M14 10h.01M18 10h.01M7 14h10"/>',
    "refresh": '<path d="M21 12a9 9 0 0 1-15.5 6.3L3 16M3 12a9 9 0 0 1 15.5-6.3L21 8M21 3v5h-5M3 21v-5h5"/>',
    "wifi-off": '<path d="M2 2l20 20M8.5 16.5a5 5 0 0 1 7 0M5 13a10 10 0 0 1 5.2-2.8M19 13a10 10 0 0 0-2.3-1.7M2 8.8a15 15 0 0 1 4.2-2.6M10.7 5a15 15 0 0 1 11.3 3.8M12 20h.01"/>',
    "navback": '<circle cx="12" cy="12" r="9"/><path d="M12.5 8l-4 4 4 4M8.5 12h7"/>',
    "navfwd": '<circle cx="12" cy="12" r="9"/><path d="M11.5 8l4 4-4 4M15.5 12h-7"/>',
    "loupe": '<circle cx="10" cy="10" r="7"/><path d="M21 21l-6-6"/><path d="M7 10a3 3 0 0 1 3-3"/>',
    "polygon": '<path d="M4 9l8-6 8 5-3 12H7z"/><circle cx="4" cy="9" r="1" fill="currentColor"/><circle cx="12" cy="3" r="1" fill="currentColor"/><circle cx="20" cy="8" r="1" fill="currentColor"/>',
    "polyline": '<path d="M3 19l5-9 5 6 4-11 4 6"/>',
    "callout": '<rect x="9" y="3" width="12" height="9" rx="1.5"/><path d="M9 9L3 20M3 20l.5-3.5M3 20l3.2-1.6M12 6.5h6M12 9h4"/>',
    "stamp": '<path d="M9.5 13V9a2.5 2.5 0 1 1 5 0v4"/><path d="M4 13h16v4H4zM6 21h12"/>',
    "ruler": '<path d="M3 17L17 3l4 4L7 21z"/><path d="M7.5 12.5l2 2M10.5 9.5l2 2M13.5 6.5l2 2"/>',
    "perimeter": '<path d="M3 17l4-9 7 3 7-6"/><circle cx="3" cy="17" r="1.3"/><circle cx="7" cy="8" r="1.3"/><circle cx="14" cy="11" r="1.3"/><circle cx="21" cy="5" r="1.3"/><path d="M3 21h18" stroke-dasharray="2 2"/>',
    "measurearea": '<path d="M4 18l3-12 10 2 3 10z" fill="currentColor" fill-opacity=".25"/><path d="M9 14h6M12 11v6" stroke-opacity=".7"/>',
    "crop": '<path d="M6 2v16h16"/><path d="M2 6h16v16"/>',
    "watermark": '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/><path d="M7.5 17.5l9-7" stroke-dasharray="2.5 2"/>',
    "headerfooter": '<rect x="4" y="2" width="16" height="20" rx="2"/><path d="M7.5 6h9M7.5 18h9"/><path d="M7.5 10.5h9M7.5 13.5h6" stroke-opacity=".45"/>',
    "ocr": '<path d="M3 7V5a2 2 0 0 1 2-2h2M17 3h2a2 2 0 0 1 2 2v2M21 17v2a2 2 0 0 1-2 2h-2M7 21H5a2 2 0 0 1-2-2v-2"/><path d="M8 16.5l4-9 4 9M9.6 13h4.8"/>',
    "flatten": '<path d="M12 3l9 5-9 5-9-5z"/><path d="M3 13l9 5 9-5"/><path d="M3 17.5l9 5 9-5" stroke-opacity=".5"/>',
    "shield": '<path d="M12 3l8 3v6c0 4.8-3.4 8-8 9-4.6-1-8-4.2-8-9V6z"/><path d="M9 12l2 2 4-4"/>',
}

_cache: dict = {}
_color = QColor("#d8dde6")
_disabled = QColor("#6b7380")


def set_icon_colors(normal: QColor, disabled: QColor) -> None:
    global _color, _disabled
    _color, _disabled = QColor(normal), QColor(disabled)
    _cache.clear()


def _svg(name: str, color: QColor) -> bytes:
    body = _P.get(name, _P["page"]).replace("currentColor", color.name())
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
            f'stroke="{color.name()}" stroke-width="1.75" stroke-linecap="round" '
            f'stroke-linejoin="round">{body}</svg>').encode()


def pixmap(name: str, size: int = 20, color: QColor | None = None, dpr: float = 2.0) -> QPixmap:
    color = color or _color
    pm = QPixmap(int(size * dpr), int(size * dpr))
    pm.fill(Qt.GlobalColor.transparent)
    r = QSvgRenderer(QByteArray(_svg(name, color)))
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    r.render(p, QRectF(0, 0, pm.width(), pm.height()))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def icon(name: str, color: QColor | None = None) -> QIcon:
    key = (name, color.name() if color else None, _color.name())
    ic = _cache.get(key)
    if ic is not None:
        return ic
    ic = QIcon()
    for s in (16, 20, 24, 32, 48):
        ic.addPixmap(pixmap(name, s, color or _color), QIcon.Mode.Normal)
        ic.addPixmap(pixmap(name, s, _disabled), QIcon.Mode.Disabled)
    _cache[key] = ic
    return ic


def color_swatch_icon(base: str, color: QColor, size: int = 20) -> QIcon:
    """An icon with a colour bar underneath (text / fill colour buttons)."""
    pm = QPixmap(int(size * 2), int(size * 2))
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    QSvgRenderer(QByteArray(_svg(base, _color))).render(p, QRectF(4, 0, size * 2 - 8, size * 2 - 10))
    p.fillRect(QRectF(4, size * 2 - 8, size * 2 - 8, 6), color)
    p.end()
    pm.setDevicePixelRatio(2.0)
    return QIcon(pm)


def all_names() -> list[str]:
    return sorted(_P)
