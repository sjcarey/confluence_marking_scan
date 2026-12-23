"""Chance matches in media, misread words in images, and phrases across PDF pages."""

import io
import random

import pytest
from conftest import needs_tesseract
from make import CLEARANCE, HARMLESS, MARKING, edit_zip, image, pdf, slides
from pptx.util import Inches
from test_archives import archive

MARKED, REVIEW, CLEARED, NOTHING, INCOMPLETE = (
    "marked", "needs review", "likely cleared", "no marking found",
    "could not read / incompletely checked")
NOISE = random.Random(3).randbytes(5_000)


def terms(result, kind):
    return {(f.hit.term, f.location, f.number) for f in result.result.findings
            if f.hit.kind == kind}


# --- Media -------------------------------------------------------------------

def media(text, name="ppt/media/media1.mp4"):
    return edit_zip(slides(HARMLESS), {name: NOISE + b"\0\1" + text + b"\2\xff" + NOISE})


@pytest.mark.parametrize("name", ["media1.mp4", "media1.WAV", "hdphoto1.wdp"])
@pytest.mark.parametrize("text", [b"UsmL", b"USML", b"(EAR)", b"iTaR", b"ECCN", b"  USML    "])
def test_chance_match_in_media(check, name, text):
    result = check(media(text, f"ppt/media/{name}"), "a.pptx")
    assert result.status == INCOMPLETE  # never clean: media is not checked
    assert name.lower()[-4:] in result.problems


@pytest.mark.parametrize("text", [
    b"USML Category XV", b"EXPORT CONTROLLED", "USML".encode("utf-16-le")])
def test_readable_text_in_media_still_counts(check, text):
    assert check(media(text), "a.pptx").status == MARKED


def test_short_text_in_other_binary_parts_still_counts(check):
    assert check(media(b"USML", "ppt/vbaProject.bin"), "a.pptx").status == MARKED
    assert check(media(b"USML", "ppt/media/unknown.xyz"), "a.pptx").status == MARKED


def test_chance_match_in_media_in_an_archive(check):
    data = NOISE + b"\0\1UsmL\2\xff" + NOISE
    assert check(archive({"a.mp4": data}), "a.zip").status == INCOMPLETE
    assert check(archive({"a.xyz": data}), "a.zip").status == MARKED


def test_reading_goes_on_after_a_chance_match(check):
    """The first marking ends the reading, so a false one used to hide a real one."""
    data = edit_zip(media(b"UsmL"), {"ppt/zzz.bin": b"\0\0EXPORT CONTROLLED\0"})
    result = check(data, "a.pptx", first_only=True)
    assert {term for term, _, _ in result.marked} == {"export controlled"}


# --- Short terms in images ---------------------------------------------------

def deck(*texts):
    def change(presentation):
        for slide, text in zip(presentation.slides, texts):
            slide.shapes.add_picture(io.BytesIO(image(text)), 0, Inches(3))
    return slides(*[HARMLESS] * len(texts), change=change)


@needs_tesseract
def test_ear_alone_in_an_image_needs_review(check):
    result = check(deck("N EAR EARTH"), "a.pptx", first_only=True)
    assert result.status == REVIEW and not result.marked
    assert terms(result, "possible marking") == {("EAR", "image (OCR)", "1")}
    result = check(pdf(HARMLESS, "", picture=image("N EAR EARTH")), "a.pdf")
    assert result.status == REVIEW
    assert terms(result, "possible marking") == {("EAR", "page image (OCR)", "2")}


@needs_tesseract
@pytest.mark.parametrize("text", ["ITAR", "EAR and ITAR", "EAR 15 CFR 730", "not ITAR. See EAR"])
def test_other_terms_in_an_image_are_markings(check, text):
    assert check(deck(text), "a.pptx").status == MARKED


@needs_tesseract
def test_reading_goes_on_after_ear_in_an_image(check):
    result = check(deck("N EAR EARTH", MARKING), "a.pptx", first_only=True)
    assert result.status == MARKED
    assert result.marked == {("export controlled", "image (OCR)", "2")}


def test_ear_in_text_is_a_marking(check):
    assert check(slides("subject to the EAR"), "a.pptx").status == MARKED
    assert check(pdf("subject to the EAR"), "a.pdf").status == MARKED


@needs_tesseract
def test_review_in_the_report(tmp_path, run_scan, capsys):
    (tmp_path / "f").mkdir()
    (tmp_path / "f" / "a.pptx").write_bytes(deck("N EAR EARTH"))
    code, rows = run_scan(tmp_path / "f")
    assert code == 1
    assert [(r["status"], r["match_kind"], r["matched_term"]) for r in rows] == [
        (REVIEW, "possible marking", "EAR")]
    output = capsys.readouterr().out
    assert "1  needs review" in output and "Needs review (" in output


# --- Markings across a page break ----------------------------------------------

ACROSS = "page text, across a page break"


@pytest.mark.parametrize("first_only", [True, False])
@pytest.mark.parametrize("before, after", [
    ("This page is EXPORT", "CONTROLLED and more"),
    ("This page is EXPORT\n\n2", "CONTROLLED and more"),  # page number
    ("This page is EXPORT\nProject plan\n2", "Rev A\nDecember\nCONTROLLED and more"),
    ("This page is export con-", "trolled and more")])
def test_marking_across_pages(check, before, after, first_only):
    data = pdf(HARMLESS, f"{HARMLESS}\n{before}", f"{after}\n{HARMLESS}")
    result = check(data, "a.pdf", first_only=first_only)
    assert ("export controlled", ACROSS, "2;3") in result.marked
    assert {(place, number) for _, place, number in result.marked} == {(ACROSS, "2;3")}


def test_required_phrase_across_pages(check):
    result = check(pdf("The technical data in this document is",
                       "controlled under the U.S. Export Regulations"), "a.pdf")
    assert ("technical data controlled under the U.S. Export Regulations", ACROSS, "1;2") in result.marked


def test_markings_on_single_pages_are_not_repeated(check):
    result = check(pdf("ITAR", f"{MARKING}\nITAR", "ITAR"), "a.pdf")
    assert {place for _, place, _ in result.marked} == {"page text"}


@pytest.mark.parametrize("before, after", [
    ("We will export", "a figure. Controlled tests followed."), ("NEAR", "EARTH"),
    ("the exports", "controlled"), (HARMLESS, HARMLESS)])
def test_ordinary_page_breaks(check, before, after):
    assert check(pdf(before, after), "a.pdf").status == NOTHING


def test_clearance_across_pages(check):
    result = check(pdf("This document does not contain export", "controlled information."), "a.pdf")
    assert result.status == CLEARED
    assert check(pdf(CLEARANCE, HARMLESS), "a.pdf").status == CLEARED


@needs_tesseract
def test_marking_across_scanned_pages(check):
    from PIL import Image
    pages = [Image.open(io.BytesIO(image(text))) for text in ("page is EXPORT", "CONTROLLED data")]
    out = io.BytesIO()
    pages[0].save(out, "PDF", resolution=150, save_all=True, append_images=pages[1:])
    assert ("export controlled", "page image (OCR), across a page break", "1;2") in check(
        out.getvalue(), "a.pdf").marked
