"""Spreadsheets, .zip archives and Office lock files."""

import io
import random
import subprocess
import zipfile

import pytest
from conftest import needs_libreoffice, needs_tesseract
from make import CLEARANCE, HARMLESS, MARKING, image, pdf, slides, word

from confluence_marking_scan.external import find_libreoffice
from confluence_marking_scan.worker import check_all

MARKED, CLEARED, NOTHING = "marked", "likely cleared", "no marking found"
INCOMPLETE = "could not read / incompletely checked"
NOISE = random.Random(3).randbytes(20_000)
MAIN = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


def archive(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


def sheet(cells=(HARMLESS,), inline=(), name="Data", header="", more=None):
    strings = "".join(f"<si><t>{c}</t></si>" for c in cells)
    row = "".join(f'<c t="s"><v>{i}</v></c>' for i in range(len(cells)))
    row += "".join(f'<c t="inlineStr"><is><t>{c}</t></is></c>' for c in inline)
    return archive({
        "[Content_Types].xml": "<Types/>",
        "xl/workbook.xml": f'<workbook {MAIN}><sheets><sheet name="{name}"/></sheets></workbook>',
        "xl/sharedStrings.xml": f"<sst {MAIN}>{strings}</sst>",
        "xl/worksheets/sheet1.xml": f"<worksheet {MAIN}><sheetData><row>{row}<c><v>12.5</v></c></row>"
                                    f"</sheetData><headerFooter><oddHeader>{header}</oddHeader>"
                                    "</headerFooter></worksheet>",
        **(more or {})})


@pytest.mark.parametrize("options, expected", [
    ({}, NOTHING),
    ({"cells": ["a", MARKING]}, MARKED),
    ({"cells": ["EXPORT", "CONTROLLED"]}, MARKED),
    ({"cells": [CLEARANCE]}, CLEARED),
    ({"cells": ["No", "ITAR"]}, MARKED),  # two cells are no clearance statement
    ({"inline": ["abc", "ITAR", "def"]}, MARKED),
    ({"name": "ITAR data"}, MARKED),
    ({"header": "&amp;L&amp;D&amp;CITAR&amp;R&amp;P"}, MARKED),
    ({"header": '&amp;C&amp;"Arial,Bold"&amp;14&amp;KFF0000CUI//SP-EXPT'}, MARKED),
    ({"more": {"xl/comments1.xml": f"<comments {MAIN}><commentList><comment><text><r><t>abc</t></r>"
               "</text></comment><comment><text><r><t>ITAR</t></r></text></comment></commentList>"
               "</comments>"}}, MARKED),
])
def test_spreadsheets(check, options, expected):
    data = sheet(**options)
    for first_only in (True, False):
        assert check(data, "a.xlsx", first_only=first_only).status == expected
    assert check(archive({"b.xlsx": data}), "a.zip").status == expected


@needs_libreoffice
def test_real_old_and_new_spreadsheets(check, tmp_path):
    (tmp_path / "s.csv").write_text(f"one,two\n{MARKING},3\n")
    for kind in ("xls", "xlsx"):
        subprocess.run([find_libreoffice(), f"-env:UserInstallation={(tmp_path / 'p').as_uri()}",
                        "--headless", "--convert-to", kind, "--outdir", str(tmp_path),
                        str(tmp_path / "s.csv")], capture_output=True, timeout=120, check=True)
        result = check((tmp_path / f"s.{kind}").read_bytes(), f"a.{kind}",
                       libreoffice=find_libreoffice())
        assert result.places == {"worksheet"} and not result.problems


@pytest.mark.parametrize("name, data", [
    ("a.docx", word(MARKING)), ("sub/b.pptx", slides(MARKING)), ("c.pdf", pdf(MARKING)),
    ("README", MARKING.encode()), ("d.txt", MARKING.encode()),
    ("inner.zip", archive({"x.txt": MARKING}))])
def test_files_in_an_archive(check, name, data):
    result = check(archive({"clean.txt": HARMLESS, name: data}), "a.zip")
    assert result.status == MARKED
    assert all(place.startswith(f"{name}: ") for place in result.places)
    assert check(archive({name: data}), "a.zip", first_only=True).status == MARKED


@needs_tesseract
def test_picture_in_an_archive(check):
    assert check(archive({"a.png": image(MARKING)}), "a.zip").places == {"a.png: image (OCR)"}


def test_clean_archive(check):
    files = {"a.txt": HARMLESS, "empty.txt": "", "folder/": "", "b.docx": word(),
             "__MACOSX/._a.txt": NOISE, ".DS_Store": NOISE, "~$b.docx": b"\x05Carey".ljust(162)}
    result = check(archive(files), "a.zip")
    assert result.status == NOTHING and not result.problems


def test_name_in_an_archive(check):
    assert check(archive({"ITAR/plan.txt": HARMLESS}), "a.zip").places == {
        "file name in the archive"}


def test_unreadable_files_in_an_archive(check):
    result = check(archive({"a.pdf": b"%PDF-1.4 broken", "b.docx": b"", "c.mp4": NOISE,
                            "d.mp4": NOISE, "e.docx": word(MARKING)}), "a.zip")
    assert result.status == MARKED  # the others do not hide it
    assert "(.mp4)" in result.problems and "empty file" in result.problems
    assert result.problems.count(".mp4") == 1
    assert check(archive({"c.mp4": NOISE}), "a.zip").status == INCOMPLETE


def test_encrypted_and_damaged_archives(check):
    data = bytearray(archive({"a.txt": HARMLESS}))
    for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        data[data.index(signature) + offset] |= 1
    result = check(bytes(data), "a.zip")
    assert result.status == INCOMPLETE and "password-protected" in result.problems
    whole = archive({"a.txt": "peaceful " * 50})
    assert check(whole[:-40], "a.zip").status == INCOMPLETE  # the end is missing
    assert check(whole.replace(b"peaceful", b"peacefux"), "a.zip").status == INCOMPLETE  # checksum


def test_an_archive_named_as_a_document_is_not_clean(check):
    assert check(archive({"a.txt": HARMLESS}), "a.docx").status == INCOMPLETE


def test_problem_names_the_type(check):
    from make import edit_zip
    result = check(edit_zip(slides(HARMLESS), {"ppt/media/m.mp4": NOISE}), "a.pptx")
    assert "(.mp4)" in result.problems
    odd = check(edit_zip(slides(HARMLESS), {"ppt/media/m.secret plan": NOISE}), "a.pptx")
    assert "(unknown type)" in odd.problems and "secret" not in odd.problems


def test_time_limit_counts_for_each_file_in_an_archive(tmp_path):
    slow = tmp_path / "slow"
    slow.write_text("#!/bin/sh\nsleep 1\n")  # two readings, so 2 s for each picture
    slow.chmod(0o700)
    pictures = archive({f"{i}.png": image(str(i)) for i in range(4)})
    (tmp_path / "a.zip").write_bytes(pictures)
    options = {"tesseract": str(slow), "libreoffice": None, "temp_dir": str(tmp_path)}
    [(_, result)] = check_all([(0, str(tmp_path / "a.zip"), ".zip")], 1, None, options, timeout=5)
    assert result.problems == [] and result.seconds > 7


def test_lock_files(tmp_path, run_scan, capsys):
    folder = tmp_path / "f"
    folder.mkdir()
    (folder / "~$deck.pptx").write_bytes(b"\x05Carey".ljust(165))
    (folder / "~$large.docx").write_bytes(word(MARKING))  # only named like one
    _, rows = run_scan(folder)
    status = {r["file"]: (r["status"], r["notes"]) for r in rows}
    assert status["~$deck.pptx"] == ("not scanned (file type)", "Office lock file, not a document")
    assert status["~$large.docx"][0] == MARKED
    assert "Office lock file, not a document (1)" in capsys.readouterr().out
