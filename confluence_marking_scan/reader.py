"""Choose the right reader for a file by its content."""

from __future__ import annotations

import html
import re
from typing import Callable

from . import archive, keynote, legacy, ooxml, pdf
from .content import MAX_DEPTH, Content, MarkingFound, Unreadable, decode_text, raw_strings, type_label
from .external import Tools

OFFICE_TYPES = (".doc", ".docx", ".docm", ".dotx", ".dotm", ".ppt", ".pptx", ".pptm", ".ppsx",
                ".ppsm", ".potx", ".potm", ".xls", ".xlsx", ".xlsm", ".xlsb", ".xltx", ".xltm")
DOCUMENT_TYPES = (".pdf", *OFFICE_TYPES, ".zip")
# Read as text whatever they hold. Other files are, if they turn out to be text.
TEXT_TYPES = (".txt", ".text", ".csv", ".tsv", ".log", ".md", ".rtf", ".htm", ".html", ".xml")
# A .key file can also be a cryptographic key. A presentation can be a folder of
# .iwa files; before 2013, of one compressed XML file.
KEYNOTE_TYPES = (".key", ".iwa")
OLD_KEYNOTE_INDEX = ".apxl.gz"
IMAGE_TYPES = tuple(f".{extension}" for extension in sorted(ooxml.RASTER | ooxml.VECTOR))
SCANNED_TYPES = DOCUMENT_TYPES + TEXT_TYPES + KEYNOTE_TYPES + IMAGE_TYPES
_TAG = re.compile(r"<[/?]?[A-Za-z][^<>]*>")


def is_lock_file(name: str, size: int) -> bool:
    """Office keeps a tiny "~$name.docx" with the user's name while a file is open."""
    return name.startswith("~$") and name.lower().endswith(OFFICE_TYPES) and size <= 1024


def looks_like_pdf(data: bytes) -> bool:
    return b"%PDF-" in data[:1024]


def looks_scannable(head: bytes, extension: str) -> bool:
    """Judge a file of no known type by its start."""
    if not extension and (looks_like_pdf(head)
                          or head.startswith((legacy.OLE_MAGIC, b"PK\x03\x04"))):
        return True
    return decode_text(head) is not None


def read_document(content: Content, data: bytes, extension: str, tools: Tools,
                  progress: Callable[[], None] = lambda: None) -> None:
    """Read one file. Raises Unreadable if nothing (more) in it can be checked.

    `progress` is called before each file in an archive.
    """

    def embedded(depth: int):
        def read_embedded(inner: bytes, inner_extension: str, nested: bool = True) -> Content:
            if not nested:
                progress()
            found = content.new()
            if depth >= MAX_DEPTH:
                found.problem("documents are nested too deeply")
                return found
            try:
                _read(found, inner, inner_extension, tools, embedded(depth + 1), nested)
            except Unreadable as exc:
                found.problem(str(exc))
            except MarkingFound:
                pass  # raised again when the caller includes this content
            return found
        return read_embedded

    _read(content, data, extension.lower().lstrip("."), tools, embedded(1), nested=False)


def _read(content: Content, data: bytes, extension: str, tools: Tools, read_embedded,
          nested: bool) -> None:
    """`nested` is for parts of a document, unlike files on disk or in an archive."""
    if not data:
        if not nested and f".{extension}" in (
                DOCUMENT_TYPES + KEYNOTE_TYPES + IMAGE_TYPES):
            raise Unreadable("empty file")
        return  # an empty text file is not damaged
    # Content decides, not the name: files are often given the wrong extension.
    if data.startswith(legacy.OLE_MAGIC):
        return legacy.read_ole(content, data, tools, read_embedded)
    if keynote.is_keynote(data, extension):
        return keynote.read(content, data, tools, read_embedded)
    if extension == "iwa":
        return keynote.read_iwa(content, data)
    if keynote.is_old_index(data):
        return keynote.read_old_index(content, data)
    if archive.is_archive(data) and f".{extension}" not in OFFICE_TYPES:
        return archive.read(content, data, read_embedded)
    if ooxml.is_ooxml(data):
        return ooxml.read(content, data, tools, read_embedded)
    text = decode_text(data)
    if looks_like_pdf(data) and (extension == "pdf" or text is None
                                 or data.lstrip().startswith(b"%PDF-")):
        return pdf.read(content, data, tools, read_embedded)
    if data.lstrip()[:5] == b"{\\rtf" or (extension == "doc" and not nested):
        # RTF, HTML and very old Word files are often named .doc.
        return legacy.read_by_conversion(content, data, "doc", tools, read_embedded)
    if extension in ooxml.RASTER:
        # Title, author, copyright and the like are stored beside the picture.
        content.add(raw_strings(data, extension), "image properties")
        return ooxml._read_image(data, content, tools, "")
    if extension in ooxml.VECTOR:
        return ooxml._read_vector(data, extension, content, tools, "")
    if text is not None:
        _read_text(content, text)
        if not nested and f".{extension}" in DOCUMENT_TYPES:
            raise Unreadable("corrupt file (plain text, not the type its name says)")
        return
    content.add(raw_strings(data, extension), "raw text")
    if nested:
        content.problem("contains a file of a type that is only partly checked "
                        f"({type_label(extension)})")
    elif f".{extension}" in DOCUMENT_TYPES:
        raise Unreadable("corrupt file (content does not match any supported type)")
    else:
        content.problem("binary data: only its readable text was checked "
                        f"({type_label(extension)})")


def _read_text(content: Content, text: str) -> None:
    if re.match(r"\s*<[!?A-Za-z]", text):
        # HTML or XML: tags and codes such as &nbsp; can split a marking.
        content.add(html.unescape(_TAG.sub(" ", text)), "text")
        content.add(html.unescape("\n\n".join(_TAG.findall(text))), "text (inside tags)")
    else:
        content.add(text, "text")
