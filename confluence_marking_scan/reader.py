"""Choose the right reader for a file by its content."""

from __future__ import annotations

from . import legacy, ooxml, pdf
from .content import MAX_DEPTH, Content, Unreadable, raw_strings
from .external import Tools

SCANNED_TYPES = (".pdf", ".doc", ".docx", ".ppt", ".pptx")


def looks_like_pdf(data: bytes) -> bool:
    return b"%PDF-" in data[:1024]


def looks_scannable(head: bytes) -> bool:
    """For files without an extension."""
    return looks_like_pdf(head) or head.startswith((legacy.OLE_MAGIC, b"PK\x03\x04"))


def read_document(data: bytes, extension: str, tools: Tools) -> Content:
    """Read one file. Raises Unreadable if nothing in it can be checked."""
    if not data:
        raise Unreadable("empty file")

    def embedded(depth: int):
        def read_embedded(inner: bytes, inner_extension: str) -> Content:
            if depth >= MAX_DEPTH:
                content = Content()
                content.problem("documents are nested too deeply")
                return content
            try:
                return _read(inner, inner_extension, tools, embedded(depth + 1), nested=True)
            except Unreadable as exc:
                content = Content()
                content.problem(str(exc))
                return content
        return read_embedded

    return _read(data, extension.lower().lstrip("."), tools, embedded(1), nested=False)


def _read(data: bytes, extension: str, tools: Tools, read_embedded, nested: bool) -> Content:
    # Content decides, not the name: files are often given the wrong extension.
    if data.startswith(legacy.OLE_MAGIC):
        return legacy.read_ole(data, tools, read_embedded)
    if ooxml.is_ooxml(data):
        return ooxml.read(data, tools, read_embedded)
    if looks_like_pdf(data):
        return pdf.read(data, tools, read_embedded)
    if data.lstrip()[:5] == b"{\\rtf" or (extension == "doc" and not nested):
        # RTF, HTML and very old Word files are often named .doc.
        return legacy.read_by_conversion(data, "doc", tools, read_embedded)
    if nested:
        content = Content()
        if extension in ooxml.RASTER:
            ooxml._read_image(data, content, tools, "")
        elif extension in ("txt", "csv", "log", "md"):
            content.add(_decode(data), "text")
        else:
            content.add(raw_strings(data), "raw text")
            content.problem("contains a file of a type that is only partly checked")
        return content
    raise Unreadable("corrupt file (content does not match any supported type)")


def _decode(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    return data.decode("utf-8", "replace")
