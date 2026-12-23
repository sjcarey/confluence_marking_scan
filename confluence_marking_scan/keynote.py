"""Read Apple Keynote presentations of every version, without Keynote.

Since 2013 a presentation holds .iwa files: messages in Google's protobuf format,
compressed with Snappy. Every string in them is read, whatever its purpose, so
no knowledge of a particular version is needed. Before 2013 it held one XML file.

LibreOffice is not used: its import leaves out the text of slide masters without
saying so, and fails for some files.
"""

from __future__ import annotations

import io
import posixpath
import re
import zipfile
import zlib
from collections.abc import Iterator

from lxml import etree

from .content import MEDIA, PASSWORD, Content, Unreadable, raw_strings
from .external import Tools
from .ooxml import CELL_BREAK, MAX_PART, RASTER, VECTOR, _extension, _name, _read_image

OLD_INDEX = {"index.apxl", "index.apxl.gz", "presentation.apxl", "presentation.apxl.gz"}
GZIP_MAGIC = b"\x1f\x8b"
SMALLER_PREVIEWS = {"preview-micro.jpg", "preview-web.jpg"}  # of preview.jpg, the first slide
NO_TEXT = {"plist", "jrsf", "documentidentifier"}  # versions and identifiers of the document

SHOW, SLIDE_NODE = 2, 4  # message types
_BAD = re.compile("[\x00-\x08\x0e-\x1f\x7f]")
_LETTERS = re.compile(r"[^\W\d_]")


class Damaged(Exception):
    pass


# --- The document ------------------------------------------------------------

def is_keynote(data: bytes, extension: str) -> bool:
    if not data.startswith(b"PK"):
        return False
    try:
        names = zipfile.ZipFile(io.BytesIO(data)).namelist()
    except Exception:
        return False
    if any(name in OLD_INDEX for name in names):
        return True
    return extension == "key" and "[Content_Types].xml" not in names


def read(content: Content, data: bytes, tools: Tools, read_embedded) -> None:
    try:
        package = zipfile.ZipFile(io.BytesIO(data))
        members = [m for m in package.infolist() if not m.is_dir()]
    except Exception as exc:
        raise Unreadable(f"corrupt file ({type(exc).__name__})") from None
    names = {m.filename for m in members}
    if any(m.flag_bits & 1 for m in members) or any(
            posixpath.basename(n).startswith(".iwp") for n in names):
        raise Unreadable(PASSWORD)

    def load(archive: zipfile.ZipFile, member: zipfile.ZipInfo) -> bytes:
        if member.file_size > MAX_PART:
            content.problem("a part of the file is too large to check")
            return b""
        try:
            return archive.read(member)
        except Exception as exc:
            content.problem(f"a part of the file is corrupt ({type(exc).__name__})")
            return b""

    parts: dict[str, bytes] = {}
    for member in members:
        if _extension(member.filename) == "iwa":
            parts[member.filename] = load(package, member)
        elif posixpath.basename(member.filename) == "Index.zip":
            try:
                inner = zipfile.ZipFile(io.BytesIO(load(package, member)))
                for item in inner.infolist():
                    if _extension(item.filename) == "iwa":
                        parts[item.filename] = load(inner, item)
            except zipfile.BadZipFile:
                content.problem("a part of the file is corrupt (BadZipFile)")
    old = [m for m in members if m.filename in OLD_INDEX]
    if not parts and not old:
        raise Unreadable("corrupt file (not a Keynote presentation)")

    # Text first, OCR last: a marking in the text can save the OCR.
    if parts:
        _read_parts(content, parts)
    for member in old:
        read_old_index(content, load(package, member))
    rest = [m for m in members if m not in old and m.filename not in parts
            and posixpath.basename(m.filename) not in {"Index.zip", *SMALLER_PREVIEWS}]
    for member in sorted(rest, key=lambda m: _extension(m.filename) in RASTER | VECTOR):
        extension = _extension(member.filename)
        part = load(package, member)
        if not part or member.filename.startswith("Contents/"):
            continue
        if extension in RASTER:
            _read_image(part, content, tools, "")
        elif extension in NO_TEXT:
            content.add(raw_strings(part), "document properties")
        elif extension in MEDIA:
            content.add(raw_strings(part, extension), "other part")
            content.problem("contains media or an embedded item of a type that is not checked "
                            f"(.{extension})")
        else:
            content.include(read_embedded(part, extension), "embedded document")


# --- Since 2013: .iwa files ----------------------------------------------------

def _read_parts(content: Content, parts: dict[str, bytes]) -> None:
    objects: dict[str, list[tuple[int, int, bytes]]] = {}
    for name, data in parts.items():
        try:
            objects[name] = list(_objects(_decompress(data)))
        except Damaged:
            content.add(raw_strings(data), _label(name))
            content.problem("a part of the file is corrupt or in an unknown format (.iwa)")
    order = _slide_order(objects)
    found = 0
    for name, items in sorted(objects.items(), key=lambda part: _label(part[0]) != "slide"):
        number = min((order[key] for key, _, _ in items if key in order), default=0)
        found += _label(name) == "slide" or number > 0
        strings = [text for _, _, payload in items for text in _strings(payload)]
        content.add(CELL_BREAK.join(strings), _label(name), str(number or ""))
    if not found:
        content.problem("no slides were found, so the file may be damaged or of an unknown version")


def read_iwa(content: Content, data: bytes) -> None:
    """One part of a presentation that is stored as a folder."""
    try:
        strings = [text for _, _, payload in _objects(_decompress(data))
                   for text in _strings(payload)]
    except Damaged:
        content.add(raw_strings(data), "raw text")
        raise Unreadable("corrupt or in an unknown format (.iwa)") from None
    content.add(CELL_BREAK.join(strings), "presentation part")


def _label(name: str) -> str:
    base = posixpath.basename(name)
    if base.startswith("Slide"):
        return "slide"
    if base.startswith(("MasterSlide", "TemplateSlide")):
        return "slide master"
    return "presentation part"


def _decompress(data: bytes) -> bytes:
    """Undo the compression: blocks with a zero byte, three bytes of length, and Snappy data."""
    pieces, position, total = [], 0, 0
    while position < len(data):
        length = int.from_bytes(data[position + 1 : position + 4], "little")
        block = data[position + 4 : position + 4 + length]
        if data[position] != 0 or not length or len(block) != length:
            raise Damaged
        pieces.append(_snappy(block))
        total += len(pieces[-1])
        if total > MAX_PART:
            raise Damaged
        position += 4 + length
    return b"".join(pieces)


def _snappy(block: bytes) -> bytes:
    size, position = _varint(block, 0)
    out = bytearray()
    try:
        while position < len(block):
            tag = block[position]
            position += 1
            kind, length = tag & 3, (tag >> 2) + 1
            if kind == 0:
                if length > 60:
                    extra = length - 60
                    length = int.from_bytes(block[position : position + extra], "little") + 1
                    position += extra
                if position + length > len(block):
                    raise Damaged
                out += block[position : position + length]
                position += length
                continue
            if kind == 1:
                length = (tag >> 2 & 7) + 4
                distance = (tag >> 5) << 8 | block[position]
                position += 1
            else:
                extra = 2 if kind == 2 else 4
                distance = int.from_bytes(block[position : position + extra], "little")
                position += extra
            if not 0 < distance <= len(out):
                raise Damaged
            start = len(out) - distance
            piece = out[start : start + length]
            out += (piece * (length // len(piece) + 1))[:length]
            if len(out) > size:
                raise Damaged
    except IndexError:
        raise Damaged from None
    if len(out) != size:
        raise Damaged
    return bytes(out)


def _varint(data: bytes, position: int) -> tuple[int, int]:
    value = shift = 0
    while position < len(data) and shift < 70:
        byte = data[position]
        position += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, position
        shift += 7
    raise Damaged


def _fields(message: bytes) -> list[tuple[int, int | bytes]]:
    """The numbered fields of a message. Raises Damaged if it is not one."""
    fields, position = [], 0
    while position < len(message):
        key, position = _varint(message, position)
        number, kind = key >> 3, key & 7
        if not number:
            raise Damaged
        if kind == 0:
            value, position = _varint(message, position)
        else:
            if kind == 2:
                length, position = _varint(message, position)
            elif kind in (1, 5):
                length = 8 if kind == 1 else 4
            else:
                raise Damaged
            value = message[position : position + length]
            if len(value) != length:
                raise Damaged
            position += length
            if kind != 2:
                value = 0  # a number
        fields.append((number, value))
    return fields


def _objects(data: bytes) -> Iterator[tuple[int, int, bytes]]:
    """(identifier, type, message) of every object in a decompressed .iwa file."""
    position = 0
    while position < len(data):
        length, position = _varint(data, position)
        header = _fields(data[position : position + length])
        position += length
        key = next((v for n, v in header if n == 1 and isinstance(v, int)), 0)
        for number, info in header:
            if number != 2 or not isinstance(info, bytes):
                continue
            values = dict(_fields(info))
            size = values.get(3, 0)
            if not isinstance(size, int) or position + size > len(data):
                raise Damaged
            yield key, values.get(1, 0), data[position : position + size]
            position += size


def _strings(payload: bytes) -> Iterator[str]:
    """Every text in a message and in the messages inside it.

    The format does not say which bytes are text and which are a message.
    """
    pending = [payload]
    while pending:
        data = pending.pop()
        try:
            fields = _fields(data)
        except Damaged:
            if data is payload:
                yield raw_strings(data)
            continue
        inner = []
        for _, value in fields:
            if not isinstance(value, bytes) or len(value) < 3:
                continue
            try:
                text = value.decode("utf-8")
            except UnicodeDecodeError:
                text = None
            message = _is_message(value)
            if text is not None and (not message or not _BAD.search(text)):
                if _LETTERS.search(text):
                    yield text
            elif text is None and not message:
                yield raw_strings(value)
            if message:
                inner.append(value)
        pending += reversed(inner)


def _is_message(data: bytes) -> bool:
    try:
        return bool(_fields(data))
    except Damaged:
        return False


def _slide_order(objects) -> dict[int, int]:
    """Map the identifiers of slides to their positions. Empty if that is unclear."""
    by_key = {key: (kind, payload) for items in objects.values() for key, kind, payload in items}

    def references(message: bytes, number: int) -> list[int]:
        return [dict(_fields(value)).get(1, 0) for n, value in _fields(message)
                if n == number and isinstance(value, bytes)]

    try:
        shows = [payload for kind, payload in by_key.values() if kind == SHOW]
        tree = next(v for n, v in _fields(shows[0]) if n == 3)
        pending = (references(tree, 2) or references(tree, 1))[::-1]
        order: dict[int, int] = {}
        seen = set()
        while pending:
            key = pending.pop()
            if key in seen or by_key.get(key, (0,))[0] != SLIDE_NODE:
                continue
            seen.add(key)
            node = by_key[key][1]
            for slide in references(node, 2):
                order.setdefault(slide, len(order) + 1)
            pending += references(node, 1)[::-1]
        return order
    except (Damaged, StopIteration, IndexError, TypeError):
        return {}


# --- Before 2013: one XML file -------------------------------------------------

def is_old_index(data: bytes) -> bool:
    return data.startswith(GZIP_MAGIC) and b"presentation" in _gunzip(data, 4096)[:4096]


def _gunzip(data: bytes, limit: int = MAX_PART) -> bytes:
    try:
        return zlib.decompressobj(31).decompress(data, limit)
    except zlib.error:
        return b""


def read_old_index(content: Content, data: bytes) -> None:
    if data.startswith(GZIP_MAGIC):
        data = _gunzip(data)
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False,
                             huge_tree=True, recover=True, remove_comments=True, remove_pis=True)
    root = etree.fromstring(data, parser) if data.strip() else None
    # Keynote 1 used namespaces without declaring them, which does no harm.
    if root is None or any(not e.type_name.startswith("NS_") for e in parser.error_log):
        content.add(raw_strings(data), "presentation part")
        content.problem("a part of the file is corrupt (invalid XML)")
    if root is None:
        return
    slides = [e for part in root.iter() if _name(part) == "slide-list"
              for e in part if _name(e) == "slide"]
    if not slides:
        content.problem("no slides were found, so the file may be damaged or of an unknown version")
    for number, slide in enumerate(slides, 1):
        content.add(_xml_text(slide), "slide", str(number))
        slide.clear()
    content.add(_xml_text(root), "slide master")


def _xml_text(root) -> str:
    """Paragraphs as a whole, other text, and attributes, where tables keep theirs."""
    texts, inside = [], set()
    for element in root.iter():
        texts += [v for v in element.attrib.values() if _LETTERS.search(v)]
        if element in inside:
            continue
        if _name(element) == "p":
            inside.update(element.iter())
            texts.append("".join(_in_order(element)))
        elif element.text and element.text.strip():
            texts.append(element.text)
    return CELL_BREAK.join(t for t in texts if t.strip())


def _in_order(paragraph) -> Iterator[str]:
    for event, element in etree.iterwalk(paragraph, events=("start", "end")):
        if event == "start":
            if element is not paragraph and _name(element) in ("br", "lnbr", "crbr", "tab", "p"):
                yield " "
            yield element.text or ""
        elif element is not paragraph:
            yield element.tail or ""
