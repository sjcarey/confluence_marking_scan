"""Image files that are attached on their own, and scans of chosen file types."""

import csv
import io

import pytest
from conftest import needs_tesseract
from make import CLEARANCE, HARMLESS, MARKING, image, pdf, word
from PIL import Image
from test_false_matches import terms

from confluence_marking_scan import cli

MARKED, REVIEW, CLEARED, NOTHING, INCOMPLETE = (
    "marked", "needs review", "likely cleared", "no marking found",
    "could not read / incompletely checked")


@needs_tesseract
@pytest.mark.parametrize("name, kind", [
    ("a.png", "PNG"), ("a.JPG", "JPEG"), ("a.jpeg", "JPEG"), ("a.tif", "TIFF"), ("a.gif", "GIF"),
    ("a.bmp", "BMP"), ("a.webp", "WEBP")])
def test_image_types(check, name, kind):
    result = check(image(MARKING, kind=kind), name)
    assert result.marked == {("export controlled", "image (OCR)", "")}
    assert check(image("Dark current", kind=kind), name).status == NOTHING


@needs_tesseract
def test_statuses(check):
    assert check(image("contains no ITAR data"), "a.png").status == CLEARED
    result = check(image("N EAR EARTH"), "a.png")
    assert result.status == REVIEW and terms(result, "possible marking")


@needs_tesseract
@pytest.mark.parametrize("angle, orientation", [(90, 6), (180, 3), (270, 8)])
def test_photo_taken_sideways(check, angle, orientation):
    turned = Image.Exif()
    turned[0x0112] = orientation
    out = io.BytesIO()
    Image.open(io.BytesIO(image(MARKING, angle=angle))).save(out, "JPEG", exif=turned)
    assert check(out.getvalue(), "a.jpg").status == MARKED


@needs_tesseract
def test_second_page_of_a_tiff(check):
    pages = [Image.open(io.BytesIO(image(text))) for text in ("Dark current", MARKING)]
    out = io.BytesIO()
    pages[0].save(out, "TIFF", save_all=True, append_images=pages[1:])
    assert check(out.getvalue(), "a.tiff").status == MARKED


def test_text_beside_the_picture(check):
    picture = Image.new("RGB", (300, 300), "white")
    properties = Image.Exif()
    properties[0x8298] = "Export controlled drawing"  # copyright
    out = io.BytesIO()
    picture.save(out, "JPEG", exif=properties)
    assert check(out.getvalue(), "a.jpg", tesseract=None).places == {"image properties"}


@pytest.mark.parametrize("data", [b"", b"\xff\xd8\xff nothing", b"<html>login</html>",
                                  image(HARMLESS)[:400]])
def test_damaged_image_is_never_clean(check, data):
    assert check(data, "a.jpg").status == INCOMPLETE


def test_without_tesseract(check):
    result = check(image(HARMLESS), "a.png", tesseract=None)
    assert result.status == INCOMPLETE and "Tesseract" in result.problems


def test_document_with_the_name_of_an_image(check):
    assert check(pdf(MARKING), "a.png").places == {"page text"}


@pytest.fixture
def mixed(tmp_path):
    root = tmp_path / "f"
    root.mkdir()
    (root / "a.PNG").write_bytes(image(CLEARANCE))
    (root / "b.docx").write_bytes(word(MARKING))
    (root / "c.pdf").write_bytes(pdf(HARMLESS))
    (root / "d.mov").write_bytes(b"\0\1\2")
    return root


@pytest.mark.parametrize("types, expected, left_out", [
    ("images", {"a.PNG"}, 3), ("images, .PDF", {"a.PNG", "c.pdf"}, 2), ("mov", {"d.mov"}, 3),
    ("key", set(), 4)])
def test_chosen_types(mixed, run_scan, capsys, types, expected, left_out):
    _, rows = run_scan(mixed, "--types", types)
    assert {r["file"] for r in rows} == expected
    assert f"{left_out} files of other types were left out" in capsys.readouterr().out


def test_chosen_types_keep_failed_downloads_of_these_types(mixed, run_scan):
    fields = ["file", "page_id", "attachment_title", "attachment_id", "version", "status", "note"]
    with open(mixed / "manifest.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, fields)
        writer.writeheader()
        for title in ("x.jpg", "y.docx"):
            writer.writerow({"page_id": "1", "attachment_title": title, "status": "failed",
                             "note": "HTTP status 403"})
    _, rows = run_scan(mixed, "--types", "images")
    assert {r["file"]: r["status"] for r in rows if r["file"] != "a.PNG"} == {"x.jpg": INCOMPLETE}


@pytest.mark.parametrize("types", ["", "a/b", "images,,pdf"])
def test_unusable_types(mixed, types):
    with pytest.raises(SystemExit) as stop:
        cli.main(["scan", str(mixed), "--types", types])
    assert stop.value.code == 2
