"""Looks up cited works in open indexes over HTTPS, by DOI in DataCite, in Crossref, and at doi.org, and by title in
Crossref, DataCite, OpenAlex, and OpenReview, one title or many at the pace of each index. DataCite holds every arXiv
preprint, Crossref the articles of most publishers, OpenAlex also books, and OpenReview the papers of recent venues."""

from __future__ import annotations

import collections
import concurrent.futures
import contextlib
import html
import http.client
import json
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from peercheck.papers.reference_match import folded

DATACITE_URL = "https://api.datacite.org/dois"
CROSSREF_URL = "https://api.crossref.org/works"
DOI_AGENCY_URL = "https://doi.org/doiRA"
OPENALEX_URL = "https://api.openalex.org/works"
OPENREVIEW_URL = "https://api2.openreview.net/notes/search"
ARXIV_DOI = "10.48550/arxiv."
ARXIV_VERSION = re.compile(r"v\d+$")
NOT_WORD = re.compile(r"[^\w\s]+")
TITLE_WORD = re.compile(r"[^\W_]+")
MARKUP = re.compile(r"<[^>]+>")
# DataCite, Crossref, and doi.org answer this many DOIs in one request.
BATCH = 50
# The types of a Crossref record that names a whole publication, such as the volume that holds a paper.
CONTAINERS = frozenset({"journal", "journal-volume", "journal-issue", "proceedings", "proceedings-series", "book",
                        "edited-book", "reference-book", "monograph", "book-series", "book-set", "report-series"})
# A phrase such as Attention Is All You Need stands in the titles of many records, with the best matches first.
RECORDS = 10
# Crossref advises 2 to 5 records for a search, since its best matches come first.
CROSSREF_ROWS = 5
TIMEOUT = 20
# A request that a service turns away for at most this many seconds goes out once more after that time.
LONGEST_WAIT = 60
# The statuses with which a service asks a client to come back later: too many requests, and not available.
COME_BACK = (429, 503)
# A failed request raises one of these, such as a refused connection, a full daily budget, an answer that ends
# early, or an answer in another form.
LOOKUP_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException)
# Requests that the lookup of many titles sends to one index at the same time.
REQUESTS_AT_ONCE = 4
# A source pauses after this many failed requests in a row, for each of these seconds in turn with one request after
# each pause, and gets no further request in the run once that request fails after the last pause.
FAILURES_IN_ROW = 3
PAUSES = (30.0, 120.0, 600.0)


@dataclass(frozen=True)
class Work:
    """The title and the authors of one record of an index, each author with the family name last. A container is
    a whole publication, such as a proceedings volume or a journal."""

    title: str
    authors: tuple[str, ...]
    container: bool = False


class Pace:
    """Holds a request back until a service that answers a number of requests in a time window takes it."""

    def __init__(self, requests: int, window: float):
        self.window = window
        self.times: collections.deque[float] = collections.deque(maxlen=requests)
        self.turn = threading.Lock()

    def wait(self) -> None:
        """Return at once, or once the oldest of the last requests has left the window."""
        with self.turn:
            if len(self.times) == self.times.maxlen:
                time.sleep(max(0.0, self.times[0] + self.window - time.monotonic()))
            self.times.append(time.monotonic())


class Slots:
    """Lets a number of requests go at once, each once a time window has passed since the answer to the request
    before it in its slot."""

    def __init__(self, slots: int, window: float):
        self.window = window
        self.free: queue.Queue[float] = queue.Queue()
        for _slot in range(slots):
            self.free.put(float("-inf"))

    @contextlib.contextmanager
    def turn(self):
        """Hold a slot for one request, once the window since the last answer in that slot has passed."""
        answered = self.free.get()
        try:
            rest = answered + self.window - time.monotonic()
            if rest > 0:
                time.sleep(rest)
            yield
        finally:
            self.free.put(time.monotonic())


class Budget:
    """The seconds that the requests of one run get, counted from the start of the run."""

    def __init__(self, seconds: float):
        self.end = time.monotonic() + seconds

    def is_spent(self) -> bool:
        return time.monotonic() >= self.end


# OpenReview answers 20 requests a minute, and two more seconds allow for the way of a request.
OPENREVIEW_PACE = Pace(20, 62.0)
# Crossref answers a search or a filter once a second and one at a time to a client that names no address, and three
# times a second and three at a time to a client that names one. It counts a request when the request arrives, which
# a request that left a second after the one before may do sooner, therefore the second counts from the answer.
CROSSREF_SLOTS = {False: Slots(1, 1.0), True: Slots(3, 1.0)}
# OpenAlex answers 10 requests a second to a client without a key.
OPENALEX_PACE = Pace(10, 1.0)


@dataclass(frozen=True)
class Question:
    """A title to look up, with the family name of its first cited author and its year where its entry gives them."""

    title: str
    author: str = ""
    year: str = ""


class Breaker:
    """Pauses the requests of one source after failures in a row, for longer each time or for the time that the
    source names, and stops them for the run after the last pause or once the daily budget of the source is spent."""

    def __init__(self, source: str, daily_budget: bool = False, notice=None):
        self.source = source
        self.daily_budget = daily_budget
        self.notice = notice or (lambda text: None)
        self.turn = threading.Condition()
        self.failures = self.pauses = self.left_open = 0
        self.until = 0.0
        self.probing = self.stopped = False
        self.reason = ""

    def admit(self) -> bool:
        """Wait until the source takes a request, with one request alone after a pause, and tell whether it does."""
        with self.turn:
            while not self.stopped:
                rest = self.until - time.monotonic()
                if rest > 0 or self.probing:
                    self.turn.wait(rest if rest > 0 else None)
                    continue
                self.probing = self.pauses > 0
                return True
            return False

    def record(self, error: BaseException | None) -> None:
        """Take the outcome of a request: None for an answer, or the error of a request that failed."""
        with self.turn:
            self.probing = False
            if error is None:
                self.failures = self.pauses = 0
            elif not self.stopped and time.monotonic() >= self.until:
                self._failed(error)
            self.turn.notify_all()

    def _failed(self, error: BaseException) -> None:
        """Pause or stop the source after a failed request. A refusal without a time to wait from a source with a
        daily budget means that the budget is spent."""
        self.failures += 1
        named = _named_wait(error)
        refused = isinstance(error, urllib.error.HTTPError) and error.code == 429
        if self.daily_budget and refused and (named is None or named > PAUSES[-1]):
            self._stop("since its daily budget is spent until midnight UTC")
            return
        if named is not None and named > PAUSES[-1]:
            self._stop(f"since it asked for a wait of {named:g} seconds")
            return
        streak = self.failures >= FAILURES_IN_ROW
        if streak and self.pauses == len(PAUSES):
            self._stop(f"since it did not answer after a wait of {PAUSES[-1]:g} seconds")
            return
        wait = max(named or 0.0, PAUSES[self.pauses] if streak else 0.0)
        if streak:
            self.pauses += 1
        if wait:
            self.until = time.monotonic() + wait
            cause = f"asked for a wait of {named:g} seconds" if named else f"did not answer {self.failures} requests"
            self.notice(f"{self.source} {cause}, so its lookups wait {wait:g} seconds.")

    def _stop(self, reason: str) -> None:
        self.stopped, self.reason = True, reason
        self.notice(f"{self.source} gets no further request in this run, {reason}.")


class IndexLookups:
    """The title lookups of one run in the open indexes, each index at its own pace and behind its own breaker, with
    the answers in a lookup cache."""

    def __init__(self, kept, notice=None):
        self.kept = kept
        self.notice = notice
        self.breakers: dict[str, Breaker] = {}

    def works(self, source: str, questions: list[Question], progress=None) -> list[list[Work] | None]:
        """Return the records of an index for each question, or None where the index gave no answer.

        A title that the cache holds goes out to no index, and a title that comes twice goes out once, to Crossref
        once for each first author and year. A title that a failed request left open goes out once more after the
        others. After each title, progress, when given, gets
        the number of titles done and the number of all titles."""
        breaker = self.breakers.setdefault(source, Breaker(source, source == "OpenAlex", self.notice))
        questions = [as_asked(source, question) for question in questions]
        firsts: dict[tuple[str, str, str], Question] = {}
        for question in questions:
            firsts.setdefault(question_key(question), question)
        answers = {key: self.kept.known(source, question.title, question.author, question.year)
                   for key, question in firsts.items()}
        asked = [key for key, answer in answers.items() if answer is None]
        done = len(answers) - len(asked)
        with concurrent.futures.ThreadPoolExecutor(max_workers=REQUESTS_AT_ONCE) as pool:
            for last in (False, True):
                futures = {pool.submit(self._asked, source, firsts[key], breaker): key for key in asked}
                for future in concurrent.futures.as_completed(futures):
                    answers[futures[future]] = future.result()
                    if answers[futures[future]] is not None or last:
                        done += 1
                        if progress:
                            progress(done, len(answers))
                asked = [key for key in asked if answers[key] is None]
        found = [answers[question_key(question)] for question in questions]
        breaker.left_open += sum(answer is None for answer in found)
        return found

    def left_open(self) -> dict[str, int]:
        """Return the number of lookups that each index left without an answer in the run, where it left any."""
        return {source: breaker.left_open for source, breaker in self.breakers.items() if breaker.left_open}

    def summary(self) -> list[str]:
        """Return a sentence for each index that left lookups without an answer, for the end of a run."""
        return [f"{source} left {breaker.left_open} lookup{'s' * (breaker.left_open != 1)} without an answer"
                + (f", {breaker.reason}" if breaker.reason else "") + ". A later run repeats them."
                for source, breaker in self.breakers.items() if breaker.left_open]

    def _asked(self, source: str, question: Question, breaker: Breaker) -> list[Work] | None:
        """Return the records of an index for a question once its breaker lets the request go, or None."""
        if not breaker.admit():
            return None
        try:
            works = TITLE_SEARCHES[source](question)
        except BaseException as error:
            # The other requests wait for the outcome of a request that follows a pause, whatever the error.
            breaker.record(error)
            if isinstance(error, LOOKUP_ERRORS):
                return None
            raise
        breaker.record(None)
        self.kept.keep(source, question.title, works, question.author, question.year)
        return works


def datacite_doi_works(dois: list[str]) -> dict[str, Work]:
    """Return the DataCite record of each of up to 50 DOIs that has one, by the DOI in lower case.

    arXiv registers the DOI 10.48550/arXiv.<ID> for every preprint, with the title and the authors of its newest
    version, while the API of arXiv allows one request in three seconds."""
    # A quote or a backslash would end the quoted DOI in the query.
    dois = [doi for doi in dois if '"' not in doi and "\\" not in doi]
    if not dois:
        return {}
    query = "doi:(" + " OR ".join(f'"{doi.lower()}"' for doi in dois) + ")"
    answer = _answer(DATACITE_URL, {"query": query, "page[size]": BATCH, "fields[dois]": "titles,creators"})
    return {record["id"].lower(): _datacite_work(record["attributes"]) for record in answer["data"]}


def crossref_doi_works(dois: list[str]) -> dict[str, Work]:
    """Return the Crossref record of each of up to 50 DOIs that has one, by the DOI in lower case.

    The address in CROSSREF_MAILTO, when set, goes with the request, since Crossref answers a client that names
    an address faster."""
    # A comma would end the DOI in the filter.
    dois = [doi for doi in dois if "," not in doi]
    if not dois:
        return {}
    query = {"filter": ",".join(f"doi:{doi.lower()}" for doi in dois), "rows": BATCH,
             "select": "DOI,title,subtitle,author,type"}
    records = _crossref_answer(query)["message"]["items"]
    return {record["DOI"].lower(): _crossref_work(record) for record in records}


def crossref_works(title: str, author: str = "", year: str = "") -> list[Work]:
    """Return the Crossref records that best match a title with the family name of its first author and its year,
    the best matches first."""
    words = " ".join(filter(None, (_words(title), _words(author), year)))
    query = {"query.bibliographic": words, "rows": CROSSREF_ROWS, "select": "title,subtitle,author,type"}
    return [_crossref_work(record) for record in _crossref_answer(query)["message"]["items"]]


def doi_agencies(dois: list[str]) -> dict[str, str]:
    """Return the registration agency of each of up to 50 DOIs that exists, such as Crossref, DataCite, ISTIC, or
    JaLC, by the DOI in lower case."""
    # A comma would end the DOI in the address.
    dois = [doi for doi in dois if "," not in doi]
    if not dois:
        return {}
    asked = ",".join(urllib.parse.quote(doi.lower(), safe="/") for doi in dois)
    return {row["DOI"].lower(): row["RA"] for row in _answer(f"{DOI_AGENCY_URL}/{asked}", {}) if "RA" in row}


def datacite_works(title: str) -> list[Work]:
    """Return the DataCite records whose title holds the words of a title in their order, the best matches first."""
    # Without the sort, DataCite returns its newest records first.
    query = {"query": f'titles.title:"{_words(title)}"', "sort": "relevance", "page[size]": RECORDS,
             "fields[dois]": "titles,creators"}
    return [_datacite_work(record["attributes"]) for record in _answer(DATACITE_URL, query)["data"]]


def openalex_works(title: str) -> list[Work]:
    """Return the OpenAlex records whose title holds the words of a title in their order, the best matches first.

    A search costs a part of the daily budget of the caller, which is ten times larger with the free key in
    OPENALEX_KEY. OpenAlex answers a request beyond the budget with an error. The search includes the works of the
    expansion of OpenAlex, which hold talks and workshop papers that its main index lacks."""
    query = {"filter": f'title.search:"{_words(title)}"', "per-page": RECORDS, "select": "title,authorships",
             "include_xpac": "true"}
    if os.environ.get("OPENALEX_KEY"):
        query["api_key"] = os.environ["OPENALEX_KEY"]
    OPENALEX_PACE.wait()
    return [Work(record.get("title") or "", tuple(name for author in record["authorships"]
                                                  if (name := (author.get("author") or {}).get("display_name"))))
            for record in _answer(OPENALEX_URL, query)["results"]]


def openreview_works(title: str) -> list[Work]:
    """Return the papers on OpenReview whose titles are the closest to a title, the best matches first.

    OpenReview holds the papers of venues such as ICLR and ICML months before a database lists them. It answers 20
    requests a minute, therefore a further request waits, and it names no author of a paper under review."""
    OPENREVIEW_PACE.wait()
    query = {"term": _words(title), "type": "terms", "content": "title", "source": "forum", "limit": RECORDS}
    return [_openreview_work(note["content"]) for note in _answer(OPENREVIEW_URL, query)["notes"]]


def title_key(title: str) -> str:
    """Return a title as its words in lower case without accents, under which the cache keeps the answers.

    Case, accents, and marks such as a quote or a hyphen between two words change no search of an index, while a
    hyphen that a line end leaves inside a word does, therefore the two parts of such a word stay apart."""
    return " ".join(TITLE_WORD.findall(folded(title)))


def as_asked(source: str, question: Question) -> Question:
    """Return a question as the search of an index takes it, with the first author and the year only for Crossref."""
    return question if source in AUTHOR_SEARCHES else Question(question.title)


def question_key(question: Question) -> tuple[str, str, str]:
    """Return the folded title of a question with its first author and its year, under which a run asks it once."""
    return title_key(question.title), question.author, question.year


# The title search of each index by its name in a report.
TITLE_SEARCHES = {
    "CrossRef": lambda question: crossref_works(question.title, question.author, question.year),
    "DataCite": lambda question: datacite_works(question.title),
    "OpenAlex": lambda question: openalex_works(question.title),
    "OpenReview": lambda question: openreview_works(question.title),
}
# The indexes whose search takes the first author and the year beside the title, which rank its records.
AUTHOR_SEARCHES = frozenset({"CrossRef"})


def _crossref_answer(query: dict) -> dict:
    """Return the answer of Crossref at the pace and with the requests at once of its public pool, or of its polite
    pool for a client that names the address in CROSSREF_MAILTO."""
    polite = bool(os.environ.get("CROSSREF_MAILTO"))
    if polite:
        query = {**query, "mailto": os.environ["CROSSREF_MAILTO"]}
    with CROSSREF_SLOTS[polite].turn():
        return _answer(CROSSREF_URL, query)


def _datacite_work(attributes: dict) -> Work:
    titles = attributes.get("titles") or [{}]
    # A record without the two parts of a name gives the name of a person with the family name first, before a comma.
    names = [" ".join(filter(None, (creator.get("givenName"), creator.get("familyName"))))
             or " ".join(reversed((creator.get("name") or "").split(", ", 1)))
             for creator in attributes.get("creators") or ()]
    return Work(titles[0].get("title") or "", tuple(name for name in names if name))


def _crossref_work(record: dict) -> Work:
    title, subtitle = (html.unescape(MARKUP.sub("", (record.get(key) or [""])[0])) for key in ("title", "subtitle"))
    # Some publishers register the part of a title after its colon as a subtitle.
    if subtitle and subtitle.lower() not in title.lower():
        title = f"{title}: {subtitle}"
    names = [" ".join(filter(None, (author.get("given"), author.get("family")))) or author.get("name") or ""
             for author in record.get("author") or ()]
    return Work(title, tuple(name for name in names if name), record.get("type") in CONTAINERS)


def _openreview_work(content: dict) -> Work:
    title, authors = ((content.get(field) or {}).get("value") for field in ("title", "authors"))
    # A note names an author by a plain name or in a record with the full name.
    names = [author.get("fullname") if isinstance(author, dict) else author for author in authors or ()]
    return Work(title or "", tuple(name for name in names if name))


def _words(title: str) -> str:
    """Return a title as words alone, since a quote, a comma, or a colon has a meaning in a query."""
    return " ".join(NOT_WORD.sub(" ", title).split())


def _answer(url: str, query: dict) -> dict | list:
    """Return the JSON answer of a service. A request that the service turns away with a short time to wait goes out
    once more after that time, as OpenAlex asks of a client that it paces."""
    address = f"{url}?{urllib.parse.urlencode(query)}" if query else url
    request = urllib.request.Request(address, headers={"User-Agent": "PeerCheck"})
    try:
        return _json(request)
    except urllib.error.HTTPError as refusal:
        wait = refusal.headers.get("Retry-After") or ""
        if refusal.code not in COME_BACK or not wait.isdigit() or int(wait) > LONGEST_WAIT:
            raise
    time.sleep(int(wait))
    return _json(request)


def _named_wait(error: BaseException) -> float | None:
    """Return the seconds in the Retry-After header of a refused request, if it names them."""
    named = (getattr(error, "headers", None) or {}).get("Retry-After") or ""
    return float(named) if named.strip().isdigit() else None


def _json(request: urllib.request.Request) -> dict | list:
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return json.load(response)
