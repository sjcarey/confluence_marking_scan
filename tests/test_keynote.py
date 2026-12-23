"""Keynote presentations, made here in their published structure."""

import gzip
import io
import random
import zipfile

import pytest
from conftest import needs_tesseract
from make import CLEARANCE, HARMLESS, MARKING, image, pdf
from test_archives import archive

MARKED, CLEARED, NOTHING, INCOMPLETE = (
    "marked", "likely cleared", "no marking found", "could not read / incompletely checked")


# --- A small writer for .iwa files ---------------------------------------------

def varint(value):
    out = bytearray()
    while value > 127:
        out.append(value & 127 | 128)
        value >>= 7
    return bytes([*out, value])


def field(number, value):
    if isinstance(value, int):
        return varint(number << 3) + varint(value)
    value = value.encode() if isinstance(value, str) else value
    return varint(number << 3 | 2) + varint(len(value)) + value


def reference(key):
    return field(1, key)


def snappy(data):
    """Literals, and a copy of what was just written where the data repeats."""
    out, position = bytearray(varint(len(data))), 0
    while position < len(data):
        run = 0
        while position and run < 64 and data[position + run : position + run + 1] == data[position - 1 : position]:
            run += 1
        if run >= 4:
            out += bytes([(run - 1) << 2 | 2, 1, 0])
            position += run
            continue
        piece = data[position : position + 5]
        out += bytes([(len(piece) - 1) << 2]) + piece
        position += len(piece)
    return bytes(out)


def iwa(*objects):
    data = b""
    for key, kind, payload in objects:
        header = field(1, key) + field(2, field(1, kind) + field(3, len(payload)))
        data += varint(len(header)) + header + payload
    blocks = [snappy(data[i : i + 65536]) for i in range(0, len(data), 65536)]
    return b"".join(b"\0" + len(b).to_bytes(3, "little") + b for b in blocks)


def storage(text):
    return field(1, 0) + field(2, reference(99)) + field(3, text) + field(10, 1)


def parts(*slides, master=HARMLESS):
    """Slides are numbered from the end, so that names do not give the order."""
    count = len(slides)
    nodes = [(100 + i, 4, field(2, reference(200 + i))) for i in range(count)]
    tree = b"".join(field(2, reference(100 + i)) for i in range(count))
    files = {
        "Index/Document.iwa": iwa((1, 1, field(2, reference(2))), (2, 2, field(3, tree)), *nodes),
        "Index/MasterSlide-9.iwa": iwa((900, 6, b""), (901, 2001, storage(master)))}
    for i, text in enumerate(slides):
        files[f"Index/Slide-{count - i}.iwa"] = iwa((200 + i, 5, field(10, "x y")),
                                                   (300 + i, 2001, storage(text)))
    return files


def key(*slides, extra=None, inner=False, **options):
    files = parts(*slides, **options)
    if inner:  # as in 2013
        files = {"Index.zip": archive(files)}
    return archive({**files, "Metadata/DocumentIdentifier": b"1234", **(extra or {})})


APXL = """<?xml version="1.0"?>
<key:presentation xmlns:key="k" xmlns:sf="s" xmlns:sfa="a"><key:theme><key:master-slide>
<sf:p>{master}</sf:p></key:master-slide></key:theme><key:slide-list>
<key:slide><sf:p>First</sf:p></key:slide><key:slide>{slide}</key:slide></key:slide-list>
</key:presentation>"""


# --- Tests -----------------------------------------------------------------------

@pytest.mark.parametrize("inner", [False, True])
@pytest.mark.parametrize("text, status", [
    (MARKING, MARKED), (CLEARANCE, CLEARED), (HARMLESS, NOTHING), ("LINEAR", NOTHING)])
def test_status(check, text, status, inner):
    result = check(key(HARMLESS, text, inner=inner), "a.key")
    assert result.status == status and not result.problems


def test_slide_number_follows_the_presentation_order(check):
    result = check(key(HARMLESS, HARMLESS, MARKING), "a.key")
    assert result.marked == {("export controlled", "slide", "3")}


def test_master_has_no_number(check):
    assert check(key(HARMLESS, master="ITAR"), "a.key").marked == {("ITAR", "slide master", "")}


@pytest.mark.parametrize("length", [4, *range(40, 130, 7), 300, 70_000])
def test_the_length_before_a_text_is_not_part_of_it(check, length):
    """The byte for a length of 65 is an "A", which would hide the word after it."""
    text = "ITAR " + "word " * (length // 5) + "end"
    assert check(key(text), "a.key").status == MARKED


def test_unknown_order_gives_no_number(check):
    files = parts(MARKING)
    files["Index/Document.iwa"] = iwa((1, 1, field(7, "something new")))
    assert check(archive(files), "a.key").marked == {("export controlled", "slide", "")}


@needs_tesseract
def test_picture_and_pdf(check):
    result = check(key(HARMLESS, extra={"Data/a.png": image(MARKING)}), "a.key")
    assert result.places == {"image (OCR)"}
    result = check(key(HARMLESS, extra={"Data/a.pdf": pdf(MARKING)}), "a.key")
    assert result.places == {"embedded document: page text 1"}


def test_movie_is_not_checked(check):
    result = check(key(HARMLESS, extra={"Data/a.mov": random.Random(1).randbytes(999)}), "a.key")
    assert result.status == INCOMPLETE and ".mov" in result.problems


def test_password(check):
    result = check(key(HARMLESS, extra={".iwpv2": b"x"}), "a.key")
    assert result.status == INCOMPLETE and "password" in result.problems


@pytest.mark.parametrize("change", [
    lambda files: files.update({"Index/Slide-1.iwa": b"\0\5\0\0abcde"}),
    lambda files: files.update({"Index/Slide-1.iwa": files["Index/Slide-1.iwa"][:-3]}),
    lambda files: files.update({"Index/Slide-1.iwa": random.Random(2).randbytes(500)}),
    lambda files: files.pop("Index/Slide-1.iwa"),
    lambda files: files.clear()])
def test_damaged_is_never_clean(check, change):
    files = parts(HARMLESS)
    change(files)
    assert check(archive(files), "a.key").status == INCOMPLETE
    assert check(archive({"x.txt": b"hello"}), "a.key").status == INCOMPLETE
    assert check(b"", "a.key").status == INCOMPLETE
    assert check(random.Random(1).randbytes(999), "a.key").status == INCOMPLETE


def test_cryptographic_key_is_text(check):
    text = b"-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQ\n-----END PRIVATE KEY-----\n"
    assert check(text, "server.key").status == NOTHING


@pytest.mark.parametrize("name, pack", [("index.apxl", bytes), ("index.apxl.gz", gzip.compress)])
def test_before_2013(check, name, pack):
    def build(slide=HARMLESS, master=HARMLESS):
        xml = APXL.format(slide=f"<sf:p>{slide}</sf:p>", master=master)
        return archive({name: pack(xml.encode())})
    assert check(build(), "a.key").status == NOTHING
    assert check(build("EX<sf:span>PORT</sf:span> CONTROLLED"), "a.key").marked == {
        ("export controlled", "slide", "2")}
    assert check(build('EXPORT<sf:br/>CONTROLLED'), "a.key").status == MARKED
    assert check(build('x</sf:p><sf:ct sfa:s="ITAR"/><sf:p>'), "a.key").status == MARKED
    assert check(build(master="ITAR"), "a.key").marked == {("ITAR", "slide master", "")}
    assert check(archive({name: pack(b"<presentation><slide-list>")}), "a.key").status == INCOMPLETE


def test_in_an_archive(check):
    result = check(archive({"talk.key": key(HARMLESS, MARKING)}), "a.zip")
    assert result.places == {"talk.key: slide 2"}


def test_folder(tmp_path, run_scan):
    for name, text in (("clean.key", HARMLESS), ("marked.key", MARKING)):
        for part, data in parts(text).items():
            path = tmp_path / "f" / name / part
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    old = tmp_path / "f" / "old.key" / "index.apxl.gz"
    old.parent.mkdir()
    old.write_bytes(gzip.compress(APXL.format(slide="<sf:p>ITAR</sf:p>", master="").encode()))
    _, rows = run_scan(tmp_path / "f")
    assert {r["file"] for r in rows if r["status"] == MARKED} == {
        "marked.key/Index/Slide-1.iwa", "old.key/index.apxl.gz"}
    assert {r["status"] for r in rows} == {MARKED, NOTHING}


def test_zipped_folder(check):
    files = {f"talk.key/{name}": data for name, data in parts(MARKING).items()}
    assert check(archive(files), "a.zip").status == MARKED
    files = {f"talk.key/{name}": data for name, data in parts(HARMLESS).items()}
    assert check(archive(files), "a.zip").status == NOTHING
