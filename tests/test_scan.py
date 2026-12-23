"""The scan command from end to end."""

import csv
import os
import stat

import pytest
from make import CLEARANCE, HARMLESS, MARKING, image, legacy_doc, pdf, slides, word

from confluence_marking_scan import cli
from confluence_marking_scan.patterns import Patterns
from confluence_marking_scan.worker import Reader, check_all


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "files"
    (root / "sub" / "deeper").mkdir(parents=True)
    (root / "marked.docx").write_bytes(word(f"{MARKING} zebra"))
    (root / "sub" / "clear.pptx").write_bytes(slides(CLEARANCE))
    (root / "sub" / "deeper" / "plain.PDF").write_bytes(pdf(HARMLESS))
    (root / "broken.pdf").write_bytes(b"nothing")
    (root / "old.doc").write_bytes(legacy_doc())
    (root / "movie.mp4").write_bytes(b"PK\x03\x04\0\0")
    (root / "no_extension").write_bytes(pdf(MARKING))
    return root


def test_report(folder, run_scan, capsys):
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.rglob("*") if p.is_file()}
    code, rows = run_scan(folder, "--libreoffice", "/nonexistent")
    assert code == 1
    assert {r["file"]: r["status"] for r in rows} == {
        "marked.docx": "marked",
        "no_extension": "marked",
        "sub/clear.pptx": "likely cleared",
        "sub/deeper/plain.PDF": "no marking found",
        "broken.pdf": "could not read / incompletely checked",
        "old.doc": "could not read / incompletely checked",
        "movie.mp4": "not scanned (file type)"}
    marked = next(r for r in rows if r["file"] == "no_extension")
    assert (marked["matched_term"], marked["page_or_slide"]) == ("export controlled", "1")

    output = capsys.readouterr().out
    assert "LibreOffice was not found" in output
    assert ".mp4 (1)" in output
    # No document text in the report or on the screen.
    assert "zebra" not in output + str(rows)
    assert "rabbit" not in output + str(rows)
    # Nothing changed, appeared or disappeared.
    assert before == {p: (p.read_bytes(), p.stat().st_mtime_ns)
                      for p in folder.rglob("*") if p.is_file()}


def test_clean_folder_exits_zero(tmp_path, run_scan):
    (tmp_path / "f").mkdir()
    (tmp_path / "f" / "a.docx").write_bytes(word())
    code, rows = run_scan(tmp_path / "f")
    assert code == 0 and len(rows) == 1


def test_manifest_columns_and_missing_files(folder, run_scan):
    with open(folder / "manifest.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, ["file", "page_id", "page_title", "attachment_id", "version",
                                    "is_current", "status", "note", "attachment_title"])
        writer.writeheader()
        writer.writerow(dict(file="marked.docx", page_id=7, page_title="=Page", version=3,
                             attachment_id="att9", is_current="no", status="downloaded"))
        writer.writerow(dict(file="gone.pdf", page_id=8, version=1, status="downloaded"))
        writer.writerow(dict(attachment_title="lost.pdf", page_id=9, version=1, status="failed",
                             note="HTTP status 500"))
    _, rows = run_scan(folder)
    by_file = {r["file"]: r for r in rows}
    row = by_file["marked.docx"]
    assert (row["page_id"], row["version"], row["attachment_id"]) == ("7", "3", "att9")
    assert row["page_title"] == "'=Page"  # cannot run as a spreadsheet formula
    assert by_file["gone.pdf"]["status"].startswith("could not read")
    assert by_file["lost.pdf"]["notes"] == "not downloaded: HTTP status 500"
    assert "manifest.csv" not in by_file


def test_unfinished_download_is_reported(folder, run_scan):
    (folder / "download_status.json").write_text('{"complete": false}')
    _, rows = run_scan(folder)
    assert any(r["file"] == "(download)" and "did not finish" in r["notes"] for r in rows)


def test_links_and_unreadable_files_are_reported(tmp_path, run_scan):
    root = tmp_path / "f"
    root.mkdir()
    (tmp_path / "elsewhere").mkdir()
    (root / "folder").symlink_to(tmp_path / "elsewhere")
    (root / "dangling.pdf").symlink_to(tmp_path / "missing")
    (root / "locked.pdf").write_bytes(pdf(HARMLESS))
    (root / "locked.pdf").chmod(0)
    (root / "closed").mkdir()
    (root / "closed").chmod(0)
    try:
        _, rows = run_scan(root)
    finally:
        (root / "closed").chmod(0o700)
    if os.getuid():
        assert {r["file"] for r in rows if r["status"].startswith("could not read")} == {
            "folder", "dangling.pdf", "locked.pdf", "closed"}


def test_custom_patterns(folder, run_scan, tmp_path):
    patterns = tmp_path / "p.toml"
    patterns.write_text('[[marking]]\nname = "animal"\nphrase = "zebra"\n')
    _, rows = run_scan(folder, "--patterns", patterns)
    assert {r["file"]: r["matched_term"] for r in rows if r["status"] == "marked"} == {
        "marked.docx": "animal"}


def test_refusals(folder, tmp_path, capsys):
    existing = tmp_path / "old.csv"
    existing.write_text("keep")
    assert cli.main(["scan", str(folder), "-o", str(existing)]) == 2
    assert existing.read_text() == "keep"
    assert cli.main(["scan", str(folder), "-o", str(folder / "r.csv")]) == 2
    assert cli.main(["scan", str(tmp_path / "missing")]) == 2
    assert cli.main(["scan", str(folder), "-o", str(tmp_path / "n.csv"), "--patterns", "none"]) == 2


def test_report_is_private(folder, run_scan, tmp_path):
    run_scan(folder)
    assert stat.S_IMODE((tmp_path / "report.csv").stat().st_mode) == 0o600


def _options(tmp_path, tesseract=None):
    return {"tesseract": tesseract, "libreoffice": None, "temp_dir": str(tmp_path)}


def test_slow_file_is_stopped_and_the_scan_goes_on(tmp_path):
    slow = tmp_path / "slow"
    slow.write_text("#!/bin/sh\nsleep 60\n")
    slow.chmod(0o700)
    a, b = tmp_path / "a.pdf", tmp_path / "b.docx"
    a.write_bytes(pdf("", picture=image("x")))
    b.write_bytes(word(MARKING))
    with Reader(None, _options(tmp_path, str(slow)), timeout=5) as reader:
        assert "stopped after" in reader.check(str(a), ".pdf").problems[0]
        assert reader.check(str(b), ".docx").findings


def test_crash_is_reported_and_the_scan_goes_on(tmp_path):
    b = tmp_path / "b.docx"
    b.write_bytes(word(MARKING))
    with Reader(None, _options(tmp_path), timeout=60) as reader:
        reader._process.kill()
        reader._process.join()
        assert "crashed" in reader.check(str(b), ".docx").problems[0]
        assert reader.check(str(b), ".docx").findings


def test_reports_do_not_depend_on_jobs(folder, run_scan):
    for i in range(6):
        (folder / f"more{i}.docx").write_bytes(word(MARKING if i % 2 else HARMLESS))

    def scan(jobs):
        code, rows = run_scan(folder, "--jobs", jobs)
        for row in rows:
            row.pop("seconds")
        return code, rows

    one = scan(1)
    assert len({row["file"] for row in one[1]}) == 13
    assert scan(4) == one
    assert scan(50) == one  # more than there are files


def test_timing(folder, run_scan, capsys):
    _, rows = run_scan(folder)
    row = next(r for r in rows if r["file"] == "marked.docx")
    assert int(row["size_bytes"]) == (folder / "marked.docx").stat().st_size
    assert float(row["seconds"]) >= 0
    assert next(r for r in rows if r["file"] == "movie.mp4")["seconds"] == ""
    table = capsys.readouterr().out.split("Timing:")[1].split("Report:")[0]
    assert ".docx" in table and "6 files took" in table
    assert "marked" not in table and "plain" not in table  # no file names


def test_all_markings_option(tmp_path, run_scan):
    (tmp_path / "f").mkdir()
    (tmp_path / "f" / "a.pdf").write_bytes(pdf(MARKING, "ITAR"))
    _, first = run_scan(tmp_path / "f")
    assert [r["page_or_slide"] for r in first] == ["1"]
    assert first[0]["notes"] == "not checked beyond the first marking"
    _, every = run_scan(tmp_path / "f", "--all-markings")
    assert [r["page_or_slide"] for r in every] == ["1", "2"]
    assert every[0]["notes"] == ""


@pytest.mark.parametrize("jobs", ["0", "-1", "x"])
def test_jobs_must_be_positive(folder, jobs):
    with pytest.raises(SystemExit) as stop:
        cli.main(["scan", str(folder), "--jobs", jobs])
    assert stop.value.code == 2


def _slow_and_quick(tmp_path):
    slow = tmp_path / "slow"
    slow.write_text("#!/bin/sh\nsleep 60\n")
    slow.chmod(0o700)
    a = tmp_path / "a.pdf"
    a.write_bytes(pdf("", picture=image("x")))
    files = [(0, str(a), ".pdf")]
    for i in range(1, 5):
        b = tmp_path / f"b{i}.docx"
        b.write_bytes(word(MARKING))
        files.append((i, str(b), ".docx"))
    return files, _options(tmp_path, str(slow))


def test_slow_file_does_not_hold_up_the_others(tmp_path):
    files, options = _slow_and_quick(tmp_path)
    results = list(check_all(files, 2, None, options, timeout=8))
    assert [number for number, _ in results] == [1, 2, 3, 4, 0]
    assert all(result.findings for _, result in results[:-1])
    assert "stopped after" in results[-1][1].problems[0]


def test_stopping_early_stops_every_process(tmp_path):
    import multiprocessing
    files, options = _slow_and_quick(tmp_path)
    checking = check_all(files, 3, None, options, timeout=60)
    next(checking)
    assert len(multiprocessing.active_children()) == 3
    checking.close()
    assert not multiprocessing.active_children()
    assert not list(tmp_path.glob("marking-scan-*"))


def test_worker_leaves_no_temporary_files(tmp_path):
    temporary = tmp_path / "t"
    temporary.mkdir()
    with Reader(None, _options(temporary), timeout=60):
        pass
    assert not list(temporary.iterdir())


def test_worker_blocks_the_network():
    import subprocess
    import sys
    code = ("import socket\nfrom confluence_marking_scan.worker import _block_network\n"
            "_block_network()\n"
            "try: socket.create_connection(('127.0.0.1', 9), 1)\n"
            "except PermissionError: print('blocked')")
    assert subprocess.run([sys.executable, "-c", code], capture_output=True,
                          text=True).stdout.strip() == "blocked"


def test_scan_does_not_load_the_download_code():
    import subprocess
    import sys
    code = ("import sys, confluence_marking_scan.scan, confluence_marking_scan.cli\n"
            "print('requests' in sys.modules)")
    assert subprocess.run([sys.executable, "-c", code], capture_output=True,
                          text=True).stdout.strip() == "False"


def test_patterns_stay_fast_on_long_text():
    import time
    start = time.monotonic()
    for text in ("e " * 200_000, "EXPORT " * 50_000, "CUI//" * 50_000, "not contain " * 20_000,
                 "ITAR, " * 20_000, "no any the data " * 20_000):
        Patterns.load().classify(text)
    assert time.monotonic() - start < 30


@pytest.mark.parametrize("data", [b"", b"plain text", pdf(HARMLESS)])
def test_unfinished_download_is_incomplete(tmp_path, run_scan, data):
    (tmp_path / "f").mkdir()
    (tmp_path / "f" / "a.pdf.part").write_bytes(data)
    for options in ([], ["--types", "images"]):
        code, rows = run_scan(tmp_path / "f", *options)
        assert code == 1
        assert [(r["status"], r["notes"]) for r in rows] == [
            ("could not read / incompletely checked", "unfinished download")]
