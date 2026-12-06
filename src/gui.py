"""Local web page of PeerCheck: a server of the standard library that runs the checks on uploaded files or on a
folder of the disk, one run at a time in the background, and tells the page its progress.

The server answers only requests addressed to 127.0.0.1 or localhost, and every upload or run needs the token of
the session, which only the page that the server printed holds."""

from __future__ import annotations

import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from peercheck import profile as profiles
from peercheck.reviews.cli import LASTING_VERDICTS

PAGE = Path(__file__).with_name("gui.html")
# The page answers only requests addressed to these names, on any port, since docker run -p and SSH tunnels forward
# another port to the port of the server.
LOCAL_NAMES = ("127.0.0.1", "localhost")
# A container listens on every address, 0.0.0.0, and docker run -p publishes its port on a local name.
LISTEN_ADDRESSES = LOCAL_NAMES + ("0.0.0.0",)
# A closed terminal sends SIGHUP and docker stop sends SIGTERM; each ends the page as Ctrl+C does.
STOP_SIGNALS = tuple(getattr(signal, name) for name in ("SIGTERM", "SIGHUP") if hasattr(signal, name))
# RequestError and json.JSONDecodeError are ValueErrors; a full disk or a file name that the file system refuses
# raises OSError, and an option of the wrong type raises TypeError.
REQUEST_ERRORS = (OSError, TypeError, ValueError)
# The upload fields of the page: the folder field takes many PDFs, and a single field takes one CSV file.
FOLDER_FIELDS = ("pdfs",)
SINGLE_FIELDS = ("authors", "submissions", "canaries", "pc", "reviews")
RUN_FILES = {"report.html": "text/html; charset=utf-8",
             "report.csv": "text/csv; charset=utf-8",
             "log.txt": "text/plain; charset=utf-8"}
LOG_LINES = 40
# The end of the log that the page shows, read from the end of the file, since a run of hours writes a long log.
LOG_TAIL_BYTES = 64 * 1024
NOTE_LINES = 50
# A line of progress, such as "Checking papers: 120 of 1,000, about 6 min left".
PROGRESS_LINE = re.compile(r"^[^:]+: [\d,]+ of [\d,]+")
# The last line of a command counts its results, such as "5 papers checked, 3 need review. Report: ...".
SUMMARY_END = re.compile(r"\s*Report: .*$")
# Seconds that a stopped run has to end on its own before the server kills it with its child processes.
STOP_SECONDS = 10.0
UPLOAD_CHUNK = 1024 * 1024


class RequestError(ValueError):
    """A request of the page that the server refuses, with the reason that the page shows."""


def command(kind: str, options: dict, folder: Path) -> list[str]:
    """Return the arguments of peercheck for one run of the page, with the files uploaded to its folder."""
    venue = ["--template", options["profile"]] if options.get("profile") else []

    def single(field: str) -> list[str]:
        files = sorted((folder / field).iterdir()) if (folder / field).is_dir() else []
        return [f"--{field}", str(files[0])] if files else []

    reports = ["--out", str(report_csv(kind, options, folder))]
    if kind == "papers":
        return [*venue, "--papers", str(pdf_folder(options, folder)), *reports, *single("authors"),
                *single("submissions")]
    if kind == "reviews":
        if not single("reviews"):
            raise RequestError("a reviews run needs the CSV file of the reviews")
        return [*venue, *single("reviews"), *reports, *single("canaries")]
    if kind == "conflicts":
        return [*venue, "--conflicts", *single("authors"), *single("pc"), *reports]
    raise RequestError(f"unknown kind of run: {kind}")


def report_csv(kind: str, options: dict, folder: Path) -> Path:
    """Return the CSV report of a run: in the folder that the page names, else in the working folder of the server
    for a folder of the disk, else in the folder of the run, which the server deletes when it stops."""
    named = str(options.get("report_folder") or "").strip()
    if not named and not str(options.get("pdf_folder") or "").strip():
        return folder / "report.csv"
    return (Path(named).expanduser() if named else Path.cwd()).resolve() / f"{kind}-report.csv"


def pdf_folder(options: dict, folder: Path) -> Path:
    """Return the folder of the PDFs: a folder of the disk that the page names, read in place, or the uploads."""
    named = str(options.get("pdf_folder") or "").strip()
    if not named:
        return folder / "pdfs"
    path = Path(named).expanduser().resolve()
    if not path.is_dir():
        raise RequestError(f"the PDF folder {path} does not exist on the computer that runs PeerCheck")
    return path


def upload_path(folder: Path, field: str, name: str) -> Path:
    """Return where an uploaded file goes in the folder of its run, keeping only the base name of the file."""
    base = Path(name.replace("\\", "/")).name
    if field not in FOLDER_FIELDS + SINGLE_FIELDS:
        raise RequestError(f"unknown field: {field}")
    if not base or base.startswith("."):
        raise RequestError(f"unusable file name: {name}")
    return folder / field / base


class Run:
    """One run of peercheck in the background: its process group, its log, its reports, and how it ended."""

    def __init__(self, run_id: str, kind: str, log: Path, csv: Path, program: list[str], arguments: list[str],
                 environment: dict[str, str]):
        self.id, self.kind, self.log = run_id, kind, log
        self.files = {"report.html": csv.with_suffix(".html"), "report.csv": csv, "log.txt": log}
        # A report from an earlier run in the same folder is no report of this run.
        self.before = {name: _modified(path) for name, path in self.files.items()}
        self.lasting = None if csv.parent == log.parent else csv.parent
        self.started, self.ended = time.monotonic(), None
        self.stopped = False
        self.code: int | None = None
        self.summary, self.notes = "", []
        with log.open("wb") as handle:
            self.process = subprocess.Popen([*program, *arguments], cwd=csv.parent, stdin=subprocess.DEVNULL,
                                            stdout=handle, stderr=subprocess.STDOUT,
                                            env={**os.environ, "PYTHONUNBUFFERED": "1", **environment},
                                            **_own_group())
        threading.Thread(target=self._wait, daemon=True).start()

    @property
    def running(self) -> bool:
        """Tell whether the run has not yet ended."""
        return self.ended is None

    def stop(self) -> None:
        """Interrupt the run as Ctrl+C does, and kill it with its child processes where it has not ended in time."""
        self.stopped = True
        _interrupt(self.process)
        timer = threading.Timer(STOP_SECONDS, lambda: self.running and self.kill())
        timer.daemon = True
        timer.start()

    def kill(self) -> None:
        """Kill the run with every child process that it started."""
        _kill_group(self.process)

    def state(self) -> dict:
        """Return what the page shows of the run."""
        tail = _tail(self.log)
        progress = next((line for line in reversed(tail) if PROGRESS_LINE.match(line)), "")
        link = f"/runs/{self.id}/"
        written = {name: link + name if name == "log.txt" or self._written(name) else None for name in self.files}
        return {"id": self.id, "kind": self.kind, "running": self.running, "status": self._status(),
                "seconds": round((self.ended or time.monotonic()) - self.started), "progress": progress,
                "log": "\n".join(tail[-LOG_LINES:]), "summary": self.summary, "notes": self.notes[:NOTE_LINES],
                "more_notes": max(0, len(self.notes) - NOTE_LINES), "report": written["report.html"],
                "table": written["report.csv"], "log_file": written["log.txt"],
                "folder": str(self.lasting) if self.lasting else None}

    def _status(self) -> str:
        if self.running:
            return "stopping" if self.stopped else "running"
        if self.stopped:
            return "stopped"
        if self.code == 0:
            return "done"
        # The commands end with 1 where they wrote the report although a check could not run, with notes after it.
        return "notes" if self.code == 1 and self.summary else "failed"

    def _written(self, name: str) -> bool:
        modified = _modified(self.files[name])
        return modified is not None and modified != self.before[name]

    def _wait(self) -> None:
        code = self.process.wait()
        if self.stopped:
            # Child processes that ignore Ctrl+C, such as the workers of the paper checks, outlive their starter.
            _kill_group(self.process)
        lines = self.log.read_text(encoding="utf-8", errors="replace").splitlines()
        last = max((index for index, line in enumerate(lines) if SUMMARY_END.search(line)), default=None)
        if last is not None:
            self.summary, self.notes = SUMMARY_END.sub("", lines[last]), lines[last + 1:]
        self.code, self.ended = code, time.monotonic()


def _own_group() -> dict:
    """Return the options of Popen that start a run in a process group of its own, which a stop ends as a whole."""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _interrupt(process: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            os.killpg(process.pid, signal.SIGINT)
    except OSError:
        pass


def _kill_group(process: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True, check=False)
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        pass


def _modified(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def _tail(log: Path) -> list[str]:
    try:
        with log.open("rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            handle.seek(max(0, size - LOG_TAIL_BYTES))
            lines = handle.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []
    # The first line of a cut log may start in the middle.
    return lines[1:] if size > LOG_TAIL_BYTES else lines


class Server(ThreadingHTTPServer):
    """The server of one session, with its token, its temporary folder, and one run at a time."""

    daemon_threads = True

    def __init__(self, port: int, profile: str | None, root: Path, host: str = "127.0.0.1") -> None:
        super().__init__((host, port), Handler)
        self.profile, self.root = profile, root
        self.token = secrets.token_urlsafe(24)
        self.program = [sys.executable, "-m", "peercheck"]
        self.changing = threading.Lock()
        self.runs: set[str] = set()
        self.started: dict[str, Run] = {}
        self.latest: Run | None = None

    def profiles(self) -> list[dict[str, str]]:
        """Return the choices of the page: the profile of the session, the default rules, then the shipped examples."""
        keys = dict.fromkeys([self.profile or profiles.DEFAULT, profiles.DEFAULT, *profiles.available()])
        # A profile given as a path shows only its file name.
        return [{"key": key, "name": profiles.load(key).name, "label": Path(key).name} for key in keys]

    def start(self, request: dict) -> dict:
        """Start one command on the files of a run in the background and return its state for the page."""
        folder = self.run_folder(str(request.get("run", "")))
        kind = str(request.get("kind", ""))
        if request.get("profile", "") not in {p["key"] for p in self.profiles()}:
            raise RequestError("unknown template")
        arguments = command(kind, request, folder)
        csv = report_csv(kind, request, folder)
        with self.changing:
            if self.latest is not None and self.latest.running:
                raise RequestError("another check is running; wait for it to end or stop it")
            if folder.name in self.started:
                raise RequestError("this run has started already; upload the files of a new run")
            csv.parent.mkdir(parents=True, exist_ok=True)
            # The verdicts of a reviews run whose report goes with the page stay in the cache for a later start.
            environment = {LASTING_VERDICTS: "1"} if kind == "reviews" and csv.parent == folder else {}
            self.latest = self.started[folder.name] = Run(folder.name, kind, folder / "log.txt", csv, self.program,
                                                          arguments, environment)
        return self.latest.state()

    def stop(self) -> dict:
        """Stop the run that is going and return its state."""
        with self.changing:
            if self.latest is None or not self.latest.running:
                raise RequestError("no check is running")
            self.latest.stop()
        return self.latest.state()

    def state(self) -> dict | None:
        """Return the state of the newest run of the session, or None before the first run."""
        return self.latest.state() if self.latest is not None else None

    def server_close(self) -> None:
        """Kill a run that is going, then close the server."""
        if self.latest is not None and self.latest.running:
            self.latest.stopped = True
            self.latest.kill()
            self.latest.process.wait()
        super().server_close()

    def new_run(self) -> str:
        """Make the folder of a new run and return its id."""
        run = secrets.token_urlsafe(16)
        (self.root / run).mkdir()
        self.runs.add(run)
        return run

    def run_folder(self, run: str) -> Path:
        """Return the folder of a run that this session made."""
        if run not in self.runs:
            raise RequestError("unknown run")
        return self.root / run


class Handler(BaseHTTPRequestHandler):
    """The requests of the page: the page itself, the profiles, uploads, runs, and the reports of each run."""

    server: Server

    def do_GET(self) -> None:
        if not self._addressed_here():
            return
        path = urlsplit(self.path).path
        if path == "/":
            self._send(HTTPStatus.OK, PAGE.read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/profiles":
            self._json(HTTPStatus.OK, {"profiles": self.server.profiles()})
        elif path == "/api/state":
            if self._with_token():
                self._json(HTTPStatus.OK, {"run": self.server.state()})
        elif path.startswith("/runs/"):
            self._run_file(path)
        else:
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_POST(self) -> None:
        if not self._addressed_here() or not self._with_token():
            return
        path = urlsplit(self.path).path
        try:
            if path == "/api/new":
                self._json(HTTPStatus.OK, {"run": self.server.new_run()})
            elif path == "/api/start":
                request = json.loads(self._body() or b"{}")
                if not isinstance(request, dict):
                    raise RequestError("a run needs its options")
                self._json(HTTPStatus.OK, {"run": self.server.start(request)})
            elif path == "/api/stop":
                self._json(HTTPStatus.OK, {"run": self.server.stop()})
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
        except REQUEST_ERRORS as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    def do_PUT(self) -> None:
        if not self._addressed_here() or not self._with_token():
            return
        query = parse_qs(urlsplit(self.path).query)
        try:
            folder = self.server.run_folder(query.get("run", [""])[0])
            target = upload_path(folder, query.get("field", [""])[0], query.get("name", [""])[0])
            target.parent.mkdir(exist_ok=True)
            self._save_body(target)
            self._json(HTTPStatus.OK, {"saved": target.name})
        except REQUEST_ERRORS as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    def log_message(self, *args) -> None:
        """Keep the terminal free of one line per request."""

    def _addressed_here(self) -> bool:
        if (self.headers.get("Host") or "").rsplit(":", 1)[0] in LOCAL_NAMES:
            return True
        self._json(HTTPStatus.FORBIDDEN, {"error": "open the page at 127.0.0.1 or localhost"})
        return False

    def _with_token(self) -> bool:
        # As bytes, since compare_digest refuses strings with characters outside ASCII.
        if secrets.compare_digest(self.headers.get("X-PeerCheck-Token", "").encode(), self.server.token.encode()):
            return True
        self._json(HTTPStatus.FORBIDDEN, {"error": "open the page from the address that peercheck --gui printed"})
        return False

    def _body(self) -> bytes:
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def _save_body(self, target: Path) -> None:
        # A PDF goes to the disk in pieces, since a batch of large files would otherwise fill the memory.
        left = int(self.headers.get("Content-Length") or 0)
        with target.open("wb") as handle:
            while left > 0:
                piece = self.rfile.read(min(left, UPLOAD_CHUNK))
                if not piece:
                    raise RequestError(f"the upload of {target.name} ended early")
                handle.write(piece)
                left -= len(piece)

    def _run_file(self, path: str) -> None:
        parts = path.split("/")
        # Only the files that a run of this session recorded, never a path that the request names.
        run = self.server.started.get(parts[2]) if len(parts) == 4 else None
        name = parts[-1]
        if run is None or name not in RUN_FILES or not run.files[name].is_file():
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        extra = {"Content-Disposition": f'attachment; filename="{name}"'} if name.endswith(".csv") else {}
        self._send(HTTPStatus.OK, run.files[name].read_bytes(), RUN_FILES[name], extra)

    def _json(self, status: HTTPStatus, data: dict) -> None:
        self._send(status, json.dumps(data, default=str).encode(), "application/json")

    def _send(self, status: HTTPStatus, body: bytes, kind: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)


def serve(profile: str | None, port: int = 0, open_browser: bool = True, host: str = "127.0.0.1") -> int:
    """Serve the page until Ctrl+C or a stop signal, then end a run that is going and delete the uploaded files."""
    for number in STOP_SIGNALS:
        signal.signal(number, signal.default_int_handler)
    with tempfile.TemporaryDirectory(prefix="peercheck-gui-") as root:
        server = Server(port, profile, Path(root), host)
        # The page opens at 127.0.0.1 even when a container listens on every address.
        url = f"http://127.0.0.1:{server.server_port}/?token={server.token}"
        try:
            print(f"PeerCheck runs at {url}\nPress Ctrl+C to stop.", flush=True)
            if open_browser:
                webbrowser.open(url)
            server.serve_forever()
        except KeyboardInterrupt:
            print()
        finally:
            server.server_close()
    return 0
