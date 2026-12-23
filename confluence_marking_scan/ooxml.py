"""Read Office Open XML (.docx, .pptx and embedded .xlsx) packages.

Every XML part is read, not a list of known places, so text in an unusual part
(a chart, SmartArt, a glossary, custom XML) is not missed.
"""

from __future__ import annotations

import io
import posixpath
import re
import zipfile
from typing import Callable
from urllib.parse import unquote

from lxml import etree

from .content import Content, Unreadable, raw_strings, type_label
from .external import ToolError, Tools

MAX_PART = 500_000_000
RASTER = {"png", "jpg", "jpeg", "jpe", "jfif", "gif", "bmp", "dib", "tif", "tiff", "webp"}
VECTOR = {"emf", "wmf", "emz", "wmz"}
DOCUMENTS = {"docx", "docm", "dotx", "pptx", "pptm", "ppsx", "potx", "sldx", "xlsx", "xlsm",
             "doc", "ppt", "pdf"}
IGNORED = {"rels", "odttf", "fntdata", "ttf", "psmdcp"}
TEXT_ATTRIBUTES = {"descr", "title", "string", "alt", "tooltip"}
JOINED = {"t", "delText"}  # runs that Word and PowerPoint split at random
SEPARATE_PACKAGE_PARTS = ("slideLayouts", "slideMasters", "notesMasters", "handoutMasters")
NAMED = {"sheet", "definedName", "table"}  # their "name" is visible in a spreadsheet
PARAGRAPHS = {"p", "si", "is", "comment"}  # "is" and "comment" hold the text of one cell
# Codes in a spreadsheet's print header: &C (centre), &"Arial,Bold", &12, &K00FF00 ...
_HEADER_CODE = re.compile(r'&(?:"[^"]*"|K[0-9A-Fa-f]{6}|K\d\d[+-]\d{3}|\d+|[A-Za-z&])')
_NUMBER = re.compile(r"[-+.\deE]+")
CELL_BREAK = "\n;\n"  # patterns do not reach across a semicolon

LABELS = [
    (r"word/document\d*\.xml", "body"),
    (r"word/header", "header"),
    (r"word/footer(?!notes)", "footer"),
    (r"(word|ppt|xl)/.*comment", "comments"),
    (r"word/(footnotes|endnotes)", "footnotes/endnotes"),
    (r"ppt/slides/", "slide"),
    (r"ppt/notesSlides/", "speaker notes"),
    (r"ppt/slideLayouts/", "slide layout"),
    (r"ppt/(slideMasters|notesMasters|handoutMasters)/", "slide master"),
    (r"(word|ppt|xl)/(charts|diagrams|drawings)/", "chart or diagram"),
    (r"(docProps|customXml|docMetadata)/", "document properties"),
    (r"xl/", "worksheet"),
]


def _label(part: str) -> str:
    return next((label for pattern, label in LABELS if re.match(pattern, part)), "other part")


def is_ooxml(data: bytes) -> bool:
    return data.startswith(b"PK")


def read(content: Content, data: bytes, tools: Tools,
         read_embedded: Callable[[bytes, str], Content]) -> None:
    try:
        package = zipfile.ZipFile(io.BytesIO(data))
        names = [i.filename for i in package.infolist() if not i.is_dir()]
    except Exception as exc:
        raise Unreadable(f"corrupt file ({type(exc).__name__})") from None
    if "[Content_Types].xml" not in names:
        raise Unreadable("corrupt file (not an Office document)")
    if not any(n in names for n in ("word/document.xml", "ppt/presentation.xml", "xl/workbook.xml")):
        main = [n for n in names if re.match(r"(word|ppt|xl)/", n)]
        if not main:
            raise Unreadable("corrupt file (main document part is missing)")

    def load(name: str) -> bytes | None:
        try:
            if package.getinfo(name).file_size > MAX_PART:
                content.problem("a part of the file is too large to check")
                return None
            return package.read(name)
        except Exception as exc:
            content.problem(f"a part of the file is corrupt ({type(exc).__name__})")
            return None

    slides = _slide_numbers(set(names), load)
    for name in sorted(names, key=_slowness):
        extension = _extension(name)
        if extension in IGNORED or name == "[Content_Types].xml":
            continue
        if name.startswith("docProps/thumbnail"):
            continue  # a small preview of the first page, which is read anyway
        part = load(name)
        if not part:
            continue
        number = ";".join(map(str, slides.get(name, [])))
        if extension in ("xml", "vml", "svg"):
            try:
                lines = xml_lines(part, tolerant=extension == "vml")
            except etree.XMLSyntaxError:
                content.problem("a part of the file is corrupt (invalid XML)")
                lines = [raw_strings(part)]
            text = "\n".join(lines)
            if name.startswith("xl/"):
                # Cells are stored in no useful order: a cell "No" before a cell "ITAR"
                # is no clearance. The second reading finds a marking split over cells.
                content.add(CELL_BREAK.join(lines), _label(name), number, text)
            else:
                content.add(text, _label(name), number)
        elif extension in RASTER:
            _read_image(part, content, tools, number)
        elif extension in VECTOR:
            _read_vector(part, extension, content, tools, number)
        elif extension in DOCUMENTS or "/embeddings/" in name:
            content.include(read_embedded(part, extension), "embedded document", number)
        elif "/printerSettings/" in name or name.endswith("vbaProject.bin"):
            content.add(raw_strings(part), "other part", number)
        else:
            content.add(raw_strings(part, extension), "other part", number)
            content.problem("contains media or an embedded item of a type that is not checked "
                            f"({type_label(extension)})")


def _extension(name: str) -> str:
    return posixpath.basename(name).rpartition(".")[2].lower()  # also for ".rels"


def _slowness(name: str) -> int:
    """Text first, OCR last: a marking in the text can save the OCR."""
    extension = _extension(name)
    return 0 if extension in ("xml", "vml") else 2 if extension in RASTER | VECTOR else 1


def _read_image(data: bytes, content: Content, tools: Tools, number: str) -> None:
    try:
        for result in tools.ocr_file(data):
            content.add(result.text, "image (OCR)", number, result.second_reading, ocr=True)
    except ToolError as exc:
        content.problem(str(exc))


def _read_vector(data: bytes, extension: str, content: Content, tools: Tools, number: str) -> None:
    """Windows metafiles: search their text records, then convert and OCR."""
    if data[:2] == b"\x1f\x8b":
        import zlib
        try:
            inflater = zlib.decompressobj(31)
            data = inflater.decompress(data, MAX_PART)
            extension = {"emz": "emf", "wmz": "wmf"}.get(extension, extension)
        except zlib.error:
            content.problem("an embedded image could not be read (error)")
            return
    content.add(raw_strings(data), "image (vector)", number)
    try:
        _read_image(tools.convert(data, extension, "png"), content, tools, number)
    except ToolError as exc:
        content.problem(f"a vector image (EMF/WMF) was only partly checked: {exc}")


def xml_text(data: bytes, tolerant: bool = False) -> str:
    return "\n".join(xml_lines(data, tolerant))


def xml_lines(data: bytes, tolerant: bool = False) -> list[str]:
    """All text in an XML part, by paragraph or spreadsheet cell."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False,
                             huge_tree=True, recover=tolerant, remove_comments=True,
                             remove_pis=True)
    root = etree.fromstring(data, parser)
    if root is None:
        return []
    lines: list[str] = []
    _walk(root, lines)
    return lines


def _name(element) -> str:
    tag = element.tag
    return tag.rpartition("}")[2] if isinstance(tag, str) else ""


def _walk(root, lines: list[str]) -> None:
    """Collect text without recursion, since nesting can be very deep.

    Text runs of a paragraph are joined. A paragraph nested in another one (a
    text box) gets its own line, and does not split the outer paragraph.
    """
    buffers: list[list[str]] = [[]]

    def flush() -> None:
        line = "".join(buffers[-1])
        if line.strip():
            lines.append(line)
        buffers[-1].clear()

    for event, element in etree.iterwalk(root, events=("start", "end")):
        name = _name(element)
        if event == "end":
            if name in PARAGRAPHS:
                flush()
                if len(buffers) > 1:
                    buffers.pop()
            continue
        if name in PARAGRAPHS:
            buffers.append([])
        for key, value in element.attrib.items():
            if key.rpartition("}")[2].lower() in TEXT_ATTRIBUTES and value.strip():
                lines.append(value)
        if name in NAMED and element.get("name"):
            lines.append(element.get("name"))
        if name == "lvlText":  # text of automatic numbering, e.g. "ITAR-%1"
            lines.extend(v for v in element.attrib.values() if v.strip())
        elif name in ("tab", "ptab"):
            buffers[-1].append(" ")
        elif name in ("br", "cr"):
            buffers[-1].append("\n")
        elif name == "noBreakHyphen":
            buffers[-1].append("-")
        elif name in ("oddHeader", "oddFooter", "evenHeader", "evenFooter", "firstHeader",
                      "firstFooter"):
            lines.append(_HEADER_CODE.sub(" ", element.text or ""))
        elif name == "v" and _NUMBER.fullmatch(element.text or ""):
            pass  # a number, or the position of a text that is read elsewhere
        elif element.text and name != "binData":
            if name in JOINED:
                text = element.text
                buffers[-1].append(text.upper() if _shown_in_capitals(element) else text)
            elif element.text.strip():
                lines.append(element.text)
        if element.tail and element.tail.strip():
            lines.append(element.tail)
    while buffers:
        flush()
        buffers.pop()


def _shown_in_capitals(text_element) -> bool:
    """True for text typed as "Ear" but displayed as "EAR"."""
    run = text_element.getparent()
    for properties in run if run is not None else ():
        if _name(properties) != "rPr":
            continue
        if properties.get("cap") in ("all", "small"):
            return True
        for item in properties:
            if _name(item) in ("caps", "smallCaps"):
                value = next(iter(item.attrib.values()), "true")
                return value not in ("0", "false", "off")
    return False


def _relationships(part: str, names: set[str], load) -> dict[str, str]:
    folder, base = posixpath.split(part)
    rels = f"{folder}/_rels/{base}.rels"
    if rels not in names:
        return {}
    try:
        root = etree.fromstring(load(rels) or b"<x/>",
                                etree.XMLParser(resolve_entities=False, no_network=True))
    except etree.XMLSyntaxError:
        return {}
    targets = {}
    for item in root:
        target = item.get("Target")
        if target and item.get("TargetMode") != "External":
            path = posixpath.normpath(posixpath.join("/", folder, unquote(target)))
            targets[item.get("Id")] = path.lstrip("/")
    return targets


def _slide_numbers(names: set[str], load) -> dict[str, list[int]]:
    """Map each part to the slides that use it, in presentation order."""
    main = "ppt/presentation.xml"
    if main not in names:
        return {}
    targets = _relationships(main, names, load)
    try:
        root = etree.fromstring(load(main) or b"<x/>",
                                etree.XMLParser(resolve_entities=False, no_network=True))
    except etree.XMLSyntaxError:
        return {}
    order = []
    for element in root.iter():
        if _name(element) == "sldId":
            for key, value in element.attrib.items():
                if key.endswith("}id") and value in targets:
                    order.append(targets[value])
    used: dict[str, list[int]] = {}
    for number, slide in enumerate(order, 1):
        pending, seen = [slide], set()
        while pending:
            part = pending.pop()
            if part in seen or part not in names:
                continue
            if part != slide and (part in order or part == main
                                  or part.split("/")[1:2] and part.split("/")[1] in SEPARATE_PACKAGE_PARTS):
                continue
            seen.add(part)
            used.setdefault(part, []).append(number)
            pending.extend(_relationships(part, names, load).values())
    return used
