"""Read files in separate processes.

A damaged file can crash or hang a document library. In its own process this
costs one file, reported as unreadable, and not the whole scan. Several such
processes read several files at once.
"""

from __future__ import annotations

import multiprocessing
import os
import signal
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from functools import partial
from multiprocessing.connection import wait

from .content import Content, MarkingFound, Unreadable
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
    seconds: float = 0.0


STOPPED = "not checked beyond the first marking"


def classify(patterns: Patterns, text: str, second_reading: str = "", ocr: bool = False) -> Counter:
    hits = patterns.classify(text)
    if second_reading:
        # Trust the first reading for a term, unless the second finds more of it.
        second = patterns.classify(second_reading)
        first_total, second_total = Counter(), Counter()
        for hit, count in hits.items():
            first_total[hit.term] += count
        for hit, count in second.items():
            second_total[hit.term] += count
        for hit, count in second.items():
            if second_total[hit.term] > first_total[hit.term]:
                hits[hit] = max(hits[hit], count)
    if ocr and all(hit.kind == "marking" and hit.term in patterns.review_in_images for hit in hits):
        # Nothing else in the image supports it, so a person has to look.
        return Counter({Hit(hit.term, "possible marking"): count for hit, count in hits.items()})
    return hits


def check_file(path: str, extension: str, patterns: Patterns, tools: Tools,
               first_only: bool = False,
               progress: Callable[[], None] = lambda: None) -> FileResult:
    """Read one file and look for markings. Only pattern names are returned."""
    started = time.monotonic()
    content = Content(partial(classify, patterns), first_only)
    try:
        content.add(os.path.basename(path), "file name")
        with open(path, "rb") as f:
            data = f.read()
        read_document(content, data, extension, tools, progress)
    except MarkingFound:
        content.problem(STOPPED)
    except OSError as exc:
        content.problem(f"file could not be opened ({type(exc).__name__})")
    except Unreadable as exc:
        content.problem(str(exc))
    except Exception as exc:
        content.problem(f"file could not be read ({type(exc).__name__})")

    counts: Counter = Counter()
    for segment in content.segments:
        for hit, count in segment.hits.items():
            counts[segment.location, segment.number, hit] += count
    raw = "raw text of legacy file"
    elsewhere = {hit for location, _, hit in counts if location != raw}
    findings = [
        Finding(hit, location, number, count)
        for (location, number, hit), count in counts.items()
        if location != raw or hit not in elsewhere
    ]
    return FileResult(findings, content.problems, time.monotonic() - started)


def _block_network() -> None:
    def hook(event: str, args) -> None:
        if event in ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.sendto"):
            raise PermissionError("network access is disabled during a scan")
    sys.addaudithook(hook)


def _serve(pipe, patterns_path, tool_options: dict, first_only: bool) -> None:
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
        pipe.send(check_file(*job, patterns, tools, first_only,
                             progress=lambda: pipe.send(None)))


class Reader:
    """Hands files to a worker process, and replaces it after a crash or timeout."""

    def __init__(self, patterns_path, tool_options: dict, timeout: float,
                 first_only: bool = False):
        self.patterns_path = patterns_path
        self.tool_options = tool_options
        self.timeout = timeout
        self.first_only = first_only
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
        self.begin(path, extension)
        return self.finish()

    def begin(self, path: str, extension: str) -> None:
        """Hand over a file without waiting for its result."""
        self._started = time.monotonic()
        self.deadline = self._started + self.timeout
        with suppress(OSError):  # after a crash, finish() finds the pipe closed
            self._pipe.send((path, extension))

    @property
    def pipe(self):
        """Ready to read once the result is there or the process has died."""
        return self._pipe

    def finish(self) -> FileResult:
        """Wait for the result."""
        while (result := self.receive()) is None:
            pass
        return result

    def receive(self) -> FileResult | None:
        """The result, or None if the process has just gone on to the next file of an archive.

        Waits until the deadline at most, which counts anew for each file of an archive.
        """
        try:
            if self._pipe.poll(max(0, self.deadline - time.monotonic())):
                result = self._pipe.recv()
                if result is None:
                    self.deadline = time.monotonic() + self.timeout
                return result
            problem = f"stopped after {self.timeout:g} seconds (see --timeout)"
        except (EOFError, OSError):
            problem = "file could not be read (the reader crashed)"
        seconds = time.monotonic() - self._started
        self._stop()
        self._start()
        return FileResult([], [problem], seconds)

    def _start(self) -> None:
        options = {**self.tool_options, "temp_dir": self._temporary.name}
        self._pipe, far_end = self._context.Pipe()
        self._process = self._context.Process(
            target=_serve, args=(far_end, self.patterns_path, options, self.first_only), daemon=True)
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


def check_all(files: Iterable[tuple[int, str, str]], jobs: int, patterns_path,
              tool_options: dict, timeout: float,
              first_only: bool = False) -> Iterator[tuple[int, FileResult]]:
    """Check (number, path, extension) items, up to `jobs` at once.

    Yields each number with its result, in the order in which the files finish.
    A file is taken from `files` only when a process is free to read it.
    """
    files = iter(files)
    busy: dict[Reader, int] = {}
    with ExitStack() as readers:  # stops every process, also after Ctrl-C
        def begin(reader: Reader | None) -> bool:
            item = next(files, None)
            if item is None:
                return False
            reader = reader or readers.enter_context(
                Reader(patterns_path, tool_options, timeout, first_only))
            number, path, extension = item
            reader.begin(path, extension)
            busy[reader] = number
            return True

        while len(busy) < jobs and begin(None):
            pass
        while busy:
            next_deadline = min(reader.deadline for reader in busy)
            ready = wait([reader.pipe for reader in busy],
                         max(0, next_deadline - time.monotonic()))
            now = time.monotonic()
            for reader in [r for r in busy if r.pipe in ready or r.deadline <= now]:
                result = reader.receive()
                if result is None:
                    continue
                number = busy.pop(reader)
                begin(reader)
                yield number, result
