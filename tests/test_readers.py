"""Each format, each place text can hide in, and each status."""

import io
import re
import socket
import subprocess
import sys

import docx
import pypdf
import pytest
from conftest import needs_libreoffice, needs_tesseract, needs_textutil
from docx.shared import Inches as DocxInches
from make import (CLEARANCE, HARMLESS, MARKING, edit_zip, image, legacy_doc, legacy_ppt, ole, pdf,
                  slides, word)
from pptx.util import Inches

from confluence_marking_scan.external import find_libreoffice

MARKED, CLEARED, NOTHING, INCOMPLETE = (
    "marked", "likely cleared", "no marking found", "could not read / incompletely checked")
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'

BUILDERS = [(".docx", word), (".pptx", slides), (".pdf", pdf)]


@pytest.mark.parametrize("extension, build", BUILDERS)
@pytest.mark.parametrize("text, status", [
    (MARKING, MARKED), (CLEARANCE, CLEARED), (HARMLESS, NOTHING),
    (f"{CLEARANCE}\nITAR", MARKED), (f"{MARKING}\n{CLEARANCE}", MARKED)])
def test_status(check, extension, build, text, status):
    result = check(build(text + "\n" + HARMLESS), "a" + extension)
    assert (result.status, result.problems) == (status, "")


# --- Word ------------------------------------------------------------------

def _header(d): d.sections[0].header.paragraphs[0].text = MARKING
def _footer(d): d.sections[0].footer.paragraphs[0].text = MARKING
def _table(d): d.add_table(1, 1).cell(0, 0).text = MARKING
def _property(d): d.core_properties.keywords = MARKING
def _comment(d): d.add_comment(d.paragraphs[0].runs, text=MARKING)


def _split_runs(d):
    p = d.add_paragraph()
    for piece in ("EXP", "ORT CON", "TROLLED"):
        p.add_run(piece).bold = piece == "ORT CON"


def _capitals(d):
    d.add_paragraph("subject to the ").add_run("ear").font.all_caps = True


@pytest.mark.parametrize("change, place", [
    (_header, "header"), (_footer, "footer"), (_table, "body"), (_property, "document properties"),
    (_comment, "comments"), (_split_runs, "body"), (_capitals, "body")])
def test_word_places(check, change, place):
    result = check(word(change=change), "a.docx")
    assert result.places == {place}


def _into_body(xml):
    return {"word/document.xml": lambda part: part.replace(b"<w:body>", b"<w:body>" + xml, 1)}


@pytest.mark.parametrize("changes, place", [
    ({"word/footnotes.xml": f"<w:footnotes {W}><w:footnote><w:p><w:r><w:t>{MARKING}</w:t></w:r>"
                            f"</w:p></w:footnote></w:footnotes>".encode()}, "footnotes/endnotes"),
    (_into_body(b"<w:p><w:r><w:t>EXPORT </w:t></w:r><w:r><w:pict><w:txbxContent><w:p><w:r>"
                b"<w:t>ITAR</w:t></w:r></w:p></w:txbxContent></w:pict></w:r><w:r>"
                b"<w:t>CONTROLLED</w:t></w:r></w:p>"), "body"),
    (_into_body(b"<w:p><w:r><w:pict><v:shape xmlns:v='urn:schemas-microsoft-com:vml'>"
                b"<v:textpath string='ITAR'/></v:shape></w:pict></w:r></w:p>"), "body"),
    (_into_body(b"<w:p><w:del><w:r><w:delText>ITAR</w:delText></w:r></w:del></w:p>"), "body"),
    ({"docProps/custom.xml": b"<Properties><property name='x'><lpwstr>ITAR</lpwstr></property>"
                             b"</Properties>"}, "document properties"),
    ({"word/charts/chart1.xml": b"<c><v>ITAR</v></c>"}, "chart or diagram")])
def test_word_unusual_places(check, changes, place):
    result = check(edit_zip(word(), changes), "a.docx")
    assert result.places == {place}


def test_text_box_does_not_split_the_paragraph_around_it(check):
    xml = (b"<w:p><w:r><w:t>EXPORT </w:t></w:r><w:r><w:txbxContent><w:p><w:r><w:t>ITAR</w:t></w:r>"
           b"</w:p></w:txbxContent></w:r><w:r><w:t>CONTROLLED</w:t></w:r></w:p>")
    result = check(edit_zip(word(), _into_body(xml)), "a.docx")
    assert {term for term, _, _ in result.marked} == {"ITAR", "export controlled"}


def test_embedded_document(check):
    data = edit_zip(word(), {"word/embeddings/inner.docx": word(MARKING)})
    assert check(data, "a.docx").places == {"embedded document: body"}


def test_unknown_embedded_item_is_incomplete(check):
    data = edit_zip(word(), {"word/media/film.mp4": b"\0" * 100})
    assert check(data, "a.docx").status == INCOMPLETE


# --- PowerPoint ------------------------------------------------------------

def _notes(d): d.slides[1].notes_slide.notes_text_frame.text = MARKING


def _on_master(d):
    d.slide_masters[0].placeholders[0].text_frame.text = MARKING


def _on_layout(d):
    d.slide_layouts[0].placeholders[0].text_frame.text = MARKING


def _slide_table(d):
    shape = d.slides[1].shapes.add_table(1, 1, Inches(1), Inches(3), Inches(3), Inches(1))
    shape.table.cell(0, 0).text = MARKING


def _alt_text(d):
    d.slides[1].shapes[0]._element.nvSpPr.cNvPr.set("descr", MARKING)


@pytest.mark.parametrize("change, place, number", [
    (_notes, "speaker notes", "2"), (_on_master, "slide master", ""),
    (_on_layout, "slide layout", ""), (_slide_table, "slide", "2"), (_alt_text, "slide", "2")])
def test_powerpoint_places(check, change, place, number):
    result = check(slides(HARMLESS, HARMLESS, change=change), "a.pptx")
    assert result.marked == {("export controlled", place, number)}


def test_slide_numbers_follow_the_presentation_order(check):
    def reorder(deck):
        ids = deck.slides._sldIdLst
        ids.insert(0, ids[2])
    result = check(slides(HARMLESS, HARMLESS, MARKING, change=reorder), "a.pptx")
    assert result.marked == {("export controlled", "slide", "1")}


# --- PDF -------------------------------------------------------------------

def test_pdf_page_number(check):
    assert check(pdf(HARMLESS, MARKING), "a.pdf").marked == {
        ("export controlled", "page text", "2")}


@pytest.mark.parametrize("options, place", [
    ({"title": MARKING}, "document properties"), ({"note": MARKING}, "annotation"),
    ({"outline": MARKING}, "bookmarks")])
def test_pdf_places(check, options, place):
    assert place in check(pdf(HARMLESS, **options), "a.pdf").places


def test_pdf_attachment_and_form_field(check):
    writer = pypdf.PdfWriter(io.BytesIO(pdf(HARMLESS)))
    writer.add_attachment("inner.docx", word(MARKING))
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, TextStringObject
    field = writer._add_object(DictionaryObject({
        NameObject("/T"): TextStringObject("box"), NameObject("/V"): TextStringObject("ITAR")}))
    writer.root_object[NameObject("/AcroForm")] = DictionaryObject({
        NameObject("/Fields"): ArrayObject([field])})
    out = io.BytesIO()
    writer.write(out)
    assert check(out.getvalue(), "a.pdf").places == {"attached file: body", "form fields"}


# --- Password-protected and damaged files ------------------------------------

def _encrypted_pdf(user, owner="owner"):
    writer = pypdf.PdfWriter(io.BytesIO(pdf(MARKING)))
    writer.encrypt(user, owner, algorithm="AES-256")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.mark.parametrize("name, build", [
    ("a.pdf", lambda: _encrypted_pdf("secret")),
    ("a.docx", lambda: ole({"EncryptedPackage": b"x", "EncryptionInfo": b"x"})),
    ("a.pptx", lambda: ole({"EncryptedPackage": b"x", "EncryptionInfo": b"x"})),
    ("a.doc", lambda: legacy_doc(encrypted=True)),
    ("a.ppt", lambda: ole({"PowerPoint Document": b"x", "EncryptedSummary": b"x"}))])
def test_password_protected(check, name, build):
    result = check(build(), name)
    assert (result.status, result.problems) == (INCOMPLETE, "password-protected")


def test_pdf_with_only_an_owner_password_is_readable(check):
    assert check(_encrypted_pdf(""), "a.pdf").status == MARKED


@pytest.mark.parametrize("extension", [".pdf", ".doc", ".docx", ".ppt", ".pptx"])
@pytest.mark.parametrize("data", [b"", b"garbage", b"PK\x03\x04 broken", b"%PDF-1.4 broken",
                                  b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 broken"])
def test_corrupt(check, extension, data):
    assert check(data, "a" + extension).status == INCOMPLETE


def test_truncated_files(check):
    for name, data in (("a.pdf", pdf(HARMLESS, HARMLESS)), ("a.docx", word()), ("a.pptx", slides(HARMLESS))):
        assert check(data[: len(data) * 3 // 4], name).status == INCOMPLETE


def test_damaged_part_inside_a_word_file(check):
    data = edit_zip(word(), {"word/header9.xml": b"<w:hdr><broken"})
    assert check(data, "a.docx").status == INCOMPLETE


def test_wrong_extension(check):
    assert check(word(MARKING), "a.doc").places == {"body"}
    assert check(pdf(MARKING), "a.docx").places == {"page text"}


def test_marking_in_file_name(check):
    assert check(word(), "ITAR_plan.docx").places == {"file name"}


# --- OCR ---------------------------------------------------------------------

def _picture(data):
    return lambda d: d.add_picture(io.BytesIO(data), width=DocxInches(5))


@needs_tesseract
def test_ocr_scanned_pdf(check):
    result = check(pdf(HARMLESS, "", picture=image(MARKING)), "a.pdf")
    assert result.marked == {("export controlled", "page image (OCR)", "2")}


@needs_tesseract
def test_ocr_sideways_scan(check):
    lines = "\n".join(["The quick brown fox jumps over"] * 6 + [MARKING])
    picture = image(lines, (1000, 700), angle=90)
    out = io.BytesIO()
    from PIL import Image
    Image.open(io.BytesIO(picture)).save(out, "PDF", resolution=150)
    assert check(out.getvalue(), "a.pdf").places == {"page image (OCR)"}


@needs_tesseract
def test_ocr_clearance_and_text_layer_do_not_mix(check):
    result = check(pdf(CLEARANCE, picture=image("Institute logo")), "a.pdf")
    assert result.status == CLEARED
    result = check(pdf(CLEARANCE, picture=image(MARKING)), "a.pdf")
    assert result.places == {"page image (OCR)"}


@needs_tesseract
def test_ocr_clearance_in_a_scan(check):
    lines = "This document does not contain\nexport controlled information."
    assert check(pdf("", picture=image(lines, (1000, 200))), "a.pdf").status == CLEARED


@needs_tesseract
@pytest.mark.parametrize("kind", ["PNG", "JPEG", "TIFF", "GIF", "BMP"])
def test_ocr_word_picture(check, kind):
    result = check(word(change=_picture(image(MARKING, kind=kind))), "a.docx")
    assert result.places == {"image (OCR)"}


@needs_tesseract
def test_ocr_slide_picture_has_a_slide_number(check):
    def change(deck):
        deck.slides[1].shapes.add_picture(io.BytesIO(image(MARKING)), 0, 0)
    result = check(slides(HARMLESS, HARMLESS, change=change), "a.pptx")
    assert result.marked == {("export controlled", "image (OCR)", "2")}


@needs_tesseract
def test_ocr_white_text_on_transparent_background(check):
    from PIL import Image, ImageDraw, ImageFont
    picture = Image.new("RGBA", (1000, 200), (0, 0, 0, 0))
    ImageDraw.Draw(picture).text((40, 60), MARKING, fill="white", font=ImageFont.load_default(56))
    out = io.BytesIO()
    picture.save(out, "PNG")
    assert check(word(change=_picture(out.getvalue())), "a.docx").status == MARKED


def test_pdf_stamp_annotation_is_seen(check):
    """The text of a stamp may exist only in its drawn appearance."""
    from pypdf.generic import (ArrayObject, DecodedStreamObject, DictionaryObject, FloatObject,
                               NameObject)
    writer = pypdf.PdfWriter(io.BytesIO(pdf(HARMLESS)))
    look = DecodedStreamObject()
    look.set_data(b"BT /F 30 Tf 10 20 Td (EXPORT CONTROLLED) Tj ET")
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    box = ArrayObject([FloatObject(n) for n in (0, 0, 400, 60)])
    look.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Form"),
                 NameObject("/BBox"): box, NameObject("/Resources"): DictionaryObject({
                     NameObject("/Font"): DictionaryObject({NameObject("/F"): font})})})
    writer.pages[0][NameObject("/Annots")] = ArrayObject([writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Stamp"),
        NameObject("/Rect"): ArrayObject([FloatObject(n) for n in (72, 300, 472, 360)]),
        NameObject("/AP"): DictionaryObject({NameObject("/N"): writer._add_object(look)})}))])
    out = io.BytesIO()
    writer.write(out)
    assert check(out.getvalue(), "a.pdf", tesseract=None).status == INCOMPLETE
    from confluence_marking_scan.external import find_tesseract
    if find_tesseract():
        assert check(out.getvalue(), "a.pdf").places == {"page image (OCR)"}


@pytest.mark.parametrize("name, data", [
    ("a.pdf", pdf(HARMLESS, picture=image("x"))),
    ("a.docx", word(change=_picture(image("x"))))])
def test_without_tesseract_images_are_incomplete(check, name, data):
    result = check(data, name, tesseract=None)
    assert result.status == INCOMPLETE
    assert "Tesseract is not installed" in result.problems


def test_failing_tesseract_is_incomplete(check):
    result = check(word(change=_picture(image("x"))), "a.docx", tesseract="/usr/bin/false")
    assert result.status == INCOMPLETE


# --- Legacy .doc and .ppt ------------------------------------------------------

@pytest.mark.parametrize("name, build", [("a.doc", legacy_doc), ("a.ppt", legacy_ppt)])
def test_legacy_without_libreoffice(check, name, build):
    result = check(build(), name)
    assert result.status == INCOMPLETE
    assert "LibreOffice is not installed" in result.problems
    assert check(build(CLEARANCE), name).status == INCOMPLETE
    assert check(build(MARKING), name).status == MARKED


@pytest.mark.parametrize("name, build, convert", [
    ("a.doc", legacy_doc, word), ("a.ppt", legacy_ppt, slides)])
@pytest.mark.parametrize("text, status", [
    (MARKING, MARKED), (CLEARANCE, CLEARED), (HARMLESS, NOTHING)])
def test_legacy_with_stand_in_converter(check, fake_libreoffice, name, build, convert, text, status):
    result = check(build(text), name, libreoffice=fake_libreoffice(convert(text)))
    assert (result.status, result.problems) == (status, "")
    assert "raw text of legacy file" not in result.places


def test_failed_conversion_is_incomplete(check):
    assert check(legacy_doc(), "a.doc", libreoffice="/usr/bin/true").status == INCOMPLETE


@pytest.mark.skipif(sys.platform != "darwin", reason="uses the macOS sandbox")
def test_converter_has_no_network(check, fake_libreoffice):
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        connect = f"import socket; socket.create_connection(('127.0.0.1', {port}), 5)"
        program = fake_libreoffice(word(), extra=connect)
        # Without the sandbox the stand-in would succeed; inside, it must fail.
        subprocess.run([sys.executable, "-c", connect], check=True)
        assert check(legacy_doc(), "a.doc", libreoffice=program).status == INCOMPLETE


@needs_textutil
@pytest.mark.parametrize("text, status", [(MARKING, MARKED), (HARMLESS, INCOMPLETE)])
def test_real_binary_doc_without_libreoffice(check, tmp_path, text, status):
    """macOS can write the genuine binary format."""
    source, target = tmp_path / "s.txt", tmp_path / "t.doc"
    source.write_text(text)
    subprocess.run(["textutil", "-convert", "doc", "-output", target, source], check=True)
    assert target.read_bytes().startswith(b"\xd0\xcf\x11\xe0")
    assert check(target.read_bytes(), "a.doc").status == status


@needs_libreoffice
@pytest.mark.parametrize("extension, build", [("doc", word), ("ppt", slides)])
@pytest.mark.parametrize("text, status", [
    (MARKING, MARKED), (CLEARANCE, CLEARED), (HARMLESS, NOTHING)])
def test_legacy_with_real_libreoffice(check, tmp_path, extension, build, text, status):
    source = tmp_path / f"s.{extension}x"
    source.write_bytes(build(text))
    subprocess.run([find_libreoffice(), f"-env:UserInstallation={(tmp_path / 'lo').as_uri()}",
                    "--headless", "--convert-to", extension, "--outdir", tmp_path, source], check=True)
    result = check((tmp_path / f"s.{extension}").read_bytes(), f"a.{extension}",
                   libreoffice=find_libreoffice())
    assert (result.status, result.problems) == (status, "")
