"""Saved results of a paper run: one line per paper and stage in a file beside the report, which a later run reads
to skip the PDFs that it already checked."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # Python 3.10 lacks typing.Self, and the annotations of this module are never evaluated at run time.
    from typing_extensions import Self

try:
    import fcntl
except ImportError:
    # Windows has no such locks, therefore two runs on one report are not told apart there.
    fcntl = None

CHUNK_BYTES = 1 << 20
_PACKAGE = Path(__file__).resolve().parent.parent


class SavedResults:
    """The results of the stages of each paper, kept in a file of JSON lines that grows as the run goes on.

    A result counts only under the key that it was saved with, which names the PDF, the settings, and the version of
    the checks behind it. The file needs no orderly end, since a line that a stopped run cut short is passed over.
    A stage names the kind of its result in its first word, such as references or the detector of a verdict. One run
    at a time holds the file, and a second run on the same report stops with an OSError."""

    def __init__(self, path: Path, keep_all: bool = False):
        self.path = path
        # A file that runs of several inputs share, such as the verdicts of the page, keeps the results of each input.
        self.keep_all = keep_all
        self._records: dict[tuple[int, str], tuple[str, object]] = {}
        self._used: set[tuple[int, str]] = set()
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = _opened_by_one_run(path)
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    record = json.loads(line)
                    self._records[(int(record["paper"]), str(record["stage"]))] = (record["key"], record["result"])
                except (ValueError, KeyError, TypeError):
                    continue

    def get(self, paper_id: int, stage: str, key: str) -> object | None:
        """Return the saved result of one stage of a paper, or None when none was saved under this key."""
        saved_key, result = self._records.get((paper_id, stage), ("", None))
        if saved_key != key:
            return None
        self._used.add((paper_id, stage))
        return result

    def put(self, paper_id: int, stage: str, key: str, result: object) -> None:
        """Save the result of one stage of a paper at once, so that a run that stops keeps it."""
        with self._lock:
            self._records[(paper_id, stage)] = (key, result)
            self._used.add((paper_id, stage))
            self._handle.write(self._line(paper_id, stage) + "\n")
            self._handle.flush()

    def close(self) -> None:
        """Rewrite the file without the results of removed PDFs and reviews.

        Of each kind of result that this run read or saved, only the results that it used stay, unless the file keeps
        all. A kind that the run left out stays whole, such as the references of a run without the reference check."""
        kinds = {_kind(stage) for _paper, stage in self._used}
        kept = sorted(place for place in self._records
                      if self.keep_all or place in self._used or _kind(place[1]) not in kinds)
        partial = self.path.with_name(self.path.name + ".partial")
        partial.write_text("".join(self._line(*place) + "\n" for place in kept), encoding="utf-8")
        if fcntl is None:
            # Windows replaces no file that is open.
            self._handle.close()
        # The lock ends after the new file stands, so that no other run opens the file that goes.
        partial.replace(self.path)
        self._handle.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, failure, *_details) -> None:
        # A run that stops has not read every result yet, therefore its file keeps them all.
        if failure is None:
            self.close()
        else:
            self._handle.close()

    def _line(self, paper_id: int, stage: str) -> str:
        key, result = self._records[(paper_id, stage)]
        # The ASCII form holds every text, also a half of a character from a PDF, which UTF-8 cannot hold.
        return json.dumps({"paper": paper_id, "stage": stage, "key": key, "result": result})


def _kind(stage: str) -> str:
    return stage.partition(" ")[0]


def _opened_by_one_run(path: Path):
    """Open the file for appending and take its lock, which ends with the process."""
    while True:
        handle = path.open("a", encoding="utf-8")
        if fcntl is None:
            return handle
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            raise OSError(f"another run of PeerCheck holds {path.name}; wait for its end, or give this run another "
                          "report with --out") from None
        # A run that ended in between replaced the file, and its lock sat on the file that went.
        if os.fstat(handle.fileno()).st_ino == path.stat().st_ino:
            return handle
        handle.close()


class NoResults:
    """Stands in for the saved results of a run that keeps none."""

    def get(self, paper_id: int, stage: str, key: str) -> None:
        """Return None, since no result is saved."""

    def put(self, paper_id: int, stage: str, key: str, result: object) -> None:
        """Keep nothing."""

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_details) -> None:
        return None


def digest(*parts: object) -> str:
    """Return one short key for some values, such as the digest of a PDF and the settings of a check."""
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:32]


def file_digest(path: Path) -> str:
    """Return the SHA-256 of the bytes of a file."""
    sha = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK_BYTES), b""):
            sha.update(chunk)
    return sha.hexdigest()


def code_digest() -> str:
    """Return a digest of the source of PeerCheck, so that results saved by another version of a check do not count."""
    sha = hashlib.sha256()
    for path in sorted(_PACKAGE.rglob("*.py")):
        sha.update(path.relative_to(_PACKAGE).as_posix().encode("utf-8"))
        sha.update(path.read_bytes())
    return sha.hexdigest()[:16]
