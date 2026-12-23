"""The optional external programs: Tesseract (OCR) and LibreOffice (conversion)."""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps, ImageSequence

LIBREOFFICE_PLACES = (
    "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    "/usr/lib/libreoffice/program/soffice",
    "/opt/libreoffice/program/soffice",
)
MAX_FRAMES = 50
Image.MAX_IMAGE_PIXELS = 200_000_000

NO_TESSERACT = "image text not checked: Tesseract is not installed"
NO_LIBREOFFICE = "LibreOffice is not installed"


def find_tesseract(path: str | None = None) -> str | None:
    return shutil.which(path or "tesseract")


def find_libreoffice(path: str | None = None) -> str | None:
    if path:
        return shutil.which(path)
    for name in ("soffice", "libreoffice", *LIBREOFFICE_PLACES):
        if found := shutil.which(name):
            return found
    return None


class ToolError(Exception):
    """An external program is missing or failed. The message is safe to report."""


def offline_command(command: list[str]) -> list[str]:
    """Deny network access to a child process, where macOS offers a way to."""
    sandbox = "/usr/bin/sandbox-exec"
    if sys.platform == "darwin" and os.access(sandbox, os.X_OK):
        profile = "(version 1)(allow default)(deny network* (remote ip))"
        return [sandbox, "-p", profile, *command]
    return command


@dataclass
class OcrText:
    text: str = ""
    second_reading: str = ""


class Tools:
    """Runs the external programs. Images already read are remembered."""

    def __init__(self, tesseract: str | None, libreoffice: str | None, temp_dir: str,
                 ocr_all_pages: bool = False, language: str = "eng"):
        self.tesseract = tesseract
        self.libreoffice = libreoffice
        self.temp_dir = temp_dir
        self.ocr_all_pages = ocr_all_pages
        self.language = language
        self._ocr_cache: dict[tuple[bytes, int], OcrText] = {}
        self._has_osd: bool | None = None

    # --- OCR ---------------------------------------------------------------

    def ocr(self, image: Image.Image, dpi: int = 300) -> OcrText:
        if not self.tesseract:
            raise ToolError(NO_TESSERACT)
        image = _flatten(image)
        key = hashlib.sha256(repr(image.size).encode() + image.tobytes()).digest(), dpi
        if key not in self._ocr_cache:
            buffer = io.BytesIO()
            image.save(buffer, "PNG", compress_level=1)
            png = buffer.getvalue()
            # The first mode follows page layout; the second finds scattered text
            # such as labels in figures. With "osd" data both cope with rotated pages.
            first, second = ("1", "12") if self._osd() else ("3", "11")
            self._ocr_cache[key] = OcrText(
                self._run_ocr(png, first, dpi), self._run_ocr(png, second, dpi)
            )
        return self._ocr_cache[key]

    def ocr_file(self, data: bytes) -> list[OcrText]:
        """OCR every frame of an image file."""
        if not self.tesseract:
            raise ToolError(NO_TESSERACT)
        try:
            with Image.open(io.BytesIO(data)) as image:
                frames = getattr(image, "n_frames", 1)
                results = []
                for index, frame in enumerate(ImageSequence.Iterator(image)):
                    if index >= MAX_FRAMES:
                        break
                    if frame.width < 40 or frame.height < 10:
                        continue  # bullets and icons cannot hold a legible marking
                    frame = ImageOps.exif_transpose(frame)  # cameras note how they were held
                    longest = max(frame.size)
                    if longest < 2000:  # Tesseract needs letters about 20 pixels high
                        factor = min(3, 4000 / longest)
                        frame = _flatten(frame).resize(
                            (round(frame.width * factor), round(frame.height * factor)),
                            Image.Resampling.LANCZOS,
                        )
                    results.append(self.ocr(frame))
        except ToolError:
            raise
        except Exception as exc:  # Pillow raises many types for damaged images
            raise ToolError(f"an image could not be read ({type(exc).__name__})") from None
        if frames > MAX_FRAMES:
            raise ToolError(f"an image has more than {MAX_FRAMES} frames")
        return results

    def _osd(self) -> bool:
        if self._has_osd is None:
            try:
                listing = subprocess.run([self.tesseract, "--list-langs"], timeout=60,
                                         capture_output=True, text=True)
                self._has_osd = "osd" in (listing.stdout + listing.stderr).split()
            except (OSError, subprocess.SubprocessError):
                self._has_osd = False
        return self._has_osd

    def _run_ocr(self, png: bytes, mode: str, dpi: int) -> str:
        command = [self.tesseract, "stdin", "stdout", "--psm", mode, "--dpi", str(dpi),
                   "-l", self.language]
        # Some builds use several threads each, which slows down a parallel scan.
        env = {"OMP_THREAD_LIMIT": "1", **os.environ}
        try:
            done = subprocess.run(command, input=png, capture_output=True, timeout=600, env=env)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ToolError(f"Tesseract failed ({type(exc).__name__})") from None
        if done.returncode:
            raise ToolError(f"Tesseract failed (exit code {done.returncode})")
        return done.stdout.decode("utf-8", "replace")

    # --- LibreOffice -------------------------------------------------------

    def convert(self, data: bytes, source_type: str, target_type: str) -> bytes:
        """Convert a private copy of the data. The scanned file is not touched."""
        if not self.libreoffice:
            raise ToolError(NO_LIBREOFFICE)
        with tempfile.TemporaryDirectory(dir=self.temp_dir) as folder:
            work = Path(folder)
            source = work / f"input.{source_type}"
            source.write_bytes(data)
            profile, output = work / "profile", work / "output"
            (profile / "user").mkdir(parents=True)
            (profile / "user" / "registrymodifications.xcu").write_text(_PROFILE)
            output.mkdir()
            command = offline_command([
                self.libreoffice, f"-env:UserInstallation={profile.as_uri()}",
                "--headless", "--norestore", "--nolockcheck", "--nodefault",
                "--nofirststartwizard", "--convert-to", target_type,
                "--outdir", str(output), str(source),
            ])
            dead_proxy = "http://127.0.0.1:9"
            env = {**os.environ, "http_proxy": dead_proxy, "https_proxy": dead_proxy,
                   "HTTP_PROXY": dead_proxy, "HTTPS_PROXY": dead_proxy, "TMPDIR": folder}
            try:
                subprocess.run(command, capture_output=True, timeout=600, env=env, cwd=folder)
            except (OSError, subprocess.SubprocessError) as exc:
                raise ToolError(f"LibreOffice failed ({type(exc).__name__})") from None
            result = output / f"input.{target_type}"
            # LibreOffice reports success even when it could not load the file.
            if not result.is_file() or not result.stat().st_size:
                raise ToolError("LibreOffice could not convert the file")
            return result.read_bytes()


def _flatten(image: Image.Image) -> Image.Image:
    """Greyscale, with transparency placed on a background that contrasts."""
    if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
        rgba = image.convert("RGBA")
        grey, alpha = rgba.convert("L"), rgba.getchannel("A")
        histogram = grey.histogram(alpha.point(lambda a: 255 if a > 127 else 0))
        total = sum(histogram) or 1
        mean = sum(level * n for level, n in enumerate(histogram)) / total
        background = Image.new("L", image.size, 0 if mean > 160 else 255)
        background.paste(grey, mask=alpha)
        return background
    if image.mode.startswith("I;16"):
        return image.convert("I").point(lambda v: v / 256).convert("L")
    return image.convert("L")


def _setting(path: str, name: str, value: str) -> str:
    return (f'<item oor:path="/org.openoffice.{path}"><prop oor:name="{name}" '
            f'oor:op="fuse"><value>{value}</value></prop></item>\n')


# A throw-away LibreOffice profile: no macros, no link updates, no remote content.
_PROFILE = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<oor:items xmlns:oor="http://openoffice.org/2001/registry" '
    'xmlns:xs="http://www.w3.org/2001/XMLSchema" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">\n'
    + _setting("Office.Common/Security/Scripting", "MacroSecurityLevel", "3")
    + _setting("Office.Common/Security/Scripting", "DisableMacrosExecution", "true")
    + _setting("Office.Common/Security/Scripting", "BlockUntrustedRefererLinks", "true")
    + _setting("Office.Common/Security/Scripting", "DisableActiveContent", "true")
    + _setting("Office.Writer/Content/Update", "Link", "0")
    + _setting("Inet/Settings", "ooInetProxyType", "2")
    + _setting("Inet/Settings", "ooInetHTTPProxyName", "127.0.0.1")
    + _setting("Inet/Settings", "ooInetHTTPProxyPort", "9")
    + _setting("Inet/Settings", "ooInetHTTPSProxyName", "127.0.0.1")
    + _setting("Inet/Settings", "ooInetHTTPSProxyPort", "9")
    + "</oor:items>\n"
)
