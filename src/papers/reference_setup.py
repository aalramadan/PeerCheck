"""Setup of the reference check: download the DBLP dump with its DTD and the Retraction Watch CSV into the cache,
build the offline DBLP database from the dump, and tell when the data is old."""

from __future__ import annotations

import datetime
import gzip
import shutil
import sys
import urllib.request
import zlib
from pathlib import Path

from lxml import etree

from peercheck import dblp, tools
from peercheck.dblp_database import Database, DatabaseError
from peercheck.dblp_database import build as build_database
from peercheck.papers import retraction_watch
from peercheck.progress import Progress

DBLP_URL = "https://dblp.uni-trier.de/xml/dblp.xml.gz"
DBLP_DTD_URL = "https://dblp.uni-trier.de/xml/dblp.dtd"
DATABASE_NAME = "dblp.sqlite"
# The DBLP dump of about 1.1 GB comes slowly, and a connection that drops resumes this many times.
DOWNLOAD_ATTEMPTS = 20
CHUNK_BYTES = 1 << 20
# A download of more bytes shows its progress.
LARGE_FILE = 100 * CHUNK_BYTES
# A server may answer with a page, such as a check for robots, in place of the file. The file starts with these
# bytes, or holds them in its first part, by the end of its name.
FILE_STARTS = {".gz": b"\x1f\x8b"}
FILE_HOLDS = {".dtd": b"<!ELEMENT", ".csv": b"OriginalPaperDOI"}
HEAD_BYTES = 1 << 16
# The build reads the whole dump, and a dump that a download cut or damaged fails it with one of these.
DAMAGED_DUMP = (EOFError, gzip.BadGzipFile, zlib.error, etree.XMLSyntaxError)
# Data older than this many days gets a note that names the command that renews it.
OLD_DAYS = 183
RENEW = "peercheck --setup --refresh"


def database_path(cache: Path) -> Path:
    """Return the place of the offline DBLP database in a cache folder."""
    return dblp.files(cache)[0].with_name(DATABASE_NAME)


def missing(cache: Path | None = None) -> list[Path]:
    """Return the files that the reference check reads and the cache lacks, which install_tools fetches or builds.

    A database that is cut off or of an older schema counts as missing."""
    cache = Path(cache or tools.cache_dir()).expanduser()
    database, csv_file = database_path(cache), cache / "retraction_watch.csv"
    return [path for path, present in ((database, _is_usable(database)), (csv_file, csv_file.is_file()))
            if not present]


def install_tools(cache: Path | None = None, retraction_csv: Path | None = None, refresh: bool = False) -> list[Path]:
    """Fill the cache with the DBLP dump and its offline database and with the Retraction Watch CSV.

    A local CSV replaces the download of the Retraction Watch data. Files already present stay unless refresh is
    set. Returns the paths of the database, the dump, and the CSV."""
    cache = Path(cache or tools.cache_dir()).expanduser()
    database = dblp_database(cache, refresh)
    csv_file = cache / "retraction_watch.csv"
    if refresh or not csv_file.is_file():
        if retraction_csv:
            partial = csv_file.with_name(csv_file.name + ".partial")
            shutil.copyfile(retraction_csv, partial)
            partial.replace(csv_file)
        else:
            _refuse_download("the Retraction Watch data")
            _fetch(retraction_watch.CSV_URL, csv_file)
    return [database, dblp.files(cache)[0], csv_file]


def dblp_database(cache: Path, refresh: bool = False) -> Path:
    """Return the DBLP database of a cache, built from the dump where it is missing, cut off, or of an older schema.

    The dump stays in the cache after the build. The download, never while tools.offline() is true, and the build
    show their progress on the standard error stream. Raises OSError or tools.ToolError where it cannot."""
    target = database_path(cache)
    if not refresh and _is_usable(target):
        return target
    dump, dtd, _index = dblp.files(cache)
    for url, path in ((DBLP_URL, dump), (DBLP_DTD_URL, dtd)):
        if refresh or not path.is_file():
            _refuse_download("the DBLP dump")
            _fetch(url, path)
    print("Building the DBLP database from the dump, which takes several minutes.", file=sys.stderr)
    try:
        build_database(dump, target, dtd, progress=lambda line: print(line, file=sys.stderr))
    except DAMAGED_DUMP as exc:
        dump.unlink(missing_ok=True)
        raise tools.ToolError(f"the DBLP dump was damaged ({exc}), so PeerCheck deleted it; run peercheck --setup "
                              "again to download it anew") from exc
    return target


def age_note(database: Path, retraction_csv: Path, today: datetime.date | None = None) -> str:
    """Return a note on the DBLP data and the Retraction Watch data that are older than six months, or an empty
    string."""
    today = today or datetime.date.today()
    dated = []
    try:
        with Database(database) as opened:
            dated.append(("the DBLP data", opened.dump_date))
    except (DatabaseError, KeyError, ValueError):
        pass
    if retraction_csv.is_file():
        dated.append(("the Retraction Watch data",
                      datetime.date.fromtimestamp(retraction_csv.stat().st_mtime)))
    old = [f"{name} dates from {day.isoformat()}" for name, day in dated if (today - day).days > OLD_DAYS]
    if not old:
        return ""
    named = " and ".join(old)
    return (f"{named[0].upper()}{named[1:]}, more than six months ago. Run {RENEW} to renew "
            f"{'them' if len(old) > 1 else 'it'}.")


def _is_usable(database: Path) -> bool:
    """Tell whether a file is a complete DBLP database of the schema of this version of PeerCheck."""
    try:
        Database(database).close()
    except DatabaseError:
        return False
    return True


def _refuse_download(what: str) -> None:
    if tools.offline():
        raise tools.ToolError(f"{what} is not downloaded, and {tools.OFFLINE} keeps PeerCheck from downloads")


def _fetch(url: str, target: Path, attempts: int = DOWNLOAD_ATTEMPTS) -> None:
    """Download a public file of a published tool or dataset, resuming after a dropped connection.

    The file replaces the target only once it is complete and starts as such a file does."""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".partial")
    partial.unlink(missing_ok=True)
    expected = None
    for _ in range(attempts):
        done = partial.stat().st_size if partial.exists() else 0
        headers = {"User-Agent": "PeerCheck"} | ({"Range": f"bytes={done}-"} if done else {})
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=120) as response:
                # A server that ignores the range sends the whole file again.
                resumed = done and response.status == 206
                length = response.headers.get("Content-Length")
                expected = (done if resumed else 0) + int(length) if length else None
                with partial.open("ab" if resumed else "wb") as handle:
                    _copy(response, handle, target.name, expected, done if resumed else 0)
        except OSError:
            continue
        if expected is None or partial.stat().st_size >= expected:
            if not _looks_complete(partial, target.suffix):
                partial.unlink()
                raise tools.ToolError(f"{url} sent a page that is not the expected file; download the file in a "
                                      f"browser, save it as {target}, and run peercheck --setup again")
            partial.replace(target)
            return
    size = partial.stat().st_size if partial.exists() else 0
    partial.unlink(missing_ok=True)
    raise tools.ToolError(f"the download of {url} stopped after {size} of {expected or 'unknown'} bytes; "
                          "run the setup again")


def _copy(response, handle, name: str, expected: int | None, done: int) -> None:
    """Copy an answer to a file in pieces of a megabyte, with a progress line for a large file of known size."""
    shown = expected is not None and expected > LARGE_FILE
    progress = Progress(f"Downloading {name} (MB)", -(-expected // CHUNK_BYTES)) if shown else None
    if progress and done:
        progress.advance(done // CHUNK_BYTES)
    for chunk in iter(lambda: response.read(CHUNK_BYTES), b""):
        handle.write(chunk)
        if progress:
            progress.advance()
    if progress:
        progress.close()


def _looks_complete(path: Path, suffix: str) -> bool:
    """Tell whether a downloaded file starts as a file of its kind does, rather than as a page of the server."""
    with open(path, "rb") as handle:
        head = handle.read(HEAD_BYTES)
    if suffix in FILE_STARTS:
        return head.startswith(FILE_STARTS[suffix])
    return FILE_HOLDS[suffix] in head if suffix in FILE_HOLDS else True
