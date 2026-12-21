"""Download a space's attachments from Confluence Server / Data Center.

Only GET requests are sent. The access token goes into one request header, to
the given server only, and is never written or printed.
"""

from __future__ import annotations

import hashlib
import re
import time
import unicodedata
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit

import requests

from .manifest import (FAILED, MANIFEST, OK, ManifestError, load_manifest, load_status,
                       private_opener, write_manifest, write_status)
from .scan import printable

PAGE_SIZE = 100
RETRIES = 5
TIMEOUT = (15, 120)  # seconds to connect, and between two pieces of data
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class DownloadError(Exception):
    """The download cannot go on."""


class RequestFailed(Exception):
    """One request failed. The message is safe to print and store."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class _BearerAuth(requests.auth.AuthBase):
    """An auth object also stops requests from using a .netrc password instead."""

    def __init__(self, token: str):
        self._token = token

    def __call__(self, request):
        request.headers["Authorization"] = f"Bearer {self._token}"
        return request


class Client:
    def __init__(self, base_url: str, token: str, ca_bundle: Path | None = None,
                 allow_http: bool = False, sleep=time.sleep):
        parts = urlsplit(base_url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise DownloadError("the base URL must look like https://confluence.example.org")
        if parts.username or parts.password or parts.query or parts.fragment:
            raise DownloadError("the base URL must not contain a login, query or fragment")
        if parts.scheme == "http" and parts.hostname not in LOCAL_HOSTS and not allow_http:
            raise DownloadError("refusing to send the token over http; use https (or --allow-http)")
        if not (token.isascii() and token.isprintable()):
            raise DownloadError("the token contains characters that are not allowed")
        self.base = base_url.rstrip("/")
        self._origin = self._origin_of(self.base)
        self._sleep = sleep
        self._session = requests.Session()
        self._session.auth = _BearerAuth(token)
        self._session.headers["User-Agent"] = "marking-scan"
        # requests lets an environment variable override Session.verify.
        self._verify = str(ca_bundle) if ca_bundle else None

    @staticmethod
    def _origin_of(url: str) -> tuple:
        parts = urlsplit(url)
        return parts.scheme, parts.hostname, parts.port or {"http": 80, "https": 443}.get(parts.scheme)

    def url(self, link: str) -> str:
        """Resolve a link from an API answer, which is relative to the base URL."""
        if urlsplit(link).scheme:
            return link
        path = urlsplit(self.base).path
        if path and link.startswith(path + "/"):
            link = link[len(path):]
        return self.base + "/" + link.lstrip("/")

    def get(self, url: str) -> requests.Response:
        """GET with retries. Redirects are followed on the same server only."""
        redirects = 0
        attempt = 0
        while True:
            if self._origin_of(url) != self._origin:
                raise RequestFailed("the server pointed to another host, which was not contacted")
            try:
                response = self._session.get(url, stream=True, timeout=TIMEOUT,
                                             allow_redirects=False, verify=self._verify)
            except requests.exceptions.SSLError:
                raise RequestFailed("the server's certificate could not be verified "
                                    "(see --ca-bundle)") from None
            except requests.RequestException as exc:
                if attempt >= RETRIES:
                    raise RequestFailed(f"no answer ({type(exc).__name__})") from None
                self._wait(attempt, None)
                attempt += 1
                continue
            status = response.status_code
            if status in (301, 302, 303, 307, 308):
                location = urljoin(url, response.headers.get("Location", ""))
                response.close()
                redirects += 1
                if "login" in urlsplit(location).path.lower():
                    raise RequestFailed("the server asked for a login", 401)
                if redirects > 5:
                    raise RequestFailed("too many redirects")
                url = location
                continue
            if status in (429, 500, 502, 503, 504) and attempt < RETRIES:
                self._wait(attempt, response.headers.get("Retry-After"))
                response.close()
                attempt += 1
                continue
            if status != 200:
                response.close()
                raise RequestFailed(f"HTTP status {status}", status)
            return response

    def _wait(self, attempt: int, retry_after: str | None) -> None:
        seconds = 2.0**attempt
        if retry_after and retry_after.isdigit():
            seconds = max(seconds, min(int(retry_after), 300))
        self._sleep(seconds)

    def json(self, link: str) -> dict:
        with self.get(self.url(link)) as response:
            try:
                value = response.json()
            except (ValueError, requests.RequestException):
                raise RequestFailed("the server did not answer with JSON") from None
        if not isinstance(value, dict):
            raise RequestFailed("the server's answer has an unexpected form")
        return value

    def listing(self, link: str):
        """All results of a paged listing, following the server's own next links."""
        seen = set()
        while link:
            if link in seen:
                raise RequestFailed("the server repeated a page of a listing")
            seen.add(link)
            page = self.json(link)
            if not isinstance(page.get("results"), list):
                raise RequestFailed("the server's answer has an unexpected form")
            yield from page["results"]
            link = (page.get("_links") or {}).get("next")

    def save(self, url: str, target: Path, expected_size: int | None) -> tuple[int, str]:
        """Stream to a .part file, check it, then give it its final name."""
        partial = target.with_name(target.name + ".part")
        for attempt in range(RETRIES + 1):
            try:
                with self.get(url) as response:
                    kind = response.headers.get("Content-Type", "").lower()
                    if kind.startswith("text/html") and target.suffix.lower() not in (".html", ".htm"):
                        raise RequestFailed("the server sent a web page instead of the file")
                    digest, size = hashlib.sha256(), 0
                    with open(partial, "wb", opener=private_opener) as f:
                        for chunk in response.iter_content(1 << 20):
                            f.write(chunk)
                            digest.update(chunk)
                            size += len(chunk)
                    length = response.headers.get("Content-Length", "")
                    if length.isdigit() and "Content-Encoding" not in response.headers:
                        expected_size = int(length) if expected_size is None else expected_size
                if expected_size is not None and size != expected_size:
                    raise RequestFailed("the file arrived with the wrong size")
                partial.replace(target)
                return size, digest.hexdigest()
            except requests.RequestException as exc:  # the connection broke midway
                if attempt >= RETRIES:
                    raise RequestFailed(f"the transfer broke off ({type(exc).__name__})") from None
                self._wait(attempt, None)
            finally:
                partial.unlink(missing_ok=True)
        raise AssertionError("unreachable")


def safe_name(title: str, limit: int = 120) -> str:
    """A file name that is harmless on any system and keeps its extension."""
    name = unicodedata.normalize("NFC", title)
    name = "".join("_" if c in '/\\:*?"<>|' or not c.isprintable() else c for c in name)
    name = name.strip(" .") or "unnamed"
    stem, dot, extension = name.rpartition(".")
    if not dot or len(extension.encode()) > 10:
        stem, extension = name, ""
    else:
        extension = "." + extension
    room = limit - len(extension.encode())
    return stem.encode()[:room].decode("utf-8", "ignore").rstrip(" .") + extension


def safe_id(value) -> str:
    return re.sub(r"[^A-Za-z0-9-]", "_", str(value)) or "unknown"


def version_url(link: str, version: int) -> str:
    """The download link of another version of the same attachment."""
    parts = urlsplit(link)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k not in ("version", "modificationDate")]
    return urlunsplit(parts._replace(query=urlencode([("version", version), *query])))


def download(base_url: str, space: str, folder: Path, token: str, ca_bundle: Path | None = None,
             allow_http: bool = False, say=print, sleep=time.sleep) -> int:
    """Download everything. Returns the number of failures."""
    if not re.fullmatch(r"~?[A-Za-z0-9._@-]+", space):
        raise DownloadError("the space key contains characters that are not allowed")
    client = Client(base_url, token, ca_bundle, allow_http, sleep)

    # A folder holds one space. Mixing two would make the manifest misleading.
    previous = load_status(folder)
    source = {"base_url": client.base, "space_key": space}
    if previous is not None and {k: previous.get(k) for k in source} != source:
        raise DownloadError(f"{folder} holds a download from another space or server")
    if previous is None and folder.exists() and any(folder.iterdir()):
        raise DownloadError(f"{folder} is not empty and was not made by this tool")

    try:
        # Without a valid token some servers answer as for an anonymous visitor,
        # which would silently leave out most attachments.
        user = client.json("/rest/api/user/current")
        if user.get("type") == "anonymous" or not (user.get("username") or user.get("userKey")):
            raise DownloadError("the server did not accept the token")
        client.json(f"/rest/api/space/{quote(space)}")
    except RequestFailed as exc:
        hint = {401: " (is the token valid?)", 403: " (no permission)",
                404: " (is the base URL or space key right, and may you view the space?)"}
        raise DownloadError(f"{exc}{hint.get(exc.status, '')}") from None

    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    manifest = folder / MANIFEST
    write_status(folder, {**source, "complete": False})
    rows: dict[tuple[str, str], dict] = {}
    if manifest.exists():
        try:
            for row in load_manifest(manifest):
                if row["status"] == OK:  # failures are tried again
                    rows[row["attachment_id"], row["version"]] = {**row, "is_current": "no"}
        except ManifestError as exc:
            raise DownloadError(str(exc)) from None

    job = _Job(client, folder, rows, say)
    try:
        for kind in ("page", "blogpost"):
            query = urlencode({"spaceKey": space, "type": kind, "limit": PAGE_SIZE})
            for page in client.listing(f"/rest/api/content?{query}"):
                job.page(page, kind)
    except RequestFailed as exc:
        raise DownloadError(f"the list of pages could not be read completely: {exc}. "
                            "Run the same command again to continue") from None
    finally:
        write_manifest(manifest, rows.values())
    write_status(folder, {**source, "complete": True})
    say(f"\n{job.pages} pages, {job.new} files downloaded, {job.kept} already present, "
        f"{job.failures} failures")
    say(f"Manifest: {manifest}")
    say("Attachments on pages this account cannot view, and trashed ones, are not included.")
    return job.failures


class _Job:
    def __init__(self, client: Client, folder: Path, rows: dict, say):
        self.client, self.folder, self.rows, self.say = client, folder, rows, say
        self.pages = self.new = self.kept = self.failures = 0
        self._current_digest = ""
        self._saved = time.monotonic()

    def page(self, page: dict, kind: str) -> None:
        self.pages += 1
        page_id = str(page.get("id", ""))
        about = {"page_id": page_id, "page_title": page.get("title", ""), "page_type": kind}
        link = f"/rest/api/content/{quote(page_id, safe='')}/child/attachment?" + urlencode(
            {"limit": PAGE_SIZE, "expand": "version"})
        try:
            for attachment in self.client.listing(link):
                self._attachment(attachment, about)
        except RequestFailed as exc:
            self._fail({**about, "note": f"attachments of the page could not be listed: {exc}"},
                       (f"page {page_id}", ""))

    def _attachment(self, attachment: dict, about: dict) -> None:
        extensions = attachment.get("extensions") or {}
        about = {**about, "attachment_id": str(attachment.get("id", "")),
                 "attachment_title": str(attachment.get("title", "")),
                 "media_type": extensions.get("mediaType", "")}
        link = (attachment.get("_links") or {}).get("download")
        current = (attachment.get("version") or {}).get("number")
        if not link or not isinstance(current, int) or current < 1:
            self._fail({**about, "note": "the server gave no download link or version"},
                       (about["attachment_id"], ""))
            return
        size = extensions.get("fileSize")
        self._current_digest = ""
        for version in range(current, 0, -1):
            latest = version == current
            self._version({**about, "version": str(version), "is_current": "yes" if latest else "no"},
                          link if latest else version_url(link, version),
                          size if latest and isinstance(size, int) else None)

    def _version(self, row: dict, link: str, size: int | None) -> None:
        key = (row["attachment_id"], row["version"])
        old = self.rows.get(key)
        if old and self._present(old):
            self.rows[key] = {**old, "is_current": row["is_current"]}
            if row["is_current"] == "yes":
                self._current_digest = old["sha256"]
            self.kept += 1
            return
        # Page, attachment ID and version make the name unique.
        name = f"{safe_id(row['attachment_id'])}_v{row['version']}_{safe_name(row['attachment_title'])}"
        relative = Path(safe_id(row["page_id"])) / name
        target = self.folder / relative
        target.parent.mkdir(exist_ok=True, mode=0o700)
        self.say(f"page {row['page_id']}: {printable(row['attachment_title'])} (version {row['version']})")
        try:
            received, digest = self.client.save(self.client.url(link), target, size)
        except RequestFailed as exc:
            if exc.status == 404 and row["is_current"] == "no":
                reason = "this older version is no longer on the server (HTTP status 404)"
            else:
                reason = str(exc)
            self._fail({**row, "note": reason}, key)
            return
        note = ""
        if row["is_current"] == "yes":
            self._current_digest = digest
        elif digest == self._current_digest:
            note = "identical to the current version"
        self.rows[key] = {**row, "file": relative.as_posix(), "size": received, "sha256": digest,
                          "status": OK, "note": note}
        self.new += 1
        self._save_sometimes()

    def _present(self, row: dict) -> bool:
        try:
            return (self.folder / row["file"]).stat().st_size == int(row["size"])
        except (OSError, ValueError):
            return False

    def _fail(self, row: dict, key: tuple[str, str]) -> None:
        self.failures += 1
        self.rows[key] = {**row, "status": FAILED}
        self.say(f"  FAILED: {row['note']}")

    def _save_sometimes(self) -> None:
        """Limit what an interruption costs, without rewriting the manifest each time."""
        if time.monotonic() - self._saved > 10:
            write_manifest(self.folder / MANIFEST, self.rows.values())
            self._saved = time.monotonic()
