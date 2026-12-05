"""Splits one entry of a reference list into its title, its authors, its year, and its venue.

The entry comes on one line without its label, as reference_list.read gives it, in the IEEE, ACM, plain, natbib,
APA, LNCS, or Springer style, with or without authors.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# A word cut at a line end keeps its hyphen only before a capital letter, as in a double family name.
CUT_WORD = re.compile(r"(?<=[^\W\d_])[-\u00ad\u2010] (?=[^\W\d_])")
ACRONYM_END = re.compile(r"\b[A-Z]{2,}$")
# Each mark that may open a title, with the marks that may close it.
QUOTE_PAIRS = (("\u201c", "\u201d\u201c"), ('"', '"'), ("\u2018", "\u2019"), ("'", "'"), ("\u00ab", "\u00bb"),
               ("\u201e", "\u201c\u201d"))
QUOTE_AFTER = " ,.;:)]"
YEAR = r"(?:19|20)\d\d[a-z]?"
# The year after the authors: ACM with periods, APA with parentheses and a period, Springer with parentheses.
ACM_YEAR = re.compile(rf"(?:^|(?<=\.)\s+)(?:{YEAR}\.|\[n\.\s?d\.\]\.|n\.\s?d\.(?:[a-z]\.)?)(?=\s|$)")
PAREN_YEAR = re.compile(rf"(?:^|\s)\((?:{YEAR}|n\.\s?d\.)(?:,[^()]{{1,30}})?\)[.:]?(?=\s|$)")
NO_TITLE = re.compile(r"\s*(?:$|https?:|www\.|doi\b|\[online\]|url\b)", re.IGNORECASE)
LNCS_COLON = re.compile(r"(?<=[^\W\d_]|\.)\s?:\s")
LNCS_END = re.compile(rf"\({YEAR}\)\.?(?:\s+(?:https?://|doi)\S*)?$", re.IGNORECASE)
# A period after these words or after an initial, as in R. S., ends no field.
ABBREVIATIONS = frozenset({"vs", "v", "e.g", "i.e", "cf", "dr", "mr", "mrs", "ms", "st", "no", "fig", "approx", "jr",
                           "sr", "ca", "resp", "inc", "ltd", "co", "corp", "dept", "univ", "md", "th", "ch", "wm"})
INITIALS = re.compile(r"(?:[^\W\d_]{1,2}\.-?)*[^\W\d_]")
# A period after an initial ends the title when the venue follows, as in Type Casts in C. In Proc.
AFTER_TITLE = re.compile(r"\s+(?:In:?\s|Proc|Journal|arXiv|Advances|https?:)")
# The start of a part of an entry that names where a work appeared, such as a venue, a publisher, or a link.
VENUE_START = re.compile(
    r"(?:in:?\s|proc\b|proceedings|journal|j\.|trans\b|transactions|ieee|acm\b|arxiv|corr\b|preprint|springer"
    r"|elsevier|wiley|press\b|o.reilly|conference|symposium|workshop|international|advances|https?:|www\.|doi\b"
    r"|retrieved|accessed|available|\[online\]|url\b|technical report|tech\. rep|ph\.?\s?d|master|thesis|vol\b"
    r"|volume|lecture notes|lncs|(?:19|20)\d\d\b|\d)", re.IGNORECASE)
# The start of a part that can only follow a title, never be one.
ONLY_VENUE = re.compile(r"(?:in:?\s|https?:|www\.|doi\b|arxiv|corr\b|proc\b|proceedings|\[online\]|url\b|accessed"
                        r"|retrieved|available)", re.IGNORECASE)
VENUE_NUMBERS = re.compile(r"\d+\s?\(\d+\)|\((?:19|20)\d\d\)|\bpp?\.\s?\d|\bvol\.\s?\d|\d+\s?\u2013\s?\d+")
LINK = re.compile(r"(?:https?://|www\.|doi:\s?|arxiv:\s?)\S*", re.IGNORECASE)
TITLE_STOP = re.compile(r"\s(?:https?://|www\.)|\s\[online\]|\sin:\s|,\s\d+(?:st|nd|rd|th)\sed\.", re.IGNORECASE)
EDITION = re.compile(r"\s*\(\d+(?:st|nd|rd|th)?\s+ed(?:\.|ition)?\)$", re.IGNORECASE)
TITLE_MARK = re.compile(r"[?!](?=\s)")
COMMA = re.compile(r",\s+")
MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
TRAILING_YEAR = re.compile(rf",\s*(?:{MONTH}\s+)?(?:\d{{1,2}},?\s+)?{YEAR}$", re.IGNORECASE)
VISIT = re.compile(r"(?:accessed|retrieved|visited|viewed|last\s+(?:updated|accessed|visited))\b.{0,20}$",
                   re.IGNORECASE)
LONE_YEAR = re.compile(r"(?<![\d.:/\u2013-])((?:19|20)\d\d)(?![\d\u2013-]|\.\d)")
VENUE_END = re.compile(
    r",?\s(?:vol\.|no\.|pp?\.|pages?\b|article\b|art\.|ser\.)|,\s\d|\s\d+\s?\(\d+\)\s?:|\s\d+(?:,\s\d+)?\s\((?:19|20)\d\d"
    r"|,?\s\((?:19|20)\d\d|,\s(?:19|20)\d\d\b|\.\s(?:https?:|doi|\[online\]|url\b|accessed|retrieved)|\s\[online\]"
    r"|\shttps?:|\sdoi:|\s(?:accessed|retrieved)\b|\.\s\d", re.IGNORECASE)
NO_VENUE = re.compile(rf"[\s\d.,;:()\[\]\u2013-]*$|{MONTH}[\s\d.,]*$|\[online\]|available\b|accessed\b"
                      r"|retrieved\b|url\b", re.IGNORECASE)
VENUE_LEAD = re.compile(r"^(?:[,.]\s*)?(?:in:?\s+)?", re.IGNORECASE)
HEAD_END = re.compile(rf"(?:[.,]?\s*\(?(?:{YEAR}|n\.\s?d\.)\)?[.,:]?|[,:\s]|(?<!\b[A-Z])\.)+$")
EDITORS = re.compile(r"\s*(?:\(eds?\.?\)|,?\s(?:eds?\.|editors?)(?=[\s,.]|$))", re.IGNORECASE)
ET_AL = re.compile(r",?\s*(?:et\.?\s?al\b\.?|and others\b)", re.IGNORECASE)
# An author list that opens with a family name and its initials, as Sun, S., Song, H., and Wen, J.-R.
LAST_FIRST = re.compile(r"[^\W\d_][^,.]*, (?:[^\W\d_]{1,2}\.\s?-?)+(?:,|\s)")
INITIAL_PERIOD = re.compile(r"\.\s+(\S+)")
NAME_SPLIT = re.compile(r"\s*;\s*|,?\s+(?:and|&)\s+|,\s*")
NAME_SEPARATOR = re.compile(r",\s+(?:and\s+)?|\s+and\s+")
# Words that follow a name after a comma: the generation of a person or the legal form of a company.
SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv", "inc", "ltd", "llc", "corp", "gmbh", "co"})
PARTICLES = frozenset({"van", "von", "der", "den", "de", "del", "della", "di", "da", "dos", "das", "du", "la", "le",
                       "ten", "ter", "bin", "al", "el", "y", "zu", "v.", "d'"})
# Lowercase words that the name of an organization may hold after its first word.
GROUP_MARKS = frozenset({"contributors", "team", "authors", "developers", "community", "project", "group",
                         "foundation", "documentation", "docs"})
GROUP_WORDS = GROUP_MARKS | {"of", "for", "the", "and", "on"}
NAME_WORDS = 6
# A long list of authors may hold a name with a lowercase part, as Han chung Lee, in one of this many names.
LONG_LIST = 10
LOOSE_NAME = re.compile(r"[^\W\d_][\w.'-]*(?: [\w.'-]+){0,2} [^\W\d_][\w'-]*")
REPEATED_AUTHOR = re.compile(r"^[-\u2013\u2014_]{2,}$")


@dataclass(frozen=True)
class Fields:
    title: str
    authors: tuple[str, ...]
    year: int | None
    venue: str


def split(text: str) -> Fields:
    """Return the title, the authors, the year, and the venue of an entry of a reference list."""
    entry = _normalized(text)
    authors_end, title_start, title_stop, title_end = (
        _quoted(entry) or _after_year(entry) or _after_colon(entry) or _after_names(entry)
        or (0, 0, *_title_span(entry, 0)))
    title, rest, head = _clean_title(entry[title_start:title_stop]), entry[title_end:], entry[:authors_end]
    trailing = TRAILING_YEAR.search(title)
    if trailing:
        title, rest = title[:trailing.start()], f"{trailing.group(0)} {rest}"
    if LINK.match(title):
        title = ""
    year = _marked_year(entry[authors_end:title_start]) or _year(rest) or _year(head)
    return Fields(title=title, authors=_authors(head), year=year, venue=_venue(rest))


def _normalized(text: str) -> str:
    """Return an entry on one line with single spaces and the words cut at a line end joined again."""
    entry = " ".join(text.replace("``", "\u201c").replace("''", "\u201d").split())
    return CUT_WORD.sub(lambda match: "-" if entry[match.end()].isupper() or ACRONYM_END.search(entry, 0, match.start())
                        else "", entry)


def _quoted(entry: str) -> tuple[int, int, int, int] | None:
    """Return the places of the authors and of a title in quotes, as IEEE and Chicago set it."""
    found = []
    for opening, closings in QUOTE_PAIRS:
        start = entry.find(opening)
        while start >= 0:
            if start == 0 or (entry[start - 1] == " " and (start == 1 or entry[start - 2] in ",.;:)]")):
                stop = next((place for place in range(start + 2, len(entry))
                             if _closes_title(entry, start, place, closings)), None)
                if stop is not None:
                    found.append((start, stop))
                    break
            start = entry.find(opening, start + 1)
    if not found:
        return None
    start, stop = min(found)
    return start, start + 1, stop, stop + 1


def _closes_title(entry: str, start: int, place: int, closings: str) -> bool:
    """Tell whether the mark at a place closes the quoted title that opens at a start: the title ends in a comma, a
    period, or its own question mark, inside or right after the quotes, unlike a quoted word inside a title."""
    if entry[place] not in closings or (place + 1 < len(entry) and entry[place + 1] not in QUOTE_AFTER):
        return False
    return entry[start + 1:place].rstrip()[-1:] in ",.?!;" or entry[place + 1:place + 2] in (",", ".")


def _after_year(entry: str) -> tuple[int, int, int, int] | None:
    """Return the places of the authors and the title of an entry whose authors end with the year, as in the ACM
    format, APA, and Springer."""
    for pattern in (ACM_YEAR, PAREN_YEAR):
        match = pattern.search(entry)
        if not match or NO_TITLE.match(entry, match.end()):
            continue
        head = entry[:match.start()]
        if not _ends_field(entry, 0, match.start()) or _names_only(head.rstrip(" .").replace(". ", " ")):
            start = len(entry) - len(entry[match.end():].lstrip())
            return match.start(), start, *_title_span(entry, start)
    return None


def _after_colon(entry: str) -> tuple[int, int, int, int] | None:
    """Return the places of the authors and the title of an LNCS entry, whose authors end with a colon."""
    match = LNCS_COLON.search(entry)
    if not match or _ends_field(entry, 0, match.start()):
        return None
    names = [name.strip() for name in NAME_SPLIT.split(ET_AL.sub("", entry[:match.start()])) if name.strip()]
    initials = any(INITIALS.fullmatch(name.replace(" ", "").rstrip(".")) for name in names[1:])
    if initials and not INITIALS.fullmatch(names[-1].replace(" ", "").replace("-", "").rstrip(".")):
        return None
    if not names or not all(_is_name(name) for name in names) or not (
            initials or " In: " in entry or LNCS_END.search(entry)):
        return None
    return match.start(), match.end(), *_title_span(entry, match.end())


def _after_names(entry: str) -> tuple[int, int, int, int] | None:
    """Return the places of the authors and the title of an entry whose authors end with a period, as in the plain
    styles, or with a comma before the title of a book, as in IEEE."""
    period = _last_first_end(entry) or _field_end(entry, 0)
    book = _book_title_start(entry, period)
    if book is not None:
        return book, book + 1, *_title_span(entry, book + 1, comma_ends=True)
    if period < len(entry) and _names_only(entry[:period].rstrip(".")):
        start = len(entry) - len(entry[period + 1:].lstrip())
        stop, end = _title_span(entry, start)
        title = entry[start:stop]
        if title and not ONLY_VENUE.match(title) and not VENUE_NUMBERS.search(title):
            return period + 1, start, stop, end
    return None


def _last_first_end(entry: str) -> int | None:
    """Return the place of the period after the last initials of an author list that opens with a family name."""
    if not LAST_FIRST.match(entry):
        return None
    for match in INITIAL_PERIOD.finditer(entry):
        word, following = entry[:match.start()].rsplit(" ", 1)[-1], match.group(1)
        if word.lower() == "al" or (INITIALS.fullmatch(word.replace("-", "")) and following not in ("and", "&")
                                    and not INITIALS.fullmatch(following.replace("-", "").rstrip(".,"))):
            return match.start()
    return None


def _book_title_start(entry: str, period: int) -> int | None:
    """Return the place of the comma before the title of an IEEE entry of a book, which follows names that open
    with initials."""
    place, comma = 0, None
    for match in NAME_SEPARATOR.finditer(entry, 0, period):
        if not _is_initials_name(ET_AL.sub("", entry[place:match.start()])):
            break
        comma = match.start() if "," in match.group(0) else None
        place = match.end()
    rest = entry[place:period]
    if comma is None or not rest.strip() or _is_initials_name(rest) or ET_AL.match(rest):
        return None
    return comma


def _title_span(entry: str, start: int, comma_ends: bool = False) -> tuple[int, int]:
    """Return where the title that starts at a place stops and where the field after it starts."""
    end = _title_end(entry, start, comma_ends)
    return len(entry[:end].rstrip()), end


def _title_end(entry: str, start: int, comma_ends: bool) -> int:
    """Return where the title that starts at a place ends, after its subtitle and its own question or exclamation
    mark, or at a comma before the venue when asked."""
    stop = TITLE_STOP.search(entry, start)
    limit = stop.start() if stop else len(entry)
    if comma_ends:
        limit = next((comma.start() for comma in COMMA.finditer(entry, start, limit)
                      if VENUE_START.match(entry, comma.end())), limit)
    end = _field_end(entry, start, limit)
    mark = TITLE_MARK.search(entry, start, end)
    if not mark:
        return min(end + 1, len(entry))
    following = _field_end(entry, mark.end() + 1, limit)
    subtitle = entry[mark.end():following].strip()
    if following < limit and subtitle and not _is_venue(subtitle) and _is_venue(entry[following + 1:].lstrip()):
        return following + 1
    return mark.end()


def _field_end(entry: str, start: int, limit: int | None = None) -> int:
    """Return the place of the first period that ends a field after a place, or the limit when none does."""
    limit = len(entry) if limit is None else limit
    return next((match.start() for match in re.finditer(r"\.(?=\s|$)", entry[:limit])
                 if match.start() >= start and _is_field_end(entry, match.start())), limit)


def _ends_field(entry: str, start: int, stop: int) -> bool:
    """Tell whether a period ends a field between two places of an entry, before the last letter."""
    return _field_end(entry, start, stop) < len(entry[:stop].rstrip(" .,"))


def _is_field_end(entry: str, place: int) -> bool:
    """Tell whether the period at a place ends a field, rather than an initial or an abbreviation."""
    word = entry[:place].rsplit(" ", 1)[-1].lstrip("([\u201c\"")
    if not word or word.lower() in ABBREVIATIONS:
        return False
    if INITIALS.fullmatch(word):
        return bool(AFTER_TITLE.match(entry, place + 1))
    return not re.match(r"\s+(?:and|&)\s", entry[place + 1:])


def _is_venue(segment: str) -> bool:
    """Tell whether a part of an entry names where a work appeared rather than a title."""
    return not segment or bool(VENUE_START.match(segment)) or bool(VENUE_NUMBERS.search(segment[:80]))


def _names_only(block: str) -> bool:
    """Tell whether a part of an entry holds only the names of people or of an organization."""
    names = [name for name in NAME_SPLIT.split(EDITORS.sub("", ET_AL.sub("", block))) if name.strip()]
    others = [name for name in names if not _is_name(name)]
    return bool(names) and (not others or (len(names) >= LONG_LIST and len(others) * LONG_LIST <= len(names)
                                           and all(LOOSE_NAME.fullmatch(name.strip()) for name in others)))


def _is_name(name: str) -> bool:
    """Tell whether a text reads as a name: a few words that start with a capital letter, initials, or particles."""
    words = name.split()
    if not 0 < len(words) <= NAME_WORDS or words[-1] in PARTICLES:
        return False
    return any(word in GROUP_MARKS for word in words[1:]) or all(
        not word.islower() or not word[0].isalpha() or word in PARTICLES or word.lower().rstrip(".") in SUFFIXES
        or (place > 0 and word in GROUP_WORDS) for place, word in enumerate(words))


def _is_initials_name(name: str) -> bool:
    """Tell whether a text reads as a name that opens with initials, as IEEE prints it."""
    words = name.split()
    return (len(words) >= 2 and words[0].endswith(".") and _is_name(name)
            and bool(INITIALS.fullmatch(words[0].replace("-", "").rstrip("."))))


def _clean_title(title: str) -> str:
    """Return a title without its quotes, the marks that close its field, a final period, and an edition in
    parentheses."""
    return EDITION.sub("", title.strip().strip("\u201c\u201d\"'\u2018\u2019\u00ab\u00bb\u201e").rstrip(" ,.;:")).strip()


def _marked_year(marker: str) -> int | None:
    """Return the year in the mark between the authors and the title, as 2020. or (2020)."""
    found = re.search(r"(?:19|20)\d\d", marker)
    return int(found.group(0)) if found else None


def _year(part: str) -> int | None:
    """Return the last year in a part of an entry, outside links and the dates of a visit to a page."""
    plain = LINK.sub(" ", part)
    years = [match for match in LONE_YEAR.finditer(plain) if not VISIT.search(plain[:match.start()])]
    return int(years[-1].group(1)) if years else None


def _venue(rest: str) -> str:
    """Return the text after the title that names the journal, the proceedings, or the publisher."""
    venue = VENUE_LEAD.sub("", rest.strip())
    end = VENUE_END.search(venue)
    venue = venue[:end.start()] if end else venue
    return "" if LINK.match(venue) or NO_VENUE.match(venue) else venue.strip(" ,.;:([")


def _authors(head: str) -> tuple[str, ...]:
    """Return each author name of the part of an entry before its title, as printed."""
    head = ET_AL.sub("", EDITORS.sub("", HEAD_END.sub("", head.strip()))).strip(" ,:;")
    if not head or REPEATED_AUTHOR.match(head):
        return ()
    if "," not in head and ("&" in head or "(" in head or any(word in GROUP_WORDS - {"and"} for word in head.split())):
        return (head,)
    names: list[str] = []
    for part in filter(None, (part.strip() for part in NAME_SPLIT.split(head))):
        if names and (part.lower().rstrip(".") in SUFFIXES or _is_initials_of(names[-1], part)):
            names[-1] = f"{names[-1]}, {part}"
        else:
            names.append(part)
    return tuple(name if _ends_in_abbreviation(name) else name.rstrip(".") for name in names)


def _ends_in_abbreviation(name: str) -> bool:
    """Tell whether a name ends in an initial or an abbreviation such as Jr., whose period belongs to it."""
    last = name.rsplit(" ", 1)[-1].rstrip(".")
    return bool(INITIALS.fullmatch(last)) or last.lower() in SUFFIXES


def _is_initials_of(family: str, part: str) -> bool:
    """Tell whether a part of initials follows a family name after a comma, as in Abreu, R. or van Gemund, A.J.C."""
    words = family.split()
    return ("," not in family and bool(INITIALS.fullmatch(part.replace(" ", "").replace("-", "").rstrip(".")))
            and all(word in PARTICLES for word in words[:-1]))
