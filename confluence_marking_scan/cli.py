"""Command line: "marking-scan scan" and "marking-scan download"."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from . import __version__

TOKEN_VARIABLE = "CONFLUENCE_TOKEN"
DEFAULT_JOBS = min(8, os.cpu_count() or 1)


def positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="marking-scan",
        description="Find export-control markings in files attached to a Confluence space. "
                    "A clean result is not proof that a file is uncontrolled.")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)

    s = commands.add_parser("scan", help="scan a local folder (never uses the network)")
    s.add_argument("folder", type=Path, help="folder to scan, including its subfolders")
    s.add_argument("-o", "--output", type=Path,
                   help="CSV report to create (default: reports/scan-<date>-<time>.csv)")
    s.add_argument("--patterns", type=Path, help="patterns file (default: the built-in one)")
    s.add_argument("--manifest", type=Path,
                   help="manifest linking files to pages (default: manifest.csv in the folder)")
    s.add_argument("-j", "--jobs", type=positive_int, default=DEFAULT_JOBS, metavar="N",
                   help=f"how many files to read at once (default here: {DEFAULT_JOBS})")
    s.add_argument("--ocr-all-pages", action="store_true",
                   help="OCR every PDF page, not just those with images or drawings (slow)")
    s.add_argument("--ocr-language", default="eng", help="Tesseract language (default: eng)")
    s.add_argument("--timeout", type=float, default=1800, metavar="SECONDS",
                   help="longest time to spend on one file (default: 1800)")
    s.add_argument("--temp-dir", type=Path,
                   help="where temporary copies of legacy files go (default: the system's)")
    s.add_argument("--tesseract", metavar="PROGRAM", help="path of the Tesseract program")
    s.add_argument("--libreoffice", metavar="PROGRAM", help="path of LibreOffice's soffice")

    d = commands.add_parser(
        "download", help="download a space's attachments",
        description=f"The personal access token is read from ${TOKEN_VARIABLE}.")
    d.add_argument("base_url", help="for example https://confluence.example.org")
    d.add_argument("space_key", help="the space's key, as shown in its address")
    d.add_argument("output", type=Path, help="local folder for the files and manifest")
    d.add_argument("--ca-bundle", type=Path,
                   help="certificate file, if the server uses your organization's own CA")
    d.add_argument("--allow-http", action="store_true",
                   help="allow an unencrypted connection, which exposes the token")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "scan":
            return run_scan(args)
        if args.command == "download":
            return run_download(args)
        raise AssertionError(f"unhandled command: {args.command}")
    except KeyboardInterrupt:
        print("\nInterrupted. The result is incomplete.", file=sys.stderr)
        return 130


def fail(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 2


def run_scan(args) -> int:
    from .external import find_libreoffice, find_tesseract
    from .manifest import ManifestError
    from .patterns import PatternError, Patterns
    from .scan import CLEARED, INCOMPLETE, MARKED, NOT_SCANNED, NOTHING, printable, scan

    if not args.folder.is_dir():
        return fail(f"{args.folder} is not a folder")
    report = args.output or Path("reports") / f"scan-{datetime.now():%Y%m%d-%H%M%S}.csv"
    if report.resolve().is_relative_to(args.folder.resolve()):
        return fail("write the report outside the scanned folder (use --output)")
    if report.exists() or report.with_name(report.name + ".partial").exists():
        return fail(f"{report} (or its .partial file) already exists")
    try:
        Patterns.load(args.patterns)
    except PatternError as exc:
        return fail(str(exc))

    tesseract = find_tesseract(args.tesseract)
    libreoffice = find_libreoffice(args.libreoffice)
    if not tesseract:
        print("Tesseract was not found. Files with images or scanned pages will be reported "
              "as incompletely checked.")
    if not libreoffice:
        print("LibreOffice was not found. Every .doc and .ppt file will be reported as "
              "incompletely checked, unless a marking is found in its raw text.")
    options = {
        "tesseract": tesseract, "libreoffice": libreoffice,
        "temp_dir": str(args.temp_dir or tempfile.gettempdir()),
        "ocr_all_pages": args.ocr_all_pages, "language": args.ocr_language,
    }
    try:
        summary = scan(args.folder, report, args.patterns, options, args.timeout, args.manifest,
                       jobs=args.jobs)
    except (ManifestError, OSError) as exc:
        return fail(str(exc))

    print()
    for status in (MARKED, CLEARED, NOTHING, INCOMPLETE, NOT_SCANNED):
        print(f"{summary.files[status]:6}  {status}")
    if summary.other_types:
        kinds = ", ".join(f"{k} ({n})" for k, n in summary.other_types.most_common())
        print(f"\nFile types not scanned: {printable(kinds)}")
    if summary.marked:
        print("\nMarked:")
        for path in summary.marked:
            print(f"  {printable(path)}")
    if summary.incomplete:
        print("\nCould not read / incompletely checked:")
        for path, reason in summary.incomplete:
            print(f"  {printable(path)}: {printable(reason)}")
    print(f"\nReport: {report}")
    print("A file without a marking can still be controlled. This result is not proof.")
    return 1 if summary.needs_attention else 0


def run_download(args) -> int:
    from .download import DownloadError, download

    token = os.environ.get(TOKEN_VARIABLE, "").strip()
    if not token:
        return fail(f"set the environment variable {TOKEN_VARIABLE} to your personal access token")
    if args.ca_bundle and not args.ca_bundle.is_file():
        return fail(f"{args.ca_bundle} is not a file")
    try:
        failures = download(args.base_url, args.space_key, args.output, token,
                            ca_bundle=args.ca_bundle, allow_http=args.allow_http)
    except (DownloadError, OSError) as exc:
        return fail(str(exc))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
