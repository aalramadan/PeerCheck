"""Keeps the records that an open index returns for a title between runs, in a SQLite file that takes each answer at
once and that several threads and runs share. A title with records and a title without one stay for 30 days."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import time
from pathlib import Path

from peercheck.papers.open_indexes import Work, title_key

DAY = 86400.0
# OpenAlex answers 100 title searches a day without a key and 1,000 with one, at up to three per title, so a venue
# with a few thousand open titles needs days to weeks to ask each once. An answer kept for a shorter time would spend
# the budget on the same titles again, and a cited work rarely enters an index within a month after its citation.
KEPT_DAYS = 30
# A run waits this many seconds for another run that writes to the file.
BUSY_SECONDS = 30.0
# A run that meets the lock of another run that sets up the file tries again after this many seconds.
RETRY_SECONDS = 0.05
SCHEMA = ("create table if not exists answers (source text not null, title text not null, author text not null, "
          "year text not null, asked real not null, works text not null, primary key (source, title, author, year))")
# A file of an earlier version keeps an answer by its title alone, also one that Crossref ranked for a first author.
EARLIER_ANSWERS = ("insert into answers select source, title, '', '', asked, works from earlier_answers "
                   "where source != 'CrossRef'")


class LookupCache:
    """The answers of the open indexes by source, folded title, and the first author and the year where a source
    takes them, in a SQLite file beside a path with the suffix .sqlite. A JSON file of an older version at the path stays untouched, and a file that cannot be opened leaves
    the answers of the run in memory."""

    def __init__(self, path: Path):
        self.path = path.with_suffix(".sqlite")
        self.turn = threading.Lock()
        try:
            self.records = self._opened_file()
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

    def known(self, source: str, title: str, author: str = "", year: str = "") -> list[Work] | None:
        """Return the records that a source gave for a title, with a first author and a year where it took them,
        within the last 30 days, or None if it gave none."""
        with self.turn, contextlib.suppress(sqlite3.Error):
            row = self.records.execute(
                "select works from answers where source = ? and title = ? and author = ? and year = ? and asked > ?",
                (source, title_key(title), author, year, time.time() - KEPT_DAYS * DAY)).fetchone()
            if row:
                return [Work(name, tuple(authors), container) for name, authors, container in json.loads(row[0])]
        return None

    def keep(self, source: str, title: str, works: list[Work], author: str = "", year: str = "") -> None:
        """Write the records that a source gave for a title, with a first author and a year where it took them. A
        file that another run holds too long keeps nothing."""
        rows = json.dumps([[work.title, list(work.authors), work.container] for work in works])
        with self.turn, contextlib.suppress(sqlite3.Error):
            self.records.execute("insert or replace into answers values (?, ?, ?, ?, ?, ?)",
                                 (source, title_key(title), author, year, time.time(), rows))

    def save(self) -> None:
        """Do nothing, since each answer is in the file once it comes. The caller of an older version calls it."""

    def _opened_file(self) -> sqlite3.Connection:
        """Open the file, again while another run sets it up, since the switch to the log mode waits for no lock."""
        deadline = time.monotonic() + BUSY_SECONDS
        while True:
            try:
                return self._opened(str(self.path))
            except sqlite3.OperationalError as error:
                if "locked" not in str(error) or time.monotonic() >= deadline:
                    raise
                time.sleep(RETRY_SECONDS)

    def _opened(self, name: str) -> sqlite3.Connection:
        records = sqlite3.connect(name, timeout=BUSY_SECONDS, isolation_level=None, check_same_thread=False)
        try:
            # The log mode of a write-ahead file lets one run read while another writes.
            records.execute("pragma journal_mode=wal")
            records.execute("begin immediate")
            columns = {row[1] for row in records.execute("pragma table_info(answers)")}
            if columns and "author" not in columns:
                records.execute("alter table answers rename to earlier_answers")
                records.execute(SCHEMA)
                records.execute(EARLIER_ANSWERS)
                records.execute("drop table earlier_answers")
            records.execute(SCHEMA)
            records.execute("delete from answers where asked <= ?", (time.time() - KEPT_DAYS * DAY,))
            records.execute("commit")
        except sqlite3.Error:
            records.close()
            raise
        return records

