import csv
import shutil
import stat
import sys

import pytest

from confluence_marking_scan import cli
from confluence_marking_scan.external import Tools, find_libreoffice, find_tesseract
from confluence_marking_scan.patterns import Patterns
from confluence_marking_scan.scan import file_status
from confluence_marking_scan.worker import check_file

needs_tesseract = pytest.mark.skipif(not find_tesseract(), reason="Tesseract is not installed")
needs_libreoffice = pytest.mark.skipif(not find_libreoffice(), reason="LibreOffice is not installed")
needs_textutil = pytest.mark.skipif(not shutil.which("textutil"), reason="textutil is macOS only")


class Checked:
    def __init__(self, result):
        self.result = result
        self.status = file_status(result)
        self.problems = "; ".join(result.problems)
        self.marked = {(f.hit.term, f.location, f.number) for f in result.findings
                       if f.hit.kind == "marking"}
        self.places = {location for _, location, _ in self.marked}


@pytest.fixture
def check(tmp_path):
    """Check one synthetic file in this process."""
    def run(data, name, tesseract=find_tesseract(), libreoffice=None,
            first_only=False, **options):
        path = tmp_path / name
        path.write_bytes(data)
        tools = Tools(tesseract, libreoffice, str(tmp_path), **options)
        result = check_file(str(path), path.suffix, Patterns.load(), tools, first_only)
        assert path.read_bytes() == data
        return Checked(result)
    return run


@pytest.fixture
def run_scan(tmp_path):
    """Run the real command line. Returns the exit code and the report's rows."""
    def run(folder, *options):
        report = tmp_path / "report.csv"
        report.unlink(missing_ok=True)
        code = cli.main(["scan", str(folder), "-o", str(report), *map(str, options)])
        with open(report, newline="", encoding="utf-8-sig") as f:
            return code, list(csv.DictReader(f))
    return run


@pytest.fixture
def fake_libreoffice(tmp_path):
    """A stand-in for soffice that "converts" to a prepared file."""
    def make(converted, extra=""):
        prepared = tmp_path / "prepared.bin"
        prepared.write_bytes(converted)
        program = tmp_path / "soffice"
        program.write_text(
            f"#!{sys.executable}\n"
            "import sys, shutil, pathlib\n"
            "a = sys.argv\n"
            "target = a[a.index('--convert-to') + 1]\n"
            "out = pathlib.Path(a[a.index('--outdir') + 1])\n"
            f"{extra}\n"
            f"shutil.copy({str(prepared)!r}, out / f'input.{{target}}')\n")
        program.chmod(program.stat().st_mode | stat.S_IXUSR)
        return str(program)
    return make
