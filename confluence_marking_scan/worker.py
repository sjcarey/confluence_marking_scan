"""Read files in a separate process.

A damaged file can crash or hang a document library. In its own process this
costs one file, reported as unreadable, and not the whole scan.
"""

from __future__ import annotations

import multiprocessing
import os
import signal
import sys
import tempfile
from dataclasses import dataclass

from .content import Content, Unreadable
from .external import Tools
from .patterns import Hit, Patterns
from .reader import read_document


@dataclass
class Finding:
    hit: Hit
    location: str
    number: str
    count: int


@dataclass
class FileResult:
    findings: list[Finding]
    problems: list[str]


def check_file(path: str, extension: str, patterns: Patterns, tools: Tools) -> FileResult:
    """Read one file and look for markings. Only pattern names are returned."""
    content = Content()
    try:
        with open(path, "rb") as f:
            data = f.read()
        content = read_document(data, extension, tools)
    except OSError as exc:
        content.problem(f"file could not be opened ({type(exc).__name__})")
    except Unreadable as exc:
        content.problem(str(exc))
    except Exception as exc:
        content.problem(f"file could not be read ({type(exc).__name__})")
    content.add(os.path.basename(path), "file name")

    counts: dict[tuple[str, str, Hit], int] = {}
    for segment in content.segments:
        hits = patterns.classify(segment.text)
        if segment.second_reading:
            # Trust the first reading for a term, unless the second finds more of it.
            first_total: dict[str, int] = {}
            for hit, count in hits.items():
                first_total[hit.term] = first_total.get(hit.term, 0) + count
            second = patterns.classify(segment.second_reading)
            second_total: dict[str, int] = {}
            for hit, count in second.items():
                second_total[hit.term] = second_total.get(hit.term, 0) + count
            for hit, count in second.items():
                if second_total[hit.term] > first_total.get(hit.term, 0):
                    hits[hit] = max(hits[hit], count)
        for hit, count in hits.items():
            key = (segment.location, segment.number, hit)
            counts[key] = counts.get(key, 0) + count
    raw = "raw text of legacy file"
    elsewhere = {hit for location, _, hit in counts if location != raw}
    findings = [
        Finding(hit, location, number, count)
        for (location, number, hit), count in counts.items()
        if location != raw or hit not in elsewhere
    ]
    return FileResult(findings, content.problems)


def _block_network() -> None:
    def hook(event: str, args) -> None:
        if event in ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.sendto"):
            raise PermissionError("network access is disabled during a scan")
    sys.addaudithook(hook)


def _serve(pipe, patterns_path, tool_options: dict) -> None:
    if hasattr(os, "setsid"):
        os.setsid()  # so that a timeout also stops Tesseract and LibreOffice
    _block_network()
    # Document libraries may print details about a file.
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    os.dup2(null, 2)
    patterns = Patterns.load(patterns_path)
    tools = Tools(**tool_options)
    while True:
        try:
            job = pipe.recv()
        except EOFError:
            return
        pipe.send(check_file(*job, patterns, tools))


class Reader:
    """Hands files to a worker process, and replaces it after a crash or timeout."""

    def __init__(self, patterns_path, tool_options: dict, timeout: float):
        self.patterns_path = patterns_path
        self.tool_options = tool_options
        self.timeout = timeout
        self._context = multiprocessing.get_context("spawn")
        self._process = None

    def __enter__(self) -> "Reader":
        self._temporary = tempfile.TemporaryDirectory(
            prefix="marking-scan-", dir=self.tool_options["temp_dir"], ignore_cleanup_errors=True)
        self._start()
        return self

    def __exit__(self, *_) -> None:
        self._stop()
        self._temporary.cleanup()

    def check(self, path: str, extension: str) -> FileResult:
        try:
            self._pipe.send((path, extension))
            if self._pipe.poll(self.timeout):
                return self._pipe.recv()
            problem = f"stopped after {self.timeout:g} seconds (see --timeout)"
        except (EOFError, OSError):
            problem = "file could not be read (the reader crashed)"
        self._stop()
        self._start()
        return FileResult([], [problem])

    def _start(self) -> None:
        options = {**self.tool_options, "temp_dir": self._temporary.name}
        self._pipe, far_end = self._context.Pipe()
        self._process = self._context.Process(
            target=_serve, args=(far_end, self.patterns_path, options), daemon=True)
        self._process.start()
        far_end.close()

    def _stop(self) -> None:
        self._pipe.close()
        if self._process.is_alive():
            try:
                # The worker leads its own process group, so this reaches its children.
                if os.getpgid(self._process.pid) == self._process.pid:
                    os.killpg(self._process.pid, signal.SIGKILL)
            except (OSError, AttributeError):
                pass
            self._process.kill()
        self._process.join()
