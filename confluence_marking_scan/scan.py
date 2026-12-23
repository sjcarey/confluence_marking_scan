"""Scan a folder and write the CSV report. Nothing here uses the network."""

from __future__ import annotations

import csv
import os
import time
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from .manifest import FAILED, MANIFEST, STATUS, load_manifest, load_status, path_key, private_opener
from .reader import OLD_KEYNOTE_INDEX, SCANNED_TYPES, is_lock_file, looks_scannable
from .worker import FileResult, check_all

MARKED = "marked"
REVIEW = "needs review"
CLEARED = "likely cleared"
NOTHING = "no marking found"
INCOMPLETE = "could not read / incompletely checked"
NOT_SCANNED = "not scanned (file type)"
UNFINISHED = ".part"  # what the download calls a file until it is complete
LOCK_FILE = "Office lock file, not a document"

COLUMNS = ["file", "status", "matched_term", "match_kind", "location", "page_or_slide", "count",
           "notes", "page_title", "page_id", "attachment_title", "attachment_id", "version",
           "is_current_version", "size_bytes", "seconds"]


@dataclass
class Item:
    path: str  # relative to the scanned folder
    kind: str  # "scan", "other" or "problem"
    problem: str = ""
    row: dict | None = None  # manifest row, for files that were not downloaded


@dataclass
class Timing:
    """Files of one type. The seconds are reading time, summed over parallel processes."""
    files: int = 0
    bytes: int = 0
    seconds: float = 0.0
    longest: float = 0.0

    def add(self, size: int, seconds: float) -> None:
        self.files += 1
        self.bytes += size
        self.seconds += seconds
        self.longest = max(self.longest, seconds)


@dataclass
class Summary:
    files: Counter = field(default_factory=Counter)
    other_types: Counter = field(default_factory=Counter)
    marked: list[str] = field(default_factory=list)
    review: list[tuple[str, str]] = field(default_factory=list)
    incomplete: list[tuple[str, str]] = field(default_factory=list)
    timing: dict[str, Timing] = field(default_factory=dict)
    elapsed: float = 0.0
    left_out: int = 0  # files of other types than asked for

    @property
    def needs_attention(self) -> bool:
        return bool(self.files[MARKED] or self.files[REVIEW] or self.files[INCOMPLETE])


def find_files(folder: Path, skip: set[Path]) -> list[Item]:
    items: list[Item] = []

    def relative(path) -> str:
        return Path(path).relative_to(folder).as_posix()

    def failed(error: OSError) -> None:
        items.append(Item(relative(error.filename), "problem", "folder could not be opened"))

    for parent, folders, names in os.walk(folder, onerror=failed):
        folders.sort()
        for name in list(folders):
            if os.path.islink(os.path.join(parent, name)):
                items.append(Item(relative(os.path.join(parent, name)), "problem",
                                  "link to another folder was not followed"))
        for name in sorted(names):
            path = Path(parent, name)
            if path in skip:
                continue
            extension = path.suffix.lower()
            if not path.is_file():
                items.append(Item(relative(path), "problem", "not a regular file, or a broken link"))
            elif extension == UNFINISHED:
                items.append(Item(relative(path), "problem", "unfinished download"))
            elif is_lock_file(name, _size(path)):
                items.append(Item(relative(path), "other", LOCK_FILE))
            elif (extension in SCANNED_TYPES or name.lower().endswith(OLD_KEYNOTE_INDEX)
                  or _sniff(path, extension)):
                items.append(Item(relative(path), "scan"))
            else:
                items.append(Item(relative(path), "other"))
    return items


def _sniff(path: Path, extension: str) -> bool:
    try:
        with open(path, "rb") as f:
            return looks_scannable(f.read(8192), extension)
    except OSError:
        return True  # so that it is reported as unreadable


def _type_name(path: str) -> str:
    return Path(path).suffix.lower() or "(no extension)"


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def file_status(result: FileResult) -> str:
    kinds = {finding.hit.kind for finding in result.findings}
    if "marking" in kinds:
        return MARKED
    if "possible marking" in kinds:
        return REVIEW
    if result.problems:
        return INCOMPLETE
    return CLEARED if kinds else NOTHING


def spreadsheet_safe(value) -> str:
    """Stop a spreadsheet from running a file name or page title as a formula."""
    text = str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def scan(folder: Path, report: Path, patterns_path: Path | None, tool_options: dict,
         timeout: float = 1800, manifest: Path | None = None, say=print,
         jobs: int = 1, first_only: bool = False, types: set[str] | None = None) -> Summary:
    began = time.monotonic()
    folder = folder.resolve()
    skip = {folder / STATUS}
    if manifest is None and (folder / MANIFEST).is_file():
        manifest = folder / MANIFEST
    rows = load_manifest(manifest) if manifest else []
    if manifest:
        skip.add(manifest.resolve())
    by_file = {path_key(r["file"]): r for r in rows if r["file"]}

    items = find_files(folder, skip)
    present = {path_key(i.path) for i in items}
    for row in rows:
        if row["status"] == FAILED or (row["file"] and path_key(row["file"]) not in present):
            name = row["file"] or row["attachment_title"] or f"page {row['page_id']}"
            reason = row["note"] if row["status"] == FAILED else "listed in the manifest but missing"
            if row["status"] == FAILED:
                reason = f"not downloaded: {reason}"
            items.append(Item(name, "problem", reason, row))
    left_out = 0
    if types is not None:
        # A folder that could not be opened may hold files of these types.
        kept = [i for i in items if Path(i.path).suffix.lower() in types
                or i.kind == "problem" and i.row is None]
        left_out = len(items) - len(kept)
        items = kept
    download = load_status(folder)
    if download is not None and download.get("complete") is not True:
        items.append(Item("(download)", "problem",
                          "the download did not finish, so attachments may be missing"))

    summary = Summary(left_out=left_out)
    report.parent.mkdir(parents=True, exist_ok=True)
    partial = report.with_name(report.name + ".partial")
    total = sum(i.kind == "scan" for i in items)

    def to_check():
        started = 0
        for number, item in enumerate(items):
            if item.kind == "scan":
                started += 1
                say(f"[{started}/{total}] {printable(item.path)}")
                path = folder / item.path
                yield number, str(path), path.suffix

    # Files finish in any order. Early results wait here for their turn in the report.
    results: dict[int, FileResult] = {}
    with (open(partial, "x", newline="", encoding="utf-8-sig", opener=private_opener) as f,
          closing(check_all(to_check(), jobs, patterns_path, tool_options, timeout,
                             first_only)) as finished):
        writer = csv.DictWriter(f, COLUMNS)
        writer.writeheader()
        for number, item in enumerate(items):
            if item.kind == "scan":
                while number not in results:
                    done, result = next(finished)
                    results[done] = result
                result = results.pop(number)
                status = file_status(result)
                size = _size(folder / item.path)
                summary.timing.setdefault(_type_name(item.path), Timing()).add(size, result.seconds)
                measured = {"size_bytes": size, "seconds": f"{result.seconds:.2f}"}
            else:
                result = FileResult([], [item.problem] if item.problem else [])
                status = INCOMPLETE if item.kind == "problem" else NOT_SCANNED
                measured = {}
            if status == MARKED:
                summary.marked.append(item.path)
            elif status == REVIEW:
                summary.review.append((item.path, "; ".join(result.problems)))
            elif status == INCOMPLETE:
                summary.incomplete.append((item.path, "; ".join(result.problems)))
            elif status == NOT_SCANNED:
                summary.other_types[item.problem or _type_name(item.path)] += 1
            summary.files[status] += 1
            origin = item.row or by_file.get(path_key(item.path), {})
            for row in report_rows(item.path, status, result, origin):
                writer.writerow({k: spreadsheet_safe(v) for k, v in (row | measured).items()})
            f.flush()
    os.replace(partial, report)
    summary.elapsed = time.monotonic() - began
    return summary


def report_rows(path: str, status: str, result: FileResult, origin: dict):
    base = {
        "file": path, "status": status, "notes": "; ".join(result.problems),
        "page_title": origin.get("page_title", ""), "page_id": origin.get("page_id", ""),
        "attachment_title": origin.get("attachment_title", ""),
        "attachment_id": origin.get("attachment_id", ""),
        "version": origin.get("version", ""), "is_current_version": origin.get("is_current", ""),
    }
    if not result.findings:
        yield base
    order = {"marking": 0, "possible marking": 1, "clearance statement": 2, "cleared marking": 3}
    for finding in sorted(result.findings, key=lambda x: order[x.hit.kind]):
        yield {**base, "matched_term": finding.hit.term, "match_kind": finding.hit.kind,
               "location": finding.location, "page_or_slide": finding.number,
               "count": finding.count}


def printable(text: str) -> str:
    """File names may hold control characters that would disturb a terminal."""
    return "".join(c if c.isprintable() else "?" for c in text)
