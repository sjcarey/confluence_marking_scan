"""The download command against an imitation Confluence on this computer."""

import csv
import io
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from make import MARKING, pdf, word
from PIL import Image

from confluence_marking_scan import cli
from confluence_marking_scan.download import Client, DownloadError, safe_name, version_url

TOKEN = "synthetic-token-123"


class Confluence:
    """Pages and attachments served under a context path, two results at a time."""

    def __init__(self):
        self.requests = []
        self.broken = {}  # path -> list of answers to give first
        self.user = {"type": "known", "username": "tester"}
        self.pages = {"page": [("1", "Home"), ("2", "Other"), ("3", "Third")],
                      "blogpost": [("4", "News")]}
        # page -> [(attachment id, title, {version: data})]
        self.files = {
            "1": [("att10", "plan.pdf", {1: pdf("old"), 2: pdf(MARKING), 3: pdf("new")}),
                  ("att11", "plan.docx", {1: word()}),
                  ("att12", "a b&c+d%20\u00e9.pdf", {1: pdf("x"), 2: pdf("y")})],
            "2": [("att20", "plan.pdf", {1: pdf("other page")}),
                  ("att21", "../../evil/.\\name.pdf", {1: pdf("z")})],
            "4": [("att40", "n" * 240 + ".pdf", {1: pdf("news")})]}

    def answer(self, path, query):
        def paged(items):
            start = int(query.get("start", ["0"])[0])
            body = {"results": items[start:start + 2], "_links": {}}
            if start + 2 < len(items):
                rest = "&".join(f"{k}={v[0]}" for k, v in query.items() if k != "start")
                body["_links"]["next"] = f"{path}?{rest}&start={start + 2}"
            return body

        if path == "/rest/api/user/current":
            return self.user
        if path == "/rest/api/space/TEST":
            return {"key": "TEST"}
        if path == "/rest/api/content":
            return paged([{"id": i, "title": t} for i, t in self.pages[query["type"][0]]])
        parts = path.split("/")
        if len(parts) == 5 and path.startswith("/rest/api/content/"):
            for kind, pages in self.pages.items():
                for i, title in pages:
                    if i == parts[4]:
                        return {"id": i, "title": title, "type": kind, "space": {"key": "TEST"}}
            return {"id": "9", "space": {"key": "ELSE"}} if parts[4] == "9" else None
        if path.endswith("/child/attachment"):
            return paged([{
                "id": i, "title": t, "version": {"number": max(v)},
                "extensions": {"mediaType": "application/pdf", "fileSize": len(v[max(v)])},
                "_links": {"download": f"/download/attachments/{parts[4]}/{i}?version={max(v)}"
                                       "&modificationDate=5&api=v2"}}
                for i, t, v in self.files.get(parts[4], [])])
        if path.startswith("/download/attachments/"):
            for i, _, versions in self.files[parts[3]]:
                if i == unquote(parts[4]):
                    return versions.get(int(query["version"][0]))
        return None


@pytest.fixture
def server():
    confluence = Confluence()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            path = url.path.removeprefix("/wiki")
            confluence.requests.append((self.command, path, url.query, dict(self.headers)))
            if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                return self.reply(401, b"")
            if confluence.broken.get(path):
                return self.reply(*confluence.broken[path].pop(0))
            body = confluence.answer(path, parse_qs(url.query))
            if body is None:
                return self.reply(404, b"")
            if isinstance(body, dict):
                return self.reply(200, json.dumps(body).encode(), {"Content-Type": "application/json"})
            self.reply(200, body, {"Content-Type": "application/pdf"})

        def __getattr__(self, name):
            if name.startswith("do_"):
                raise AssertionError("only GET is allowed")
            raise AttributeError(name)

        def reply(self, status, body, headers={}, length=None):
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(length or len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True).start()
    confluence.url = f"http://127.0.0.1:{httpd.server_port}/wiki"
    yield confluence
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def fetch(server, tmp_path, monkeypatch):
    monkeypatch.setenv("CONFLUENCE_TOKEN", TOKEN)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr("confluence_marking_scan.download.time.sleep", lambda s: None)
    monkeypatch.setattr(Client, "_wait", lambda self, attempt, after: None)
    folder = tmp_path / "out"

    def run(space="TEST", only=None):
        code = cli.main(["download", server.url, space, str(folder),
                         *(["--only", str(only)] if only else [])])
        path = folder / "manifest.csv"
        rows = list(csv.DictReader(open(path, newline="", encoding="utf-8"))) if path.exists() else []
        return code, rows
    run.folder = folder
    return run


def test_everything_is_downloaded(server, fetch):
    code, rows = fetch()
    assert code == 0
    expected = {(page, i, str(v)): data for page, files in server.files.items()
                for i, _, versions in files for v, data in versions.items()}
    got = {(r["page_id"], r["attachment_id"], r["version"]): (fetch.folder / r["file"]).read_bytes()
           for r in rows}
    assert got == expected
    assert len({r["file"].lower() for r in rows}) == len(rows)
    assert {r["version"] for r in rows if r["attachment_id"] == "att10" and r["is_current"] == "yes"} == {"3"}
    assert {r["page_type"] for r in rows} == {"page", "blogpost"}
    assert json.loads((fetch.folder / "download_status.json").read_text())["complete"] is True
    assert {method for method, *_ in server.requests} == {"GET"}


def test_files_stay_inside_the_folder(server, fetch, tmp_path):
    _, rows = fetch()
    for row in rows:
        path = (fetch.folder / row["file"]).resolve()
        assert path.is_relative_to(fetch.folder.resolve())
        assert len(path.name.encode()) < 200 and path.suffix in (".pdf", ".docx")
    assert not (tmp_path / "evil").exists()


def test_token_is_never_written_or_printed(server, fetch, capfd):
    fetch()
    server.broken["/rest/api/user/current"] = [(403, b"")]
    fetch()
    written = b"".join(p.read_bytes() for p in fetch.folder.rglob("*") if p.is_file())
    captured = capfd.readouterr()
    assert TOKEN not in captured.out + captured.err
    assert TOKEN.encode() not in written
    assert all(TOKEN not in path + query for _, path, query, _ in server.requests)


def test_resume_fetches_only_what_is_missing(server, fetch):
    _, rows = fetch()
    lost, damaged = fetch.folder / rows[0]["file"], fetch.folder / rows[1]["file"]
    lost.unlink()
    damaged.write_bytes(b"short")
    server.files["1"][0][2][4] = pdf("newest")  # and a new version appears
    server.requests.clear()
    code, rows = fetch()
    assert code == 0
    assert sum(path.startswith("/download") for _, path, *_ in server.requests) == 3
    assert {r["version"] for r in rows if r["attachment_id"] == "att10" and r["is_current"] == "yes"} == {"4"}
    assert len(rows) == 10


def test_failures_are_recorded_reported_and_retried(server, fetch, run_scan):
    server.broken["/download/attachments/2/att20"] = [(403, b"")]
    server.broken["/rest/api/content/4/child/attachment"] = [(403, b"")]
    del server.files["1"][2][2][1]  # an old version that was removed from the server
    code, rows = fetch()
    assert code == 1
    failed = {r["page_id"]: r["note"] for r in rows if r["status"] == "failed"}
    assert failed["2"] == "HTTP status 403"
    assert "could not be listed" in failed["4"]
    assert "no longer on the server" in failed["1"]
    _, report = run_scan(fetch.folder)
    assert sum(r["notes"].startswith("not downloaded") for r in report) == 3

    code, rows = fetch()
    assert [r["page_id"] for r in rows if r["status"] == "failed"] == ["1"]


def test_temporary_errors_are_retried(server, fetch):
    server.broken["/rest/api/content"] = [(429, b"", {"Retry-After": "1"}), (503, b"")]
    server.broken["/download/attachments/2/att20"] = [(200, b"%PDF", {}, 5000)]  # cut off
    code, _ = fetch()
    assert code == 0


@pytest.mark.parametrize("answer, note", [
    ((200, b"<html>", {"Content-Type": "text/html"}), "web page instead"),
    ((302, b"", {"Location": "/wiki/login.action?x"}), "asked for a login"),
    ((302, b"", {"Location": "http://localhost:1/steal"}), "another host"),
    ((200, b"%PDF"), "wrong size")])
def test_wrong_answers_are_not_saved_as_files(server, fetch, answer, note):
    server.broken["/download/attachments/2/att20"] = [answer]
    code, rows = fetch()
    row = next(r for r in rows if r["attachment_id"] == "att20")
    assert code == 1 and row["status"] == "failed" and note in row["note"] and not row["file"]
    assert not list(fetch.folder.rglob("*.part"))


def test_interrupted_listing_marks_the_download_incomplete(server, fetch):
    server.broken["/rest/api/content"] = [(403, b"")]
    code, _ = fetch()
    assert code == 2
    assert json.loads((fetch.folder / "download_status.json").read_text())["complete"] is False


def test_anonymous_answer_stops_the_download(server, fetch):
    server.user = {"type": "anonymous", "displayName": "Anonymous"}
    code, _ = fetch()
    assert code == 2 and not fetch.folder.exists()


def test_refusals(server, fetch, monkeypatch, capsys):
    assert fetch("WRONG")[0] == 2
    assert fetch("../x")[0] == 2
    assert fetch()[0] == 0
    status = fetch.folder / "download_status.json"
    status.write_text(status.read_text().replace("TEST", "OTHER"))
    assert fetch()[0] == 2
    status.unlink()
    assert fetch()[0] == 2  # a folder that this tool did not make
    monkeypatch.delenv("CONFLUENCE_TOKEN")
    assert fetch()[0] == 2
    assert "CONFLUENCE_TOKEN" in capsys.readouterr().err


def test_netrc_does_not_replace_the_token(server, fetch, tmp_path, monkeypatch):
    netrc = tmp_path / "netrc"
    netrc.write_text("machine 127.0.0.1 login a password b\n")
    netrc.chmod(0o600)
    monkeypatch.setenv("NETRC", str(netrc))
    assert fetch()[0] == 0


@pytest.mark.parametrize("url", ["http://confluence.example.org", "confluence.example.org",
                                 "https://user:pw@example.org", "ftp://example.org"])
def test_unsafe_base_urls(url):
    with pytest.raises(DownloadError):
        Client(url, TOKEN)


def test_links_with_and_without_the_context_path():
    client = Client("https://example.org/wiki/", TOKEN)
    assert client.url("/rest/api") == client.url("/wiki/rest/api") == "https://example.org/wiki/rest/api"


def test_names_and_version_links():
    assert safe_name("CON:<a>/b.pdf") == "CON__a__b.pdf"
    assert safe_name("...") == "unnamed"
    assert safe_name("a\u202efdp.exe") == "a_fdp.exe"
    assert version_url("/d/1/a%20b.pdf?version=3&modificationDate=1&api=v2", 2) == (
        "/d/1/a%20b.pdf?version=2&api=v2")


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_downloads_are_private(server, fetch):
    fetch()
    for path in [fetch.folder, *fetch.folder.rglob("*")]:
        assert Path(path).stat().st_mode & 0o077 == 0


# --- Only the files in a list -------------------------------------------------------

def write_list(path, rows, fields=None):
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fields or list(rows[0]), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return path


def downloads(server):
    return [(path, query) for _, path, query, _ in server.requests if path.startswith("/download")]


@pytest.mark.parametrize("whole_manifest", [True, False])
def test_only_the_failures_of_a_manifest_are_fetched(server, fetch, tmp_path, whole_manifest):
    server.broken["/download/attachments/2/att20"] = [(403, b"")]
    server.broken["/download/attachments/1/att10"] = [(403, b""), (403, b"")]  # versions 3 and 2
    code, before = fetch()
    assert code == 1
    rows = before if whole_manifest else [r for r in before if r["status"] == "failed"]
    server.requests.clear()
    code, after = fetch(only=write_list(tmp_path / "list.csv", rows))
    assert code == 0 and len(downloads(server)) == 3
    assert not any(path == "/rest/api/content" for _, path, *_ in server.requests)
    assert {r["status"] for r in after} == {"downloaded"} and len(after) == len(before)
    current = {(r["attachment_id"], r["version"]): r["is_current"] for r in before}
    assert current == {(r["attachment_id"], r["version"]): r["is_current"] for r in after}
    assert json.loads((fetch.folder / "download_status.json").read_text())["complete"] is True


def test_the_manifest_itself_can_be_the_list(server, fetch):
    server.broken["/download/attachments/2/att20"] = [(403, b"")]
    fetch()
    code, rows = fetch(only=fetch.folder / "manifest.csv")
    assert code == 0 and len(rows) == 9


def test_rows_that_are_not_listed_stay(server, fetch, tmp_path, capsys):
    server.broken["/download/attachments/2/att20"] = [(403, b""), (403, b"")]
    server.broken["/download/attachments/2/att21"] = [(403, b"")]
    _, before = fetch()
    rows = [r for r in before if r["attachment_id"] == "att21"]
    code, after = fetch(only=write_list(tmp_path / "list.csv", rows))
    assert code == 0
    assert [r["attachment_id"] for r in after if r["status"] == "failed"] == ["att20"]
    assert "1 failures left" in capsys.readouterr().out
    code, after = fetch(only=tmp_path / "list.csv")  # and once more, with nothing to do
    assert code == 0 and len(after) == len(before)


def test_list_with_the_needed_columns_and_a_new_folder(server, fetch, tmp_path, run_scan):
    wanted = [{"file": "", "page_id": "1", "attachment_id": "att10", "version": "1"},
              {"file": "", "page_id": "4", "attachment_id": "att40", "version": ""}]
    code, rows = fetch(only=write_list(tmp_path / "list.csv", wanted))
    assert code == 0
    assert [(r["attachment_id"], r["version"], r["is_current"], r["page_title"]) for r in rows] == [
        ("att10", "1", "no", "Home"), ("att40", "1", "yes", "News")]
    assert (fetch.folder / rows[0]["file"]).read_bytes() == server.files["1"][0][2][1]
    _, report = run_scan(fetch.folder)
    assert any("did not finish" in r["notes"] for r in report)  # it is not the whole space


def test_page_that_could_not_be_listed(server, fetch, tmp_path):
    listing = "/rest/api/content/4/child/attachment"
    server.broken[listing] = [(403, b""), (403, b"")]
    _, rows = fetch()
    failed = write_list(tmp_path / "list.csv", [r for r in rows if r["status"] == "failed"])
    code, rows = fetch(only=failed)
    assert code == 1 and [r["page_id"] for r in rows if r["status"] == "failed"] == ["4"]
    code, rows = fetch(only=failed)
    assert code == 0 and [r["status"] for r in rows if r["page_id"] == "4"] == ["downloaded"]


def test_what_the_list_names_may_be_gone(server, fetch, tmp_path):
    fetch()
    wanted = [{"file": "", "page_id": "1", "attachment_id": "att99", "version": "1"},
              {"file": "", "page_id": "1", "attachment_id": "att10", "version": "999999999"},
              {"file": "", "page_id": "77", "attachment_id": "att10", "version": "1"},
              {"file": "", "page_id": "9", "attachment_id": "att90", "version": "1"}]
    code, rows = fetch(only=write_list(tmp_path / "list.csv", wanted))
    notes = {r["attachment_id"]: r["note"] for r in rows if r["status"] == "failed"}
    assert code == 1
    assert notes["att99"] == "the attachment is no longer on the page"
    assert "not in this space" in notes["att90"]
    assert sum(r["status"] == "downloaded" for r in rows) == 9  # none was lost


@pytest.mark.parametrize("text", [
    "", "file,page_id\n", "page_id,version\n1,1\n", "file,page_id\nx,\n", "file,page_id\nx,../1\n",
    "file,page_id,attachment_id,version\n,1,att10,two\n"])
def test_unusable_lists(server, fetch, tmp_path, text):
    path = tmp_path / "list.csv"
    path.write_text(text)
    assert fetch(only=path)[0] == 2
    assert not server.requests and not fetch.folder.exists()


def test_file_named_login_is_not_a_login_page(server, fetch):
    server.files["2"].append(("att22", "login screen.png", {1: b"picture"}))
    server.broken["/download/attachments/2/att22"] = [
        (302, b"", {"Location": "/wiki/download/moved/login%20screen.png"})]
    server.broken["/download/moved/login%20screen.png"] = [
        (200, b"picture", {"Content-Type": "image/png"})]
    code, rows = fetch()
    assert code == 0
    assert next(r for r in rows if r["attachment_id"] == "att22")["status"] == "downloaded"


# --- Photos that the server changes ---------------------------------------------------

def photo(quality):
    out = io.BytesIO()
    Image.effect_noise((400, 300), 60).convert("RGB").save(out, "JPEG", quality=quality)
    return out.getvalue()


@pytest.mark.parametrize("listed, sent", [(50, 95), (95, 50)])
def test_complete_photo_of_another_size_is_kept(server, fetch, listed, sent):
    listed, sent = photo(listed), photo(sent)
    server.files["2"].append(("att25", "a.jpg", {1: listed}))
    server.broken["/download/attachments/2/att25"] = [(200, sent, {"Content-Type": "image/jpeg"})]
    code, rows = fetch()
    row = next(r for r in rows if r["attachment_id"] == "att25")
    assert code == 0 and row["status"] == "downloaded" and int(row["size"]) == len(sent)
    assert row["note"] == f"complete JPEG, but the server lists {len(listed)} bytes"
    assert (fetch.folder / row["file"]).read_bytes() == sent
    server.requests.clear()
    code, rows = fetch(only=fetch.folder / "manifest.csv")  # it is not fetched again
    assert code == 0 and not downloads(server)


@pytest.mark.parametrize("kept", [0.3, 0.9, 0.99])
def test_photo_that_is_cut_off_is_rejected(server, fetch, kept):
    whole = photo(90)
    server.files["2"].append(("att25", "a.jpg", {1: whole}))
    server.broken["/download/attachments/2/att25"] = [
        (200, whole[:int(kept * len(whole))], {"Content-Type": "image/jpeg"})]
    code, rows = fetch()
    row = next(r for r in rows if r["attachment_id"] == "att25")
    assert code == 1 and row["note"] == "the file arrived with the wrong size"
    assert not list((fetch.folder / "2").glob("att25*"))
    code, _ = fetch(only=fetch.folder / "manifest.csv")
    assert code == 0
