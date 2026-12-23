# confluence-marking-scan

A command-line tool that looks for export-control markings, such as "EXPORT CONTROLLED",
ITAR or CUI//SP-EXPT, in files attached to a Confluence space.

It has two separate steps:

1. `download` copies a space's attachments, with their older versions, to a local folder.
2. `scan` searches a local folder and writes a CSV report. It works on any folder, so an
   administrator can supply the files instead.

> **A clean result is not proof.** The tool finds *markings*. It cannot recognize controlled
> content that nobody marked.

## Before you use it on real files

- **Never let an AI assistant read real attachments or real reports.** What an assistant such as
  Claude reads is sent to its provider's servers, and a real document may be export controlled.
  Run this tool yourself, in your own terminal, on a machine approved for such files. Do not
  paste its output, reports or errors into an assistant, and do not open the download or report
  folder in one. Use only synthetic files for development.
- **Ask your export compliance office first** which marking phrases to search for, where the
  downloaded copies and reports may be stored, and what to do when a file matches. Do not
  forward, delete or move a matching file before you know.
- Downloading makes new copies of files that may be controlled. Remove them as your compliance
  office directs.

## Setup

Python 3.11 or later is needed.

```bash
python3 -m venv .venv
```

```bash
.venv/bin/pip install .
```

Two optional programs do part of the work. Without them the tool still runs, but it reports the
affected files as incompletely checked, never as clean.

| Program | Needed for | macOS (Homebrew) | Debian/Ubuntu |
|---|---|---|---|
| Tesseract | scanned PDF pages, images | `brew install tesseract` | `apt install tesseract-ocr` |
| LibreOffice | `.doc`, `.ppt`, `.xls`, `.rtf`, EMF/WMF images | `brew install --cask libreoffice` | `apt install libreoffice` |

## Scan a folder

```bash
.venv/bin/marking-scan scan path/to/folder
```

This writes `reports/scan-<date>-<time>.csv`. Scanned files are only read, never changed, moved
or deleted. Useful options (`marking-scan scan --help` lists all):

| Option | Meaning |
|---|---|
| `-o FILE` | where to write the report (never inside the scanned folder) |
| `--patterns FILE` | your own patterns file |
| `--manifest FILE` | a manifest, if it is not `manifest.csv` in the folder |
| `--ocr-all-pages` | OCR every PDF page (slow, most thorough) |
| `--temp-dir DIR` | where temporary copies of files being converted go |
| `-j N`, `--jobs N` | how many files to read at once (default: one per CPU core, at most 8) |
| `--types LIST` | scan only these file types, such as `images,key`; `images` stands for every image type. Other files are counted, but are not in the report |
| `--all-markings` | check marked files to their end, not just to the first marking (slower) |
| `--timeout SECONDS` | longest time for one file, or one file in an archive (default 1800) |

Several files are read at once, each in its own process. The report lists them in the same order
whatever `--jobs` is. One long file still takes as long as before, since its pages are not shared
out. Use a smaller number if the computer runs short of memory, or if files that used to finish
reach the time limit.

The exit code is 0 if nothing needs attention, 1 if a file is marked, needs review or is
incompletely checked, and 2 if the scan could not run.

A file is checked up to the first piece of text with a marking (such as a slide, a page or an
image), since one is enough to treat it as controlled. All terms in that piece are reported. Quick
text is read before slow images, so a marked file often needs no OCR. Its `notes` then say "not
checked beyond the first marking": the report does **not** list every marking in it. Use
`--all-markings` for that, for example before removing markings from a file.

### Which files are read

- PDF files, and Word, PowerPoint and Excel files, old and new (`.doc`, `.docx`, `.ppt`, `.pptx`,
  `.xls`, `.xlsx`, and their template and macro variants).
- Apple Keynote presentations (`.key`), of all versions: slides, notes, slide masters, comments,
  tables, and images. Neither Keynote nor LibreOffice is needed. A presentation can also be a
  folder. Each file in it is then reported by itself, without slide numbers.
- Every file in a `.zip` archive, and in archives inside it. It is read in memory, not unpacked to
  the disk. The report has one entry for the archive, and `location` starts with the name of the
  marked file in it. `--timeout` counts for each file inside. An archive that also holds files of
  other types, such as videos, is reported as incompletely checked.
- Image files (`.png`, `.jpg`, `.gif`, `.bmp`, `.tif`, `.webp`, `.emf`, `.wmf`), with OCR. Text
  stored beside the picture, such as a title or copyright notice, is searched too. An image without
  legible text counts as `no marking found`.
- Text files: `.txt`, `.csv`, `.log`, `.md`, `.html`, `.xml`, `.rtf` and similar, and **any other
  file that turns out to be text**, whatever its name (scripts, configuration files, `README`).
  UTF-8, UTF-16 and Western 8-bit encodings are recognized. For HTML and XML, the text, the
  comments and the attributes are searched.
- A file that starts as text and goes on as binary data, such as a FITS image, is searched for
  readable text and reported as incompletely checked.

The small `~$name.docx` files that Office keeps while a document is open are not documents. They
are listed as "Office lock file".

### Timing

The scan ends with a table of times by file type. It has no file names, so it can be shared to
plan a larger scan. `total s` is reading time summed over the parallel processes; the last line
gives the time that really passed. The report has `size_bytes` and `seconds` for each file (repeated on
each of its rows). Marked files stop early, so a folder with few markings takes longer than one
with many. `--all-markings` measures the slowest case.

### Reading the report

There is one row for each term and place in a file, or a single row for a file without any.

| `status` | Meaning |
|---|---|
| `marked` | at least one marking that no clearance statement covers |
| `needs review` | a short term such as "EAR" was recognized in an image, with nothing else in the image to support it. It can be a misread word ("NEAR" read as "N EAR"). Have a person look at the image. The rest of the file was read too. |
| `likely cleared` | only markings inside statements such as "does not contain export controlled information". Have a person check these. |
| `no marking found` | everything the tool can read was read, and nothing matched |
| `could not read / incompletely checked` | password-protected, corrupt, failed, or partly unchecked. `notes` says why. Have a person check these. |
| `not scanned (file type)` | neither a document of a known type nor text |

A file that is marked or needs review may also be incompletely checked; see its `notes`.
`match_kind` tells a real `marking` from a `possible marking` (needs review), a `clearance
statement` and a `cleared marking` inside one. `location` says where
the match is, for example header, speaker notes, slide master, OCR or file name.
`page_or_slide` is filled in for PDF, PowerPoint and the text of Keynote slides; Word files do not
store page numbers. For a PDF it is the position of the page in the file, not the number printed on
it, and `2;3` with "across a page break" means a marking that starts on page 2 and ends on page 3.

The report and the console never show text from inside a document. They do show file names and,
in the report, page titles, which can be sensitive themselves. A leading `'` in a cell stops
spreadsheets from treating a name such as `=x` as a formula.

## Change the patterns

Copy the built-in file, edit the copy, and pass it with `--patterns`:

```bash
cp confluence_marking_scan/default_patterns.toml my_patterns.toml
```

A plain phrase takes three lines, and ignores case, line breaks, hyphens and extra spaces:

```toml
[[marking]]
name = "company phrase"
phrase = "Contains Controlled Technology"
```

The comments in the file explain regular expressions, clearance statements and case. The
built-in list is a starting point, not an official one. "EAR" is matched only in capitals, as a
separate word, and not in phrases such as "EAR PROTECTION".

## Download a space

The tool uses the REST API of Confluence Server / Data Center (not Confluence Cloud). It needs a
personal access token, which Confluence offers from version 7.9 on, under your profile's
settings. Give the token only through an environment variable. This prompt keeps it out of your
shell history (zsh; in bash use `read -rs CONFLUENCE_TOKEN`):

```bash
read -rs "CONFLUENCE_TOKEN?Token: " && export CONFLUENCE_TOKEN
```

```bash
.venv/bin/marking-scan download https://confluence.example.org SPACEKEY downloads/SPACEKEY
```

```bash
unset CONFLUENCE_TOKEN
```

Include the context path in the address if there is one (`https://example.org/confluence`). If the
server's certificate comes from your organization's own authority, add `--ca-bundle FILE`.

- Only GET requests are sent, and only to the given server. The token is never written or shown.
- Attachments of pages and blog posts are included, with every older version still on the server.
- Files are named `<page id>/<attachment id>_v<version>_<title>`. `manifest.csv` links each to its
  page, attachment ID and version, and `scan` copies this to its report.
- Run the same command again to continue after an interruption, retry failures, or fetch new
  versions. Complete files are not fetched again.
- To fetch only certain files, add `--only LIST.csv`. The list has the columns of `manifest.csv`, so
  that file, or a copy with some of its rows, can be used as it is. Only `file` (which may be
  empty), `page_id`, `attachment_id` and `version` are needed. Every listed file is fetched unless
  it is already in the folder, so of a whole manifest only the failures are tried again. The
  results go into the folder's own `manifest.csv`, and its other rows stay as they are. Keep the
  list outside the download folder, or `scan` will read it too.
- A file must have the size that Confluence lists. Confluence can change JPEG photos when it sends
  them, so a JPEG of another size is kept if it is complete. The manifest's `note` has the listed
  size.
- Failed downloads stay in the manifest, and `scan` reports them as incompletely checked. It also
  reports a download that did not finish.
- A download can be stopped with Ctrl-C or `kill`. An unfinished file has a name ending in `.part`,
  and is removed. After `kill -9` or a crash it stays until the same command is run again. `scan`
  reports it as incompletely checked.

## Limits

**What the download cannot see**

- The API leaves out pages and attachments that your account may not view, without saying so.
  Even Confluence administrators may not see restricted pages in search results or listings. For
  a complete check, an administrator may need to supply the files, for example from a backup or
  the attachment storage. Then use `scan` on that folder alone.
- Trashed pages and attachments, unpublished drafts, and files attached to the space itself (such
  as its logo) are not included. An administrator must check those.
- Text on Confluence pages, in comments, and in linked or embedded content from other systems is
  not checked. The tool covers attachments only.
- An older version deleted from the server is reported as a failed download on every run.

**What the scan can miss**

- Controlled content without a marking, and marking phrases missing from the patterns file.
- Handwriting, blurred, very small, slanted, sideways or artistic text in images. OCR makes
  mistakes, and an image in which it finds nothing is only flagged on a PDF page.
- Text drawn as outlines on a PDF page that has few other drawings. `--ocr-all-pages` covers it.
- A marking of fewer than 10 characters alone in the data of a video, sound or unsupported picture
  format, such as a video titled "USML". Compressed data contains such letters by chance. These
  files are always reported as incompletely checked.
- A marking split across two PDF pages with more than two lines of header or footer in between.
- Keynote's format is not documented. The tool reads every string in it, and reports a file as
  incompletely checked if it cannot make sense of a part or finds no slides.
- Encoded text inside a text file, such as base64 attachments in a saved e-mail (`.eml`).
- Other file types, such as `.tar`, `.gz`, `.7z`, `.odt` or `.heic` photos. They are
  listed, not searched. Audio, video and unusual embedded objects make a file incompletely
  checked.

**What it can report wrongly**

- Documents *about* export control, such as training slides, will be marked. The default pattern
  "export control(s)" is broad, and also matches the name of an export control office.
- A clearance statement may be misread in either direction. "Likely cleared" is a hint for a
  person, not a decision.

**Privacy of a scan**

- `scan` makes no network connections; the process that reads files is blocked from opening any.
  LibreOffice, a separate program, runs with a temporary profile that disables macros, links and
  remote content. On macOS it also runs in a sandbox without network access. On other systems,
  disconnect the machine if you need that guarantee.
- To convert a file such as a `.doc`, a temporary copy is made and then removed. A crash or power cut
  can leave a folder named `marking-scan-*` behind. `--temp-dir` controls where.

## Tests

```bash
.venv/bin/pip install -e '.[test]'
```

```bash
.venv/bin/pytest
```

The tests generate all their files, and imitate Confluence with a small server on the same
computer. Tests that need Tesseract or LibreOffice are skipped if it is not installed. The tool
has not been tested against a real Confluence server.

## Acknowledgement of AI use

The code, tests and documentation in this repository were written by Claude Opus 5.6
(`claude-opus-5-6`), an AI model by Anthropic, working in Claude Code under a person's direction.
The model worked only with synthetic files. It had no access to the Confluence server, to any real
attachment or to any real scan report. Review the code before relying on its results.
