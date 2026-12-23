# Changelog

`marking-scan --version` shows the installed version. The number is set in
`confluence_marking_scan/__init__.py`. Small changes raise its last part.

Versions 0.1.1 to 0.1.5 were numbered afterwards: their installed command still says 0.1.0.

## 0.1.9 (2026-12-23)

- Stopping with `kill`, or by closing the terminal window, cleans up as Ctrl-C does.
- `scan` reports files ending in `.part`, which are unfinished downloads, as incompletely checked.

## 0.1.8 (2026-12-23)

- A complete JPEG is kept when the server sends another size than it lists, with a note in the
  manifest. Confluence can change photos when it sends them. Cut-off files are still rejected.

## 0.1.7 (2026-12-23)

- Image files attached on their own are scanned, and photos are turned upright first.
- `scan --types LIST` scans only some file types, such as `images,key`.

## 0.1.6 (2026-12-23)

- `download --only LIST.csv` fetches only the files in a list, such as the failures in a manifest.
- A redirect to a file with "login" in its name is no longer taken for a login page.
- Every change now has a version number and an entry in this file.

## 0.1.5 (2026-12-22)

- Apple Keynote presentations (`.key`) are scanned.

## 0.1.4 (2026-12-22)

- Short chance matches in the data of videos, sounds and unsupported pictures are ignored.
- New status `needs review` for "EAR" found only by text recognition in an image.
- Markings split across two PDF pages are found.

## 0.1.3 (2026-12-21)

- Excel files, macro and template versions of Office files, and `.zip` archives are scanned.
- Office lock files (`~$name.docx`) are listed as such, and unchecked media by type.

## 0.1.2 (2026-12-21)

- Text files are scanned, whatever their name.
- A file is read up to its first marking. `--all-markings` reads it to the end.
- The scan ends with a table of times by file type.

## 0.1.1 (2026-12-21)

- Several files are read at once (`--jobs`).
- A command, `scan` or `download`, always has to be given explicitly.

## 0.1.0 (2026-12-21)

- First version: `scan` for PDF, Word and PowerPoint files, and `download` for a Confluence space.
