"""Types shared by the readers.

Problem messages are fixed text or exception class names. They must never carry
text from a document, because they are printed and written to the report.
"""

from __future__ import annotations

import codecs
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Callable

MAX_DEPTH = 4  # documents embedded in documents embedded in ...


@dataclass
class Segment:
    text: str
    location: str
    number: str = ""  # page or slide number
    # A second reading of the same image, used only for markings the first missed.
    second_reading: str = ""
    hits: Counter = field(default_factory=Counter)


class MarkingFound(BaseException):
    """Ends the reading of a file at its first marking.

    Not an Exception, so that code which survives damaged parts lets it through.
    """


@dataclass
class Content:
    """What was read so far. Text is classified as soon as it is added."""

    classify: Callable[..., Counter]  # (text, second_reading, ocr)
    first_only: bool = False
    segments: list[Segment] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def add(self, text: str, location: str, number: str = "", second_reading: str = "",
            ocr: bool = False) -> None:
        """`ocr` is for text recognized in an image, which can be misread."""
        if text.strip() or second_reading.strip():
            hits = self.classify(text, second_reading, ocr)
            self._append(Segment(text, location, number, second_reading, hits))

    def add_hits(self, hits: Counter, text: str, location: str, number: str = "") -> None:
        """Add text that is already classified."""
        self._append(Segment(text, location, number, hits=hits))

    def _append(self, segment: Segment) -> None:
        self.segments.append(segment)
        if self.first_only and any(hit.kind == "marking" for hit in segment.hits):
            raise MarkingFound

    def new(self) -> "Content":
        """Empty content for an embedded document."""
        return Content(self.classify, self.first_only)

    def problem(self, message: str) -> None:
        if message not in self.problems:
            self.problems.append(message)

    def include(self, other: "Content", prefix: str, number: str = "",
                problem_prefix: str = "") -> None:
        """Merge the content of an embedded document."""
        for message in other.problems:
            self.problem(f"{problem_prefix or prefix}: {message}")
        for s in other.segments:
            inner = f"{prefix}: {s.location}" + (f" {s.number}" if s.number else "")
            self._append(replace(s, location=inner, number=number))

    def include_copy(self, other: "Content") -> None:
        """Merge the content of a converted copy of this same document."""
        for message in other.problems:
            self.problem(message)
        for s in other.segments:
            self._append(s)


class Unreadable(Exception):
    """The whole file cannot be read. The message is safe to report."""


PASSWORD = "password-protected"


def type_label(extension: str) -> str:
    """A file type for a problem message. An odd "extension" could be document text."""
    return f".{extension}" if re.fullmatch("[a-z0-9]{1,8}", extension) else "unknown type"

_SINGLE_BYTE = re.compile(rb"[\x20-\x7e\x91-\x97\xa0\t\r\n]{4,}")
_TWO_BYTE = re.compile(rb"(?:[\x20-\x7e\xa0\xad\t\r\n]\x00|[\x10-\x15\x18-\x1d]\x20){4,}")
_PLAIN = re.compile(rb"[A-Za-z0-9 .,:;()/\-\t\r\n]+")


# Sound, video and picture formats that are not read. Their data is compressed.
MEDIA = {"mp4", "m4v", "mov", "qt", "avi", "wmv", "asf", "mpg", "mpeg", "mpe", "m2v", "m2ts", "mkv",
         "webm", "flv", "f4v", "3gp", "3g2", "ogv", "swf",
         "mp3", "m4a", "m4b", "aac", "wav", "wma", "aif", "aiff", "aifc", "au", "snd", "ogg", "oga",
         "opus", "flac", "amr", "mid", "midi",
         "wdp", "hdp", "jxr", "heic", "heif", "avif"}
PICTURES = {"png", "jpg", "jpeg", "jpe", "jfif", "gif", "bmp", "dib", "tif", "tiff", "webp"}
SHORTEST_IN_MEDIA = 10


def raw_strings(data: bytes, extension: str = "") -> str:
    """Readable runs of 8-bit and UTF-16 text in binary data.

    Gigabytes of compressed data contain any four letters by chance, such as
    "UsmL" between unreadable bytes. In media, such short runs are left out.
    """
    shortest = SHORTEST_IN_MEDIA if extension in MEDIA | PICTURES else 4
    single = (
        m.group().decode("cp1252", "replace")
        for m in _SINGLE_BYTE.finditer(data)
        # Short runs with odd characters are chance matches in compressed data.
        if len(m.group()) >= 12
        or len(m.group().strip()) >= shortest and _PLAIN.fullmatch(m.group())
    )
    double = (m.group().decode("utf-16-le", "replace") for m in _TWO_BYTE.finditer(data))
    return "\n\n".join([*single, *double])


_CONTROL = re.compile("[\x00-\x07\x0e-\x1a\x1c-\x1f\x7f\ufffd]")
_BOMS = [(b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe\x00\x00", "utf-32"),
         (b"\x00\x00\xfe\xff", "utf-32"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")]


def decode_text(data: bytes) -> str | None:
    """The text of a plain text file in any common encoding, or None for binary data.

    `data` may be only the start of a file.
    """
    codec = next((codec for bom, codec in _BOMS if data.startswith(bom)), None)
    if codec is None and b"\0" in data:
        # Mostly English UTF-16 without a mark: every other byte is zero.
        half = len(data) / 2
        even, odd = data[0::2].count(0), data[1::2].count(0)
        if odd > 0.6 * half and even < 0.05 * half:
            codec = "utf-16-le"
        elif even > 0.6 * half and odd < 0.05 * half:
            codec = "utf-16-be"
        else:
            return None
    if codec is None:
        try:
            text = codecs.getincrementaldecoder("utf-8")().decode(data)  # may end mid-letter
        except UnicodeDecodeError:
            # cp1252 leaves five bytes undefined; other 8-bit encodings use them.
            text = data.decode("cp1252", "ignore")
    else:
        text = data.decode(codec, "replace")
    # Compressed or numeric data is full of control characters.
    return text if len(_CONTROL.findall(text)) <= 0.01 * len(text) + 1 else None
