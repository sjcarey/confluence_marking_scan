"""Builders for synthetic files. Nothing here comes from a real document."""

import io
import struct
import zipfile

import docx
import pptx
from PIL import Image, ImageDraw, ImageFont
from pptx.util import Inches
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

HARMLESS = "Synthetic test file about the weather near the ear of a rabbit this year."
MARKING = "EXPORT CONTROLLED"
CLEARANCE = "This document does not contain export controlled information."


def image(text, size=(1000, 200), angle=0, kind="PNG"):
    picture = Image.new("RGB", size, "white")
    ImageDraw.Draw(picture).text((40, 60), text, fill="black", font=ImageFont.load_default(56))
    out = io.BytesIO()
    picture.rotate(angle, expand=True).save(out, kind)
    return out.getvalue()


def pdf(*pages, picture=None, encrypt=None, title=None, note=None, outline=None):
    out = io.BytesIO()
    c = canvas.Canvas(out, pagesize=letter, encrypt=encrypt)
    if title:
        c.setTitle(title)
    for number, text in enumerate(pages):
        c.setFont("Helvetica", 12)
        for i, line in enumerate(text.split("\n")):
            c.drawString(72, 700 - 16 * i, line)
        if picture and number == len(pages) - 1:
            c.drawImage(ImageReader(io.BytesIO(picture)), 72, 300, 450, 90)
        if note and number == 0:
            c.textAnnotation(note, Rect=[100, 100, 200, 200])
        if outline and number == 0:
            c.bookmarkPage("a")
            c.addOutlineEntry(outline, "a")
        c.showPage()
    c.save()
    return out.getvalue()


def saved(document):
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def word(text=HARMLESS, change=None):
    document = docx.Document()
    document.core_properties.comments = ""
    document.add_paragraph(text)
    if change:
        change(document)
    return saved(document)


def slides(*texts, change=None):
    deck = pptx.Presentation()
    for text in texts:
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text_frame.text = text
    if change:
        change(deck)
    return saved(deck)


def edit_zip(data, changes):
    """Replace or add parts of an Office file. A change is bytes or a function."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as old, zipfile.ZipFile(out, "w") as new:
        for name in old.namelist():
            part = old.read(name)
            change = changes.get(name)
            new.writestr(name, change(part) if callable(change) else change or part)
        for name in set(changes) - set(old.namelist()):
            new.writestr(name, changes[name])
    return out.getvalue()


def ole(streams):
    """A minimal OLE2 container, enough to imitate legacy Office files."""
    sector = 512
    end, free = 0xFFFFFFFE, 0xFFFFFFFF
    body, fat, entries = b"", [], []
    for name, data in streams.items():
        data = data.ljust(4096, b"\0")  # smaller streams would need a mini FAT
        size = len(data)
        data = data.ljust(-(-size // sector) * sector, b"\0")
        start, count = len(fat), len(data) // sector
        fat += [*range(start + 1, start + count), end]
        body += data
        entries.append((name, 2, start, size))

    def entry(name, kind, start, size, right=free, child=free):
        raw = name.encode("utf-16-le")
        return (raw.ljust(64, b"\0") + struct.pack("<HBB", len(raw) + 2 if name else 0, kind, 1)
                + struct.pack("<III", free, right, child) + bytes(36)
                + struct.pack("<IQ", start, size))

    directory = entry("Root Entry", 5, end, 0, child=1)
    entries.sort(key=lambda e: (len(e[0]), e[0].upper()))
    for i, (name, kind, start, size) in enumerate(entries, 1):
        directory += entry(name, kind, start, size, right=i + 1 if i < len(entries) else free)
    while len(directory) % sector:
        directory += entry("", 0, 0, 0)
    directory_start = len(fat)
    count = len(directory) // sector
    fat += [*range(directory_start + 1, directory_start + count), end]
    body += directory
    fat_start = len(fat)
    fat.append(0xFFFFFFFD)
    assert len(fat) <= 128, "test file too large for one FAT sector"
    body += struct.pack("<128I", *fat, *[free] * (128 - len(fat)))
    header = (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(16)
              + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + bytes(6)
              + struct.pack("<IIIIIIIII", 0, 1, directory_start, 0, 4096, end, 0, end, 0)
              + struct.pack("<109I", fat_start, *[free] * 108))
    return header + body


def legacy_doc(text=HARMLESS, encrypted=False):
    flags = 0x0100 if encrypted else 0
    return ole({"WordDocument": struct.pack("<HHHHHH", 0xA5EC, 193, 0, 0, 0, flags)
                + bytes(500) + text.encode("cp1252") + b"\r"})


def legacy_ppt(text=HARMLESS):
    return ole({"PowerPoint Document": bytes(64) + text.encode("utf-16-le"),
                "Current User": bytes(12) + struct.pack("<I", 0xE391C05F)})
