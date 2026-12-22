"""Plain text files, whatever their name, and stopping at the first marking."""

import random

import pytest
from make import CLEARANCE, HARMLESS, MARKING, edit_zip, image, legacy_doc, pdf, slides, word

from confluence_marking_scan.content import decode_text

MARKED, CLEARED, NOTHING = "marked", "likely cleared", "no marking found"
INCOMPLETE = "could not read / incompletely checked"
NOT_SCANNED = "not scanned (file type)"
NOISE = random.Random(1).randbytes(50_000)


@pytest.fixture
def status(tmp_path, run_scan):
    """The status of one file from the real command line."""
    def run(name, data):
        folder = tmp_path / "one"
        folder.mkdir(exist_ok=True)
        (folder / name).write_bytes(data)
        _, rows = run_scan(folder, "--jobs", 1)
        return next(r["status"] for r in rows if r["file"] == name)
    return run


def test_text_is_recognized_whatever_the_name(tmp_path, run_scan):
    folder = tmp_path / "f"
    folder.mkdir()
    names = ["a.txt", "b.csv", "README", "script.py", "settings.yaml", "odd.xyz", ".hidden", "c.TXT"]
    for name in names:
        (folder / name).write_text(f"# first line\n{MARKING}\n")
        (folder / f"clean_{name}").write_text(f"# first line\n{HARMLESS}\n")
    _, rows = run_scan(folder)
    assert {r["file"]: r["status"] for r in rows} == {
        **{n: MARKED for n in names}, **{f"clean_{n}": NOTHING for n in names}}


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be",
                                      "utf-32", "cp1252"])
def test_encodings(check, encoding):
    text = f"Caf\u00e9 \u2013 r\u00e9sum\u00e9\r\n{MARKING}\r\n"
    assert decode_text(text.encode(encoding)).lstrip("\ufeff") == text
    assert check(text.encode(encoding), "a.dat").places == {"text"}


def test_marking_across_lines(check):
    assert check(b"this is export\ncontrolled data", "a.txt").status == MARKED


def test_clearance(check):
    assert check(CLEARANCE.encode(), "a.txt").status == CLEARED


@pytest.mark.parametrize("body, expected", [
    ("<p>EXPORT&nbsp;CONTROLLED</p>", MARKED),
    ("<td>EXPORT</td><td>CONTROLLED</td>", MARKED),
    ("<td>ITAR</td><td>data</td>", MARKED),
    ("<!-- EXPORT CONTROLLED -->", MARKED),
    ("<img alt='EXPORT CONTROLLED'>", MARKED),
    ("<p>This does not contain <b>ITAR</b> data.</p>", CLEARED),
    ("<p>Nothing</p>", NOTHING),
])
def test_html(check, body, expected):
    assert check(f"<html>{body}</html>".encode(), "a.html").status == expected


def test_binary_files_are_not_text(status):
    for name, data in {"a.dat": NOISE, "b.gz": b"\x1f\x8b\x08" + NOISE, "c.png": image("ITAR"),
                       "d.npy": bytes(5000)}.items():
        assert status(name, data) == NOT_SCANNED


@pytest.mark.parametrize("card", [HARMLESS, MARKING])
def test_text_header_before_binary_data(status, card):
    header = f"SIMPLE  = T\nCOMMENT {card}".ljust(11520).encode()  # like a FITS file
    assert status("a.fits", header + NOISE) == (MARKED if card == MARKING else INCOMPLETE)


def test_text_named_as_a_document(check):
    assert check(MARKING.encode(), "a.pdf").status == MARKED
    assert check(HARMLESS.encode(), "a.pdf").status == INCOMPLETE


def test_text_that_mentions_a_pdf_signature(check):
    assert check(b"data[:5] == b'%PDF-' " + MARKING.encode(), "a.py").places == {"text"}


def test_empty_text_file(check):
    assert check(b"", "a.txt").status == NOTHING
    assert check(b"", "a.pdf").status == INCOMPLETE


# --- Stopping at the first marking ---


@pytest.fixture
def forbidden(tmp_path):
    """An external program that leaves a trace when it runs."""
    program, trace = tmp_path / "program", tmp_path / "trace"
    program.write_text(f"#!/bin/sh\ntouch '{trace}'\nexit 1\n")
    program.chmod(0o700)
    return str(program), trace


@pytest.mark.parametrize("name, build", [
    ("a.pdf", lambda t: pdf(HARMLESS, t, picture=image("logo"))),
    ("a.docx", lambda t: edit_zip(word(t), {"word/media/a.png": image("logo")})),
    ("a.pptx", lambda t: edit_zip(slides(t), {"ppt/media/a.png": image("logo")})),
])
def test_marked_text_saves_the_ocr(check, forbidden, name, build):
    program, trace = forbidden
    assert check(build(MARKING), name, tesseract=program, first_only=True).status == MARKED
    assert not trace.exists()
    for text in (HARMLESS, CLEARANCE):  # neither ends the reading
        trace.unlink(missing_ok=True)
        assert check(build(text), name, tesseract=program, first_only=True).status == INCOMPLETE
        assert trace.exists()


def test_marked_raw_text_saves_the_conversion(check, forbidden):
    program, trace = forbidden
    result = check(legacy_doc(MARKING), "a.doc", libreoffice=program, first_only=True)
    assert result.status == MARKED and not trace.exists()


def test_embedded_marking_keeps_its_place(check):
    data = edit_zip(word(), {"word/embeddings/x.docx": word(f"{MARKING}")})
    result = check(data, "a.docx", first_only=True)
    assert result.places == {"embedded document: body"}
    assert result.problems == "not checked beyond the first marking"


def test_marked_file_name_is_enough(check):
    assert check(NOISE, "ITAR_plan.pdf", first_only=True).places == {"file name"}


@pytest.mark.parametrize("text", [MARKING, CLEARANCE, HARMLESS, f"{CLEARANCE}\n\nITAR"])
@pytest.mark.parametrize("name, build", [
    ("a.pdf", pdf), ("a.docx", word), ("a.pptx", slides), ("a.txt", str.encode),
    ("a.doc", legacy_doc)])
def test_stopping_early_never_changes_the_status(check, name, build, text):
    data = build(text)
    assert check(data, name, first_only=True).status == check(data, name).status
