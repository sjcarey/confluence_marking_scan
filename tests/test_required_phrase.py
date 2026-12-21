"""The organization's required marking phrase, in every supported format."""

import subprocess

import pytest
from conftest import needs_libreoffice, needs_tesseract, needs_textutil
from make import HARMLESS, image, legacy_doc, legacy_ppt, pdf, slides, word

from confluence_marking_scan.external import find_libreoffice
from confluence_marking_scan.patterns import Patterns

FULL = "The technical data in this document is controlled under the U.S. Export Regulations"
CORE = "controlled under the U.S. Export Regulations"
FULL_NAME = "technical data controlled under the U.S. Export Regulations"
CORE_NAME = "controlled under the U.S. Export Regulations"

VARIANTS = [
    FULL, FULL.upper(), FULL.lower(), FULL + ".",
    FULL.replace("U.S.", "US"), FULL.replace("U.S.", "U. S."), FULL.replace("U.S.", "U.S"),
    FULL.replace(" ", "   "), FULL.replace(" ", "\n"), FULL.replace("U.S. ", "U.\nS.\n"),
    FULL.replace("Regulations", "Regu-\nlations"),
]
FORMATS = [("a.pdf", pdf), ("a.docx", word), ("a.pptx", slides),
           ("a.doc", legacy_doc), ("a.ppt", legacy_ppt)]


def terms(text):
    return {h.term for h in Patterns.load().classify(text) if h.kind == "marking"}


@pytest.mark.parametrize("text", VARIANTS)
def test_variants(text):
    assert terms(text) == {FULL_NAME, CORE_NAME}


@pytest.mark.parametrize("text", [
    FULL.replace("document", "presentation"), "Data " + CORE, "CONTROLLED UNDER THE US EXPORT REGULATIONS"])
def test_changed_wording_matches_the_core(text):
    assert terms(text) == {CORE_NAME}


@pytest.mark.parametrize("text", [
    "The technical data in this document is under review",
    "controlled under the U.S. Import Regulations", "Export regulations apply to us"])
def test_similar_text_does_not_match(text):
    assert terms(text) == set()


def test_negated_phrase_is_not_a_marking():
    assert terms(FULL.replace("is controlled", "is not controlled")) == set()


def test_punctuation_is_optional_only_where_the_phrase_has_it(tmp_path):
    path = tmp_path / "p.toml"
    path.write_text('[[marking]]\nname = "a"\nphrase = "U.S. only"\n'
                    '[[marking]]\nname = "b"\nphrase = "restricted transfer"\n')
    patterns = Patterns.load(path)
    assert all(patterns.classify(t) for t in ("US only", "U. S. Only", "u.s. only"))
    assert not any(patterns.classify(t) for t in ("bus only", "USonly", "restricted. Transfer"))


@pytest.mark.parametrize("name, build", FORMATS)
@pytest.mark.parametrize("text", [
    FULL, FULL.upper().replace("U.S.", "US"), FULL.replace("this document is ", "this presentation is\n"),
    FULL.replace("U.S.", "U. S.").replace("the ", "the  ")])
def test_every_format_is_marked(check, name, build, text):
    result = check(build(f"{HARMLESS}\n{text}"), name)
    assert result.status == "marked"
    assert CORE_NAME in {term for term, _, _ in result.marked}


@pytest.mark.parametrize("name, build, convert", [
    ("a.doc", legacy_doc, word), ("a.ppt", legacy_ppt, slides)])
def test_converted_legacy_file(check, fake_libreoffice, name, build, convert):
    """The phrase only in the converted file, so that this path is what finds it."""
    result = check(build(HARMLESS), name, libreoffice=fake_libreoffice(convert(FULL)))
    assert (result.status, result.problems) == ("marked", "")


@needs_textutil
def test_real_binary_doc(check, tmp_path):
    source, target = tmp_path / "s.txt", tmp_path / "t.doc"
    source.write_text(FULL)
    subprocess.run(["textutil", "-convert", "doc", "-output", target, source], check=True)
    assert check(target.read_bytes(), "a.doc").status == "marked"


@needs_libreoffice
@pytest.mark.parametrize("extension, build", [("doc", word), ("ppt", slides)])
def test_real_libreoffice(check, tmp_path, extension, build):
    (tmp_path / f"s.{extension}x").write_bytes(build(FULL))
    subprocess.run([find_libreoffice(), f"-env:UserInstallation={(tmp_path / 'lo').as_uri()}",
                    "--headless", "--convert-to", extension, "--outdir", tmp_path,
                    tmp_path / f"s.{extension}x"], check=True)
    result = check((tmp_path / f"s.{extension}").read_bytes(), f"a.{extension}",
                   libreoffice=find_libreoffice())
    assert (result.status, result.problems) == ("marked", "")


@needs_tesseract
def test_scanned_page(check):
    lines = "The technical data in this document is\ncontrolled under the U.S. Export\nRegulations"
    result = check(pdf("", picture=image(lines, (1200, 300))), "a.pdf")
    assert result.places == {"page image (OCR)"}
