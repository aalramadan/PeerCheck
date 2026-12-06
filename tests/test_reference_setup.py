"""Tests of the setup of the reference check, with a tiny made-up DBLP dump and stand-ins for the downloads."""

from __future__ import annotations

import datetime
import gzip
import os
import re
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from peercheck import dblp, dblp_database, tools
from peercheck.papers import reference_setup, retraction_watch

FIXTURES = Path(__file__).parent / "fixtures"
CSV = FIXTURES / "references" / "retraction_watch.csv"
DUMP = (FIXTURES / "dblp" / "dblp.xml").read_bytes()
DTD = (FIXTURES / "dblp" / "dblp.dtd").read_bytes()
# The function of the module itself, since every test runs with a stand-in that counts the data as present.
MISSING = reference_setup.missing


@pytest.fixture
def served(monkeypatch):
    """Serve the DBLP dump, its DTD, and the Retraction Watch CSV, and record each download."""
    files = {reference_setup.DBLP_URL: gzip.compress(DUMP), reference_setup.DBLP_DTD_URL: DTD,
             retraction_watch.CSV_URL: CSV.read_bytes()}
    fetched = []

    def fetch(url, target):
        fetched.append(url)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(files[url])

    monkeypatch.setattr(reference_setup, "_fetch", fetch)
    monkeypatch.delenv(tools.OFFLINE)
    return fetched


def with_dump(cache: Path, dump: bytes = DUMP) -> Path:
    """Put a gzipped dump and its DTD into the cache and return the path of the dump."""
    path, dtd = dblp.files(cache)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(dump))
    dtd.write_bytes(DTD)
    return path


def test_cache_lacks_the_database_and_the_retraction_data_until_each_one_is_there(tmp_path):
    database, csv_file = reference_setup.database_path(tmp_path), tmp_path / "retraction_watch.csv"
    assert MISSING(tmp_path) == [database, csv_file]
    dblp_database.build(with_dump(tmp_path), database)
    assert MISSING(tmp_path) == [csv_file]
    csv_file.write_bytes(CSV.read_bytes())
    assert MISSING(tmp_path) == []


def test_database_lives_beside_the_dump_in_the_cache(tmp_path):
    assert reference_setup.database_path(tmp_path) == tmp_path / "dblp" / "dblp.sqlite"


def test_install_tools_downloads_the_data_builds_the_database_and_keeps_the_dump(tmp_path, served):
    database, dump, csv_file = reference_setup.install_tools(tmp_path / "cache")
    assert served == [reference_setup.DBLP_URL, reference_setup.DBLP_DTD_URL, retraction_watch.CSV_URL]
    with dblp_database.Database(database) as opened:
        assert opened.dump_date == datetime.date(2026, 1, 10)
    assert dump.is_file() and dump.with_name("dblp.dtd").is_file()
    assert csv_file.read_bytes() == CSV.read_bytes()


def test_install_tools_builds_the_database_from_a_dump_in_the_cache_and_copies_a_local_csv(tmp_path, served):
    with_dump(tmp_path / "cache")
    database, _dump, csv_file = reference_setup.install_tools(tmp_path / "cache", retraction_csv=CSV)
    assert served == []
    assert database.is_file() and csv_file.read_bytes() == CSV.read_bytes()


def test_install_tools_keeps_files_already_present(tmp_path, served):
    cache = tmp_path / "cache"
    reference_setup.install_tools(cache)
    built = reference_setup.database_path(cache).stat().st_mtime_ns
    reference_setup.install_tools(cache)
    assert len(served) == 3
    assert reference_setup.database_path(cache).stat().st_mtime_ns == built


def test_refresh_downloads_every_file_again_and_builds_the_database_anew(tmp_path, served):
    cache = tmp_path / "cache"
    reference_setup.install_tools(cache)
    reference_setup.install_tools(cache, refresh=True)
    assert served == [reference_setup.DBLP_URL, reference_setup.DBLP_DTD_URL, retraction_watch.CSV_URL] * 2


@pytest.mark.parametrize("spoil", ["cut", "schema"])
def test_database_that_is_cut_off_or_of_an_older_schema_is_built_again_from_the_kept_dump(tmp_path, served, spoil):
    cache = tmp_path / "cache"
    database = reference_setup.dblp_database(cache)
    if spoil == "cut":
        with open(database, "r+b") as handle:
            handle.truncate(database.stat().st_size - 1024)
    else:
        with sqlite3.connect(database) as connection:
            connection.execute(f"pragma user_version={dblp_database.SCHEMA + 1}")
    assert MISSING(cache) == [database, cache / "retraction_watch.csv"]
    assert reference_setup.dblp_database(cache) == database
    assert served == [reference_setup.DBLP_URL, reference_setup.DBLP_DTD_URL]
    dblp_database.Database(database).close()


def test_second_setup_waits_for_the_first_one_and_uses_its_database(tmp_path, monkeypatch, capsys):
    with_dump(tmp_path)
    building, release, builds = threading.Event(), threading.Event(), []

    def build(*args, **kwargs):
        builds.append(args)
        if len(builds) == 1:
            building.set()
            release.wait(10)
        dblp_database.build(*args, **kwargs)

    monkeypatch.setattr(reference_setup, "build_database", build)
    found = []
    first = threading.Thread(target=lambda: found.append(reference_setup.dblp_database(tmp_path)))
    second = threading.Thread(target=lambda: found.append(reference_setup.dblp_database(tmp_path)))
    first.start()
    building.wait(10)
    second.start()
    waited = ""
    for _ in range(100):
        waited += capsys.readouterr().err
        if "Waiting" in waited:
            break
        time.sleep(0.05)
    release.set()
    first.join(10)
    second.join(10)
    assert f"Waiting for another run of PeerCheck that sets up the DBLP data in {tmp_path}.\n" in waited
    assert len(builds) == 1 and found == [reference_setup.database_path(tmp_path)] * 2


def test_setup_removes_the_files_that_a_stopped_build_left(tmp_path):
    with_dump(tmp_path)
    folder = reference_setup.database_path(tmp_path).parent
    for name in ("dblp.sqlite.partial", "dblp.sqlite.k3x9.partial", "dblp.sqlite.k3x9.staging"):
        (folder / name).write_bytes(b"left by a stopped build")
    reference_setup.dblp_database(tmp_path)
    assert sorted(path.name for path in folder.iterdir()) == ["dblp.dtd", "dblp.sqlite", "dblp.xml.gz"]


def test_build_shows_its_progress_on_the_standard_error_stream(tmp_path, served, capsys):
    reference_setup.dblp_database(tmp_path / "cache")
    lines = capsys.readouterr().err.splitlines()
    assert lines[0] == "Building the DBLP database from the dump, which takes several minutes."
    assert any(line.startswith("Building the DBLP database: indexing") for line in lines)


def test_offline_setup_downloads_nothing_and_says_why(tmp_path, monkeypatch):
    monkeypatch.setattr(reference_setup, "_fetch", lambda url, target: pytest.fail("no download while offline"))
    with pytest.raises(tools.ToolError, match=f"{tools.OFFLINE} keeps PeerCheck from downloads"):
        reference_setup.dblp_database(tmp_path)
    assert not reference_setup.database_path(tmp_path).exists()


def test_offline_setup_builds_the_database_from_a_dump_already_in_the_cache(tmp_path):
    with_dump(tmp_path)
    assert reference_setup.dblp_database(tmp_path).is_file()


@pytest.mark.parametrize("dump", [gzip.compress(DUMP)[:200], b"\x1f\x8b" + b"not a gzip stream" * 20,
                                  gzip.compress(DUMP.replace(b"</dblp>", b"<article"))])
def test_damaged_dump_is_deleted_so_that_the_next_setup_downloads_it_again(tmp_path, dump):
    path = with_dump(tmp_path)
    path.write_bytes(dump)
    with pytest.raises(tools.ToolError, match="damaged"):
        reference_setup.dblp_database(tmp_path)
    assert not path.exists() and not reference_setup.database_path(tmp_path).exists()


@pytest.mark.parametrize(("dump_date", "csv_date", "note"), [
    ("2026-07-01", "2026-12-01", ""),
    ("2026-05-01", "2026-05-01", ("The DBLP data dates from 2026-05-01 and the Retraction Watch data dates from "
                                  "2026-05-01, more than six months ago. Run peercheck --setup --refresh to renew them.")),
    ("2026-06-30", "2026-05-01", ("The Retraction Watch data dates from 2026-05-01, more than six months ago. Run "
                                  "peercheck --setup --refresh to renew it."))])
def test_note_names_the_data_older_than_six_months_and_the_command_that_renews_it(tmp_path, dump_date, csv_date,
                                                                                  note):
    database = reference_setup.database_path(tmp_path)
    dated = re.sub(rb'mdate="[^"]*"', f'mdate="{dump_date}"'.encode(), DUMP)
    dblp_database.build(with_dump(tmp_path, dated), database)
    csv_file = tmp_path / "retraction_watch.csv"
    csv_file.write_bytes(CSV.read_bytes())
    stamp = datetime.datetime.fromisoformat(f"{csv_date}T12:00:00").timestamp()
    os.utime(csv_file, (stamp, stamp))
    assert reference_setup.age_note(database, csv_file, today=datetime.date(2026, 12, 6)) == note


def test_note_on_old_data_passes_over_files_that_are_missing(tmp_path):
    assert reference_setup.age_note(tmp_path / "dblp.sqlite", tmp_path / "retraction_watch.csv") == ""


class _Dropping(BaseHTTPRequestHandler):
    """Serve a payload, cutting the first answer in half as a dropped connection does, and honor byte ranges."""

    payload = b"\x1f\x8b" + bytes(range(256)) * 400
    answers: ClassVar[list[str]] = []
    drop_every_answer = False

    def do_GET(self):
        start = int(self.headers.get("Range", "bytes=0-")[6:].rstrip("-") or 0)
        first = not self.answers
        self.answers.append(self.headers.get("Range", ""))
        self.send_response(206 if start else 200)
        self.send_header("Content-Length", str(len(self.payload) - start))
        self.end_headers()
        body = self.payload[start:]
        self.wfile.write(body[: len(body) // 2] if first or self.drop_every_answer else body)
        self.close_connection = True

    def log_message(self, *args):
        pass


class _BotCheck(BaseHTTPRequestHandler):
    """Answer every request with a page that asks a browser to prove that it is no robot."""

    def do_GET(self):
        page = b"<!DOCTYPE html><html><body>Please confirm that you are a person.</body></html>"
        self.send_response(200)
        self.send_header("Content-Length", str(len(page)))
        self.end_headers()
        self.wfile.write(page)

    def log_message(self, *args):
        pass


def _serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_fetch_resumes_a_dropped_download_from_where_it_stopped(tmp_path):
    handler = type("Handler", (_Dropping,), {"answers": []})
    server = _serve(handler)
    try:
        reference_setup._fetch(f"http://127.0.0.1:{server.server_port}/dblp.xml.gz", tmp_path / "dblp.xml.gz")
    finally:
        server.shutdown()
    assert (tmp_path / "dblp.xml.gz").read_bytes() == _Dropping.payload
    assert handler.answers[1] == f"bytes={len(_Dropping.payload) // 2}-"


def test_fetch_reports_a_download_that_keeps_dropping_and_leaves_no_file(tmp_path):
    handler = type("Handler", (_Dropping,), {"answers": [], "drop_every_answer": True})
    server = _serve(handler)
    try:
        with pytest.raises(tools.ToolError, match="run the setup again"):
            reference_setup._fetch(f"http://127.0.0.1:{server.server_port}/dblp.xml.gz", tmp_path / "dblp.xml.gz",
                                   attempts=2)
    finally:
        server.shutdown()
    assert not (tmp_path / "dblp.xml.gz").exists()


@pytest.mark.parametrize("name", ["dblp.xml.gz", "dblp.dtd", "retraction_watch.csv"])
def test_fetch_keeps_no_page_that_a_server_sends_in_place_of_the_file(tmp_path, name):
    server = _serve(_BotCheck)
    try:
        with pytest.raises(tools.ToolError, match="not the expected file"):
            reference_setup._fetch(f"http://127.0.0.1:{server.server_port}/{name}", tmp_path / name, attempts=1)
    finally:
        server.shutdown()
    assert list(tmp_path.iterdir()) == []


def test_fetch_shows_the_progress_of_a_large_download_in_megabytes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(reference_setup, "LARGE_FILE", 1000)
    monkeypatch.setattr(reference_setup, "CHUNK_BYTES", 1 << 14)
    handler = type("Handler", (_Dropping,), {"answers": ["started"]})
    server = _serve(handler)
    try:
        reference_setup._fetch(f"http://127.0.0.1:{server.server_port}/dblp.xml.gz", tmp_path / "dblp.xml.gz")
    finally:
        server.shutdown()
    assert capsys.readouterr().err.splitlines()[-1] == "Downloading dblp.xml.gz (MB): 7 of 7"
