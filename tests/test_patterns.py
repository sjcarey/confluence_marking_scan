import pytest

from confluence_marking_scan.patterns import DEFAULT_PATTERNS, PatternError, Patterns

P = Patterns.load()


def terms(text, kind="marking"):
    return {hit.term for hit in P.classify(text) if hit.kind == kind}


@pytest.mark.parametrize(
    "text, term",
    [
        ("EXPORT CONTROLLED", "export controlled"),
        ("Export-Controlled information", "export controlled"),
        ("export\n   controlled", "export controlled"),
        ("export con-\ntrolled", "export controlled"),
        ("export con\u00adtrolled", "export controlled"),
        ("export con\ufffe\ntrolled", "export controlled"),
        ("E X P O R T   C O N T R O L L E D", "export controlled"),
        ("EXPORT\u00a0CONTROLLED", "export controlled"),
        ("EXPORT_CONTROLLED_v2", "export controlled"),
        ("thisisexportcontrolleddata", "export controlled"),
        ("WARNING - Export control laws apply", "export control warning/notice"),
        ("subject to U.S. export controls", "subject to export control"),
        ("ITAR", "ITAR"),
        ("itar-restricted", "ITAR"),
        ("ITAR_drawing", "ITAR"),
        ("I.T.A.R.", "ITAR"),
        ("International Traffic\nin Arms Regulations", "International Traffic in Arms Regulations"),
        ("subject to the EAR.", "EAR"),
        ("(EAR)", "EAR"),
        ("EAR99", "EAR99"),
        ("ECCN 9A515", "ECCN"),
        ("USML Category XV", "USML"),
        ("U.S. Munitions List", "United States Munitions List"),
        ("22 CFR 120-130", "22 CFR 120-130"),
        ("22 C.F.R. \u00a7\u00a7 120\u2013130", "22 CFR 120-130"),
        ("22 CFR Parts 120 through 130", "22 CFR 120-130"),
        ("Title 22, Code of Federal Regulations, Part 125.4", "22 CFR 120-130"),
        ("15 CFR 730-774", "15 CFR 730-774"),
        ("15 CFR\nPart 734", "15 CFR 730-774"),
        ("CUI//SP-EXPT", "CUI//SP-EXPT"),
        ("CUI // SP\u2011EXPT // NOFORN", "CUI//SP-EXPT"),
        ("CUI//SP-PRVCY/SP-EXPT", "CUI//SP-EXPT"),
    ],
)
def test_markings_match(text, term):
    assert term in terms(text)


@pytest.mark.parametrize(
    "text",
    [
        "The ear hears; Ear canal; near, year, EARTH, LINEAR, EARLY, BEAR",
        "EAR PROTECTION REQUIRED",
        "EAR-PLUGS",
        "guitar sitar",
        "22 CFR 1200, 22 CFR 131, 122 CFR 120, 15 CFR 729, 15 CFR 775",
        "CUI//SP-PRVCY",
        "export of controlled vocabulary",
        "We exported the figures. Controlled tests followed.",
    ],
)
def test_ordinary_text_does_not_match(text):
    assert terms(text) == set()


@pytest.mark.parametrize(
    "text",
    [
        "This document does not contain export controlled information.",
        "does not contain\nany export-controlled technical data",
        "reviewed and determined not to contain export controlled information",
        "Contains no ITAR or EAR data",
        "This document is not export controlled.",
        "This is not subject to the ITAR (22 CFR 120-130) or the EAR (15 CFR 730-774).",
        "Non-export controlled",
        "does not contain information controlled under ITAR, EAR, or USML.",
        "No export controlled information.",
        "does not contain ITAR/EAR data and may be released",
    ],
)
def test_clearance_statements(text):
    assert terms(text) == set()
    assert terms(text, "clearance statement")
    assert terms(text, "cleared marking")


@pytest.mark.parametrize(
    "text",
    [
        "This does not contain export controlled information. ITAR",
        "does not contain export controlled information\nITAR",
        "does not contain export controlled information except in section 3",
        "This is not subject to the ITAR but is subject to the EAR",
        "Verify that this file does not contain export controlled information",
        "It is unknown whether this file does not contain ITAR data",
        "\u2610 This document does not contain export controlled information",
        "Do not release export controlled information",
        "No export controlled information may be posted here",
        "This is not ITAR and is subject to the EAR",
        "Not for release. Export controlled.",
    ],
)
def test_real_marking_survives_clearance_wording(text):
    assert terms(text)


def test_custom_file(tmp_path):
    path = tmp_path / "p.toml"
    path.write_text('[[marking]]\nname = "house"\nphrase = "Company Restricted"\n')
    custom = Patterns.load(path)
    assert {h.term for h in custom.classify("COMPANY  restricted, ITAR")} == {"house"}


@pytest.mark.parametrize(
    "body",
    [
        "",
        "not toml",
        '[[marking]]\nname = "x"',
        '[[marking]]\nname = "x"\nregex = "("',
        '[[marking]]\nname = "x"\nregex = "a*"',
        '[[marking]]\nname = "x"\nphrase = "a"\ncase_senstive = true',
        '[[markings]]\nname = "x"\nphrase = "a"',
    ],
)
def test_bad_files_are_rejected(tmp_path, body):
    path = tmp_path / "p.toml"
    path.write_text(body)
    with pytest.raises(PatternError):
        Patterns.load(path)


def test_default_file_exists():
    assert DEFAULT_PATTERNS.is_file()
