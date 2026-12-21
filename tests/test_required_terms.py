"""The confirmed default terms and their variants, in every supported format."""

import pytest
from make import HARMLESS, legacy_doc, legacy_ppt, pdf, slides, word

from confluence_marking_scan.patterns import Patterns

FORMATS = [("a.pdf", pdf), ("a.docx", word), ("a.pptx", slides),
           ("a.doc", legacy_doc), ("a.ppt", legacy_ppt)]
TERMS = [
    ("export controlled", "export controlled"),
    ("Export-Controlled", "export controlled"),
    ("export control", "export control(s)"),
    ("EXPORT CONTROLS", "export control(s)"),
    ("export-control", "export control(s)"),
    ("ITAR", "ITAR"),
    ("I.T.A.R.", "ITAR"),
    ("International Traffic in Arms Regulations", "International Traffic in Arms Regulations"),
    ("EAR", "EAR"),
    ("E.A.R.", "EAR"),
    ("Export Administration Regulations", "Export Administration Regulations"),
]


def terms(text, kind="marking"):
    return {h.term for h in Patterns.load().classify(text) if h.kind == kind}


@pytest.mark.parametrize("name, build", FORMATS)
@pytest.mark.parametrize("text, term", TERMS)
def test_every_format(check, name, build, text, term):
    result = check(build(f"{HARMLESS}\nSee {text} here"), name)
    assert result.status == "marked"
    assert {t for t, _, _ in result.marked} == {term}


@pytest.mark.parametrize("text", [
    "ear", "Ear", "year", "early", "YEAR", "EARLY", "HEARING", "e.a.r.", "the left ear.",
    "We export controlling software"])
def test_not_matched(text):
    assert terms(text) == set()


@pytest.mark.parametrize("text", [
    "This file is not subject to export controls.", "This is not subject to the E.A.R."])
def test_cleared(text):
    assert terms(text) == set() and terms(text, "cleared marking")
