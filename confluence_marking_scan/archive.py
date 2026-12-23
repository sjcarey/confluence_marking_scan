"""Read the files in a .zip archive, in memory. Nothing is unpacked to the disk."""

from __future__ import annotations

import io
import posixpath
import zipfile

from .content import PASSWORD, Content, Unreadable
from .ooxml import CELL_BREAK, MAX_PART, RASTER, VECTOR

INSIDE = "file in the archive"


def is_archive(data: bytes) -> bool:
    """True for a zip file that is not an Office document, which is one too."""
    if not data.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return False
    try:
        return "[Content_Types].xml" not in zipfile.ZipFile(io.BytesIO(data)).namelist()
    except Exception:
        return False


def read(content: Content, data: bytes, read_embedded) -> None:
    from .reader import is_lock_file

    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        members = archive.infolist()
    except Exception as exc:
        raise Unreadable(f"corrupt file ({type(exc).__name__})") from None
    content.add(CELL_BREAK.join(m.filename for m in members), "file name in the archive")

    for member in sorted(members, key=lambda m: _extension(m) in RASTER | VECTOR):
        name = posixpath.basename(member.filename)
        if (member.is_dir() or member.filename.startswith("__MACOSX/") or name == ".DS_Store"
                or is_lock_file(name, member.file_size)):
            continue  # macOS and Office add these; they hold no document
        if member.flag_bits & 1:
            content.problem(f"{INSIDE}: {PASSWORD}")
            continue
        if member.file_size > MAX_PART:
            content.problem(f"{INSIDE}: too large to check")
            continue
        try:
            part = archive.read(member)
        except Exception as exc:
            content.problem(f"{INSIDE}: corrupt ({type(exc).__name__})")
            continue
        found = read_embedded(part, _extension(member), nested=False)
        # The report says which file is marked. Problems are merged: there can be thousands.
        shown = "".join(c if c.isprintable() else "?" for c in member.filename)
        content.include(found, shown, problem_prefix=INSIDE)


def _extension(member: zipfile.ZipInfo) -> str:
    return posixpath.splitext(member.filename)[1].lstrip(".").lower()
