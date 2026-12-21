"""A command must be named: nothing runs, least of all a download, by default."""

import pytest

from confluence_marking_scan import cli


@pytest.mark.parametrize("argv", [[], ["bogus"]])
def test_nothing_runs_without_a_valid_command(argv, monkeypatch):
    ran = []
    monkeypatch.setattr(cli, "run_scan", lambda args: ran.append("scan"))
    monkeypatch.setattr(cli, "run_download", lambda args: ran.append("download"))
    with pytest.raises(SystemExit) as stop:
        cli.main(argv)
    assert stop.value.code == 2
    assert ran == []


@pytest.mark.parametrize("argv, expected", [
    (["scan", "folder"], "scan"),
    (["download", "https://confluence.example.org", "KEY", "folder"], "download"),
])
def test_each_command_runs_only_itself(argv, expected, monkeypatch):
    ran = []
    monkeypatch.setattr(cli, "run_scan", lambda args: ran.append("scan") or 0)
    monkeypatch.setattr(cli, "run_download", lambda args: ran.append("download") or 0)
    assert cli.main(argv) == 0
    assert ran == [expected]
