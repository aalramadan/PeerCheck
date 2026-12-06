"""Rules that match the people of the input to dblp person records, and the index of their dblp publications.

The records come from the dblp XML dump (https://dblp.org/xml/dblp.xml.gz, CC0 1.0) through the database of
dblp_database. The index keeps, for each person of the input, the dblp names that count as that person, and the
publications (key, year, title, DOI, authors) under those names.

A person matches dblp in one of four ways.

- A dblp person ID in Person.dblp, such as 12/3456 or https://dblp.org/pid/12/3456.html, selects
  the names of that person record exactly, after the crossref of a merged record.
- An ORCID iD in Person.dblp, such as https://orcid.org/0000-0002-1825-0097, selects the person
  record that lists it. An ORCID iD that no record lists leaves the person to the name.
- Otherwise the name selects the person records whose names fold to the same words once the dblp
  homonym suffix, such as " 0001", is removed, together with the records whose names share the
  first and the last word, such as Lionel C. Briand for Lionel Briand, since dblp may keep one
  person under both forms. A name with middle names that one record holds in full selects that
  record alone. The first and the last word are compared without a generational suffix,
  such as Jr. An umlaut also matches its ASCII spelling, such as Juergen Mueller for Jürgen Müller,
  while two plain names stay apart, such as Xue and Xu. A plain name that no person record holds
  also finds the other plain spelling of an umlaut, where ae, oe, ue, or aa stands before a
  consonant, such as Jorg for Joerg. Two names that both hold middle names name one person only
  where a middle name of one starts as one of the other does, which keeps Mona Reza Farid apart
  from Mona Amin Farid.
- When several person records match, or a dblp disambiguation page holds the name, the affiliation
  notes of each record are compared with Person.affiliation by the method of ISCA-2021-Script
  (github.com/hibagus/ISCA-2021-Script, filter_affiliation, fuzzy partial ratio of at least 80),
  with whole folded words in place of letters, a rapidfuzz token set ratio of at least 80, since a
  partial ratio lets ETH fit the word Netherlands. An affiliation of three letters or fewer, such as
  UW, picks no record. One surviving record resolves the name. Otherwise the identity is ambiguous
  and keeps the names of every matching record, with their number, and each record apart, so that
  the conflict check can pick the record that the co-authors of a paper point to.
"""

from __future__ import annotations

import gzip
import json
import re
import unicodedata
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from itertools import product
from pathlib import Path

from lxml import etree
from rapidfuzz import fuzz

from peercheck.models import Person

RECORDS = (
    "article", "inproceedings", "proceedings", "book", "incollection", "phdthesis", "mastersthesis", "www",
    "person", "data",
)
# The affiliation cutoff of filter_affiliation in ISCA-2021-Script.
AFFILIATION_MIN = 80
# Affiliations of at most this many letters, such as UW, may name several organizations.
SHORT_AFFILIATION = 3
# Crossrefs of merged person records that resolve follows at most, which ends a loop of them.
MAX_REDIRECTS = 5
# An index of an earlier version resolved the names by other rules or kept no homonym apart, so it misses everyone.
INDEX_VERSION = 3
PEOPLE = ("www", "person")
HOMEPAGES = "homepages/"
_HOMONYM = re.compile(r"\s+\d{4}$")
_GENERATIONS = frozenset(["jr", "sr", "ii", "iii"])
# The ASCII spellings of the letters that fold to one letter, such as ue in Mueller.
_UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "å": "aa", "ø": "oe", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue",
                          "Å": "Aa", "Ø": "Oe"})
# The second letter of ae, oe, ue, and aa before a consonant, where the two letters may spell an umlaut.
_DIGRAPH = re.compile(r"(?:(?<=[aou])e|(?<=a)a)(?=[b-df-hj-np-tv-z])")
_PID = re.compile(r"(?:^|^pid/|/pid/|homepages/)([a-z0-9]+/[A-Za-z0-9_-]+)$")
_ORCID = re.compile(r"(?:^|orcid\.org/)(\d{4}-\d{4}-\d{4}-\d{3}[\dX])$", re.IGNORECASE)
_ORCID_URL = "orcid.org/"
_WORD = re.compile(r"[a-z0-9]+")
_DOI = re.compile(r"(?:doi\.org/|^doi:)(10\.\d{4,9}/\S+)$", re.IGNORECASE)
_ARXIV = re.compile(r"arxiv\.org/abs/([a-z.-]+/\d{7}|\d{4}\.\d{4,5})", re.IGNORECASE)
# Letters that Unicode decomposition leaves as they are.
_SPECIAL = str.maketrans({
    "ø": "o", "Ø": "O", "ß": "ss", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "ł": "l", "Ł": "L", "đ": "d",
    "Đ": "D", "ð": "d", "Ð": "D", "þ": "th", "Þ": "Th", "ı": "i",
})


@dataclass(frozen=True)
class Publication:
    """One dblp record with the fields that the checks of PeerCheck use."""

    key: str
    year: int | None
    title: str
    doi: str
    authors: tuple[str, ...]


@dataclass(frozen=True)
class Identity:
    """The dblp names that count as one person of the input, and how they were found."""

    names: tuple[str, ...] = ()
    pid: str = ""
    records: int = 0
    ambiguous: bool = False
    method: str = "no match"
    # The person ID and the names of each person record that an ambiguous name matches.
    candidates: tuple[tuple[str, tuple[str, ...]], ...] = ()


@dataclass
class DblpIndex:
    """The publications of a set of people, keyed by dblp key, and the dblp identity of each person."""

    publications: dict[str, Publication] = field(default_factory=dict)
    identities: dict[str, Identity] = field(default_factory=dict)
    names: dict[str, list[str]] = field(default_factory=dict)
    source: str = ""
    version: int = INDEX_VERSION
    _by_name: dict[str, list[str]] = field(default_factory=dict, init=False, repr=False, compare=False)
    _by_doi: dict[str, str] = field(default_factory=dict, init=False, repr=False, compare=False)

    def identity(self, person: Person) -> Identity | None:
        """Return the identity of a person by key, or else the identity of the only input of that name."""
        found = self.identities.get(person_key(person))
        if found is not None:
            return found
        keys = self.names.get(fold(person.name), [])
        candidates = {self.identities[key] for key in keys}
        return candidates.pop() if len(candidates) == 1 else None

    def publications_of(self, person: Person, since: int | None = None) -> list[Publication]:
        """Return the publications under the dblp names of a person, from a year on if one is given."""
        identity = self.identity(person)
        if identity is None:
            return []
        found = self.publications_under(identity.names)
        return [p for p in found if since is None or (p.year is not None and p.year >= since)]

    def publications_under(self, names: Iterable[str]) -> list[Publication]:
        """Return the indexed publications with an author under one of the dblp names, in the order of their keys."""
        if not self._by_name:
            for publication in self.publications.values():
                for author in publication.authors:
                    self._by_name.setdefault(author, []).append(publication.key)
        keys = sorted({key for name in names for key in self._by_name.get(name, ())})
        return [self.publications[key] for key in keys]

    def find_doi(self, doi: str) -> Publication | None:
        """Return the indexed publication with a DOI, compared without case, or None."""
        if not self._by_doi:
            self._by_doi = {p.doi: p.key for p in self.publications.values() if p.doi}
        key = self._by_doi.get(doi.strip().lower())
        return self.publications[key] if key else None

    def missing(self, people: Iterable[Person]) -> list[Person]:
        """Return the people the index holds no identity for, who are all of them under an older format."""
        return [person for person in people if self.version != INDEX_VERSION or self.identity(person) is None]


def load_index(path: Path) -> DblpIndex:
    """Read an index that an earlier version of --conflicts saved, and raise ValueError for a damaged file."""
    try:
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            data = json.load(handle)
        version = data.get("version")
        if version not in (1, 2, INDEX_VERSION):
            raise ValueError(f"{path} holds a dblp index of another version; build it again")
        return DblpIndex(
            publications={
                row[0]: Publication(row[0], row[1], row[2], row[3], tuple(row[4])) for row in data["publications"]
            },
            identities={key: _identity(row) for key, row in data["identities"].items()},
            names=data["names"],
            source=data["source"],
            version=version,
        )
    except (EOFError, zlib.error, gzip.BadGzipFile, UnicodeDecodeError, json.JSONDecodeError, AttributeError,
            KeyError, IndexError, TypeError) as exc:
        raise ValueError(f"the saved dblp index {path} is damaged ({exc}); build it again") from exc


def _identity(row: list) -> Identity:
    """Return the identity of a row of a saved index, whose candidates an index before version 3 lacks."""
    names, pid, records, ambiguous, method, *rest = row
    candidates = tuple((one, tuple(held)) for one, held in rest[0]) if rest else ()
    return Identity(tuple(names), pid, records, ambiguous, method, candidates)


def files(cache: Path) -> tuple[Path, Path, Path]:
    """Return the dump, its DTD, and the co-author index of an earlier version of --conflicts, in the cache."""
    folder = cache / "dblp"
    return folder / "dblp.xml.gz", folder / "dblp.dtd", folder / "coauthors.json.gz"


def fold(text: str) -> str:
    """Return the words of a text in lowercase ASCII, joined by single spaces."""
    if not text.isascii():
        decomposed = unicodedata.normalize("NFKD", text.translate(_SPECIAL))
        # Accents drop out, while any other character outside ASCII, such as a dash, parts two words.
        text = "".join(c if c.isascii() else " " for c in decomposed if not unicodedata.combining(c))
    return " ".join(_WORD.findall(text.lower()))


def base_name(name: str) -> str:
    """Return a dblp name without its homonym suffix, such as Wei Wang for Wei Wang 0042."""
    return _HOMONYM.sub("", name.strip())


def loose_keys(name: str) -> tuple[str, ...]:
    """Return the first and the last word of a folded name without suffixes, in each spelling of its umlauts.

    Jürgen Müller gives jurgen muller, juergen muller, jurgen mueller, and juergen mueller, and a plain name one key.
    """
    base = base_name(name)
    first, _middle, last = _name_words(base)
    if base.isascii():
        return (f"{first} {last}".strip(),)
    spelled = _name_words(base.translate(_UMLAUTS))
    pairs = product((first, spelled[0]), (last, spelled[2]))
    return tuple(dict.fromkeys(f"{one} {other}".strip() for one, other in pairs))


def umlaut_keys(name: str) -> tuple[str, ...]:
    """Return the loose keys of a name, then each with ae, oe, ue, and aa before a consonant as one letter."""
    keys = loose_keys(name)
    plain = tuple([_DIGRAPH.sub("", key) for key in keys])
    return keys if plain == keys else tuple(dict.fromkeys(keys + plain))


def parse_pid(text: str) -> str:
    """Return the dblp person ID of a pid, a homepages key, or a dblp person URL, or an empty string."""
    text = re.sub(r"\.(?:html|xml|bib|rss|nt|rdf|ttl)$", "", text.strip().rstrip("/"))
    match = _PID.search(text)
    return match.group(1) if match else ""


def _name_words(name: str) -> tuple[str, list[str], str]:
    """Return the first word, the middle words, and the last word of a folded name without a generational suffix."""
    words = fold(name).split()
    while len(words) > 1 and words[-1] in _GENERATIONS:
        words.pop()
    return (words[0] if words else ""), words[1:-1], (words[-1] if len(words) > 1 else "")


def parse_orcid(text: str) -> str:
    """Return the ORCID iD of an iD or an ORCID URL, with a capital X as its check character, or an empty string."""
    match = _ORCID.search(text.strip().rstrip("/"))
    return match.group(1).upper() if match else ""


def listed_orcids(links: Iterable[str]) -> tuple[str, ...]:
    """Return the ORCID iDs of the ORCID links of a dblp person record, without a link that holds no iD."""
    return tuple(orcid for link in links if _ORCID_URL in link and (orcid := parse_orcid(link)))


def person_key(person: Person) -> str:
    """Return the key of a person in the index, by dblp person ID, by ORCID iD, or else by name and affiliation."""
    pid, orcid = parse_pid(person.dblp), parse_orcid(person.dblp)
    if pid:
        return f"pid:{pid}"
    return f"orcid:{orcid}" if orcid else f"name:{fold(person.name)}|{fold(person.affiliation)}"


@dataclass(frozen=True)
class PersonRecord:
    """One dblp person record: its person ID, its names, its affiliation notes, whether it is a page of homonyms, and
    its ORCID iDs."""

    pid: str
    names: tuple[str, ...]
    affiliations: tuple[str, ...]
    disambiguation: bool
    orcids: tuple[str, ...] = ()


@dataclass
class PersonRecords:
    """The person records gathered for some people, keyed by name, loose key, merged ID, and ORCID iD for resolve."""

    records: dict[str, PersonRecord] = field(default_factory=dict)
    by_name: dict[str, list[str]] = field(default_factory=dict)
    by_loose: dict[str, list[str]] = field(default_factory=dict)
    redirects: dict[str, str] = field(default_factory=dict)
    by_orcid: dict[str, str] = field(default_factory=dict)


class DtdResolver(etree.Resolver):
    """Resolves the DTD of the dump to the local dblp.dtd and every other external entity to nothing."""

    def __init__(self, dtd: Path) -> None:
        super().__init__()
        self.dtd = str(dtd)

    def resolve(self, system_url, public_id, context):
        if system_url and system_url.endswith("dblp.dtd"):
            return self.resolve_filename(self.dtd, context)
        # Any other external entity reads as empty, so a crafted dump cannot pull in a local file.
        return self.resolve_string("", context)


def record_title(element) -> str:
    """Return the text of the title element of a dblp record without markup and final period."""
    if element is None:
        return ""
    text = " ".join("".join(element.itertext()).split())
    return text.removesuffix(".")


def record_doi(links: list[str]) -> str:
    """Return the DOI of the first DOI link of a dblp record in lowercase, or else the DOI of its arXiv link."""
    for link in links:
        match = _DOI.search(link.strip())
        if match:
            return match.group(1).lower()
    for link in links:
        match = _ARXIV.search(link)
        if match:
            return f"10.48550/arxiv.{match.group(1).lower()}"
    return ""


def resolve(person: Person, found: PersonRecords) -> Identity:
    """Return the identity of a person among the person records gathered for the name, person ID, or ORCID iD."""
    pid, orcid = parse_pid(person.dblp), parse_orcid(person.dblp)
    if orcid in found.by_orcid:
        record = found.records[found.by_orcid[orcid]]
        return Identity(names=record.names, pid=record.pid, records=1, method="orcid")
    if pid:
        for _ in range(MAX_REDIRECTS):
            if pid not in found.redirects:
                break
            pid = found.redirects[pid]
        record = found.records.get(pid)
        if record is None:
            return Identity(pid=pid, method="pid not found")
        return Identity(names=record.names, pid=pid, records=1, method="pid")
    # Records that add middle names join the exact matches, since dblp may keep a person under both forms.
    exact = found.by_name.get(fold(person.name), [])
    # The other plain spelling of an umlaut, such as Jorg for Joerg, counts only where no record holds the name.
    for spell in (loose_keys, umlaut_keys):
        keys = spell(person.name)
        loose = [pid for key in keys for pid in found.by_loose.get(key, [])
                 if _fits(person.name, keys, found.records[pid], spell)]
        candidates = [found.records[pid] for pid in dict.fromkeys(exact + loose)]
        if candidates:
            break
    if not candidates:
        return Identity()
    people = [r for r in candidates if not r.disambiguation]
    if len(people) == 1 and len(candidates) == 1:
        method = "name" if people[0].pid in exact else "first and last name"
        return Identity(names=people[0].names, pid=people[0].pid, records=1, method=method)
    # A name with middle names that one record holds in full names that person, beside the records of shorter forms.
    held = [r for r in people if r.pid in exact]
    if len(held) == 1 and _name_words(person.name)[1]:
        return Identity(names=held[0].names, pid=held[0].pid, records=1, method="name")
    wanted = fold(person.affiliation)
    if len(wanted.replace(" ", "")) > SHORT_AFFILIATION:
        fitting = [
            r for r in people
            if any(fuzz.token_set_ratio(wanted, fold(note)) >= AFFILIATION_MIN for note in r.affiliations)
        ]
        if len(fitting) == 1:
            return Identity(names=fitting[0].names, pid=fitting[0].pid, records=1, method="name and affiliation")
    ordered = sorted(candidates, key=lambda r: r.pid)
    names = tuple(dict.fromkeys(name for r in ordered for name in r.names))
    # A disambiguation page gathers the papers of several people, so it never stands for one person.
    apart = tuple((r.pid, r.names) for r in ordered if not r.disambiguation)
    return Identity(names=names, records=len(candidates), ambiguous=True, method="ambiguous name", candidates=apart)


def _fits(name: str, keys: tuple[str, ...], record: PersonRecord, spell: Callable[[str], tuple[str, ...]]) -> bool:
    """Return True if a name of the record shares the first and last word in a spelling and fits the middle names."""
    middle = _name_words(base_name(name))[1]
    for other in record.names:
        theirs = _name_words(base_name(other))[1]
        agree = not middle or not theirs or any(one[0] == word[0] for one in middle for word in theirs)
        if agree and not set(keys).isdisjoint(spell(other)):
            return True
    return False
