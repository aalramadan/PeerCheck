"""Tests of the local web page: the commands it runs, the runs it follows and stops, the uploads it keeps, and the
requests it refuses."""

import csv
import http.client
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

import pytest

from peercheck import cli, dblp_database, gui
from peercheck.papers import reference_setup

SAMPLES = Path(__file__).resolve().parents[1] / "examples"
DBLP_DUMP = Path(__file__).resolve().parent / "fixtures" / "dblp" / "dblp.xml"
# A stand-in for peercheck that prints progress lines, waits for a file where one is named, writes its reports, and
# ends with the status that the environment gives.
STAND_IN = """
import os, pathlib, signal, subprocess, sys, time
arguments = sys.argv[1:]
out = pathlib.Path(arguments[arguments.index("--out") + 1])
print("arguments: " + " ".join(arguments), file=sys.stderr)
print("lasting verdicts: " + os.environ.get("PEERCHECK_LASTING_VERDICTS", "no"), file=sys.stderr)
if os.environ.get("STAND_IN_CHILD"):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    sleeper = "import signal, time; signal.signal(signal.SIGINT, signal.SIG_IGN); time.sleep(600)"
    child = subprocess.Popen([sys.executable, "-c", sleeper])
    pathlib.Path(os.environ["STAND_IN_CHILD"]).write_text(str(child.pid))
print("Checking papers: 1 of 3", file=sys.stderr)
release = os.environ.get("STAND_IN_RELEASE")
while release and not os.path.exists(release):
    time.sleep(0.05)
code = int(os.environ.get("STAND_IN_EXIT", "0"))
if code == 2:
    print("peercheck: the template cannot be read", file=sys.stderr)
    sys.exit(code)
print("Checking papers: 3 of 3", file=sys.stderr)
out.with_suffix(".html").write_text("<p>Made-up report</p>")
out.write_text("Paper\\n1\\n")
print(f"3 papers checked, 1 needs review. Report: {out.with_suffix('.html')} and {out}")
for note in filter(None, os.environ.get("STAND_IN_NOTES", "").split("|")):
    print(note, file=sys.stderr)
sys.exit(code)
"""


@pytest.fixture
def server(tmp_path):
    """Serve the page of one session from a folder inside a temporary folder, on a free port."""
    root = tmp_path / "session"
    root.mkdir()
    running = gui.Server(0, "icse-2027", root)
    threading.Thread(target=running.serve_forever, daemon=True).start()
    yield running
    running.shutdown()
    running.server_close()


@pytest.fixture
def stand_in(server, tmp_path):
    """Let the server run the stand-in in place of peercheck."""
    script = tmp_path / "stand_in.py"
    script.write_text(STAND_IN, encoding="utf-8")
    server.program = [sys.executable, str(script)]
    return server


def call(server, method, path, body=None, token=True, host=None, headers=None):
    """Send one request to the server and return its status and body."""
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=300)
    headers = {"Host": host or f"127.0.0.1:{server.server_port}", **(headers or {})}
    if token:
        headers["X-PeerCheck-Token"] = server.token
    connection.request(method, path, body=body, headers=headers)
    reply = connection.getresponse()
    data = reply.read()
    connection.close()
    return reply.status, data


def start_run(server, uploads, options):
    """Upload (field, file) pairs to a new run, start it with the options, and return the answer of the start."""
    run = json.loads(call(server, "POST", "/api/new")[1])["run"]
    for field, path in uploads:
        status, _ = call(server, "PUT", f"/api/file?run={run}&field={field}&name={path.name}", path.read_bytes())
        assert status == 200
    status, data = call(server, "POST", "/api/start", json.dumps({"run": run, **options}).encode())
    return status, json.loads(data)


def state(server):
    """Return the state of the newest run as the page reads it."""
    status, data = call(server, "GET", "/api/state")
    assert status == 200
    return json.loads(data)["run"]


def wait_for(server, ready, seconds=60):
    """Ask for the state until ready holds for it, as the page does, and return that state."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        current = state(server)
        if ready(current):
            return current
        time.sleep(0.1)
    raise AssertionError(f"the run never reached the state: {state(server)}")


def finished_run(server, uploads, options):
    """Start a run and return its state once it ended."""
    status, data = start_run(server, uploads, options)
    assert status == 200, data
    return wait_for(server, lambda current: not current["running"])


def alive(pid):
    """Tell whether a process runs, counting a process that ended but was not yet reaped as gone."""
    stat = Path(f"/proc/{pid}/stat")
    try:
        return stat.read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (FileNotFoundError, ProcessLookupError):
        return False


def test_papers_command_passes_the_uploaded_files_and_leaves_the_checks_to_the_venue_rules(tmp_path):
    (tmp_path / "authors").mkdir()
    (tmp_path / "authors" / "authors.csv").write_text("paper,first,last,email,affiliation\n")
    arguments = gui.command("papers", {"profile": "fse-2027"}, tmp_path)
    assert arguments[:4] == ["--template", "fse-2027", "--papers", str(tmp_path / "pdfs")]
    assert arguments[arguments.index("--authors") + 1] == str(tmp_path / "authors" / "authors.csv")
    assert "--checks" not in arguments and "--submissions" not in arguments


def test_page_offers_the_default_rules_before_the_shipped_examples(tmp_path):
    keys = [choice["key"] for choice in gui.Server(0, None, tmp_path).profiles()]
    assert keys == ["default", "fse-2027", "icse-2027"]


def test_page_offers_the_profile_of_the_session_first_and_each_choice_once(tmp_path):
    keys = [choice["key"] for choice in gui.Server(0, "icse-2027", tmp_path).profiles()]
    assert keys == ["icse-2027", "default", "fse-2027"]


def test_reviews_command_hands_the_uploaded_csv_file_to_the_review_checks(tmp_path):
    (tmp_path / "reviews").mkdir()
    (tmp_path / "reviews" / "reviews.csv").write_text("paper,review,Comments for authors\n1,A,Fine.\n")
    arguments = gui.command("reviews", {"profile": "icse-2027"}, tmp_path)
    assert arguments[:4] == ["--template", "icse-2027", "--reviews", str(tmp_path / "reviews" / "reviews.csv")]
    assert arguments[4:] == ["--out", str(tmp_path / "report.csv")]


def test_reviews_run_without_a_reviews_file_is_refused(tmp_path):
    with pytest.raises(gui.RequestError, match="CSV file of the reviews"):
        gui.command("reviews", {"profile": "icse-2027"}, tmp_path)


def test_unknown_kind_of_run_is_refused(tmp_path):
    with pytest.raises(gui.RequestError):
        gui.command("delete", {"profile": "icse-2027"}, tmp_path)


def test_upload_keeps_only_the_base_name_of_a_file(tmp_path):
    assert gui.upload_path(tmp_path, "pdfs", "../../etc/conf-paper1.pdf") == tmp_path / "pdfs" / "conf-paper1.pdf"
    assert gui.upload_path(tmp_path, "pc", "C:\\lists\\pc.csv") == tmp_path / "pc" / "pc.csv"


@pytest.mark.parametrize(("field", "name"), [("scripts", "run.sh"), ("pdfs", ".bashrc"), ("pdfs", "")])
def test_upload_refuses_unknown_fields_and_hidden_or_empty_names(tmp_path, field, name):
    with pytest.raises(gui.RequestError):
        gui.upload_path(tmp_path, field, name)


def test_requests_addressed_to_another_host_are_refused(server):
    assert call(server, "GET", "/", host=f"rebound.example:{server.server_port}")[0] == 403


def test_requests_through_another_port_of_a_local_name_are_answered(server):
    assert call(server, "GET", "/", token=False, host="localhost:9000")[0] == 200
    assert call(server, "GET", "/", token=False, host="localhost")[0] == 200
    assert call(server, "POST", "/api/new", host="127.0.0.1:9000")[0] == 200


def test_uploads_and_runs_need_the_token_of_the_session(server):
    assert call(server, "POST", "/api/new", token=False)[0] == 403
    status, data = call(server, "POST", "/api/new")
    assert status == 200 and json.loads(data)["run"]


def test_page_and_profiles_load_without_the_token(server):
    status, page = call(server, "GET", "/", token=False)
    assert status == 200 and b"<title>PeerCheck</title>" in page
    profiles = json.loads(call(server, "GET", "/api/profiles", token=False)[1])["profiles"]
    assert profiles[0]["key"] == "icse-2027"


def test_profile_outside_the_offered_list_is_refused(server, tmp_path):
    status, data = start_run(server, [], {"kind": "conflicts", "profile": str(tmp_path / "venue.yaml")})
    assert status == 400 and data["error"] == "unknown template"


def test_files_of_an_unknown_run_or_name_are_not_served(server):
    run = json.loads(call(server, "POST", "/api/new")[1])["run"]
    assert call(server, "GET", "/runs/unknown/report.html")[0] == 404
    assert call(server, "GET", f"/runs/{run}/report.html")[0] == 404
    assert call(server, "GET", f"/runs/{run}/../../secret.txt")[0] == 404


def test_run_ids_that_the_session_did_not_issue_are_refused(server, tmp_path):
    (tmp_path / "report.html").write_text("a report that another program left in the temporary folder")
    assert call(server, "GET", "/runs/../report.html", token=False)[0] == 404
    assert call(server, "PUT", "/api/file?run=..&field=pdfs&name=paper1.pdf", b"%PDF-1.4\n")[0] == 400
    assert not (tmp_path / "pdfs").exists()


def test_requests_that_fail_inside_the_server_get_an_answer_with_the_reason(server):
    run = json.loads(call(server, "POST", "/api/new")[1])["run"]
    too_long = quote("\u00e9" * 126 + ".pdf")
    status, data = call(server, "PUT", f"/api/file?run={run}&field=pdfs&name={too_long}", b"%PDF")
    assert status == 400 and json.loads(data)["error"]
    status, data = call(server, "PUT", f"/api/file?run={run}&field=pdfs&name=a.pdf", b"%PDF",
                        headers={"Content-Length": "abc"})
    assert status == 400 and json.loads(data)["error"]
    options = {"run": run, "kind": "papers", "profile": ["icse-2027"]}
    status, data = call(server, "POST", "/api/start", json.dumps(options).encode())
    assert status == 400 and json.loads(data)["error"]
    assert call(server, "POST", "/api/new", token=False, headers={"X-PeerCheck-Token": "\u00e9\u00e9"})[0] == 403


def test_page_offers_only_the_file_formats_that_peercheck_reads():
    accepted = re.findall(r'accept="([^"]*)"', gui.PAGE.read_text(encoding="utf-8"))
    assert {kind for kinds in accepted for kind in kinds.split(",")} == {".pdf", ".csv"}


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP], ids=lambda number: number.name)
def test_page_deletes_the_folder_of_uploads_when_a_signal_stops_it(tmp_path, number):
    command = [sys.executable, "-m", "peercheck", "--gui"]
    # The command true stands in for the browser that the page opens.
    environment = {**os.environ, "TMPDIR": str(tmp_path), "BROWSER": "true"}
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True, env=environment) as page:
        try:
            assert "PeerCheck runs at" in page.stdout.readline()
            assert list(tmp_path.glob("peercheck-gui-*"))
            page.send_signal(number)
            assert page.wait(timeout=30) == 0
        finally:
            page.kill()
    assert not list(tmp_path.glob("peercheck-gui-*"))


def test_page_runs_the_conflict_check_and_returns_its_rows(server, monkeypatch, tmp_path):
    # A cache with the DBLP database of the fixture dump keeps the run from the DBLP copy of the machine and from the
    # download of the first run, which the command of the page would start.
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    dblp_database.build(DBLP_DUMP, reference_setup.database_path(tmp_path / "cache" / "peercheck"))
    outcome = finished_run(server, [("authors", SAMPLES / "authors.csv"), ("pc", SAMPLES / "committee.csv")],
                           {"kind": "conflicts", "profile": "icse-2027"})
    assert outcome["status"] == "done", outcome["log"]
    assert outcome["summary"] == "2 possible conflicts: 2 email domain."
    status, table = call(server, "GET", outcome["table"])
    assert status == 200 and sorted(row["Paper"] for row in csv.DictReader(io.StringIO(table.decode("utf-8-sig")))) == [
        "2", "3"]
    assert call(server, "GET", outcome["report"])[0] == 200


def test_page_runs_a_papers_check_and_serves_its_report(server, tmp_path):
    # A template without the reference check keeps the run offline.
    template = tmp_path / "venue.yaml"
    template.write_text("checks:\n  hidden_text:\n", encoding="utf-8")
    server.profile = str(template)
    outcome = finished_run(server, [("pdfs", SAMPLES / "papers" / "conf2027-paper4.pdf")],
                           {"kind": "papers", "profile": str(template)})
    assert outcome["status"] == "done", outcome["log"]
    assert outcome["summary"] == "1 paper checked, 1 needs review."
    reply, page = call(server, "GET", outcome["report"])
    assert reply == 200 and b"hidden-text.white-text" in page


def test_server_in_a_container_listens_on_every_address_but_answers_only_local_names(tmp_path):
    running = gui.Server(0, "icse-2027", tmp_path, host="0.0.0.0")
    threading.Thread(target=running.serve_forever, daemon=True).start()
    try:
        assert running.server_address[0] == "0.0.0.0"
        assert call(running, "GET", "/", token=False, host="localhost:8765")[0] == 200
        assert call(running, "GET", "/", token=False, host="rebound.example:8765")[0] == 403
    finally:
        running.shutdown()
        running.server_close()


def test_gui_in_the_docker_image_listens_on_its_address_and_port_without_a_browser(monkeypatch):
    monkeypatch.setenv("PEERCHECK_GUI_HOST", "0.0.0.0")
    monkeypatch.setenv("PEERCHECK_GUI_PORT", "8765")
    served = []
    monkeypatch.setattr(cli.gui, "serve", lambda *args: served.append(args) or 0)
    assert cli.main(["--gui"]) == 0
    assert served == [(None, 8765, False, "0.0.0.0")]


def test_papers_command_reads_a_folder_of_the_disk_in_place_and_reports_into_the_working_folder(tmp_path,
                                                                                               monkeypatch):
    pdfs, work = tmp_path / "submissions", tmp_path / "work"
    pdfs.mkdir()
    work.mkdir()
    monkeypatch.chdir(work)
    arguments = gui.command("papers", {"profile": "fse-2027", "pdf_folder": str(pdfs)}, tmp_path / "run")
    assert arguments[arguments.index("--papers") + 1] == str(pdfs)
    assert arguments[arguments.index("--out") + 1] == str(work / "papers-report.csv")


def test_command_writes_the_reports_into_the_folder_that_the_page_names(tmp_path):
    (tmp_path / "reviews").mkdir()
    (tmp_path / "reviews" / "reviews.csv").write_text("paper,review,Comments for authors\n1,A,Fine.\n")
    arguments = gui.command("reviews", {"profile": "icse-2027", "report_folder": str(tmp_path / "kept")}, tmp_path)
    assert arguments[-2:] == ["--out", str(tmp_path / "kept" / "reviews-report.csv")]


def test_papers_command_refuses_a_pdf_folder_that_does_not_exist(tmp_path):
    with pytest.raises(gui.RequestError, match="does not exist"):
        gui.command("papers", {"profile": "fse-2027", "pdf_folder": str(tmp_path / "missing")}, tmp_path)


def test_start_returns_at_once_and_the_state_shows_the_newest_progress_line(stand_in, tmp_path, monkeypatch):
    release = tmp_path / "release"
    monkeypatch.setenv("STAND_IN_RELEASE", str(release))
    status, data = start_run(stand_in, [("pdfs", SAMPLES / "papers" / "conf2027-paper4.pdf")],
                             {"kind": "papers", "profile": "icse-2027"})
    assert status == 200 and data["run"]["running"]
    running = wait_for(stand_in, lambda current: current["progress"])
    assert running["progress"] == "Checking papers: 1 of 3" and running["status"] == "running"
    assert "seconds" in running and "Checking papers: 1 of 3" in running["log"]
    release.touch()
    ended = wait_for(stand_in, lambda current: not current["running"])
    assert ended["status"] == "done" and ended["summary"] == "3 papers checked, 1 needs review."
    assert ended["progress"] == "Checking papers: 3 of 3"
    assert ended["id"] == running["id"] == data["run"]["id"]
    assert call(stand_in, "GET", ended["report"])[0] == 200 and call(stand_in, "GET", ended["table"])[0] == 200


def test_a_second_run_is_refused_while_one_is_going(stand_in, tmp_path, monkeypatch):
    monkeypatch.setenv("STAND_IN_RELEASE", str(tmp_path / "release"))
    assert start_run(stand_in, [], {"kind": "papers", "profile": "icse-2027"})[0] == 200
    status, data = start_run(stand_in, [], {"kind": "papers", "profile": "icse-2027"})
    assert status == 400 and "another check is running" in data["error"]
    (tmp_path / "release").touch()
    wait_for(stand_in, lambda current: not current["running"])


def test_run_that_ends_with_status_1_shows_its_report_with_its_notes(stand_in, monkeypatch):
    note = "The reference check stayed out of this run, since its data could not be set up: offline."
    monkeypatch.setenv("STAND_IN_EXIT", "1")
    monkeypatch.setenv("STAND_IN_NOTES", note)
    ended = finished_run(stand_in, [], {"kind": "papers", "profile": "icse-2027"})
    assert ended["status"] == "notes" and ended["notes"] == [note]
    assert ended["summary"] == "3 papers checked, 1 needs review."
    assert call(stand_in, "GET", ended["report"])[0] == 200


def test_run_that_stops_with_an_error_shows_no_report(stand_in, monkeypatch):
    monkeypatch.setenv("STAND_IN_EXIT", "2")
    ended = finished_run(stand_in, [], {"kind": "papers", "profile": "icse-2027"})
    assert ended["status"] == "failed" and ended["report"] is None
    assert "the template cannot be read" in ended["log"]


@pytest.mark.skipif(not Path("/proc/self/stat").is_file(), reason="reads the state of processes from /proc")
def test_stop_ends_the_run_with_all_of_its_child_processes(stand_in, tmp_path, monkeypatch):
    monkeypatch.setattr(gui, "STOP_SECONDS", 0.5)
    child = tmp_path / "child.pid"
    monkeypatch.setenv("STAND_IN_CHILD", str(child))
    monkeypatch.setenv("STAND_IN_RELEASE", str(tmp_path / "release"))
    start_run(stand_in, [], {"kind": "papers", "profile": "icse-2027"})
    wait_for(stand_in, lambda current: current["progress"])
    pid = int(child.read_text())
    status, data = call(stand_in, "POST", "/api/stop")
    assert status == 200 and json.loads(data)["run"]["status"] in {"stopping", "stopped"}
    ended = wait_for(stand_in, lambda current: not current["running"], seconds=30)
    assert ended["status"] == "stopped" and ended["report"] is None
    deadline = time.monotonic() + 10
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not alive(pid)


def test_a_reviews_run_without_a_report_folder_keeps_its_verdicts_in_the_cache(stand_in, tmp_path):
    reviews = tmp_path / "reviews.csv"
    reviews.write_text("paper,review,Comments for authors\n1,A,Fine.\n")
    passing = finished_run(stand_in, [("reviews", reviews)], {"kind": "reviews", "profile": "icse-2027"})
    kept = finished_run(stand_in, [("reviews", reviews)], {"kind": "reviews", "profile": "icse-2027",
                                                           "report_folder": str(tmp_path / "kept")})
    assert "lasting verdicts: 1" in passing["log"] and "lasting verdicts: no" in kept["log"]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run the script of the page")
@pytest.mark.parametrize(("folder", "ending"), [
    (None, "a new start goes on from them."), ("/data/kept", "a new start with this report folder goes on from them.")])
def test_page_says_after_a_stopped_reviews_run_that_a_new_start_goes_on_from_the_saved_verdicts(folder, ending):
    endings = re.search(r"const endings = \{.*?\n\};", gui.PAGE.read_text(encoding="utf-8"), re.DOTALL).group(0)
    run = json.dumps({"kind": "reviews", "folder": folder})
    shown = subprocess.run(["node", "-e", f"{endings}\nconsole.log(endings.stopped({run}))"], capture_output=True,
                           text=True, check=True).stdout.strip()
    assert shown.startswith("The run was stopped. The verdicts of the reviews labeled so far are saved")
    assert shown.endswith(ending)


def test_stop_without_a_run_going_is_refused(stand_in):
    status, data = call(stand_in, "POST", "/api/stop")
    assert status == 400 and json.loads(data)["error"]


def test_run_of_a_pdf_folder_copies_nothing_and_keeps_its_reports_in_the_named_folder(stand_in, tmp_path):
    pdfs, kept = tmp_path / "submissions", tmp_path / "kept"
    pdfs.mkdir()
    (pdfs / "conf2027-paper1.pdf").write_bytes(b"%PDF-1.4\n")
    run = json.loads(call(stand_in, "POST", "/api/new")[1])["run"]
    options = {"run": run, "kind": "papers", "profile": "icse-2027", "pdf_folder": str(pdfs),
               "report_folder": str(kept)}
    assert call(stand_in, "POST", "/api/start", json.dumps(options).encode())[0] == 200
    ended = wait_for(stand_in, lambda current: not current["running"])
    assert f"--papers {pdfs} " in ended["log"] and ended["folder"] == str(kept)
    assert not (stand_in.root / run / "pdfs").exists()
    assert (kept / "papers-report.html").is_file() and (kept / "papers-report.csv").is_file()
    status, page = call(stand_in, "GET", ended["report"])
    assert status == 200 and b"Made-up report" in page


def test_state_and_stop_need_the_token_of_the_session(stand_in):
    assert call(stand_in, "GET", "/api/state", token=False)[0] == 403
    assert call(stand_in, "POST", "/api/stop", token=False)[0] == 403


def test_state_before_any_run_holds_no_run(stand_in):
    assert state(stand_in) is None


@pytest.mark.skipif(not Path("/proc/self/stat").is_file(), reason="reads the state of processes from /proc")
def test_closing_the_server_ends_a_run_that_is_going(tmp_path, monkeypatch):
    script = tmp_path / "stand_in.py"
    script.write_text(STAND_IN, encoding="utf-8")
    child = tmp_path / "child.pid"
    monkeypatch.setenv("STAND_IN_CHILD", str(child))
    monkeypatch.setenv("STAND_IN_RELEASE", str(tmp_path / "release"))
    (tmp_path / "session").mkdir()
    running = gui.Server(0, "icse-2027", tmp_path / "session")
    running.program = [sys.executable, str(script)]
    threading.Thread(target=running.serve_forever, daemon=True).start()
    try:
        start_run(running, [], {"kind": "papers", "profile": "icse-2027"})
        wait_for(running, lambda current: current["progress"])
    finally:
        running.shutdown()
        running.server_close()
    pid = int(child.read_text())
    deadline = time.monotonic() + 10
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not alive(pid)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to read the script of the page")
def test_script_of_the_page_is_valid_javascript(tmp_path):
    script = re.search(r"<script>(.*)</script>", gui.PAGE.read_text(encoding="utf-8"), re.DOTALL).group(1)
    (tmp_path / "page.js").write_text(script, encoding="utf-8")
    checked = subprocess.run(["node", "--check", str(tmp_path / "page.js")], capture_output=True, text=True,
                             check=False)
    assert checked.returncode == 0, checked.stderr


def test_log_tail_keeps_whole_lines_of_a_long_log_and_all_of_a_short_one(tmp_path, monkeypatch):
    monkeypatch.setattr(gui, "LOG_TAIL_BYTES", 100)
    log = tmp_path / "log.txt"
    log.write_text("".join(f"Checking papers: {count} of 50\n" for count in range(1, 51)))
    tail = gui._tail(log)
    assert tail[-1] == "Checking papers: 50 of 50" and all(line.startswith("Checking papers: ") for line in tail)
    assert len(tail) < 50
    log.write_text("Found authors.csv, which the run reads as --authors.\n")
    assert gui._tail(log) == ["Found authors.csv, which the run reads as --authors."]
