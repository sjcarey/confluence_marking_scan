"""Read legacy binary .doc, .ppt and .xls files, and other OLE containers."""

from __future__ import annotations

import io
import struct
from typing import Callable

import olefile

from .content import PASSWORD, Content, Unreadable, raw_strings
from .external import ToolError, Tools

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def read_ole(content: Content, data: bytes, tools: Tools,
             read_embedded: Callable[[bytes, str], Content]) -> None:
    try:
        ole = olefile.OleFileIO(io.BytesIO(data))
        streams = {"/".join(path): path for path in ole.listdir()}
    except Exception as exc:
        raise Unreadable(f"corrupt file ({type(exc).__name__})") from None

    def load(name: str) -> bytes:
        try:
            return ole.openstream(streams[name]).read()
        except Exception as exc:
            raise Unreadable(f"corrupt file ({type(exc).__name__})") from None

    if "EncryptedPackage" in streams or "EncryptedSummary" in streams:
        raise Unreadable(PASSWORD)
    if "WordDocument" in streams:
        header = load("WordDocument")[:12]
        if len(header) == 12 and struct.unpack_from("<H", header, 10)[0] & 0x0100:
            raise Unreadable(PASSWORD)
        return read_by_conversion(content, data, "doc", tools, read_embedded,
                                  _strings(streams, load))
    if "PowerPoint Document" in streams:
        if "Current User" in streams:
            header = load("Current User")[:16]
            if len(header) == 16 and struct.unpack_from("<I", header, 12)[0] == 0xF3D1C4DF:
                raise Unreadable(PASSWORD)
        return read_by_conversion(content, data, "ppt", tools, read_embedded,
                                  _strings(streams, load))
    if "Workbook" in streams or "Book" in streams:
        return read_by_conversion(content, data, "xls", tools, read_embedded,
                                  _strings(streams, load))

    content.add(_strings(streams, load), "embedded object (raw text)")
    if "Package" in streams:
        content.include(read_embedded(load("Package"), ""), "embedded document")
    elif not any("Equation Native" in name for name in streams):
        content.problem("an embedded object of a type that is only partly checked")


def _strings(streams: dict, load) -> str:
    # "Pictures" and "Data" hold compressed images, not text.
    return "\n\n".join(raw_strings(load(name)) for name in streams
                       if name not in ("Pictures", "Data"))


def read_by_conversion(content: Content, data: bytes, kind: str, tools: Tools,
                       read_embedded: Callable[[bytes, str], Content],
                       raw: str | None = None) -> None:
    """Convert with LibreOffice and read the result.

    The readable strings of the original are searched as well. They catch text
    that a conversion drops, and find some markings without LibreOffice. They
    come first, because a marking in them can save the slow conversion.
    """
    content.add(raw if raw is not None else raw_strings(data), "raw text of legacy file")
    try:
        converted = read_embedded(tools.convert(data, kind, kind + "x"), kind + "x")
    except ToolError as exc:
        content.problem(f"legacy format not fully checked: {exc}")
    else:
        content.include_copy(converted)
