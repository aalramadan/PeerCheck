"""Offline database of the dblp dump for the reference check and the conflict check, built by PeerCheck itself.

build() streams the dump once into one SQLite file: the publications with an index of their title words, the person
records of dblp, and the publications under each name. Database reads it, also from several processes at once."""

from __future__ import annotations

import contextlib
import datetime
import gzip
import itertools
import os
import sqlite3
import struct
import tempfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from lxml import etree

from peercheck import dblp
from peercheck.dblp import DblpIndex, PersonRecord, PersonRecords, Publication
from peercheck.models import Person
from peercheck.papers import reference_match

if TYPE_CHECKING:
    # Python 3.10 lacks typing.Self, and the annotations of this module are never evaluated at run time.
    from typing_extensions import Self

# A database of another schema number holds other tables or other words, so Database refuses it.
SCHEMA = 2
REBUILD = "Run peercheck --setup --refresh to build it again."
# No dblp name holds a line end, so a line end joins the names of one row.
SEPARATOR = "\n"
# Values that one query binds at most.
BATCH = 500
# Rows that the build hands SQLite in one call.
ROWS = 20_000
# Share of the dump between two messages of progress.
PROGRESS_STEP = 0.05
# The page size, the number of pages, and the user_version in the first 100 bytes of a SQLite file.
HEADER = struct.Struct(">16xH10xI28xI36x")
# Memory of SQLite during the build, in KiB, as SQLite takes it in a negative cache_size.
BUILD_CACHE_KIB = 262_144
_TABLES = """
create table meta(key text primary key, value text not null) without rowid;
create table publications(id integer primary key, key text not null, title text not null, year integer,
    venue text not null, doi text not null, authors text not null, editors text not null);
create virtual table titles using fts5(words, content='', tokenize='ascii');
create table names(id integer primary key, name text not null);
create table persons(pid text primary key, target text not null, disambiguation integer not null,
    names text not null, affiliations text not null, orcids text not null) without rowid;
create table staging.written(name integer not null, publication integer not null);
create table staging.keyed(key text not null, exact integer not null, pid text not null);
create table staging.listed(orcid text not null, pid text not null);
"""
_INDEXES = """
create unique index name_texts on names(name);
create table authorship(name integer not null, publication integer not null, primary key(name, publication))
    without rowid;
insert or ignore into authorship select name, publication from staging.written order by name, publication;
create table person_keys(key text not null, exact integer not null, pid text not null,
    primary key(key, exact, pid)) without rowid;
insert or ignore into person_keys select key, exact, pid from staging.keyed order by key, exact, pid;
create table person_orcids(orcid text primary key, pid text not null) without rowid;
insert or ignore into person_orcids select orcid, pid from staging.listed order by orcid, rowid;
create table words(word text primary key, titles integer not null) without rowid;
create virtual table temp.vocabulary using fts5vocab(main, titles, row);
insert into words select term, doc from temp.vocabulary;
"""
_RECORD_COLUMNS = "key, title, year, venue, doi, authors, editors"
_PERSON_COLUMNS = "pid, target, disambiguation, names, affiliations, orcids"


class DatabaseError(Exception):
    """The DBLP database is missing, cut off, or of another version of PeerCheck."""


@dataclass(frozen=True)
class Record:
    """One dblp publication with its key, title, year, venue, DOI, and authors and editors in the order of dblp."""

    key: str
    title: str
    year: int | None
    venue: str
    doi: str
    authors: tuple[str, ...]
    editors: tuple[str, ...]


def build(dump: Path, target: Path, dtd: Path | None = None,
          progress: Callable[[str], None] | None = None) -> None:
    """Build the database from the dblp dump into a file beside the target that replaces the target once complete.

    Each build writes files of its own, so that two builds at once leave each other whole. progress, when given,
    gets a line on the share of the dump read and on each later step."""
    dump, target = Path(dump), Path(target)
    dtd = Path(dtd) if dtd else dump.with_name("dblp.dtd")
    for needed in (dump, dtd):
        if not needed.is_file():
            raise FileNotFoundError(f"{needed} is missing. The DBLP database is built from the dump and its DTD.")
    target.parent.mkdir(parents=True, exist_ok=True)
    partial, staging = _own_file(target, ".partial"), _own_file(target, ".staging")
    try:
        with contextlib.closing(sqlite3.connect(partial, isolation_level=None)) as connection:
            _fill(connection, dump, dtd, staging, progress or (lambda _line: None))
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    finally:
        staging.unlink(missing_ok=True)
    partial.replace(target)


def _own_file(target: Path, suffix: str) -> Path:
    """Return a new empty file beside the target that no other build uses, named after the target."""
    handle, name = tempfile.mkstemp(suffix, f"{target.name}.", target.parent)
    os.close(handle)
    return Path(name)


def _fill(connection: sqlite3.Connection, dump: Path, dtd: Path, staging: Path, tell: Callable[[str], None]) -> None:
    """Write the records of the dump, then the indexes, the date of the dump, and the schema number."""
    # The rows that wait to be sorted go to a file of their own, which leaves no free pages in the database.
    connection.execute("attach database ? as staging", (str(staging),))
    connection.executescript(f"pragma journal_mode=off; pragma staging.journal_mode=off; pragma synchronous=off;"
                             f"pragma staging.synchronous=off; pragma cache_size=-{BUILD_CACHE_KIB}; {_TABLES}")
    writer = _Writer(connection)
    connection.execute("begin")
    for element in _elements(dump, dtd, tell):
        writer.add(element)
    writer.finish()
    connection.executemany("insert into meta values(?, ?)", [
        ("dump_date", writer.newest), ("built", datetime.date.today().isoformat()), ("dump", dump.name),
        ("publications", str(writer.publications)), ("persons", str(writer.persons)),
    ])
    connection.execute("commit")
    tell("Building the DBLP database: indexing the names and the title words.")
    connection.executescript(_INDEXES)
    tell("Building the DBLP database: merging the index of the title words.")
    connection.execute("insert into titles(titles) values('optimize')")
    connection.execute("detach database staging")
    connection.execute(f"pragma user_version={SCHEMA}")
    connection.execute("pragma journal_mode=delete")


class _Writer:
    """Hands the records of the dump to SQLite in batches and keeps the id of each name."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection
        self.names: dict[str, int] = {}
        self.rows: dict[str, list[tuple]] = {"publications": [], "titles": [], "written": [], "persons": [],
                                             "keyed": [], "listed": []}
        self.publications = self.persons = 0
        self.newest = ""

    def add(self, element) -> None:
        """Keep one record of the dump, a publication or a person record."""
        self.newest = max(self.newest, element.get("mdate") or "")
        key = element.get("key", "")
        if element.tag in dblp.PEOPLE and key.startswith(dblp.HOMEPAGES):
            self._person(element, key[len(dblp.HOMEPAGES):])
        else:
            self._publication(element, key)
        if max(map(len, self.rows.values())) >= ROWS:
            self._flush()

    def finish(self) -> None:
        """Write the rows that are left and every name with its id."""
        self._flush()
        self.connection.executemany("insert into names(id, name) values(?, ?)",
                                    ((number, name) for name, number in self.names.items()))
        self.names.clear()

    def _publication(self, element, key: str) -> None:
        authors, editors, links, title, year, venue = [], [], [], None, None, ""
        for child in element:
            tag = child.tag
            if tag == "author":
                authors.append((child.text or "").strip())
            elif tag == "editor":
                editors.append((child.text or "").strip())
            elif tag == "ee":
                links.append(child.text or "")
            elif tag == "title" and title is None:
                title = child
            elif tag == "year" and year is None:
                year = (child.text or "").strip()
            elif tag in ("journal", "booktitle") and not venue:
                venue = " ".join((child.text or "").split())
        self.publications += 1
        number, text = self.publications, dblp.record_title(title)
        self.rows["publications"].append((number, key, text, int(year) if year and year.isdigit() else None,
                                          venue, dblp.record_doi(links), SEPARATOR.join(authors), SEPARATOR.join(editors)))
        self.rows["titles"].append((number, title_words(text)))
        self.rows["written"].extend((self._name(name), number) for name in authors)

    def _person(self, element, pid: str) -> None:
        self.persons += 1
        target = (element.findtext("crossref") or "").strip()
        if target.startswith(dblp.HOMEPAGES):
            self.rows["persons"].append((pid, target[len(dblp.HOMEPAGES):], 0, "", "", ""))
            return
        names = [(child.text or "").strip() for child in element if child.tag == "author"]
        notes = [(note.text or "").strip() for note in element
                 if note.tag == "note" and note.get("type") == "affiliation"]
        disambiguation = "disambiguation" in (element.get("publtype") or "").split()
        orcids = dblp.listed_orcids((url.text or "") for url in element if url.tag == "url")
        self.rows["persons"].append((pid, "", int(disambiguation), SEPARATOR.join(names), SEPARATOR.join(notes),
                                     SEPARATOR.join(orcids)))
        self.rows["listed"].extend((orcid, pid) for orcid in orcids)
        for name in names:
            self._name(name)
            self.rows["keyed"].append((dblp.fold(dblp.base_name(name)), 1, pid))
            self.rows["keyed"].extend((key, 0, pid) for key in dblp.umlaut_keys(name))

    def _name(self, name: str) -> int:
        return self.names.setdefault(name, len(self.names) + 1)

    def _flush(self) -> None:
        statements = {
            "publications": "insert into publications values(?, ?, ?, ?, ?, ?, ?, ?)",
            "titles": "insert into titles(rowid, words) values(?, ?)",
            "written": "insert into staging.written values(?, ?)",
            "persons": "insert or ignore into persons values(?, ?, ?, ?, ?, ?)",
            "keyed": "insert into staging.keyed values(?, ?, ?)",
            "listed": "insert into staging.listed values(?, ?)",
        }
        for table, rows in self.rows.items():
            if rows:
                self.connection.executemany(statements[table], rows)
                rows.clear()


def _elements(dump: Path, dtd: Path, tell: Callable[[str], None]) -> Iterator:
    """Yield each record of the dump as lxml parses it, with the entities of the DTD resolved."""
    with open(dump, "rb") as raw:
        size, shown = os.fstat(raw.fileno()).st_size or 1, 0.0
        handle: BinaryIO = gzip.GzipFile(fileobj=raw) if dump.suffix == ".gz" else raw
        events = etree.iterparse(handle, events=("end",), tag=dblp.RECORDS, load_dtd=True, resolve_entities=True,
                                 no_network=True, huge_tree=True)
        events.resolvers.add(dblp.DtdResolver(dtd))
        for _, element in events:
            yield element
            # Clearing each record and its finished siblings keeps the memory flat over the dump.
            element.clear()
            while element.getprevious() is not None:
                del element.getparent()[0]
            read = raw.tell() / size
            if read - shown >= PROGRESS_STEP:
                shown = read
                tell(f"Building the DBLP database: {read:.0%} of the dump read.")


def title_words(title: str) -> str:
    """Return the words of a title as the reference check folds them, joined by spaces."""
    # folded() changes plain ASCII only in case and by dropping ^ and `, and takes long on millions of titles.
    plain = title.isascii() and "^" not in title and "`" not in title
    return " ".join(reference_match.WORD.findall(title.lower() if plain else reference_match.folded(title)))


class _Queries:
    """A connection to the database whose queries raise DatabaseError where SQLite fails, as on a damaged page."""

    def __init__(self, connection: sqlite3.Connection, path: Path) -> None:
        self._connection = connection
        self._path = path

    def execute(self, query: str, values: Iterable = ()) -> _Rows:
        """Run a query and return its rows."""
        with _read(self._path):
            return _Rows(self._connection.execute(query, tuple(values)), self._path)

    def close(self) -> None:
        """Close the connection to the file."""
        self._connection.close()


class _Rows:
    """The rows of a query, which SQLite reads from the file as they are taken."""

    def __init__(self, cursor: sqlite3.Cursor, path: Path) -> None:
        self._cursor = cursor
        self._path = path

    def fetchone(self) -> tuple | None:
        """Return the next row, or None after the last one."""
        with _read(self._path):
            return self._cursor.fetchone()

    def fetchall(self) -> list[tuple]:
        """Return the rows that are left."""
        with _read(self._path):
            return self._cursor.fetchall()

    def __iter__(self) -> Iterator[tuple]:
        return iter(self.fetchall())


class Database:
    """The DBLP database that build() wrote, opened read only; each thread opens its own."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        problem = _problem(self.path)
        if not problem:
            self.connection = _Queries(
                sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro&immutable=1", uri=True), self.path)
            try:
                self.meta = dict(self.connection.execute("select key, value from meta"))
                return
            except DatabaseError:
                self.connection.close()
                problem = "is damaged"
        raise DatabaseError(f"The DBLP database {self.path} {problem}. {REBUILD}")

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        """Close the connection to the file."""
        self.connection.close()

    @property
    def dump_date(self) -> datetime.date:
        """Return the date of the newest record of the dump, which is about the day dblp wrote it."""
        return datetime.date.fromisoformat(self.meta["dump_date"])

    def sharing_rare_words(self, words: Iterable[str], most: int, common: int, limit: int) -> list[Record]:
        """Return the publications whose titles hold two of the rarest of the words, best first by bm25.

        The words are folded as title_words() folds them. A word counts when fewer than common titles hold it, and
        at most most words count, the rarest first. Where only one word counts, it alone selects the titles."""
        counts = self._word_counts(set(words))
        rare = sorted((word for word, count in counts.items() if count < common), key=lambda word: (counts[word], word))
        rare = rare[:most]
        if not rare:
            return []
        pairs = itertools.combinations(rare, min(2, len(rare)))
        query = " OR ".join("(" + " AND ".join(f'"{word}"' for word in pair) + ")" for pair in pairs)
        return [_record(row) for row in self.connection.execute(
            f"select {_RECORD_COLUMNS} from titles join publications p on p.id = titles.rowid "
            "where titles match ? order by rank limit ?", (query, limit))]

    def publications(self, names: Iterable[str]) -> list[Record]:
        """Return the publications with an author under one of the dblp names, such as Wei Wang 0042, by key."""
        ids = self._many("select id from names where name in ({})", sorted(set(names)))
        found = self._many("select publication from authorship where name in ({})", sorted(set(ids)))
        rows = self._many(f"select {_RECORD_COLUMNS} from publications where id in ({{}})", sorted(set(found)),
                          whole=True)
        return sorted(map(_record, rows), key=lambda record: record.key)

    def person(self, pid: str) -> PersonRecord | None:
        """Return the person record of a dblp person ID, also of a merged record, or None."""
        found = PersonRecords()
        self._follow(dblp.parse_pid(pid) or pid, found)
        return next(iter(found.records.values()), None)

    def persons(self, name: str) -> list[PersonRecord]:
        """Return each person record under a name, its spellings, or its first and last name, homonyms apart."""
        found = PersonRecords()
        self._named(name, found)
        return [found.records[pid] for pid in sorted(found.records)]

    def index(self, people: Iterable[Person]) -> DblpIndex:
        """Return the dblp identity of each person and the publications under the dblp names of each."""
        people = list({dblp.person_key(p): p for p in people}.values())
        found = PersonRecords()
        for person in people:
            pid, orcid = dblp.parse_pid(person.dblp), dblp.parse_orcid(person.dblp)
            if pid:
                self._follow(pid, found)
                continue
            if orcid:
                self._listing(orcid, found)
            self._named(person.name, found)
        identities = {dblp.person_key(p): dblp.resolve(p, found) for p in people}
        held = {name for identity in identities.values() for name in identity.names}
        names: dict[str, list[str]] = {}
        for p in people:
            names.setdefault(dblp.fold(p.name), []).append(dblp.person_key(p))
        publications = {r.key: Publication(r.key, r.year, r.title, r.doi, r.authors) for r in self.publications(held)}
        return DblpIndex(publications=publications, identities=identities, names=names, source=str(self.path))

    def _follow(self, pid: str, found: PersonRecords) -> None:
        """Gather the record of a person ID, through the crossref of each merged record on the way."""
        for _ in range(dblp.MAX_REDIRECTS):
            row = self.connection.execute(f"select {_PERSON_COLUMNS} from persons where pid = ?", (pid,)).fetchone()
            if row is None:
                return
            if not row[1]:
                found.records[pid] = _person(row)
                return
            found.redirects[pid] = pid = row[1]

    def _named(self, name: str, found: PersonRecords) -> None:
        """Gather the records of a name, by the whole name and by its loose keys."""
        exact = dblp.fold(name)
        found.by_name[exact] = self._pids(exact, 1)
        keys = dblp.umlaut_keys(name)
        for key in keys:
            found.by_loose[key] = self._pids(key, 0)
        wanted = {pid for pids in (*(found.by_loose[key] for key in keys), found.by_name[exact]) for pid in pids}
        wanted -= found.records.keys()
        for row in self._many(f"select {_PERSON_COLUMNS} from persons where pid in ({{}})", sorted(wanted), whole=True):
            found.records[row[0]] = _person(row)

    def _listing(self, orcid: str, found: PersonRecords) -> None:
        """Gather the first record of the dump that lists an ORCID iD."""
        row = self.connection.execute("select pid from person_orcids where orcid = ?", (orcid,)).fetchone()
        if row is not None:
            found.by_orcid[orcid] = row[0]
            self._follow(row[0], found)

    def _pids(self, key: str, exact: int) -> list[str]:
        return [pid for (pid,) in self.connection.execute(
            "select pid from person_keys where key = ? and exact = ?", (key, exact))]

    def _word_counts(self, words: set[str]) -> dict[str, int]:
        """Return the number of titles that hold each word that some title holds."""
        return dict(self._many("select word, titles from words where word in ({})", sorted(words), whole=True))

    def _many(self, query: str, values: list, whole: bool = False) -> list:
        """Run a query over the values in batches and return the rows, or their first columns unless whole."""
        rows = []
        for start in range(0, len(values), BATCH):
            batch = values[start:start + BATCH]
            found = self.connection.execute(query.format(", ".join("?" * len(batch))), batch).fetchall()
            rows.extend(found if whole else [row[0] for row in found])
        return rows


@contextlib.contextmanager
def _read(path: Path) -> Iterator[None]:
    """Turn a failure of SQLite on the database into a DatabaseError that names the fix."""
    try:
        yield
    except sqlite3.Error as exc:
        raise DatabaseError(f"The DBLP database {path} could not be read ({exc}). {REBUILD}") from exc


def _problem(path: Path) -> str:
    """Return what keeps a file from serving as the database, read from its SQLite header, or an empty string."""
    try:
        with open(path, "rb") as handle:
            header, size = handle.read(HEADER.size), os.fstat(handle.fileno()).st_size
    except FileNotFoundError:
        return "is missing"
    if len(header) < HEADER.size or not header.startswith(b"SQLite format 3\x00"):
        return "is damaged"
    page_size, pages, schema = HEADER.unpack(header)
    if schema != SCHEMA:
        return "comes from another version of PeerCheck"
    # A page size of 1 stands for 65,536 bytes in the header.
    return "is cut off" if pages * (page_size if page_size > 1 else 65_536) != size else ""


def _record(row: tuple) -> Record:
    key, title, year, venue, doi, authors, editors = row
    return Record(key, title, year, venue, doi, _split(authors), _split(editors))


def _person(row: tuple) -> PersonRecord:
    pid, _target, disambiguation, names, affiliations, orcids = row
    return PersonRecord(pid, _split(names), _split(affiliations), bool(disambiguation), _split(orcids))


def _split(joined: str) -> tuple[str, ...]:
    return tuple(joined.split(SEPARATOR)) if joined else ()
