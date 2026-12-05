"""Keeps the records that an open index returns for a title between runs, in a SQLite file that takes each answer at
once and that several threads and runs share. A title with records and a title without one stay for 30 days."""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
import threading
import time
from pathlib import Path

from peercheck.papers.open_indexes import Work
from peercheck.papers.reference_match import folded

DAY = 86400.0
# OpenAlex answers 100 title searches a day without a key and 1,000 with one, at up to three per title, so a venue
# with a few thousand open titles needs days to weeks to ask each once. An answer kept for a shorter time would spend
# the budget on the same titles again, and a cited work rarely enters an index within a month after its citation.
KEPT_DAYS = 30
# A run waits this many seconds for another run that writes to the file.
BUSY_SECONDS = 30.0
TITLE_WORD = re.compile(r"[^\W_]+")
SCHEMA = ("create table if not exists answers (source text not null, title text not null, asked real not null, "
          "works text not null, primary key (source, title))")


class LookupCache:
    """The answers of the open indexes by source and folded title, in a SQLite file beside a path with the suffix
    .sqlite. A JSON file of an older version at the path stays untouched, and a file that cannot be opened leaves
    the answers of the run in memory."""

    def __init__(self, path: Path):
        self.path = path.with_suffix(".sqlite")
        self.turn = threading.Lock()
        try:
            self.records = self._opened(str(self.path))
        except sqlite3.Error:
            self.records = self._opened(":memory:")

    def works(self, source: str, title: str, lookup) -> list[Work]:
        """Return the records of a source for a title from the file, or else from the lookup, whose error passes
        on and keeps nothing."""
        known = self.known(source, title)
        if known is None:
            known = lookup(title)
            self.keep(source, title, known)
        return known

    def known(self, source: str, title: str) -> list[Work] | None:
        """Return the records that a source gave for a title within the last 30 days, or None if it gave none."""
        with self.turn, contextlib.suppress(sqlite3.Error):
            row = self.records.execute("select works from answers where source = ? and title = ? and asked > ?",
                                       (source, title_key(title), time.time() - KEPT_DAYS * DAY)).fetchone()
            if row:
                return [Work(name, tuple(authors), container) for name, authors, container in json.loads(row[0])]
        return None

    def keep(self, source: str, title: str, works: list[Work]) -> None:
        """Write the records that a source gave for a title. A file that another run holds too long keeps nothing."""
        rows = json.dumps([[work.title, list(work.authors), work.container] for work in works])
        with self.turn, contextlib.suppress(sqlite3.Error):
            self.records.execute("insert or replace into answers values (?, ?, ?, ?)",
                                 (source, title_key(title), time.time(), rows))

    def save(self) -> None:
        """Do nothing, since each answer is in the file once it comes. The caller of an older version calls it."""

    def _opened(self, name: str) -> sqlite3.Connection:
        records = sqlite3.connect(name, timeout=BUSY_SECONDS, isolation_level=None, check_same_thread=False)
        try:
            # The log mode of a write-ahead file lets one run read while another writes.
            records.execute("pragma journal_mode=wal")
            records.execute(SCHEMA)
            records.execute("delete from answers where asked <= ?", (time.time() - KEPT_DAYS * DAY,))
        except sqlite3.Error:
            records.close()
            raise
        return records


def title_key(title: str) -> str:
    """Return a title as its words in lower case without accents, the form under which the cache keeps it.

    Case, accents, and marks such as a quote or a hyphen between two words change no search of an index, while a
    hyphen that a line end leaves inside a word does, therefore the two parts of such a word stay apart."""
    return " ".join(TITLE_WORD.findall(folded(title)))
