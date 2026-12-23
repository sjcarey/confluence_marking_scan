"""Load the patterns file, and classify text as marked, cleared or neither."""

from __future__ import annotations

import re
import tomllib
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATTERNS = Path(__file__).with_name("default_patterns.toml")

# Each marking found is replaced by this private-use character before the
# clearance patterns run, so clearance patterns need not repeat the markings.
TOKEN = "\ue000"

_NOUN = (
    r"(?:information|data|technical|technology|content|contents|material|materials|"
    r"items?|articles?|software|controlled|restricted|regulated|regulations?|parts?)"
)
_CONNECTOR = (
    r"(?:and/or|and|or|nor|either|the|any|under|per|by|pursuant\s+to|as\s+defined|"
    r"defined|in|in\s+accordance\s+with|e\.g\.,?|i\.e\.,?)"
)
_SEPARATOR = (
    rf"(?:\s+{_NOUN}\b){{0,4}}[)\]\"']*"
    rf"(?:\s*[,/&(\[]\s*(?:{_CONNECTOR}\s+){{0,4}}|\s+(?:{_CONNECTOR}\s+){{1,4}}|\ )"
)
MARKING_LIST = rf"{TOKEN}(?:{_SEPARATOR}{TOKEN})*"
FILLER = (
    r"(?:[\s,]+(?:any|the|either|an?|considered|deemed|designated|determined\s+to\s+be|"
    r"to\s+be|be|subject\s+to|controlled\s+(?:under|by)|regulated\s+(?:under|by)|"
    r"restricted\s+(?:under|by)|that\s+(?:is|are)|which\s+(?:is|are)|"
    r"information|data|technical|technology|content|material|items?)\b){0,8}[\s\"'(]*"
)

_MARKING_KEYS = {"name", "phrase", "regex", "case_sensitive", "review_in_images"}
_CLEARANCE_KEYS = {"name", "regex", "case_sensitive"}
_TOP_KEYS = {"marking", "clearance", "doubt_before", "doubt_after"}


class PatternError(ValueError):
    """The patterns file is unusable."""


@dataclass(frozen=True)
class Hit:
    term: str
    kind: str  # "marking", "possible marking", "cleared marking" or "clearance statement"


def normalize(text: str) -> str:
    """Remove typographic differences that would hide a marking."""
    text = unicodedata.normalize("NFKC", text.replace(TOKEN, " "))
    # Soft hyphens, and the characters PDFium emits for a hyphen at a line end.
    text = re.sub("[\u00ad\ufffe\uffff\x02](?:\r?\n)?", "", text)
    text = re.sub("[\u200b-\u200f\u2060\ufeff]", "", text)
    text = re.sub("[\u2010-\u2015\u2212]", "-", text)
    text = re.sub("[\u201c\u201d]", '"', text).replace("\u2019", "'")
    text = re.sub("\r\n?|[\v\f\x85\u2028\u2029]", "\n", text)
    # An underscore counts as a letter in regular expressions; "ITAR_data" must match.
    return re.sub("[\x00-\x08\x0e-\x1f_]", " ", text)


def phrase_to_regex(phrase: str) -> str:
    phrase = normalize(phrase)
    words = re.findall(r"[^\W_]+", phrase)
    if not words:
        raise PatternError("a phrase must contain letters or digits")
    # Punctuation written between two words of the phrase is optional in the text
    # at that place, so that "U.S." also finds "US" and "U. S.".
    gaps = re.split(r"[^\W_]+", phrase)[1:-1]
    marks = ["".join(map(re.escape, sorted(set(re.sub(r"[\s\-/]", "", g))))) for g in gaps]
    if sum(map(len, words)) < 8:  # too short to allow gaps between letters safely
        parts = [re.escape(w) for w in words]
        shortest = [1 if re.search(r"[\s\-/]", g) or not m else 0 for g, m in zip(gaps, marks)]
        start, end = r"(?<![^\W_])", r"(?![^\W_])"
    else:
        # Between letters: letter-spacing, or a word hyphenated across a line break.
        parts = [r"(?:-?\s{0,3})".join(map(re.escape, w)) for w in words]
        shortest = [0] * len(marks)
        start = end = ""
    body = parts[0]
    for part, mark, least in zip(parts[1:], marks, shortest):
        body += rf"[\s\-/{mark}]{{{least},10}}{part}"
    return start + body + end


def _compile(regex: str, case_sensitive: bool, where: str) -> re.Pattern:
    try:
        compiled = re.compile(regex, 0 if case_sensitive else re.IGNORECASE)
    except re.error as exc:
        raise PatternError(f"{where}: invalid regular expression: {exc}") from None
    if compiled.match(""):
        raise PatternError(f"{where}: the pattern matches empty text")
    return compiled


class Patterns:
    def __init__(self, config: dict):
        unknown = set(config) - _TOP_KEYS
        if unknown:
            raise PatternError(f"unknown setting: {', '.join(sorted(unknown))}")
        self.markings = [
            self._entry(e, i, "marking", _MARKING_KEYS)
            for i, e in enumerate(config.get("marking", []), 1)
        ]
        self.clearances = [
            self._entry(e, i, "clearance", _CLEARANCE_KEYS)
            for i, e in enumerate(config.get("clearance", []), 1)
        ]
        if not self.markings:
            raise PatternError("the file defines no [[marking]] entries")
        # Terms so short that a misread word can look like them.
        self.review_in_images = {
            e["name"] for e in config["marking"] if e.get("review_in_images", False)}
        self.doubt_before = self._doubt(config, "doubt_before")
        self.doubt_after = self._doubt(config, "doubt_after")

    @classmethod
    def load(cls, path: Path | None = None) -> "Patterns":
        path = Path(path or DEFAULT_PATTERNS)
        try:
            return cls(tomllib.loads(path.read_text(encoding="utf-8")))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, PatternError) as exc:
            raise PatternError(f"patterns file {path}: {exc}") from None

    @staticmethod
    def _doubt(config: dict, key: str) -> re.Pattern | None:
        value = config.get(key)
        return _compile(value, False, key) if value else None

    @staticmethod
    def _entry(entry, number, section, allowed) -> tuple[str, re.Pattern]:
        where = f"[[{section}]] number {number}"
        if not isinstance(entry, dict) or set(entry) - allowed:
            raise PatternError(f"{where}: allowed settings are {', '.join(sorted(allowed))}")
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            raise PatternError(f"{where}: needs a name")
        where += f" ({name})"
        if ("phrase" in entry) == ("regex" in entry):
            raise PatternError(f"{where}: needs either a phrase or a regex")
        case_sensitive = entry.get("case_sensitive", False)
        source = entry.get("regex", entry.get("phrase"))
        if (not isinstance(case_sensitive, bool) or not isinstance(source, str)
                or not isinstance(entry.get("review_in_images", False), bool)):
            raise PatternError(f"{where}: a setting has the wrong type")
        if "phrase" in entry:
            source = phrase_to_regex(source)
        elif section == "clearance":
            source = source.replace("{marking}", MARKING_LIST).replace("{filler}", FILLER)
        return name, _compile(source, case_sensitive, where)

    def classify(self, text: str) -> Counter:
        """Count the hits in one piece of text."""
        text = normalize(text)
        found = [
            (m.start(), m.end(), name)
            for name, regex in self.markings
            for m in regex.finditer(text)
            if m.end() > m.start()
        ]
        found.sort()

        # Merge overlapping markings, then put one token in place of each.
        groups: list[list] = []
        for start, end, name in found:
            if groups and start < groups[-1][1]:
                groups[-1][1] = max(end, groups[-1][1])
                groups[-1][2].append(name)
            else:
                groups.append([start, end, [name]])
        pieces, position = [], 0
        for start, end, _ in groups:
            pieces += [text[position:start], TOKEN]
            position = end
        masked = "".join([*pieces, text[position:]])

        hits: Counter = Counter()
        cleared: set[int] = set()
        for name, regex in self.clearances:
            for m in regex.finditer(masked):
                if self._doubtful(masked, m):
                    continue
                hits[Hit(name, "clearance statement")] += 1
                first = masked.count(TOKEN, 0, m.start())
                cleared.update(range(first, first + m.group().count(TOKEN)))
        for index, (_, _, names) in enumerate(groups):
            kind = "cleared marking" if index in cleared else "marking"
            for name in names:
                hits[Hit(name, kind)] += 1
        return hits

    def _doubtful(self, text: str, match: re.Match) -> bool:
        before = re.split(r"[.!?;]\s|\n\s*\n", text[max(0, match.start() - 100) : match.start()])[-1]
        after = re.split(r"[.!?;](?:\s|$)|\n\s*\n", text[match.end() : match.end() + 120])[0]
        return bool(
            (self.doubt_before and self.doubt_before.search(before))
            or (self.doubt_after and self.doubt_after.search(after))
        )
