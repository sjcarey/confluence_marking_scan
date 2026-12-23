"""Read PDF files: text, OCR of images, annotations, forms, properties, attachments."""

from __future__ import annotations

import io
import logging
from collections import Counter
from typing import Callable

import pypdf
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from .content import PASSWORD, Content, Unreadable
from .external import ToolError, Tools
from .ooxml import xml_text

# pypdf's warnings can quote the document.
logging.getLogger("pypdf").setLevel(logging.CRITICAL + 1)

RENDER_DPI = 300
MIN_DPI = 100
MAX_PIXELS = 80_000_000
LITTLE_TEXT = 50  # a page with fewer characters may be a scan
MANY_PATHS = 10  # drawings may show letters as outlines instead of text
DRAWN_ANNOTATIONS = {"/Stamp", "/FreeText", "/Watermark", "/Ink", "/Screen", "/3D", "/RichMedia"}
BREAK_CHARACTERS = 400  # how much text to join on each side of a page break
BREAK_LINES = 2  # headers, footers and page numbers that may come in between
ANNOTATION_TEXT = ("/Contents", "/Subj", "/T", "/TU", "/RC", "/V", "/Name")


def read(content: Content, data: bytes, tools: Tools,
         read_embedded: Callable[[bytes, str], Content]) -> None:
    try:
        document = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        if getattr(exc, "err_code", None) == pdfium_c.FPDF_ERR_PASSWORD:
            raise Unreadable(PASSWORD) from None
        raise Unreadable("corrupt file (PDF could not be opened)") from None
    if not len(document):
        raise Unreadable("corrupt file (PDF has no pages)")
    if b"%%EOF" not in data[-4096:]:
        content.problem("PDF looks truncated, so pages may be missing")

    # Text first and OCR last: a marking in the text can save the OCR.
    texts: dict[int, str] = {}
    for index in range(len(document)):
        try:
            text = document[index].get_textpage().get_text_range()
            content.add(text, "page text", str(index + 1))
            texts[index] = text
            if index - 1 in texts:
                _read_page_break(texts[index - 1], text, index, "page text", content)
        except Exception as exc:
            content.problem(f"page {index + 1} could not be read ({type(exc).__name__})")
    drawn = _read_structure(data, content, read_embedded, len(document))
    scanned: set[int] = set()
    for index, text in list(texts.items()):
        try:
            found = _read_drawing(document[index], text, index + 1, index in drawn, content, tools)
            if len(text.strip()) < LITTLE_TEXT and found.strip():
                texts[index] = f"{text}\n{found}"
                scanned.add(index)
            if index - 1 in texts and scanned & {index - 1, index}:
                _read_page_break(texts[index - 1], texts[index], index, "page image (OCR)", content)
        except Exception as exc:
            content.problem(f"page {index + 1} could not be read ({type(exc).__name__})")


def _read_page_break(before: str, after: str, number: int, location: str, content: Content) -> None:
    """Find a marking that starts on page `number` and ends on the next one.

    Only what neither page holds by itself is added. The last lines of a page and
    the first of the next can be a footer and a header, so they are left out in turn.
    """
    ends = _shortened(before[-BREAK_CHARACTERS:], last=True)
    starts = _shortened(after[:BREAK_CHARACTERS], last=False)
    apart = {part: content.classify(part) for part in {*ends, *starts}}
    for end in ends:
        for start in starts:
            joined = f"{end}\n{start}"
            hits = content.classify(joined)
            known = apart[end] + apart[start]
            gained = Counter(hit.term for hit in hits.elements() if hit.kind != "clearance statement")
            gained.subtract(hit.term for hit in known.elements() if hit.kind != "clearance statement")
            across = Counter({hit: gained[hit.term] for hit in hits - known if gained[hit.term] > 0})
            if across:
                cleared = all(hit.kind == "cleared marking" for hit in across)
                if cleared:
                    across += Counter({hit: n for hit, n in (hits - known).items()
                                       if hit.kind == "clearance statement"})
                content.add_hits(across, joined, f"{location}, across a page break",
                                 f"{number};{number + 1}")
                return


def _shortened(text: str, last: bool) -> list[str]:
    """The text, and the text without its last (or first) line, two lines ..."""
    lines = [line for line in text.splitlines() if line.strip()]
    kept = [lines[: len(lines) - n] if last else lines[n:] for n in range(BREAK_LINES + 1)]
    return ["\n".join(part) for part in kept if part]


def _read_drawing(page, text: str, number: int, has_drawn_annotation: bool, content: Content,
                  tools: Tools) -> str:
    """OCR what the page's text layer does not cover. Returns the text found."""
    paths = 0
    images = False
    for item in page.get_objects(max_depth=15):
        images = images or item.type == pdfium_c.FPDF_PAGEOBJ_IMAGE
        paths += item.type == pdfium_c.FPDF_PAGEOBJ_PATH
    little_text = len(text.strip()) < LITTLE_TEXT
    garbled = _garbled(text)
    if not (tools.ocr_all_pages or images or paths >= MANY_PATHS or little_text or garbled
            or has_drawn_annotation):
        return ""

    if not garbled and not tools.ocr_all_pages:
        # The text layer was read above. Hide it so that OCR sees only the rest,
        # and a misread clearance statement cannot turn into a false marking.
        for item in list(page.get_objects(max_depth=1)):
            if item.type == pdfium_c.FPDF_PAGEOBJ_TEXT:
                page.remove_obj(item)
    width, height = page.get_size()
    scale = RENDER_DPI / 72
    if width * height * scale**2 > MAX_PIXELS:
        scale = (MAX_PIXELS / (width * height)) ** 0.5
        if scale * 72 < MIN_DPI:
            content.problem(f"page {number} is very large, so OCR used a low resolution")
    image = page.render(scale=scale, may_draw_forms=False).to_pil().convert("L")
    darkest, lightest = image.getextrema()
    if lightest - darkest < 8:
        return ""  # nothing is drawn on the page besides its text
    try:
        result = tools.ocr(image, round(scale * 72))
    except ToolError as exc:
        content.problem(str(exc))
        return ""
    content.add(result.text, "page image (OCR)", str(number), result.second_reading, ocr=True)
    if images and not (text + result.text + result.second_reading).strip():
        content.problem(f"page {number} is an image in which OCR found no text")
    return result.text


def _garbled(text: str) -> bool:
    """True when a font does not say which letters its shapes stand for."""
    visible = [c for c in text if not c.isspace()]
    if len(visible) < 20:
        return False
    bad = sum(c == "\ufffd" or "\ue000" <= c <= "\uf8ff" or c < " " for c in visible)
    letters = [c for c in visible if c.isascii() and c.isalpha()]
    vowels = sum(c in "aeiouAEIOU" for c in letters)
    return bad > 0.05 * len(visible) or (len(letters) > 100 and vowels < 0.15 * len(letters))


def _read_structure(data: bytes, content: Content, read_embedded, page_count: int) -> set[int]:
    """Read everything besides the pages. Returns pages with drawn annotations."""
    drawn: set[int] = set()
    try:
        reader = pypdf.PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            reader.decrypt("")
        root = reader.trailer["/Root"]
        page_total = len(reader.pages)
    except Exception as exc:
        content.problem(f"PDF properties, comments and attachments not checked ({type(exc).__name__})")
        return set(range(page_count))
    if page_total != page_count:
        content.problem("PDF is damaged, so pages may be missing")

    def attempt(what: str, action: Callable[[], None]) -> None:
        try:
            action()
        except Exception as exc:
            content.problem(f"PDF {what} not fully checked ({type(exc).__name__})")

    def properties() -> None:
        info = reader.trailer.get("/Info")
        info = info.get_object() if info is not None else None
        if info:
            content.add("\n".join(f"{k}: {_string(v)}" for k, v in info.items()),
                        "document properties")
        xmp = root.get("/Metadata")
        if xmp is not None:
            content.add(xml_text(xmp.get_object().get_data(), tolerant=True), "document properties")

    def outline() -> None:
        titles, seen = [], set()
        pending = [root.get("/Outlines")]
        while pending:
            item = pending.pop()
            item = item.get_object() if item is not None else None
            if not item or id(item) in seen:
                continue
            seen.add(id(item))
            titles.append(_string(item.get("/Title", "")))
            pending += [item.get("/Next"), item.get("/First")]
        content.add("\n".join(titles), "bookmarks")

    def forms() -> None:
        form = root.get("/AcroForm")
        if form is None:
            return
        form = form.get_object()
        lines, seen, pending = [], set(), list(form.get("/Fields", []))
        while pending:
            field = pending.pop().get_object()
            if id(field) in seen:
                continue
            seen.add(id(field))
            lines += [_string(field[k]) for k in ("/T", "/TU", "/V", "/DV") if k in field]
            pending += list(field.get("/Kids", []))
        content.add("\n".join(lines), "form fields")
        xfa = form.get("/XFA")
        if xfa is not None:
            xfa = xfa.get_object()
            for item in xfa if isinstance(xfa, list) else [xfa]:
                item = item.get_object()
                if hasattr(item, "get_data"):
                    content.add(xml_text(item.get_data(), tolerant=True), "form fields")

    def attach(spec, number: str = "") -> None:
        spec = spec.get_object()
        name = _string(spec.get("/UF", spec.get("/F", "")))
        content.add(name, "attached file name", number)
        files = spec.get("/EF")
        if files is None:
            return
        files = files.get_object()
        stream = files.get("/UF", files.get("/F"))
        if stream is None:
            stream = next(iter(files.values()))
        extension = name.rpartition(".")[2].lower() if "." in name else ""
        content.include(read_embedded(stream.get_object().get_data(), extension),
                        "attached file", number)

    def attachments() -> None:
        names = root.get("/Names")
        tree = names.get_object().get("/EmbeddedFiles") if names is not None else None
        pending, seen = [tree], set()
        while pending:
            node = pending.pop()
            node = node.get_object() if node is not None else None
            if not node or id(node) in seen:
                continue
            seen.add(id(node))
            pending += list(node.get("/Kids", []))
            for spec in list(node.get("/Names", []))[1::2]:
                attach(spec)

    def annotations(index: int) -> None:
        page_annotations = reader.pages[index].get("/Annots")
        page_annotations = page_annotations.get_object() if page_annotations is not None else None
        for reference in page_annotations or []:
            item = reference.get_object()
            if not item:
                continue
            kind = item.get("/Subtype")
            if kind in DRAWN_ANNOTATIONS:
                drawn.add(index)
            text = "\n".join(_string(item[k]) for k in ANNOTATION_TEXT if k in item)
            content.add(text, "annotation", str(index + 1))
            if kind == "/FileAttachment" and "/FS" in item:
                attach(item["/FS"], str(index + 1))
            if kind in ("/RichMedia", "/Movie", "/Sound", "/3D"):
                content.problem("contains media that is not checked")

    attempt("properties", properties)
    attempt("bookmarks", outline)
    attempt("form fields", forms)
    attempt("attachments", attachments)
    for index in range(page_total):
        attempt(f"comments on page {index + 1}", lambda: annotations(index))
    return drawn


def _string(value) -> str:
    value = value.get_object() if hasattr(value, "get_object") else value
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, list):
        return "\n".join(map(_string, value))
    if hasattr(value, "get_data"):
        return value.get_data().decode("utf-8", "replace")
    return str(value)
