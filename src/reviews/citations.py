"""Citation requests in reviews, including requests for works by the reviewers of the same paper.

The check reads Review.author_text and extracts three kinds of items.

- DOIs, with the pattern that Crossref recommends for modern DOIs, 10.\\d{4,9}/[-._;()/:A-Z0-9]+
  (https://www.crossref.org/blog/dois-and-matching-regular-expressions/).
- arXiv identifiers of the two arXiv schemes, YYMM.NNNNN and archive/YYMMNNN, after the word arXiv
  or in an arxiv.org link.
- Reference-like strings, namely a numbered or bulleted line with a year and a mark of a reference
  (et al., initials, a venue, or pages), an author-year citation such as "Smith et al. (2020)" or
  "(Smith, 2020)", and a quoted title in title case. A bulleted comment with a citation inside a
  sentence gives its citations, and a title quoted right beside a citation counts with it as one work.

A review with items gets citations.requests (INFO) with their count, the items, and any request
phrase such as "should cite". A review that cites more works than the paper has pages gets
citations.many-requests (WARNING). Wren, Valencia, and Kelso (Bioinformatics 35(18):3217-3218, 2019,
doi:10.1093/bioinformatics/btz071) propose "more than one reference per printed journal page of the
paper" as the rule of thumb for a substantial request.

With a dblp index, the items are matched against the publications of the reviewers of the paper:
the author of the review (Review.reviewer) and the authors of the other reviews of the same paper. Barnett (eLife 2025, doi:10.7554/eLife.108748) matched the
DOIs cited in reviews to the publications of the reviewers in the same way. An item matches a
publication by DOI (arXiv items through the arXiv DOI 10.48550/arXiv.<id>), by a publication title
that the item contains, or, for an author-year citation, by the surname of the first author and the
year. A citation in a bulleted comment also matches a title that the comment spells out. Each
reviewer with matches gives citations.self-citation-request with the matched dblp records: a WARNING
with, for the author of the review, the number of that reviewer's reviews with such requests, when a
DOI or a title matches, and an INFO when only the first author and the year match, which a common
surname often does, or when the name of the reviewer matches several dblp people, whose works may be
those of a namesake.

Options (profile key "citations"):

- dblp_index: the DblpIndex of the reviewers, which the review run reads from the DBLP database. Without
  an index the check skips the self-citation part.
- pages (10): the page count of the papers, one number for all or a mapping from paper ID to pages.
  The default is the main page limit of the ICSE 2027 research track.
- title_min (90): the rapidfuzz partial ratio at or above which a publication title counts as
  present in an item, or the plain ratio for an item shorter than the title. Titles shorter than
  20 characters never match this way.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, replace

from rapidfuzz import fuzz

from peercheck.dblp import DblpIndex, Publication, base_name, fold
from peercheck.findings import Finding, Severity, excerpt
from peercheck.models import Person, Review

DEFAULTS = {"dblp_index": None, "pages": 10, "title_min": 90}
TITLE_MIN_CHARS = 20
SURNAME_MATCH = "first author and year"
# The most characters that an item keeps of the line it stands in.
LINE_LIMIT = 160
_DOI = re.compile(r"\b(10\.\d{4,9}/[-._;()/:a-z0-9]+)", re.IGNORECASE)
_ARXIV = re.compile(
    r"arxiv(?:\.org/(?:abs|pdf)/|\s*:\s*|\s+)((?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z]{2})?/\d{7}))(?:v\d+)?",
    re.IGNORECASE,
)
_LETTERS = r"[^\W\d_](?:[^\W\d_]|['’-])*"
_YEAR = r"((?:19|20)\d{2})[a-z]?"
_ET_AL = re.compile(rf"\b({_LETTERS})\s+et\s+al\.?,?\s*[(\[]?\s*{_YEAR}\s*[)\]]?")
_TWO = re.compile(rf"\b({_LETTERS})\s+(?:and|&)\s+{_LETTERS},?\s*[(\[]\s*{_YEAR}\s*[)\]]")
_ONE = re.compile(rf"\b({_LETTERS})\s+[(\[]\s*{_YEAR}\s*[)\]]")
_AMPERSAND = re.compile(rf"\b({_LETTERS})\s+&\s+{_LETTERS},?\s+{_YEAR}\b")
_BRACKETED_TWO = re.compile(rf"(?<=[(\[;])\s*({_LETTERS})\s+and\s+{_LETTERS},?\s*{_YEAR}\b")
# One word before a year may also be a short month, an acronym such as NeurIPS, or stand before a count of 2000 items.
_BRACKETED = re.compile(
    rf"(?<=[(\[;])\s*(?!(?:Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec),|\w*[A-Z]{{2}})"
    rf"({_LETTERS}),\s*{_YEAR}(?=\s*[)\];,])"
)
_CITATIONS = (_ET_AL, _TWO, _ONE, _AMPERSAND, _BRACKETED_TWO, _BRACKETED)
_CITED_YEAR = re.compile(_YEAR)
# A citation after running text and before more text stands in a sentence, unlike the authors of a reference entry.
_LOWERCASE_WORD = re.compile(r"\b[a-z]{4,}\b")
_AFTER_A_WORD = re.compile(r"[^\W\d_]\s+[(\[]?\s*$")
_QUOTED = re.compile(r"[\"“]([^\"”\n]{15,250})[\"”]")
# A quoted passage of the paper, such as one that names authors, a table label, or a figure number, is no title.
_PASSAGE = re.compile(
    r"^[(\[]|\bet al\b|\s[+<>=]\s|\b(?:fig(?:ure|\.)?|table|sec(?:tion|\.)?|eq(?:uation|\.)?)\s*\d", re.IGNORECASE)
# A quoted title may end with its year or its citation in brackets.
_YEAR_AT_END = re.compile(r"\s*[(\[][^()\[\]]*(?:19|20)\d{2}[a-z]?\s*[)\]]$")
_LIST_ITEM = re.compile(r"^\s*(?:\[\d{1,3}\]|\d{1,3}[.)]|[-*•])\s+")
_HAS_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
# A line that opens with initials and a surname, or with a surname, a comma, and an initial.
_REFERENCE_START = re.compile(r"^(?:[A-Z]\.\s?(?:[A-Z]\.\s?)?[^\W\d_]{2,}|[^\W\d_]{2,},\s+[A-Z]\.)")
_REFERENCE_MARK = re.compile(
    r"et al\.|\bProc(?:eedings|\.)|\bJournal\b|\bTrans(?:actions|\.)|\bpp\.\s*\d|\bvol\.\s*\d"
    r"|\b[A-Z]\.\s?(?:[A-Z]\.\s?)?[A-Z][a-z]+|\b[A-Z][a-z]+,\s+[A-Z]\."
    r"|\b(?:ICSE|FSE|ESEC|ASE|ISSTA|ICSME|SANER|MSR|ICST|ICPC|OOPSLA|PLDI|POPL|TSE|TOSEM|EMSE|NeurIPS|ICML|ICLR|ACL"
    r"|EMNLP|CHI|CSCW)\b"
)
_REQUEST = re.compile(
    r"\b(?:please\s+(?:also\s+)?cite|should\s+(?:also\s+)?(?:cite|discuss|refer\s+to|compare\s+(?:with|to|against))"
    r"|consider\s+(?:citing|discussing|referring\s+to)|(?:is|are)\s+not\s+(?:cited|referenced)"
    r"|(?:missing|lacks?|overlooks?|omits?)\s+(?:\w+\s+){0,3}?(?:references?|citations?|related\s+work|prior\s+work)"
    r"|(?:must|should|needs?\s+to)\s+(?:also\s+)?be\s+(?:cited|discussed|referenced)"
    r"|(?:references?|citations?|related\s+work|prior\s+work)\s+(?:is|are)\s+(?:missing|incomplete))\b",
    re.IGNORECASE,
)
# Capitalized words that precede a year in text without being a surname.
_NOT_SURNAMES = {
    "in", "on", "at", "by", "since", "from", "until", "after", "before", "during", "the", "this", "that", "these",
    "those", "section", "table", "figure", "fig", "version", "release", "year", "spring", "summer", "fall", "autumn",
    "winter", "january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
    "november", "december", "java", "python", "and", "or", "see", "also", "e", "g", "i", "ours",
}


@dataclass(frozen=True)
class Item:
    """One work that a review names, with what the matching needs."""

    kind: str
    text: str
    doi: str = ""
    surname: str = ""
    year: int | None = None
    comment: str = ""


def check_reviews(reviews: list[Review], options: dict) -> dict[str, list[Finding]]:
    """Return the citation findings of each review, keyed by review ID."""
    settings = {**DEFAULTS, **(options or {})}
    index = settings["dblp_index"]
    findings: dict[str, list[Finding]] = {review.review_id: [] for review in reviews}
    requests = []
    for review in reviews:
        items = extract(review.author_text)
        if items:
            findings[review.review_id].extend(_requests(review, items, _pages(settings["pages"], review.paper_id)))
            requests.append((review, items))
    if index is None:
        return findings
    panels = _panels(reviews)
    works: dict[str, list[Publication]] = {}
    hits = []
    for review, items in requests:
        for reviewer in panels.get(review.paper_id, []):
            if _key(reviewer) not in works:
                works[_key(reviewer)] = index.publications_of(reviewer)
            matches = _matches(items, works[_key(reviewer)], int(settings["title_min"]))
            if matches:
                hits.append((review, reviewer, matches))
    written = Counter(_key(review.reviewer) for review in reviews if review.reviewer is not None)
    asking = Counter(_key(review.reviewer) for review, reviewer, matches in hits
                     if _is_author(review, reviewer) and _certain(reviewer, matches, index))
    for review, reviewer, matches in hits:
        finding = _self_request(review, reviewer, matches, index)
        if _is_author(review, reviewer) and finding.severity is Severity.WARNING:
            key = _key(review.reviewer)
            finding = replace(finding, evidence=f"{finding.evidence}; this reviewer asks for own works in "
                                                f"{asking[key]} of {written[key]} reviews")
        findings[review.review_id].append(finding)
    return findings


def known_reviewers(reviews: list[Review], index: DblpIndex) -> tuple[int, int]:
    """Return how many of the reviewers of the reviews the dblp index knows, and how many there are."""
    people = reviewers(reviews)
    return len(index.known(people)), len(people)


def reviewers(reviews: list[Review]) -> list[Person]:
    """Return each reviewer that the reviews name, once."""
    return list({_key(review.reviewer): review.reviewer for review in reviews if review.reviewer is not None}.values())


def extract(text: str) -> list[Item]:
    """Return the DOIs, arXiv identifiers, and reference-like strings of a review text, without repeats."""
    items: list[Item] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        taken: list[tuple[int, int]] = []
        for match in _DOI.finditer(line):
            items.append(Item("doi", excerpt(line, LINE_LIMIT), doi=_trim_doi(match.group(1))))
            taken.append(match.span())
        for match in _ARXIV.finditer(line):
            items.append(Item("arxiv", excerpt(line, LINE_LIMIT), doi=f"10.48550/arxiv.{match.group(1).lower()}"))
            taken.append(match.span())
        cited = [m for pattern in _CITATIONS for m in pattern.finditer(line)
                 if _is_surname(m.group(1))] if _CITED_YEAR.search(line) else []
        listed = _LIST_ITEM.match(line) and _REFERENCE_MARK.search(line)
        entry = _HAS_YEAR.search(line) and (listed or _REFERENCE_START.match(line))
        comment = excerpt(_LIST_ITEM.sub("", line), LINE_LIMIT) if entry else ""
        # An entry that opens with its authors may hold a venue before a year in brackets, which reads as a citation.
        if entry and (taken or _REFERENCE_START.match(comment) or not _in_a_sentence(line, cited)):
            # A reference entry names one work, already counted when it carries a DOI or an arXiv identifier.
            if not taken:
                items.append(Item("reference", comment))
            continue
        named: dict[int, tuple[int, int]] = {}
        for match in cited:
            if _overlaps(match.span(), taken):
                continue
            named[len(items)] = match.span()
            items.append(Item("citation", match.group(0).strip(" ,"), surname=match.group(1), year=int(match.group(2)),
                              comment=comment))
            taken.append(match.span())
        for match in _QUOTED.finditer(line):
            if not _is_title(match.group(1)):
                continue
            # A title quoted beside a citation names the same work, which keeps the surname and the year. Each
            # citation joins one title, the leftmost first, as in a list of titles with their citations.
            beside = min((number for number, span in named.items() if _beside(line, span, match.span())),
                         key=named.get, default=None)
            if beside is None:
                items.append(Item("title", match.group(1).strip()))
            else:
                del named[beside]
                items[beside] = replace(items[beside], kind="title", text=match.group(1).strip())
    unique: dict[tuple[str, str], Item] = {}
    for item in items:
        key = (item.doi or item.kind, item.doi or fold(item.text))
        first = unique.setdefault(key, item)
        # A repeated citation keeps each comment around it, since any of them may spell out the title.
        if item.comment not in first.comment:
            unique[key] = replace(first, comment=f"{first.comment}\n{item.comment}".strip())
    return list(unique.values())


def _requests(review: Review, items: list[Item], pages: int) -> list[Finding]:
    phrases = sorted({m.group(0).lower() for m in _REQUEST.finditer(review.author_text)})
    asks = f", with the request phrases {'; '.join(phrases)}" if phrases else ""
    found = [Finding(
        check="citations.requests",
        severity=Severity.INFO,
        message=f"The review cites {_works(len(items))}{asks}",
        evidence="; ".join(f"{item.kind}: {item.doi or item.text}" for item in items),
    )]
    if len(items) > pages:
        found.append(Finding(
            check="citations.many-requests",
            severity=Severity.WARNING,
            message=f"The review cites {_works(len(items))}, more than one per page of a {pages}-page paper",
            evidence="Wren, Valencia, and Kelso (Bioinformatics 2019) call more than one requested reference per "
                     "printed page of the paper substantial",
        ))
    return found


def _matches(items: list[Item], publications: list[Publication], title_min: int) -> list[tuple[Item, Publication, str]]:
    found = []
    for item in items:
        for publication in publications:
            how = _match(item, publication, title_min)
            if how:
                found.append((item, publication, how))
    return found


def _match(item: Item, publication: Publication, title_min: int) -> str:
    if item.doi and item.doi == publication.doi:
        return "DOI"
    if item.surname:
        first = fold(base_name(publication.authors[0])).split() if publication.authors else []
        # A surname such as O'Brien or Garcia-Molina folds to several words.
        surname = fold(item.surname).split()
        if surname and first[-len(surname):] == surname and publication.year == item.year:
            return SURNAME_MATCH
    # A citation holds no title, therefore only the bulleted comment around it can spell one out.
    cited = item.kind == "citation"
    if cited and not item.comment:
        return ""
    title, text = fold(publication.title), fold(item.comment if cited else item.text)
    # The partial ratio finds a title inside a longer item; a shorter item has to match the title as a whole.
    ratio = fuzz.partial_ratio if len(title) <= len(text) else fuzz.ratio
    if len(title) >= TITLE_MIN_CHARS and ratio(title, text) >= title_min:
        return "title in the same comment" if cited else "title"
    return ""


def _self_request(review: Review, reviewer: Person, matches, index: DblpIndex) -> Finding:
    works = {publication.key for _, publication, _ in matches}
    if _is_author(review, reviewer):
        who = f"its own reviewer {reviewer.name}"
    elif review.reviewer is not None:
        who = f"{reviewer.name}, another reviewer of paper {review.paper_id}"
    else:
        who = f"{reviewer.name}, a reviewer of paper {review.paper_id}"
    identity = index.identity(reviewer)
    note = ""
    if identity is not None and identity.ambiguous:
        note = f" The name {reviewer.name} matches {identity.records} dblp person records; confirm the person."
    if _surname_only(matches):
        asks = f"may ask for {_works(len(works))} by {who}, since the first author and the year match"
    elif note:
        asks = f"may ask for {_works(len(works))} by {who}"
    else:
        asks = f"asks for {_works(len(works))} by {who}"
    return Finding(
        check="citations.self-citation-request",
        severity=Severity.WARNING if _certain(reviewer, matches, index) else Severity.INFO,
        message=f"The review {asks}.{note}",
        evidence="; ".join(
            f"{item.doi or item.text} matches dblp {publication.key} ({publication.year}, {publication.title}) by {how}"
            for item, publication, how in matches
        ),
    )


def _certain(reviewer: Person, matches, index: DblpIndex) -> bool:
    """Tell whether a DOI or a title matches a work of the one dblp person that the reviewer is."""
    identity = index.identity(reviewer)
    return not _surname_only(matches) and not (identity is not None and identity.ambiguous)


def _surname_only(matches) -> bool:
    return all(how == SURNAME_MATCH for _, _, how in matches)


def _is_author(review: Review, reviewer: Person) -> bool:
    return review.reviewer is not None and _same(review.reviewer, reviewer)


def _panels(reviews: list[Review]) -> dict[int | None, list[Person]]:
    """Return the authors of the reviews of each paper, each person once."""
    panels: dict[int | None, list[Person]] = {}
    for paper_id, person in [(r.paper_id, r.reviewer) for r in reviews if r.reviewer is not None]:
        panel = panels.setdefault(paper_id, [])
        if not any(_same(person, other) for other in panel):
            panel.append(person)
    return panels


def _pages(pages, paper_id: int | None) -> int:
    if isinstance(pages, dict):
        return int(pages.get(paper_id, DEFAULTS["pages"]))
    return int(pages)


def _key(person: Person) -> str:
    return person.email.strip().lower() or _name(person)


def _same(first: Person, second: Person) -> bool:
    if first.email and second.email:
        return first.email.strip().lower() == second.email.strip().lower()
    return _name(first) == _name(second)


def _name(person: Person) -> str:
    # A name in a non-Latin script folds to nothing, therefore it counts as written.
    return fold(person.name) or person.name.casefold()


def _trim_doi(doi: str) -> str:
    doi = doi.rstrip(".,;:")
    while doi.endswith(")") and doi.count(")") > doi.count("("):
        doi = doi[:-1].rstrip(".,;:")
    return doi.lower()


def _is_surname(word: str) -> bool:
    return word[0].isupper() and not word.isupper() and word.lower() not in _NOT_SURNAMES


def _in_a_sentence(line: str, cited: list[re.Match]) -> bool:
    word = _LOWERCASE_WORD.search(line)
    return bool(word) and any(_AFTER_A_WORD.search(line, word.end(), m.start()) and re.search(r"\w", line[m.end():])
                              for m in cited)


def _beside(line: str, first: tuple[int, int], second: tuple[int, int]) -> bool:
    between = line[min(first[1], second[1]):max(first[0], second[0])]
    return len(between) <= 3 and not re.search(r"\w", between)


def _is_title(text: str) -> bool:
    text = _YEAR_AT_END.sub("", text.strip())
    if _PASSAGE.search(text):
        return False
    words = [w for w in re.findall(r"[^\W\d_]+", text) if len(w) >= 4]
    return len(text.split()) >= 3 and bool(words) and sum(w[0].isupper() for w in words) >= 0.6 * len(words)


def _overlaps(span: tuple[int, int], taken: list[tuple[int, int]]) -> bool:
    return any(start < span[1] and span[0] < end for start, end in taken)


def _works(count: int) -> str:
    return "1 work" if count == 1 else f"{count} works"
