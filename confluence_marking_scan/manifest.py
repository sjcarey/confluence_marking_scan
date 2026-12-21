"""The manifest links each downloaded file to its Confluence page and version."""

from __future__ import annotations

import csv
import json
import os
import unicodedata
from pathlib import Path

MANIFEST = "manifest.csv"
STATUS = "download_status.json"
FIELDS = ["file", "page_id", "page_title", "page_type", "attachment_id", "attachment_title",
          "version", "is_current", "size", "media_type", "sha256", "status", "note"]
OK, FAILED = "downloaded", "failed"


class ManifestError(ValueError):
    pass


def path_key(path: str) -> str:
    """macOS may return file names in another Unicode form than was written."""
    return unicodedata.normalize("NFC", path)


def load_manifest(path: Path) -> list[dict]:
    """Rows of a manifest. Only the "file" column is required."""
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            if "file" not in (reader.fieldnames or []):
                raise ManifestError(f"{path} has no 'file' column")
            rows = [{k: v or "" for k, v in r.items() if k is not None} for r in reader]
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise ManifestError(f"cannot read {path} ({type(exc).__name__})") from None
    return [{**dict.fromkeys(FIELDS, ""), **r} for r in rows]


def private_opener(path, flags):
    return os.open(path, flags, 0o600)


def write_manifest(path: Path, rows) -> None:
    temporary = path.with_name(path.name + ".part")
    with open(temporary, "w", newline="", encoding="utf-8", opener=private_opener) as f:
        writer = csv.DictWriter(f, FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    os.replace(temporary, path)


def load_status(folder: Path) -> dict | None:
    try:
        value = json.loads((folder / STATUS).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}


def write_status(folder: Path, status: dict) -> None:
    temporary = folder / (STATUS + ".part")
    with open(temporary, "w", encoding="utf-8", opener=private_opener) as f:
        json.dump(status, f, indent=2)
    os.replace(temporary, folder / STATUS)
