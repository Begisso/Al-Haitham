<p align="center"><img src="assets/icon.png" width="96" alt="Al-Haitham logo"></p>

<h1 align="center">Al-Haitham</h1>

<p align="center">A portable PDF and DjVu viewer and editor for Windows, with Word, Excel and Visio-style editors,
conversion to DOCX / XLSX / VSDX, and an online AI translator. One <code>.exe</code>, no installation.</p>

Named after Ibn al-Haytham (Alhazen, c. 965–1040), author of the *Book of Optics*.

## Features

**Viewer (PDF, DjVu, XPS, EPUB, CBZ, FB2, MOBI, images)**
- Fast rendering in background worker processes, tiled for large pages, with an image cache.
- Continuous and two-page layouts; fit width or page; rotate; night mode; a magnifier (loupe).
- Documents open with the whole first page in view (Settings → General → Open documents at).
- Back and forward through the places you jumped to (Alt+Left / Alt+Right or the mouse side buttons).
- Thumbnails, outline, annotation list, search results, form fields and attachments in the sidebar.
- Full-text search with highlighted hits, F3 / Shift+F3 to step through them.

**PDF editor**
- Annotate: highlight, underline, strike-out, squiggly, notes, text boxes, callouts, pen, lines and arrows, rectangles, ellipses, polygons, polylines, clouds, stamps (standard, custom text or a picture), file attachments, signatures.
- Measure distances, perimeters and areas in mm, cm, m, inches, feet or points, with a drawing scale such as 1:100.
- Edit the page's own text in place, white-out, and true redaction.
- **Text recognition (OCR)**: scanned pages and pictures get an invisible, searchable text layer, so they can be searched, selected, copied and translated. *Edit text* also works on words inside scans and pictures: it recognises the paragraph, covers it with the background colour and typesets your new text in a matching size and colour. OCR runs offline with the engine built into Windows 10 and 11, in every OCR language installed in Windows (several at once, chosen line by line).
- Page design: headers and footers with page numbers, dates, file name and Bates numbers; text or picture watermarks; crop pages.
- Document: password security (AES-256; open password and/or printing, copying and editing restrictions), file attachments, flatten comments and form fields, document properties, links to pages or web addresses.
- Move, restyle and delete annotations; fill and edit form fields; edit bookmarks.
- Pages: reorder by drag and drop, rotate, delete, duplicate, insert blank pages or other files, extract, split, compress.
- Undo and redo for every edit. Saves incrementally when possible.

**Conversion**
- PDF → Word (`.docx`), Excel (`.xlsx`, tables detected), Visio (`.vsdx`, vector shapes and text), images, text.
- DjVu → PDF (with its text layer) and the same targets as PDF.
- Merge PDFs, and turn images into a PDF.

**Editors**
- *Documents* (`.docx`, `.md`, `.html`, `.txt`): fonts, paragraphs, lists, styles, tables, images, page size and margins, find and replace. Export to PDF and print.
- *Spreadsheets* (`.xlsx`, `.csv`, `.tsv`): formula engine with the common Excel functions, number formats, merged cells, sorting, fill, insert and delete rows and columns, several sheets.
- *Diagrams* (`.vsdx`): flowchart shapes, connectors that stay glued to shapes, inline text, alignment, z-order, several pages. Export to PDF, PNG and SVG.

**AI translator (needs an internet connection)**
- A side panel that translates the current selection live, inserts the result or adds it as a note.
- Translates whole documents: a PDF keeps its layout (scanned pages get the translation laid over them); Word, Excel and diagram documents get a translated copy.
- Engines: Google Neural MT (no key), Claude by Anthropic (your API key, default model `claude-opus-5-5`), DeepL (your API key). API keys are stored encrypted for your Windows account (DPAPI).

## Download and run

Download `Al-Haitham.exe` from the [Releases](../../releases) page and run it. There is nothing to install.

- If the folder holding the exe is writable, settings are kept next to it in `Al-Haitham.ini`, so the app can travel on a USB stick. Otherwise they go to `%APPDATA%\Al-Haitham`.
- Opening a second file while the app is running opens it as a new tab in the existing window.
- Files can be opened from the command line (`Al-Haitham.exe file1.pdf file2.docx`) or by dropping them on the window.

## Keyboard shortcuts

| Action | Keys |
|---|---|
| Open, save, save as, print | Ctrl+O, Ctrl+S, Ctrl+Shift+S, Ctrl+P |
| New document | Ctrl+N |
| Close tab, next / previous tab | Ctrl+W, Ctrl+Tab / Ctrl+Shift+Tab |
| Undo, redo | Ctrl+Z, Ctrl+Y |
| Find, next / previous hit | Ctrl+F, F3 / Shift+F3 |
| Translator panel | Ctrl+Shift+T |
| Full screen | F11 |
| PDF tools: select, hand, zoom area, select area, loupe, pen, eraser, edit text | V, H, Z, A, L, P, E, T |
| Highlight, note | Ctrl+Shift+H, Ctrl+Shift+N |
| Back, forward | Alt+Left, Alt+Right |
| Polygon tools: finish, remove last point, cancel | Double-click or Enter, Backspace, Esc |
| Loupe magnification | Shift+wheel |

## Build from source

Requires Windows and Python 3.12.

```powershell
python -m pip install -r requirements.txt
python main.py                  # run from source
.\build.ps1                     # build dist\Al-Haitham.exe
```

The DjVuLibre runtime used for DjVu files lives in `vendor\djvulibre` and is bundled into the exe.

## Project layout

```
main.py                 entry point (also used by PyInstaller)
Al-Haitham.spec         one-file build definition
al_haitham/
  app.py                start-up, single instance, error reporting
  core/                 rendering service and workers, PDF/DjVu back-ends, conversion,
                        translation engines, VSDX reader/writer, spreadsheet formula engine
  editors/              Word, spreadsheet and diagram editors with their file formats
  ui/                   main window, ribbon, PDF tab, sidebar, dialogs, theme, icons
assets/                 application icon
vendor/djvulibre/       DjVuLibre runtime (Windows DLLs)
```

## Limitations

- Older binary formats (`.doc`, `.xls`, `.vsd`) cannot be opened; save them as `.docx`, `.xlsx` or `.vsdx` first.
- Spreadsheet freeze panes are kept when saving but are not shown frozen in the editor.
- VSDX import covers shapes, text, connectors, images and multiple pages; advanced Visio features (layers, data graphics, themes) are not edited.
- Text recognition needs Windows 10 or 11 with at least one OCR language installed (Settings → Time & language → Language & region → a language's options → "Optical character recognition"). Text replaced in a scan covers the old words with the background colour; the original picture stays underneath.

## License

Al-Haitham is free software: you can redistribute it and/or modify it under the terms of the
[GNU Affero General Public License v3.0](LICENSE). It is distributed WITHOUT ANY WARRANTY.

## Third-party software

Al-Haitham is built on [Qt for Python](https://www.qt.io/qt-for-python) (LGPL-3.0), [PyMuPDF](https://pymupdf.io) / MuPDF (AGPL-3.0, or a commercial licence from Artifex), [DjVuLibre](https://djvu.sourceforge.net) (GPL-2.0), [python-docx](https://github.com/python-openxml/python-docx) (MIT), [openpyxl](https://openpyxl.readthedocs.io) (MIT), the [Anthropic Python SDK](https://github.com/anthropics/anthropic-sdk-python) (MIT), [truststore](https://github.com/sethmlarson/truststore) (MIT) and [PyWinRT](https://github.com/pywinrt/pywinrt) (MIT, for the Windows OCR engine). Their licences are compatible with Al-Haitham's AGPL-3.0; anyone redistributing builds must keep to them too.
