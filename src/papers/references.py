"""Reference check: each entry of a reference list is split into its fields and looked up first in the offline DBLP
database, as Hallucinator (github.com/gianlucasb/hallucinator) does, then by its DOI or arXiv ID in the registries and
by its title in open indexes. The Retraction Watch data marks the cited works that carry a retraction notice."""

from __future__ import annotations

import collections
import concurrent.futures
import dataclasses
import datetime
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from peercheck import tools
from peercheck.dblp_database import Database, DatabaseError, Record, title_words
from peercheck.findings import Finding, Severity, excerpt
from peercheck.models import Paper
from peercheck.papers import (
    open_indexes,
    reference_entry,
    reference_list,
    reference_match,
    reference_setup,
    retraction_watch,
)
from peercheck.papers.lookup_cache import LookupCache
from peercheck.papers.open_indexes import IndexLookups, Question
from peercheck.papers.paper_processes import Failed, PaperProcesses, processors
from peercheck.papers.reference_match import Citation
from peercheck.profile import Profile, ProfileError
from peercheck.progress import Progress

# A warning rests on the answer of each of these sources, which hold the most articles and papers.
CORE_SOURCES = ("DBLP", "CrossRef", "OpenAlex")
# The registration agencies whose records PeerCheck reads, by the name of doi.org, with their names in a report.
REGISTRIES = {"Crossref": "CrossRef", "DataCite": "DataCite"}
# Options of earlier versions, which named the parts of an external tool that the check no longer runs.
RETIRED_OPTIONS = ("local_corpus", "timeout", "binary", "dblp_db", "acl_db", "arxiv_db", "openalex_db")
EVIDENCE_LIMIT, TITLE_LIMIT, NAMES_LIMIT = 200, 90, 4
UNCONFIRMED = ("not found, as is common for a book, a report, a talk, a web page, a dataset, a title of fewer than "
               "four words, or a work registered in another script or at another DOI agency")
REPEATED = "A later run repeats the lookup"
FAILED_LOOKUP = "not looked up, since the lookup failed at {sources}. " + REPEATED
WAITING = re.compile(re.escape(FAILED_LOOKUP).replace(re.escape("{sources}"), "(.+)") + "$")
OPENALEX_KEY_NOTE = "A free key in OPENALEX_KEY raises the daily limit of OpenAlex from 100 to 1,000 searches."
PASSED_OVER = ("not looked up. Such an entry hides a work for the review, names a web page, or bears no title of four "
               "words or more")
NO_LIST = "No reference list was found in the PDF, therefore no reference was checked."
NOT_IN_DBLP = "The local DBLP copy does not hold {references}, and the online sources were not asked about {them}."
OTHER_AUTHORS_IN_DBLP = ("The local DBLP copy holds the {titles} of {references} under other authors, and the online "
                         "sources were not asked about {them}.")
LOOKUPS_OFF = ("The online lookups of the reference check are off. The check therefore compares each reference with the "
               "local DBLP copy alone, leaves the DOIs, the arXiv IDs, and the works that DBLP does not index "
               "unchecked, and gives a note in place of a warning for each reference that this copy does not confirm.")
TITLE_LOOKUPS_OFF = ("The online title lookups of the reference check are off. The check therefore asks the online "
                     "sources only about DOIs and arXiv IDs and gives a note in place of a warning for each reference "
                     "without them that the local DBLP copy does not confirm.")
DOI_IN_TEXT = re.compile(r"10\.\d{4,9}/[^\s\",]+")
# A line end inside a DOI leaves a space in the entry, such as after the slash or before digits after a period.
DOI_BREAK = re.compile(r"(10\.\d{4,9}/)\s+|(?<=\.)\s+(?=\d)")
# An arXiv ID follows the word arXiv, the abs/ of an address of arXiv or of a CoRR entry, or the address of its PDF.
ARXIV_IN_TEXT = re.compile(
    r"(?:arxiv:?\s*|\babs/|arxiv\.org/pdf/)(\d{4}\.\d{4,5}(?:v\d+)?|[a-z-]+/\d{7}(?:v\d+)?)", re.IGNORECASE)
# What an entry adds to the ID that arXiv registers: the space that a line end leaves after the period of an ID, and
# the subject class of an old ID, since arXiv registers cs.SE/0601001 as cs/0601001.
ARXIV_EXTRA = re.compile(
    r"((?:arxiv:?\s*|\babs/)\d{4}\.)\s+(?=\d{4,5}(?!\d))|(?<=[a-z])\.[a-z]{2}(?=/\d{7}(?!\d))", re.IGNORECASE)
# The host of each web address of an entry, also after the space that a line end leaves behind the slashes.
WEB_ADDRESS = re.compile(r"(?:https?://\s?|\bwww\.)((?:[\w-]+\.)+[a-z]{2,})", re.IGNORECASE)
# Sites of publishers, registries, and indexes, whose address an entry of an article gives beside its venue.
SCHOLARLY_HOST = re.compile(
    r"(?:^|\.)(?:doi\.org|arxiv\.org|acm\.org|ieee\.org|springer\.com|sciencedirect\.com|elsevier\.com|wiley\.com|"
    r"openreview\.net|aclanthology\.org|neurips\.cc|mlr\.press|jmlr\.org|usenix\.org|aaai\.org|ijcai\.org|dblp\.org|"
    r"nature\.com|science\.org|mdpi\.com|plos\.org|tandfonline\.com|sagepub\.com|iop\.org|oup\.com|cambridge\.org|"
    r"pubmed\.ncbi\.nlm\.nih\.gov|semanticscholar\.org)$", re.IGNORECASE)
# Another source can still confirm a reference in one of these states. A record with other authors leaves the
# reference open, since two works may bear one title.
OPEN = ("not_found", "mismatch")
# What the record of a DOI or an arXiv ID is to a reference.
CITED_WORK, OTHER_AUTHORS, NO_AUTHOR, OTHER_WORK, NOTHING = "cited work", "other authors", "no author", "other work", ""
# Processes that read the lists and look the entries up in DBLP at the same time.
WORKERS = min(8, processors())
# Seconds that a process gets to read one list or to look up one share of the entries.
CALL_SECONDS = 600
# Entries that one process looks up in DBLP in one call, which sets the step of the progress line.
SHARE = 200
# A registry that leaves this many requests in a row without an answer gets no further request in that run.
MOST_FAILURES = 3
# A range of two years is no range of pages.
YEARS = r"(?:19|20)\d\d\s*(?:–|--|-)\s*(?:19|20)\d\d(?!\d)"
# A dash between two numbers marks pages, unless the numbers are parts of a date or of a version.
DASH_PAGES = rf"(?<![\d.-])(?!{YEARS})\d+\s*(?:–|--)\s*\d+(?![\d-]|\.\d)"
# A hyphen marks pages only between two whole numbers that stand after a comma, a bracket, or the colon of a volume
# and end a field, as in 26(3), 1-34 (2021), since a date, an ISBN, and an identifier hold a hyphen too.
HYPHEN_PAGES = rf"(?:,\s+|\)\s*|(?<=[\d)]):\s*)(?!{YEARS})[1-9]\d*-[1-9]\d*(?=\s*(?:[.,;(]|$))"
# Marks that only a published article or a paper bears: the word proceedings or transactions, a volume, an article
# number, or pages.
PUBLISHED = re.compile(
    rf"\b(?:proceedings|proc|transactions|trans|vol|pp)\b|\barticle\s+\d|{DASH_PAGES}|{HYPHEN_PAGES}", re.IGNORECASE)
# Words and marks of a reference to an article or a paper, which a bibliographic database should hold: the marks
# above, a DOI, or the name of an event, a periodical, or a preprint server, which a talk or a news item also bears.
SCHOLARLY = re.compile(
    rf"{PUBLISHED.pattern}|\b(?:conference|conf|symposium|symp|workshop|journal|letters|magazine|arxiv|corr|"
    r"preprint)\b|10\.\d{4,9}/", re.IGNORECASE)
# An entry that goes on after its title with in and one word of two capital letters or more gives the short name of
# its venue, as in ICSE, 2021 or In: ASE (2021), also with a year, as In ICSE ’21.
SHORT_VENUE = re.compile(
    r"\W*[Ii]n:?\s+[A-Z][A-Za-z&/-]*[A-Z][A-Za-z]*(?:\s?['’‘]\s?\d\d|\s+(?:19|20)\d\d)?\s*(?:[,.(]|$)")
# Marks of a work that the databases often lack although its entry gives a venue, pages, or a DOI: a book, a standard,
# a thesis, a report, an upload to a repository, a blog post, or a talk, which IEEE style cites as presented at.
UNLISTED = re.compile(
    r"\b(?:\d+(?:st|nd|rd|th)|first|second|third|fourth|fifth|revised|new)\s+ed(?:ition|\.)(?!\s+of\b)|"
    r"\bch(?:ap(?:ter)?)?\.?\s*\d|\bstd\b|\bstandard\s+\d|(?-i:\bISO\b)|\brfc\s*\d|\bthesis\b|\bdissertation\b|"
    r"\btech(?:nical)?\.?\s+rep(?:ort|\.)|\bzenodo\b|\bfigshare\b|\bdryad\b|\bdataverse\b|\bsoftware\s+heritage\b|"
    r"\bpresented\s+at\b|\bkeynote\b|\binvited\s+talk\b|\btalk\s+at\b|\bblog\b", re.IGNORECASE)
# A publisher of books after the title of an entry that names no venue, no volume, and no pages marks a book, whose
# title DBLP may hold only as a review by another author.
BOOK_PUBLISHER = re.compile(
    r"\b(?:wiley|springer(?:-verlag)?|mit\s+press|\w+\s+university\s+press|o['’]reilly|routledge|addison[-\s]wesley|"
    r"prentice[-\s]hall|morgan\s+kaufmann|crc\s+press|mcgraw[-\s]hill|academic\s+press)\b", re.IGNORECASE)
VENUE_WORDS = re.compile(
    r"\b(?:journal|j|transactions|trans|proceedings|proc|conference|conf|symposium|symp|workshop|letters|magazine|"
    r"review|arxiv|corr|preprint|lncs|lecture\s+notes)\b|\bin:?\s+(?-i:[A-Z])", re.IGNORECASE)
# An entry by Anonymous, or with its authors or its details left out, names a work that the authors hide for the
# review. Anon before a capital letter is the given name of an author.
HIDDEN = r"(?:omitted|anonymi[sz]ed|blinded|removed|hidden|redacted|withheld|suppressed)"
HIDDEN_ENTRY = re.compile(
    rf"^\W*(?:anonym\w*|anon(?!\s+(?-i:[A-Z]))|blinded|self-(?:reference|citation)s?)\b|"
    rf"^\W*under\s+(?:double[-\s]?)?blind\s+review|"
    rf"^\W*(?:authors?(?:\(s\))?|names?)[’']?(?:\s+[\w-]+,?){{0,2}}\s+{HIDDEN}\b|"
    rf"\b{HIDDEN}\s+(?:for|due\s+to|because\s+of|to\s+(?:preserve|keep|ensure|maintain))\s+(?:[\w-]+\s+){{0,3}}"
    rf"(?:review\w*|submission|anonymity|blind\w*)|"
    rf"[\[(](?:anonymi[sz]ed|blinded|redacted)\b[^\])]*[\])]|[\[(][^\])]*(?<![\w-]){HIDDEN}[\])]",
    re.IGNORECASE)
# Outside the title, a sentence that ends in one of these words is a note of the authors on what they left out.
HIDDEN_NOTE = re.compile(rf"\b{HIDDEN}\s*(?:\.|$)", re.IGNORECASE)
# The splitter leaves the year of an LNCS entry after its title, as in Title (2023) or Title (2 2021).
TITLE_YEAR = re.compile(r"\s*\((?:\d{1,2}\s+)?(?:19|20)\d\d[a-z]?\)$")
# An entry that opens with a dash cites the authors of the entry before it.
REPEATED_AUTHORS = re.compile(r"^\s*[-\u2013\u2014_]{2,}")
# A year on its own, never a part of a DOI or of an arXiv ID.
YEAR = re.compile(r"(?<![\d./])(?:19|20)\d\d(?!\d|\.\d)")
LINE_END_WORD = re.compile(r"([a-z]+)- ([a-z]+)")
# No online source gets a title of fewer words, since many works share a short title. Such a title stays unchecked
# unless DBLP confirms it or its entry gives an identifier.
MIN_TITLE_WORDS = 4
# DBLP gets the two of the rarest words of a title that the most titles hold beside each other, first among the
# three rarest words and then among the six rarest, and passes over a word that this many titles hold. Where no
# record bears the title, the search takes words of the whole entry, whose names and short words of a venue are
# rarer than a word of a title.
TITLE_SEARCHES = ((3, 1_000_000), (6, 1_000_000))
ENTRY_WORDS, COMMON_ENTRY_WORD = 16, 50_000
CANDIDATES = 50


@dataclass(frozen=True)
class Settings:
    """Options of one run, resolved against the cache."""

    online: bool
    online_titles: bool
    database: Path
    retraction_csv: Path
    index_cache: Path


@dataclass(frozen=True)
class Reference:
    """One entry of a reference list with its fields and what the lookups add.

    The status is verified, not_found, mismatch, or skipped. answered holds the sources that looked the reference
    up, and failed the core sources and the registries that did not answer for it. A mismatch names the source and
    the authors of a record under the title of the reference. confirmed_doi is the DOI of the record that confirmed
    the reference, where its source gives one. other_title is the title of another work under the DOI or the arXiv
    ID of the reference. registered marks a DOI that exists without a record that PeerCheck reads. dblp_only marks
    an open reference that no online source was asked about."""

    number: int
    title: str
    text: str
    status: str
    answered: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    authors: tuple[str, ...] = ()
    year: int | None = None
    record_source: str = ""
    record_authors: tuple[str, ...] = ()
    confirmed_doi: str = ""
    dois: tuple[str, ...] = ()
    arxiv_id: str = ""
    other_title: str = ""
    registered: bool = False
    dblp_only: bool = False


class Candidate(NamedTuple):
    """A record of a source that bears the title of a reference, with its authors and its DOI if the source gives
    one."""

    title: str
    authors: tuple[str, ...]
    doi: str = ""


def check_batch(papers: list[Paper], profile: Profile, workdir: Path) -> dict[int, list[Finding]]:
    """Look up the references of every submission and return the findings of each paper.

    Several processes read the lists and look their entries up in DBLP. The online lookups then take the references
    of all papers that DBLP leaves open. The check writes nothing into workdir."""
    options = profile.options("references")
    settings = settings_from(options)
    retired = [name for name in RETIRED_OPTIONS if name in options]
    if retired:
        print(f"The template sets {' and '.join(retired)} under references, which the reference check no longer "
              f"reads, so the check runs without {'them' if len(retired) > 1 else 'it'}.", file=sys.stderr)
    try:
        Database(settings.database).close()
    except DatabaseError as exc:
        failure = Finding("references.error", Severity.WARNING, f"The reference check did not run: {exc}")
        return {paper.paper_id: [failure] for paper in papers}
    age = reference_setup.age_note(settings.database, settings.retraction_csv)
    if age:
        print(age, file=sys.stderr)
    with _processes(len(papers)) as pool:
        listed, errors = _read_lists(papers, pool)
        _look_up_in_dblp(listed, settings.database, pool)
    places = [(paper_id, index) for paper_id, found in listed.items() for index, ref in enumerate(found)
              if settings.online and _is_open(ref)]
    if places:
        total = sum(map(len, listed.values()))
        print(f"Asking the online sources about {len(places)} of {total} references.", file=sys.stderr)
        answers = _online_lookups(settings, [listed[paper_id][index] for paper_id, index in places])
        for (paper_id, index), answer in zip(places, answers):
            listed[paper_id][index] = answer
    for found in listed.values():
        found[:] = [_left_to_dblp(ref, settings) for ref in found]
    return {paper.paper_id: [errors[paper.paper_id]] if paper.paper_id in errors
            else _findings(listed[paper.paper_id], settings) if listed[paper.paper_id]
            else [Finding("references.no-list", Severity.INFO, NO_LIST)]
            for paper in papers}


def settings_from(options: dict) -> Settings:
    """Resolve the options of a profile against the cache and the defaults."""
    cache = Path(options.get("cache") or tools.cache_dir()).expanduser()
    online, online_titles = (_switch(options, name) for name in ("online", "online_titles"))
    return Settings(
        online=online,
        online_titles=online and online_titles,
        database=reference_setup.database_path(cache),
        retraction_csv=Path(options.get("retraction_csv") or cache / "retraction_watch.csv").expanduser(),
        index_cache=cache / "index-lookups.sqlite",
    )


def offline_note(options: dict) -> str:
    """Return the note of a run whose online lookups are off on what they leave unchecked, or nothing."""
    settings = settings_from(options)
    if not settings.online:
        return LOOKUPS_OFF
    return "" if settings.online_titles else TITLE_LOOKUPS_OFF


def result_basis(options: dict) -> tuple:
    """Return what the findings of a paper rest on beside its PDF and the options: the lookups that run and the
    state of the DBLP database and of the Retraction Watch data. A saved result counts only while these stay."""
    settings = settings_from(options)
    return (settings.online, settings.online_titles, _state(settings.database), _state(settings.retraction_csv))


def _state(path: Path) -> tuple[int, int] | None:
    try:
        status = path.stat()
    except OSError:
        return None
    return (status.st_size, status.st_mtime_ns)


def repeats_lookups(findings: list[Finding]) -> bool:
    """Tell whether a later run would look up more of the references of a paper, since a source did not answer."""
    return any(finding.check == "references.unchecked" and finding.message.endswith(REPEATED) for finding in findings)


def waiting_note(found: dict[int, list[Finding]]) -> str:
    """Return the note of a run on the papers whose references wait for a source that did not answer, or nothing."""
    sources, papers = set(), 0
    for findings in found.values():
        listed = [match.group(1) for finding in findings
                  if finding.check == "references.unchecked" and (match := WAITING.search(finding.message))]
        papers += bool(listed)
        sources.update(name for names in listed for name in names.split(", "))
    if not papers:
        return ""
    citing = "The paper cites" if len(found) == 1 else f"{papers} of the {len(found)} papers cite{'s' * (papers == 1)}"
    note = (f"{citing} works that got no answer from {' and '.join(sorted(sources))} and have no verdict yet. A later "
            "run repeats only these lookups.")
    with_key = "OpenAlex" not in sources or os.environ.get("OPENALEX_KEY")
    return note if with_key else f"{note} {OPENALEX_KEY_NOTE}"


def _switch(options: dict, name: str) -> bool:
    """Return an option that turns lookups on or off. Any other value than true or false is an error of the template,
    since the word false in quotes would turn the lookups on."""
    value = options.get(name, True)
    if not isinstance(value, bool):
        raise ProfileError(f"references.{name} must be true or false, not {value!r}")
    return value


def _processes(papers: int) -> concurrent.futures.Executor:
    """Return processes for the lists of several papers, or one thread of this process for a single paper."""
    return PaperProcesses(WORKERS, CALL_SECONDS) if WORKERS > 1 and papers > 1 else (
        concurrent.futures.ThreadPoolExecutor(1))


def _read_lists(papers: list[Paper], pool: concurrent.futures.Executor) -> tuple[
        dict[int, list[Reference]], dict[int, Finding]]:
    """Return the references of each paper, and the finding of each paper whose list could not be read."""
    listed: dict[int, list[Reference]] = {paper.paper_id: [] for paper in papers}
    errors = {}
    progress = Progress("Reading reference lists", len(papers))
    jobs = {pool.submit(_listed_references, paper.pdf): paper.paper_id for paper in papers}
    for job in concurrent.futures.as_completed(jobs):
        try:
            listed[jobs[job]] = job.result()
        except Failed as exc:
            errors[jobs[job]] = Finding("references.error", Severity.WARNING, f"The reference check did not run: {exc}")
        progress.advance()
    progress.close()
    return listed, errors


def _listed_references(pdf: Path) -> list[Reference]:
    """Return the references of the list of a PDF, each split into its title, authors, year, and identifiers.

    An entry that opens with a dash in place of its authors takes the authors of the entry before it."""
    refs: list[Reference] = []
    for entry in reference_list.read(pdf):
        fields = reference_entry.split(entry.text)
        if not fields.authors and refs and REPEATED_AUTHORS.match(entry.text):
            fields = dataclasses.replace(fields, authors=refs[-1].authors)
        refs.append(_reference(entry.number, entry.text, fields))
    return refs


def _reference(number: int, text: str, fields: reference_entry.Fields) -> Reference:
    """Return a reference that no source has looked up, with the DOIs and the arXiv ID of its entry. An entry
    without a title and an identifier gives nothing to look up."""
    arxiv = ARXIV_IN_TEXT.search(ARXIV_EXTRA.sub(r"\1", text))
    dois = tuple(dict.fromkeys(doi for doi in _dois(text) if retraction_watch.normalize_doi(doi)))
    title = TITLE_YEAR.sub("", fields.title)
    status = "not_found" if title.strip() or dois or arxiv else "skipped"
    return Reference(number=number, title=title, text=text, status=status, authors=fields.authors,
                     year=fields.year, dois=dois, arxiv_id=arxiv.group(1) if arxiv else "")


def _look_up_in_dblp(listed: dict[int, list[Reference]], database: Path, pool: concurrent.futures.Executor) -> None:
    """Compare the references of all papers with DBLP, in shares that the processes take, and pass over those that
    no source gets and DBLP does not confirm.

    The entries of one title go to one share one after another, so a work that several papers cite costs one
    search of its title."""
    places = sorted(((paper_id, index) for paper_id, found in listed.items() for index, ref in enumerate(found)
                     if ref.status != "skipped"),
                    key=lambda place: open_indexes.title_key(listed[place[0]][place[1]].title))
    shares = [places[start:start + SHARE] for start in range(0, len(places), SHARE)]
    progress = Progress("Looking up references in DBLP", len(places))
    jobs = {pool.submit(_dblp_answers, database, [listed[paper_id][index] for paper_id, index in share]): share
            for share in shares}
    for job in concurrent.futures.as_completed(jobs):
        try:
            answers = job.result()
        except Failed:
            answers = [_asked(listed[paper_id][index], "DBLP") for paper_id, index in jobs[job]]
        for (paper_id, index), answer in zip(jobs[job], answers):
            listed[paper_id][index] = answer
        progress.advance(len(jobs[job]))
    progress.close()
    for found in listed.values():
        found[:] = [_passed_over(ref) for ref in found]


def _dblp_answers(database: Path, refs: list[Reference]) -> list[Reference]:
    """Return references after the comparison with the DBLP records that share rare words with each of them."""
    searched: dict[tuple, list[Record]] = {}
    with Database(database) as opened:
        return [_in_dblp(ref, opened, searched) for ref in refs]


def _in_dblp(ref: Reference, opened: Database, searched: dict[tuple, list[Record]]) -> Reference:
    """Return a reference after the comparison with the DBLP records that share rare words with it.

    The words come from the title, first the rarest few and then more of them while no record confirms the
    reference. Where no record bears the title, as for a title that the splitter read from another part of the
    entry, the words come from the whole entry. An entry of a web page gets the first search alone, since the
    others found no web page that the first one missed and took most of the time of such entries."""
    cited = _citation(ref)
    answer = dataclasses.replace(ref, answered=(*ref.answered, "DBLP"))
    words = _search_words(reference_match.folded(ref.title))
    web_page = _is_web_page(ref)
    dois = set(_identifiers(ref))
    records: dict[Record, None] = {}
    for most, common in TITLE_SEARCHES[:1] if web_page else TITLE_SEARCHES:
        records.update(dict.fromkeys(_searched(opened, searched, words, most, common)))
        if _compared(answer, cited, _bearing(cited, records, dois), "DBLP").status == "verified":
            break
    if not web_page and not _bearing(cited, records, dois):
        records.update(dict.fromkeys(_searched(opened, searched, _search_words(cited.entry), ENTRY_WORDS,
                                               COMMON_ENTRY_WORD)))
    return _compared(answer, cited, _bearing(cited, records, dois), "DBLP")


def _search_words(text: str) -> frozenset[str]:
    """Return the words of a folded text that a title search takes, with each word that a line end cut joined."""
    words = set(title_words(text).split()) | {first + second for first, second in LINE_END_WORD.findall(text)}
    return frozenset(word for word in words if len(word) > 2 and not word.isdigit())


def _searched(opened: Database, searched: dict[tuple, list[Record]], words: frozenset[str], most: int,
              common: int) -> list[Record]:
    """Return the DBLP records of a search, once for each set of words within a share."""
    key = (words, most, common)
    if key not in searched:
        searched[key] = opened.sharing_rare_words(words, most, common, CANDIDATES)
    return searched[key]


def _bearing(cited: Citation, records, dois: set[str]) -> list[Candidate]:
    """Return the DBLP records that bear the title of a reference, with the editors of a record without authors.

    A record of the cited authors under a DOI or the arXiv ID of the entry also bears a title that shares words with
    it, as the record of a preprint does whose title changed from one version to the next."""
    candidates = [Candidate(record.title, record.authors or record.editors, record.doi) for record in records]
    under = _under_title(cited, candidates)
    return under + [candidate for candidate in candidates if candidate.doi in dois and candidate not in under
                    and reference_match.share_words(cited.title, candidate.title)
                    and reference_match.compared_authors(candidate.authors)
                    and cited.same_authors(candidate.authors, candidate.title)]


def _under_title(cited: Citation, candidates: list[Candidate]) -> list[Candidate]:
    """Return the records of a source that bear the title of a reference, also a record of the cited authors under
    a title close to it."""
    return [candidate for candidate in candidates
            if cited.bears(candidate.title) or cited.bears_reordered(candidate.title)
            or (cited.resembles(candidate.title) and reference_match.compared_authors(candidate.authors)
                and cited.same_authors(candidate.authors, candidate.title))]


def _passed_over(ref: Reference) -> Reference:
    """Return a reference that DBLP leaves open as passed over where no other source gets it: an entry that hides
    a work for the review, that names a web page, or that bears a title of fewer than four words and no
    identifier."""
    short = not (_has_long_title(ref) or ref.dois or ref.arxiv_id)
    if _is_open(ref) and (short or _is_hidden(ref) or _is_web_page(ref)):
        return dataclasses.replace(ref, status="skipped")
    return ref


def _left_to_dblp(ref: Reference, settings: Settings) -> Reference:
    """Return an open reference that the online lookups did not get as one that only DBLP looked up."""
    asked = settings.online_titles or (settings.online and _identifiers(ref))
    return ref if asked or not _is_open(ref) else dataclasses.replace(ref, dblp_only=True)


def _citation(ref: Reference) -> Citation:
    return Citation(ref.text, ref.title, ref.authors)


def _compared(ref: Reference, cited: Citation, records: list[Candidate], source: str) -> Reference:
    """Return a reference after the comparison with the records of a source that bear its title.

    A record of the cited authors confirms the reference. Otherwise a record of other authors under nearly the
    title that the splitter read leaves a mismatch. A record without an author to compare confirms the reference
    when it bears nearly that whole title and no record names other authors, since many works share the part of a
    title before its colon."""
    named = [record for record in records if reference_match.compared_authors(record.authors)]
    same = next((record for record in named if cited.same_authors(record.authors, record.title)), None)
    if same:
        return dataclasses.replace(ref, status="verified", confirmed_doi=same.doi)
    if ref.status == "mismatch":
        return ref
    other = next((record.authors for record in named if reference_match.near(cited.title, record.title)), None)
    if other:
        return dataclasses.replace(ref, status="mismatch", record_source=source, record_authors=tuple(other))
    whole = next((record for record in records if reference_match.near(cited.title, record.title)), None)
    return dataclasses.replace(ref, status="verified", confirmed_doi=whole.doi) if whole and not named else ref


def _asked(ref: Reference, source: str) -> Reference:
    """Return an open reference with a core source among the failed ones, unless the source answered for it."""
    if not _is_open(ref) or source not in CORE_SOURCES or source in (*ref.answered, *ref.failed):
        return ref
    return dataclasses.replace(ref, failed=(*ref.failed, source))


def _is_open(ref: Reference) -> bool:
    """Tell whether another source can still confirm a reference."""
    return ref.status in OPEN


def _is_hidden(ref: Reference) -> bool:
    """Tell whether the entry of a reference hides a work for the review, which no source gets."""
    return bool(HIDDEN_ENTRY.search(ref.text) or HIDDEN_NOTE.search(_beside_title(ref)))


def _is_web_page(ref: Reference) -> bool:
    """Tell whether an entry names a web page: it gives the address of a site outside the publishers, the
    registries, and the indexes, and no mark of a published article or paper."""
    hosts = WEB_ADDRESS.findall(ref.text)
    return any(not SCHOLARLY_HOST.search(host) for host in hosts) and not _is_published(ref)


def _is_recent(ref: Reference) -> bool:
    """Tell whether the newest year of an entry is this year or the year before, or whether it names no year."""
    years = [int(year) for year in YEAR.findall(ref.text)]
    return not years or max(years) >= datetime.date.today().year - 1


def _is_article(ref: Reference) -> bool:
    """Tell whether a reference names an article or a paper under a title that is long enough to look up.

    Its entry bears a mark of a venue, a volume, pages, or an identifier and, outside its title, no mark of a book, a
    standard, a thesis, a report, an upload to a repository, a talk, a blog post, or a book with its publisher."""
    if not _has_long_title(ref):
        return False
    before, after = _around_title(ref)
    scholarly = SCHOLARLY.search(ref.text) or SHORT_VENUE.match(after)
    return bool(scholarly) and not UNLISTED.search(f"{before} {after}") and not _is_book(after)


def _is_book(after: str) -> bool:
    """Tell whether the entry after a title names a publisher of books and no venue, volume, or pages."""
    return bool(BOOK_PUBLISHER.search(after)) and not (PUBLISHED.search(after) or VENUE_WORDS.search(after))


def _has_long_title(ref: Reference) -> bool:
    """Tell whether the title of a reference is long enough to look up."""
    return len(ref.title.split()) >= MIN_TITLE_WORDS


def _is_published(ref: Reference) -> bool:
    """Tell whether a reference names an article or a paper by a mark that a talk or a news item lacks: an
    identifier or, outside its title, a mark of a published work."""
    return _is_article(ref) and bool(ref.dois or ref.arxiv_id or PUBLISHED.search(_beside_title(ref)))


def _beside_title(ref: Reference) -> str:
    """Return the entry of a reference without its title."""
    return " ".join(_around_title(ref))


def _around_title(ref: Reference) -> tuple[str, str]:
    """Return the entry of a reference before and after its title, or the whole entry and nothing when the entry
    does not hold the title. Only the letters and the digits of the title count, since a line end may cut a word
    of the title in the entry."""
    places = [place for place, letter in enumerate(ref.text) if letter.isalnum()]
    wanted = "".join(filter(str.isalnum, ref.title))
    start = "".join(ref.text[place] for place in places).find(wanted) if wanted else -1
    if start < 0:
        return ref.text, ""
    return ref.text[:places[start]], ref.text[places[start + len(wanted) - 1] + 1:]


def _is_reported(ref: Reference) -> bool:
    """Tell whether the check would report a reference, which is an open article or paper."""
    return _is_open(ref) and _is_article(ref)


def _online_lookups(settings: Settings, pending: list[Reference]) -> list[Reference]:
    """Return the open references of all papers after the online lookups.

    DataCite, Crossref, and doi.org first answer for the DOIs and the arXiv IDs. With title lookups, Crossref then
    gets the articles and the papers with the first cited author and the year, and DataCite each title that stays
    open. OpenAlex gets each article or paper that the check would otherwise report, and OpenReview those among
    them of the last two years, since it answers few requests and a database lists the papers of a venue some months
    after the venue. Each answer goes into the lookup cache at once, and the run ends with what stayed open."""
    refs = _confirmed_by_identifier(pending)
    if not settings.online_titles:
        return refs
    settings.index_cache.parent.mkdir(parents=True, exist_ok=True)
    lookups = IndexLookups(LookupCache(settings.index_cache), notice=lambda text: print(text, file=sys.stderr))
    refs = _confirmed_by_title(refs, lookups, "CrossRef", _is_reported)
    refs = _confirmed_by_title(refs, lookups, "DataCite", lambda ref: _is_open(ref) and _has_long_title(ref))
    refs = _confirmed_by_title(refs, lookups, "OpenAlex", _is_reported, halves=True)
    refs = _confirmed_by_title(refs, lookups, "OpenReview", lambda ref: _is_reported(ref) and _is_recent(ref))
    for line in lookups.summary():
        print(line, file=sys.stderr)
    return refs


def _confirmed_by_identifier(refs: list[Reference]) -> list[Reference]:
    """Compare each reference with the records of its DOIs and its arXiv ID in DataCite and Crossref."""
    dois = [_identifiers(ref) for ref in refs]
    works, failed, unread = _registry_records(sorted({doi for found in dois for doi in found}))
    return [_identified(ref, found, works, failed, unread) if found else ref for ref, found in zip(refs, dois)]


def _identifiers(ref: Reference) -> list[str]:
    """Return the DOIs of a reference in lower case, the DOI of its arXiv ID first."""
    arxiv = [open_indexes.ARXIV_DOI + open_indexes.ARXIV_VERSION.sub("", ref.arxiv_id).lower()] * bool(ref.arxiv_id)
    return arxiv + [doi.lower() for doi in ref.dois]


def _registry_records(dois: list[str]) -> tuple[dict[str, tuple[open_indexes.Work, str]], dict[str, tuple[str, ...]],
                                                 set[str]]:
    """Ask DataCite, Crossref, and doi.org about DOIs, each one about the DOIs that the one before it lacks.

    Returns the record of each DOI with its source, the sources that did not answer for a DOI without a record, and
    the DOIs that exist without a record that PeerCheck reads, such as a DOI of another registration agency."""
    datacite, no_datacite = _registry_answer(open_indexes.datacite_doi_works, dois)
    # DataCite holds a record of every arXiv preprint.
    rest = [doi for doi in dois if doi not in datacite and not doi.startswith(open_indexes.ARXIV_DOI)]
    crossref, no_crossref = _registry_answer(open_indexes.crossref_doi_works, rest)
    agencies, no_agency = _registry_answer(open_indexes.doi_agencies, [doi for doi in rest if doi not in crossref])
    works = {doi: (work, source) for source, found in (("CrossRef", crossref), ("DataCite", datacite))
             for doi, work in found.items()}
    down = {"DataCite": no_datacite, "CrossRef": no_crossref, "doi.org": no_agency}
    failed, unread = {}, set()
    for doi in dois:
        registry = REGISTRIES.get(agencies.get(doi))
        if doi in works:
            continue
        if doi in agencies and (registry is None or doi not in down[registry]):
            unread.add(doi)
        elif doi in agencies:
            failed[doi] = (registry,)
        elif doi in no_agency or doi.startswith(open_indexes.ARXIV_DOI):
            # A DOI that doi.org does not know exists nowhere, whichever registry did not answer for it.
            failed[doi] = tuple(name for name, unanswered in down.items() if doi in unanswered)
    return works, {doi: names for doi, names in failed.items() if names}, unread


def _registry_answer(lookup, dois: list[str]) -> tuple[dict, set[str]]:
    """Return what a registry holds on DOIs, 50 per request, and the DOIs of the requests that it did not answer."""
    found, unanswered, failures = {}, set(), 0
    for first in range(0, len(dois), open_indexes.BATCH):
        batch = dois[first:first + open_indexes.BATCH]
        answer = _answer(lookup, batch) if failures < MOST_FAILURES else None
        failures = failures + 1 if answer is None else 0
        if answer is None:
            unanswered.update(batch)
        else:
            found.update(answer)
    return found, unanswered


def _answer(lookup, question):
    """Return the answer of a registry, or None when it did not answer."""
    try:
        return lookup(question)
    except open_indexes.LOOKUP_ERRORS:
        return None


def _identified(ref: Reference, dois: list[str], works: dict, failed: dict, unread: set[str]) -> Reference:
    """Return a reference after the comparison with the records of its DOIs and its arXiv ID.

    The cited work confirms the reference, and so does a record under its title without an author to compare. A
    record under its title that names other authors leaves a mismatch, unless an earlier source left one. Another
    work goes into the report. A record without a title or under a title in another script gives nothing to
    compare, therefore its DOI counts as registered."""
    cited = _citation(ref)
    records = [works[doi] for doi in dois if doi in works]
    kinds = [_record_kind(cited, work) for work, _source in records]
    if CITED_WORK in kinds or (NO_AUTHOR in kinds and OTHER_AUTHORS not in kinds):
        return dataclasses.replace(ref, status="verified")
    apart = [work.title for (work, _source), kind in zip(records, kinds) if kind == OTHER_WORK]
    answered = [source for _work, source in records]
    if any(doi.startswith(open_indexes.ARXIV_DOI) and doi not in works and doi not in failed for doi in dois):
        answered.append("DataCite")
    down = dict.fromkeys(name for doi in dois for name in failed.get(doi, ()) if name not in ref.failed)
    answer = dataclasses.replace(
        ref, answered=(*ref.answered, *answered), failed=(*ref.failed, *down),
        other_title=next((title for title in apart if title and reference_match.in_latin_letters(title)), ""),
        registered=bool(unread.intersection(dois)) or any(
            not title or not reference_match.in_latin_letters(title) for title in apart))
    if OTHER_AUTHORS not in kinds or ref.status == "mismatch":
        return answer
    work, source = records[kinds.index(OTHER_AUTHORS)]
    return dataclasses.replace(answer, status="mismatch", record_source=source, record_authors=work.authors)


def _record_kind(cited: Citation, work: open_indexes.Work) -> str:
    """Tell what the record of a DOI or an arXiv ID is to a reference.

    The cited work names the cited authors under the title or under a title that shares words with it, since a
    preprint may change its title from one version to the next. A record of a whole publication or without an
    author to compare stands under the title only when it bears nearly the whole title, since an entry holds the
    name of its journal as a field and many works share the part of a title before its colon. A record of the
    cited authors, of the volume, or of the journal is no other work, and neither is a record without an author
    under another form of the title, such as the full title of a standard."""
    named = bool(reference_match.compared_authors(work.authors))
    same = named and cited.same_authors(work.authors, work.title)
    whole = work.container or not named
    under = reference_match.near(cited.title, work.title) if whole else cited.bears(work.title)
    if same and (under or reference_match.share_words(cited.title, work.title)):
        return CITED_WORK
    if under:
        return OTHER_AUTHORS if named else NO_AUTHOR
    other_form = not named and reference_match.is_other_form(cited.title, work.title)
    return NOTHING if same or work.container or other_form or cited.holds_words(work.title) else OTHER_WORK


def _confirmed_by_title(refs: list[Reference], lookups: IndexLookups, source: str, wanted,
                        halves: bool = False) -> list[Reference]:
    """Compare each wanted reference with the records that an open index holds under its title.

    With halves, a reference that the whole title leaves unconfirmed goes to the index again under parts of its
    title, since one wrong letter in a title, such as a hyphen that a line end left, hides the record from a
    search for the whole title. A reference that a core source did not answer counts as not looked up."""
    asked = [index for index, ref in enumerate(refs) if wanted(ref)]
    answers = list(refs)
    found = _works(lookups, source, [_question(refs[index], refs[index].title) for index in asked],
                   f"Looking up titles in {source}")
    for index, works in zip(asked, found):
        answers[index] = _index_answer(refs[index], works, source)
    if not halves:
        return answers
    again = [index for index in asked if _is_open(answers[index]) and source in answers[index].answered
             and _halves(refs[index].title)]
    parts = [(index, part) for index in again for part in _halves(refs[index].title)]
    found = _works(lookups, source, [_question(refs[index], part) for index, part in parts],
                   f"Looking up parts of titles in {source}")
    by_reference: dict[int, list] = collections.defaultdict(list)
    for (index, _part), works in zip(parts, found):
        by_reference[index].append(works)
    for index in again:
        answered = by_reference[index]
        answers[index] = (_asked(refs[index], source) if None in answered else
                          _index_answer(answers[index], [work for works in answered for work in works], source))
    return answers


def _works(lookups: IndexLookups, source: str, questions: list[Question], label: str) -> list:
    """Return the records of an index for each question, with a progress line on the titles that it gets."""
    if not questions:
        return []
    progress = Progress(label, len({open_indexes.question_key(open_indexes.as_asked(source, question))
                                    for question in questions}))
    shown = 0

    def advance(done: int, _total: int) -> None:
        nonlocal shown
        progress.advance(done - shown)
        shown = done

    found = lookups.works(source, questions, advance)
    progress.close()
    return found


def _question(ref: Reference, title: str) -> Question:
    """Return the question for a title of a reference with the family name of its first author and its year."""
    family = next(iter(reference_match.family_names(ref.authors[:1])), "")
    return Question(title, family, str(ref.year or ""))


def _index_answer(ref: Reference, works: list[open_indexes.Work] | None, source: str) -> Reference:
    """Return a reference after the comparison with the records of an open index, or with the index among the
    failed sources where it gave no answer."""
    if works is None:
        return _asked(ref, source)
    cited = _citation(ref)
    answer = ref if source in ref.answered else dataclasses.replace(ref, answered=(*ref.answered, source))
    return _compared(answer, cited, _under_title(cited, [Candidate(work.title, work.authors) for work in works]),
                     source)


def _halves(title: str) -> list[str]:
    """Return the two halves of a title of eight words or more, or the first and the last four words of a title of
    five to seven words."""
    words = title.split()
    middle = len(words) // 2
    if middle >= MIN_TITLE_WORDS:
        return [" ".join(words[:middle]), " ".join(words[middle:])]
    if len(words) > MIN_TITLE_WORDS:
        return [" ".join(words[:MIN_TITLE_WORDS]), " ".join(words[-MIN_TITLE_WORDS:])]
    return []


def _findings(refs: list[Reference], settings: Settings) -> list[Finding]:
    findings = [finding for ref in refs for finding in _lookup_findings(ref)]
    findings.extend(_notes(refs))
    findings.extend(_retraction_findings(refs, settings.retraction_csv))
    findings.append(_summary(refs, settings))
    return findings


def _lookup_findings(ref: Reference) -> list[Finding]:
    evidence = excerpt(ref.text, EVIDENCE_LIMIT)
    other = f'"{excerpt(ref.other_title, TITLE_LIMIT)}"'
    outcome = _outcome(ref)
    findings = []
    if outcome == "not found" and _is_warned(ref):
        hint = f". Its DOI or arXiv ID belongs to {other}" if ref.other_title else ""
        findings.append(Finding("references.not-found", Severity.WARNING,
                                f"{_label(ref)} was not found in {', '.join(dict.fromkeys(ref.answered))}{hint}",
                                evidence=evidence))
    if outcome == "conflict" and ref.other_title:
        findings.append(Finding("references.identifier-mismatch", Severity.WARNING,
                                f"{_label(ref)} gives the DOI or arXiv ID of another work, {other}", evidence=evidence))
    if _has_other_authors(ref):
        findings.append(Finding("references.author-mismatch", Severity.WARNING,
                                f"{_label(ref)} matches a title in {ref.record_source} whose authors differ: "
                                f"{_names(ref)}",
                                evidence=evidence))
    return findings


def _label(ref: Reference) -> str:
    return f'Reference [{ref.number}] "{excerpt(ref.title, TITLE_LIMIT)}"'


def _outcome(ref: Reference) -> str:
    """Return the group of a reference in the summary: found, not found, conflict, not looked up, or not confirmed by
    DBLP alone where no online source was asked about it.

    A lookup that failed leaves a reference as not looked up, unless its identifier belongs to another work, since
    no other source changes whose work an identifier names."""
    if ref.status == "skipped":
        return "not looked up"
    if _has_other_work(ref) or _has_other_authors(ref):
        return "conflict"
    if ref.status == "verified":
        return "found"
    if ref.failed:
        return "not looked up"
    return "not confirmed by DBLP alone" if ref.dblp_only else "not found"


def _has_other_work(ref: Reference) -> bool:
    """Tell whether the report names the work of the DOI or the arXiv ID of a reference in a finding of its own.

    The warning of an article or a paper that no source holds names that work itself. The record of a dataset, a
    software release, or a report often bears a title of its own, therefore only a title that shares no words with
    the cited one names another work."""
    if not ref.other_title:
        return False
    if ref.status == "verified":
        return True
    if _is_article(ref):
        return bool(ref.failed) or ref.status == "mismatch"
    return not reference_match.share_words(ref.title, ref.other_title)


def _has_other_authors(ref: Reference) -> bool:
    """Tell whether a record under the title of an article or a paper names other authors, once each core source
    and the registry of its DOI answered, since a source that did not answer may hold the cited work under the
    same title. DBLP lists other works under the title of a book, such as its reviews."""
    return ref.status == "mismatch" and not ref.failed and not ref.dblp_only and _is_article(ref)


def _is_warned(ref: Reference) -> bool:
    """Tell whether a reference not found calls for a warning: an article or a paper, unless its DOI exists."""
    return _is_article(ref) and not ref.registered


def _notes(refs: list[Reference]) -> list[Finding]:
    """Return the notes on the references that no database confirms and that call for no warning. The references
    whose lookup failed get one note for each set of sources that failed."""
    unconfirmed = [ref for ref in refs if _outcome(ref) == "not found" and not _is_warned(ref)]
    failed: dict[frozenset[str], list[Reference]] = {}
    passed_over = []
    for ref in refs:
        if _outcome(ref) != "not looked up":
            continue
        if ref.status == "skipped":
            passed_over.append(ref)
        else:
            failed.setdefault(frozenset(ref.failed), []).append(ref)
    notes = (("references.unconfirmed", unconfirmed, UNCONFIRMED),
             *(("references.unchecked", listed, FAILED_LOOKUP.format(sources=", ".join(listed[0].failed)))
               for listed in failed.values()),
             ("references.unchecked", passed_over, PASSED_OVER))
    found = [Finding(check_id, Severity.INFO, f"{_numbers(listed)} {reason}",
                     evidence=excerpt("; ".join(f"[{ref.number}] {ref.title}" for ref in listed), EVIDENCE_LIMIT))
             for check_id, listed, reason in notes if listed]
    return found + _dblp_only_notes(refs)


def _dblp_only_notes(refs: list[Reference]) -> list[Finding]:
    """Return the notes on the references that DBLP alone does not confirm: one on those that it lacks, and one on
    the articles and papers whose titles it holds under other authors."""
    left = [ref for ref in refs if _outcome(ref) == "not confirmed by DBLP alone"]
    others = [ref for ref in left if ref.status == "mismatch" and _is_article(ref)]
    lacking = [ref for ref in left if ref not in others]
    notes = []
    if lacking:
        notes.append(Finding(
            "references.unconfirmed", Severity.INFO,
            NOT_IN_DBLP.format(references=_listed(lacking), them=_them(lacking)),
            evidence=excerpt("; ".join(f"[{ref.number}] {ref.title}" for ref in lacking), EVIDENCE_LIMIT)))
    if others:
        notes.append(Finding(
            "references.unconfirmed", Severity.INFO,
            OTHER_AUTHORS_IN_DBLP.format(titles="title" if len(others) == 1 else "titles",
                                         references=_listed(others), them=_them(others)),
            evidence=excerpt("; ".join(f"[{ref.number}] {ref.title} (DBLP: {_names(ref)})" for ref in others),
                             EVIDENCE_LIMIT)))
    return notes


def _numbers(refs: list[Reference]) -> str:
    return f"{_listed(refs).capitalize()} {'was' if len(refs) == 1 else 'were'}"


def _listed(refs: list[Reference]) -> str:
    labels = [f"[{ref.number}]" for ref in refs]
    if len(labels) == 1:
        return f"reference {labels[0]}"
    return f"references {', '.join(labels[:-1])}{',' if len(labels) > 2 else ''} and {labels[-1]}"


def _them(refs: list[Reference]) -> str:
    return "it" if len(refs) == 1 else "them"


def _names(ref: Reference) -> str:
    """Return the first four authors of the record of other authors, with et al. after more of them."""
    return ", ".join(ref.record_authors[:NAMES_LIMIT]) + " et al." * (len(ref.record_authors) > NAMES_LIMIT)


def _retraction_findings(refs: list[Reference], path: Path) -> list[Finding]:
    """Return a finding for each reference whose DOI, or the DOI of the record that confirmed it, has a notice."""
    if not path.is_file():
        return [Finding("references.error", Severity.WARNING,
                        f"The Retraction Watch data is missing at {path}; run peercheck --setup")]
    try:
        index = retraction_watch.load(path)
    except (OSError, ValueError) as exc:
        return [Finding("references.error", Severity.WARNING, f"The Retraction Watch data is unreadable: {exc}")]
    findings = []
    for ref in refs:
        dois = (*ref.dois, ref.confirmed_doi) if ref.confirmed_doi else ref.dois
        for doi, notices in retraction_watch.match(dois, index).items():
            notice = retraction_watch.in_force(notices)
            if notice:
                findings.append(Finding(
                    "references.retracted", Severity.WARNING,
                    f"{_label(ref)} carries a Retraction Watch notice: {notice.nature} of {notice.date}",
                    evidence=excerpt(f"DOI {doi}. Reason: {notice.reason}", EVIDENCE_LIMIT),
                ))
                break
    return findings


def _summary(refs: list[Reference], settings: Settings) -> Finding:
    counts = collections.Counter(_outcome(ref) for ref in refs)
    mode = ("with online title lookups" if settings.online_titles
            else "with DOI and arXiv ID lookups" if settings.online else "offline")
    left = counts["not confirmed by DBLP alone"]
    dblp_only = f"{left} not confirmed by DBLP alone, " if left else ""
    return Finding(
        "references.summary", Severity.INFO,
        f"{len(refs)} reference{'s' * (len(refs) != 1)} checked {mode}: {counts['found']} found, {dblp_only}"
        f"{counts['not found']} not found, {counts['conflict']} with other authors or identifiers, "
        f"{counts['not looked up']} not looked up",
    )


def _dois(text: str) -> list[str]:
    found = []
    # The text with its breaks joined adds a DOI that a line end cut, and the text as it is keeps one that ends a
    # sentence before a number, such as a year.
    for raw in DOI_IN_TEXT.findall(text) + DOI_IN_TEXT.findall(DOI_BREAK.sub(r"\1", text)):
        doi = raw.rstrip(".;\"'”’")
        # A closing bracket belongs to the DOI only when the DOI also opens one, as in SICI DOIs.
        while doi and doi[-1] in ")]" and doi.count(doi[-1]) > doi.count("(" if doi[-1] == ")" else "["):
            doi = doi[:-1].rstrip(".;")
        found.append(doi)
    return found
