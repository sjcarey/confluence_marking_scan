"""Types shared by the readers.

Problem messages are fixed text or exception class names. They must never carry
text from a document, because they are printed and written to the report.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MAX_DEPTH = 4  # documents embedded in documents embedded in ...


@dataclass
class Segment:
    text: str
    location: str
    number: str = ""  # page or slide number
    # A second reading of the same image, used only for markings the first missed.
    second_reading: str = ""


@dataclass
class Content:
    segments: list[Segment] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def add(self, text: str, location: str, number: str = "", second_reading: str = "") -> None:
        if text.strip() or second_reading.strip():
            self.segments.append(Segment(text, location, number, second_reading))

    def problem(self, message: str) -> None:
        if message not in self.problems:
            self.problems.append(message)

    def include(self, other: "Content", prefix: str, number: str = "") -> None:
        """Merge the content of an embedded document."""
        for s in other.segments:
            inner = f"{prefix}: {s.location}" + (f" {s.number}" if s.number else "")
            self.add(s.text, inner, number, s.second_reading)
        for message in other.problems:
            self.problem(f"{prefix}: {message}")


class Unreadable(Exception):
    """The whole file cannot be read. The message is safe to report."""


PASSWORD = "password-protected"

_SINGLE_BYTE = re.compile(rb"[\x20-\x7e\x91-\x97\xa0\t\r\n]{4,}")
_TWO_BYTE = re.compile(rb"(?:[\x20-\x7e\xa0\xad\t\r\n]\x00|[\x10-\x15\x18-\x1d]\x20){4,}")
_PLAIN = re.compile(rb"[A-Za-z0-9 .,:;()/\-\t\r\n]+")


def raw_strings(data: bytes) -> str:
    """Readable runs of 8-bit and UTF-16 text in binary data."""
    single = (
        m.group().decode("cp1252", "replace")
        for m in _SINGLE_BYTE.finditer(data)
        # Short runs with odd characters are chance matches in compressed data.
        if len(m.group()) >= 12 or _PLAIN.fullmatch(m.group())
    )
    double = (m.group().decode("utf-16-le", "replace") for m in _TWO_BYTE.finditer(data))
    return "\n\n".join([*single, *double])
