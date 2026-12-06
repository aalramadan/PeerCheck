"""Anonymity check of a submission PDF on PyMuPDF, a Python port of the ACM SIGSOFT Submission Checker.

It follows the PeerCheck revision in external/submission-checker of the checker by Arie van Deursen and Tao Xie
(Apache License 2.0, changes in its PORT.md) and gives the findings of that checker without its page counts.
"""

from __future__ import annotations

import bisect
import math
import re
import unicodedata
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

import pymupdf

from peercheck.findings import Finding, Severity
from peercheck.models import Paper, Person
from peercheck.papers.layout import is_references_heading
from peercheck.profile import Profile

CHECK = "anonymity"
WRONG_TEMPLATE, VERY_SHORT, EMAIL = "wrong-template", "paper-very-short", "author-revealing-email"
META_AUTHOR, PREVIOUS_WORK = "possibly-author-revealing-meta-data", "previous-work-mentioned"
IDENTITY_DATA, IDENTITY_IN_REFERENCES = "possibly-identity-revealing-data", "identity-data-in-references"
IDENTITY_LINK, ACKNOWLEDGMENTS = "identity-link", "acknowledgments-present"
SEVERITY = {
    WRONG_TEMPLATE: Severity.ERROR,
    EMAIL: Severity.ERROR,
    IDENTITY_DATA: Severity.ERROR,
    # Citing one's own work in the third person is allowed under double-anonymous review.
    IDENTITY_IN_REFERENCES: Severity.INFO,
    META_AUTHOR: Severity.WARNING,
    PREVIOUS_WORK: Severity.WARNING,
    IDENTITY_LINK: Severity.WARNING,
    ACKNOWLEDGMENTS: Severity.WARNING,
    VERY_SHORT: Severity.INFO,
}
MESSAGES = {
    WRONG_TEMPLATE: "not the expected template",
    EMAIL: "author email",
    IDENTITY_DATA: "author name, email, or affiliation of this paper",
    IDENTITY_IN_REFERENCES: "the reference list cites a work by an author of this paper",
    META_AUTHOR: "PDF metadata may name an author",
    PREVIOUS_WORK: "self-citation in the first person",
    IDENTITY_LINK: "link that may identify the authors",
    ACKNOWLEDGMENTS: "acknowledgments section",
    VERY_SHORT: "very short paper",
}

# PDFBox reads the text in the order of the content stream and starts a line where a glyph leaves the height of the
# line; these are the tolerances of its PDFTextStripper.
SPACING_TOLERANCE, AVERAGE_CHAR_TOLERANCE, SAME_BASELINE = 0.5, 0.3, 0.1
# The share of the font size that PDFBox takes as the width of a space and the height of a glyph in a font whose
# dictionary gives neither, such as Times-Roman.
SPACE_WIDTH, GLYPH_HEIGHT = 0.25, 0.56
SPACE_MAPPING = re.compile(rb"<([0-9A-Fa-f]{2,4})>\s*<0020>")
DIFFERENCE_32 = re.compile(r"(?<![\d.])32\s*/")
# PDFBox computes in 32-bit floats, where a gap as wide as the space it expects reads as equal, not wider.
ROUNDING = 1e-3
# PDFBox spells out a ligature, such as U+FB01, in the line it writes.
PRESENTATION_FORMS = re.compile("[\ufb00-\ufdff\ufe70-\ufeff]")
NUMBER = re.compile(r"-?\d+(?:\.\d*)?|-?\.\d+")
# The combining forms that PDFBox gives a spacing accent that overlaps a letter, DIACRITICS in TextPosition.java.
COMBINING = {"`": "\u0300", "\u02cb": "\u0300", "'": "\u0301", "\u02b9": "\u0301", "\u02ca": "\u0301",
             "^": "\u0302", "\u02c6": "\u0302", "~": "\u0303", "\u02c9": "\u0304", "\u00b0": "\u030a",
             "\u02ba": "\u030b", "\u02c7": "\u030c", "\u02c8": "\u030d", '"': "\u030e", "\u02bb": "\u0312",
             "\u02bc": "\u0313", "\u0486": "\u0313", "\u055a": "\u0313", "\u02bd": "\u0314", "\u0485": "\u0314",
             "\u0559": "\u0314", "\u02d4": "\u031d", "\u02d5": "\u031e", "\u02d6": "\u031f", "\u02d7": "\u0320",
             "\u02b2": "\u0321", "\u02cc": "\u0329", "\u02b7": "\u032b", "\u02cd": "\u0331", "_": "\u0332",
             "\u204e": "\u0359"}

# Letters whose mark is part of the letter, which Unicode decomposition therefore keeps whole.
PLAIN_LETTERS = {"ø": "o", "Ø": "o", "đ": "d", "Đ": "d", "ð": "d", "Ð": "d", "ł": "l", "Ł": "l", "æ": "ae",
                 "Æ": "ae", "œ": "oe", "Œ": "oe", "ß": "ss", "þ": "th", "Þ": "th", "ı": "i"}
SOFT_HYPHEN, MINUS_SIGN = "\u00ad", "\u2212"
# Printable ASCII that folding only turns to lower case: all but the dash and the accents ^ and `.
PLAIN_RUN = re.compile(r"[!-,.-\]_a-~]+")
SPACE_RUN = re.compile(r"[^\S\x85]+")
LINE_BREAK = re.compile("[\n\r\u2028\u2029]")
# Java reads \s as the ASCII white space, which these patterns keep.
JAVA_SPACE = "[ \t\n\x0b\f\r]"
SOFT_BREAK = re.compile(rf"(?<=[^\W\d_])[-\u00ad\u2010\u2011]{JAVA_SPACE}*[\r\n]{JAVA_SPACE}*(?=[^\W\d_])")
SPACES = re.compile(f"{JAVA_SPACE}+")

LETTER = r"[^\W\d_]"
WORD_BEFORE, WORD_AFTER = r"(?<![^\W_])", r"(?![^\W_])"
MIDDLE_INITIAL = rf"(?:\s{LETTER}\.)?"
MORE_INITIALS = rf"(?:\s?-?\s?{LETTER}\.)*"
EMAIL_BEFORE, EMAIL_AFTER = r"(?<![\w.%+-])", r"(?![\w-]|\.[^\W_])"
# LaTeX accent commands that author lists may hold, such as K{\"a}stner.
LATEX_ACCENT = re.compile(rf"\\[`'^\"~=.uvHtcdbkr]\s*\{{?\s*({LETTER})\s*\}}?")
MISSING_VALUES = frozenset({"n/a", "na", "none", "unknown", "-"})

# A placeholder only counts as a whole word, therefore names such as Anna or Kenneth stay checked.
PLACEHOLDER = re.compile(r"anon|anonymous|anonymi[sz]ed|doe|blind|blinded|nn|nobody|none|email|firstname|lastname|xyz"
                         r"|x{3,}|authors?|example|domain|address|review")
ACM_PERMISSIONS = re.compile(r"(?<![\w.])permissions@acm\.org(?!\w)", re.IGNORECASE | re.ASCII)
# A local part and a domain label take at most 64 and 63 characters, as in RFC 5321, and a group at most 30 local
# parts, which keeps the search linear on a long token.
EMAIL_NAME = r"\w[\w.\-]{0,63}"
PAGE_EMAIL = re.compile(rf"(\{{)?{EMAIL_NAME}(,\s*{EMAIL_NAME}){{0,29}}(\}})?\s*@\s*\w{{1,63}}(\.[a-zA-Z]\w{{0,62}})+",
                        re.MULTILINE | re.IGNORECASE | re.ASCII)
# The local parts of addresses of a service or a role, which name no person.
ROLE_ADDRESS = re.compile(r"support|info|contact|admin|help|helpdesk|no-?reply|team|office|editors?|permissions"
                          r"|webmaster")
# The text before the abstract on the first page, the block of the title and the authors.
TITLE_BLOCK_END = re.compile(r"\babstract\b|^(?:(?:[0-9]+|i)\.?\s)?introduction$", re.MULTILINE)
# The characters around an author name or email within which an affiliation of one word counts.
NEAR_AUTHOR = 300
# The letters at the start of a name that a local part of an email may keep, as aggar138 for Aggarwal.
NAME_START = 4
ACM_SIGNS = (re.compile("acmart", re.IGNORECASE), re.compile(r"permissions@acm\.org", re.IGNORECASE),
             re.compile("ACM Reference format:", re.IGNORECASE))
# A page with more numbered lines at its start than this one has the line numbers of the acmart review mode.
NUMBERED_LINES = 30
LINE_NUMBER = re.compile(r"[+-]?\d+")
ACKNOWLEDGMENT_HEADING = re.compile(r"^(?:(?:[ivxlc]+|[0-9]+)\.?\s)?acknowledge?ments?(?:\s?[.:]|$)", re.MULTILINE)
FILE_NAME_SEPARATORS = re.compile(r"[._/\\-]")


def _previous_work_pattern() -> re.Pattern[str]:
    """Return the self-citation forms of PdfChecker.previousWork, which run on folded text."""
    boundary = r"(?a:\b)"
    our, previous = "(?:our|my)", "(?:previous|earlier|prior|recent|past)"
    work = r"(?:works?|papers?|stud(?:y|ies)|tools?|approach(?:es)?|publications?)"
    result = "(?:results?|findings?)"
    citation = r"(?:\[\s?[0-9]+(?:\s?[,-]\s?[0-9]+)*\s?\]|\([^()]{0,80}?(?:19|20)[0-9]{2}[a-z]?\))"
    forms = [
        rf"{boundary}{our}\s{previous}(?:\s(?:{LETTER}|-)+)?\s{work}{boundary}(?:\s?{citation})?",
        rf"{boundary}{our}\s{previous}\s{result}\s?{citation}",
        rf"{boundary}we\s(?:have\s|had\s)?previously\s{LETTER}+(?:[^.;\[\]()]{{0,60}}?\s?{citation})?",
        rf"{boundary}(?:in\s)?{our}\s?{citation}",
        rf"{boundary}in\s{citation},?\swe\s{LETTER}+",
        rf"{boundary}{previous}\s{work}\s?{citation},?\swe\s{LETTER}+",
    ]
    return re.compile("(?:" + "|".join(forms) + ")")


PREVIOUS_WORK_FORMS = _previous_work_pattern()

CODE_HOST_ACCOUNT, PERSONAL_PAGE, CLOUD_SHARE = "code host account", "personal page", "cloud drive share"
URL_CHARS = r"[^ \t\n\x0b\f\r<>\"'{}|\\^`\[\]]"
# A host takes at most 126 labels of 63 characters, as DNS allows, which keeps the search linear on a long token.
URL = re.compile(rf"(?:\bhttps?://|\bwww\.){URL_CHARS}+"
                 rf"|\b(?:[a-z0-9](?:[a-z0-9-]{{0,61}}[a-z0-9])?\.){{1,126}}[a-z]{{2,63}}/{URL_CHARS}*",
                 re.IGNORECASE | re.ASCII)
SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:(?://)?", re.IGNORECASE | re.ASCII)
LINK_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*://")
TRAILING_PUNCTUATION = ".,;:!?)]}'\""
CODE_HOSTS = frozenset({"github.com", "gist.github.com", "raw.githubusercontent.com", "gitlab.com", "bitbucket.org"})
CODE_HOST_PAGES = ("github.io", "gitlab.io", "bitbucket.io")
# First path segments of a code host that name a page of the host itself, never an account.
CODE_HOST_RESERVED = frozenset({
    "about", "features", "topics", "collections", "trending", "explore", "marketplace", "pricing", "enterprise",
    "security", "site", "login", "join", "signup", "settings", "search", "contact", "readme", "customer-stories",
    "events", "help", "dashboard", "product", "blog", "docs"})
# First path segments after which the next segment names the account.
CODE_HOST_ACCOUNT_PREFIXES = frozenset({"orgs", "users", "groups", "sponsors", "u"})
PERSONAL_HOST_LABELS = frozenset({"people", "person", "homes", "homepages", "staff", "users", "faculty", "personal",
                                  "www-personal"})
PERSONAL_PATH_SEGMENTS = frozenset({
    "people", "person", "persons", "staff", "faculty", "homes", "users", "members", "member", "employees", "employee",
    "researchers", "researcher", "profile", "profiles", "team"})
PROFILE_HOSTS = frozenset({"orcid.org", "about.me", "twitter.com", "x.com", "sites.google.com"})
CLOUD_HOSTS = ("drive.google.com", "docs.google.com", "dropbox.com", "dropboxusercontent.com", "onedrive.live.com",
               "1drv.ms", "sharepoint.com", "box.com", "icloud.com", "mega.nz", "wetransfer.com", "we.tl")
SCHOLAR_HOST = re.compile(r"scholar\.google\.[a-z.]+")
DBLP_HOST = re.compile(r"dblp\.org|dblp\.uni-trier\.de|dblp\.dagstuhl\.de")
# The signs between the words of an account on a code host, such as brandt-lab, and the shortest name part that
# counts as a word of it.
ACCOUNT_PARTS = re.compile(r"[^a-z0-9]+")
SHORT_NAME = 3

# A detail with its place or kind in parentheses, such as Lena Brandt (XMP dc:creator).
LABELED = re.compile(r"(.*?) \(((?:[^()]|\([^()]*\))*)\)", re.DOTALL)
# The signs between the names of one metadata string, such as Lena Brandt; Omar Haddad.
NAME_SEPARATOR = re.compile(r"(?<!\s)\s*(?:[;,&]|\band\b)\s*")
LINK_START = re.compile(r"^(?:[a-z][a-z0-9+.-]*://)?(?:www\.)?")

DUBLIN_CORE = "{http://purl.org/dc/elements/1.1/}"
XMP_SYNTAX = frozenset({"{http://www.w3.org/1999/02/22-rdf-syntax-ns#}about",
                        "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}parseType", "{adobe:ns:meta/}xmptk"})
XML_TAG = re.compile(r"<[^>]*>")
# A small stream may inflate to gigabytes, therefore decoding stops at this size.
STREAM_LIMIT = 1 << 20
DICT_REFERENCE = re.compile(r"/([^\s/<>\[\]()%{}]+)\s*(\d+)\s+\d+\s+R")
DICT_NAME = re.compile(r"/([^\s/<>\[\]()%{}]+)")
# The annotations that PDFBox reads as markup, whose author field (/T) the check matches.
MARKUP = frozenset({"/Text", "/FreeText", "/Line", "/Square", "/Circle", "/Polygon", "/PolyLine", "/Highlight",
                    "/Underline", "/Squiggly", "/StrikeOut", "/Stamp", "/Caret", "/Ink", "/FileAttachment", "/Sound"})
INFO, XMP, FIGURE_INFO, FIGURE_FILE, ANNOTATION = "info", "xmp", "figure info", "figure file", "annotation"


@dataclass(frozen=True)
class Source:
    """A text that a PDF holds outside its page text, with its kind, the name of its place, and its page."""

    kind: str
    label: str
    page: int | None
    text: str


@dataclass(slots=True)
class Glyph:
    """A character of a page with the position and the size that PDFBox gives it."""

    text: str
    x: float
    y: float
    width: float
    height: float
    size: float
    font: str
    space: float


class FoldedText:
    """Text in lower case without accents, with each run of white space reduced to one space or one line break and
    a word joined where a line break hyphenated it, which maps each folded character back to the original."""

    __slots__ = ("ends", "folded", "original", "starts")

    def __init__(self, original: str):
        self.original = original
        chars: list[str] = []
        self.starts: list[int] = []
        self.ends: list[int] = []
        length, i = len(original), 0
        while i < length:
            run = PLAIN_RUN.match(original, i)
            if run:
                chars.append(run[0].lower())
                self.starts.extend(range(i, run.end()))
                self.ends.extend(range(i + 1, run.end() + 1))
                i = run.end()
                continue
            blank = SPACE_RUN.match(original, i)
            if blank:
                self._space(chars, "\n" if LINE_BREAK.search(blank[0]) else " ", i, blank.end())
                i = blank.end()
                continue
            char = original[i]
            if _is_dash(char):
                i = self._dash(chars, i)
            elif unicodedata.category(char) in ("Cf", "Sk", "Cc", "Mn", "Me", "Mc"):
                i += 1
            else:
                plain = PLAIN_LETTERS.get(char)
                for part in plain if plain is not None else unicodedata.normalize("NFKD", char):
                    if _is_mark(part):
                        continue
                    if part.isspace():
                        self._space(chars, " ", i, i + 1)
                    else:
                        lower = part.lower()
                        self._add(chars, lower if len(lower) == 1 else part, i, i + 1)
                i += 1
        self.folded = "".join(chars)

    def start(self, folded_start: int) -> int:
        """Map the start of a match on the folded text to the original text."""
        return self.starts[folded_start] if folded_start < len(self.starts) else len(self.original)

    def end(self, folded_end: int) -> int:
        """Map the exclusive end of a match on the folded text to the original text."""
        if folded_end <= 0:
            return 0
        end = self.ends[folded_end - 1]
        # A combining accent after the last letter belongs to that letter, as in a decomposed José.
        while end < len(self.original) and _is_mark(self.original[end]):
            end += 1
        return end

    def evidence(self, folded_start: int, folded_end: int) -> str:
        """Return the original words behind a span of the folded text, on one line."""
        return clean(self.original[self.start(folded_start):self.end(folded_end)])

    def _add(self, chars: list[str], char: str, start: int, end: int) -> None:
        chars.append(char)
        self.starts.append(start)
        self.ends.append(end)

    def _space(self, chars: list[str], char: str, start: int, end: int) -> None:
        if not chars:
            return
        if chars[-1] == " " or chars[-1] == "\n":
            if char == "\n":
                chars[-1] = "\n"
            self.ends[-1] = end
        else:
            self._add(chars, char, start, end)

    def _dash(self, chars: list[str], i: int) -> int:
        """Fold a dash, joining a word that a line break hyphenated, and return the place after it."""
        text, dash = self.original, self.original[i]
        after_dash = i + 1
        blank = SPACE_RUN.match(text, after_dash)
        end = blank.end() if blank else after_dash
        if blank and end < len(text) and LINE_BREAK.search(blank[0]) and i > 0 and text[i - 1].isalpha():
            following = text[end]
            if unicodedata.category(following) == "Ll":
                return end
            if following.isalpha():
                if dash != SOFT_HYPHEN:
                    self._add(chars, "-", i, after_dash)
                return end
        if dash != SOFT_HYPHEN:
            self._add(chars, "-", i, after_dash)
        return after_dash


def fold(text: str) -> str:
    """Fold a short text, such as a name, and drop the white space around it."""
    return FoldedText(text).folded.strip()


def clean(excerpt: str) -> str:
    """Return an excerpt with hyphenated line breaks joined, accents composed, and white space runs as one space."""
    joined = SOFT_BREAK.sub(lambda m: "" if unicodedata.category(excerpt[m.end()]) == "Ll" else m[0], excerpt)
    return SPACES.sub(" ", unicodedata.normalize("NFC", joined)).strip()


def _is_dash(char: str) -> bool:
    return char in (SOFT_HYPHEN, MINUS_SIGN) or unicodedata.category(char) == "Pd"


def _is_mark(char: str) -> bool:
    return unicodedata.category(char) in ("Mn", "Me", "Mc")


def name_pattern(first: str, last: str) -> str:
    """Return a regex of a name in the forms First Last, Last, First, F. Last, and Last, F., on folded text."""
    given, family = _fold_name(first), _fold_name(last)
    if not (given and family):
        return WORD_BEFORE + _words(given or family) + WORD_AFTER if given or family else ""
    family_words = _words(family)
    forms = []
    for given_words in dict.fromkeys((_words(given), _words(given.split(" ")[0]))):
        forms += [given_words + MIDDLE_INITIAL + r"\s" + family_words, family_words + r"\s?,\s?" + given_words]
    if given[0].isalpha():
        initial = re.escape(given[0])
        forms += [initial + r"\." + MORE_INITIALS + r"\s?" + family_words, family_words + r"\s?,\s?" + initial + r"\."]
    return WORD_BEFORE + "(?:" + "|".join(forms) + ")" + WORD_AFTER


def email_pattern(email: str) -> str:
    """Return a regex of an email address on folded text, alone or in a group such as {anna, bob}@kth.se."""
    folded = fold(email or "")
    local, at, domain = folded.partition("@")
    if not (local and at and domain) or " " in folded:
        return ""
    local, domain = re.escape(local), re.escape(domain)
    plain = EMAIL_BEFORE + local + r"\s?@\s?" + domain
    grouped = r"\{[^{}]{0,200}?" + EMAIL_BEFORE + local + r"(?![\w.%+-])[^{}]{0,200}\}\s?@\s?" + domain
    return "(?:" + grouped + "|" + plain + ")" + EMAIL_AFTER


def affiliation_pattern(affiliation: str) -> str:
    """Return a regex of an affiliation as a whole phrase on folded text, or nothing for a missing value."""
    folded = fold(affiliation or "")
    if not folded or folded.lower() in MISSING_VALUES or sum(char.isalpha() for char in folded) < 2:
        return ""
    return WORD_BEFORE + _words(folded) + WORD_AFTER


def people_patterns(authors: tuple[Person, ...]) -> list[re.Pattern[str]]:
    """Return the patterns of the name and the email of each author."""
    regexes = [regex for person in authors for regex in (
        name_pattern(person.first.strip(), person.last.strip()), email_pattern(person.email.strip())) if regex]
    return [re.compile(regex) for regex in regexes]


def author_patterns(authors: tuple[Person, ...]) -> list[re.Pattern[str]]:
    """Return the patterns of the name and the email of each author and of each affiliation of several words."""
    phrases = [affiliation_pattern(person.affiliation.strip()) for person in authors
               if len(fold(person.affiliation or "").split()) > 1]
    return people_patterns(authors) + [re.compile(regex) for regex in phrases if regex]


def word_affiliations(authors: tuple[Person, ...]) -> list[tuple[str, re.Pattern[str]]]:
    """Return each affiliation of one word, such as Meta, as the authors wrote it, with its pattern on folded text."""
    found = {}
    for person in authors:
        regex = affiliation_pattern(person.affiliation.strip())
        if regex and len(fold(person.affiliation).split()) == 1:
            found[unicodedata.normalize("NFC", person.affiliation.strip())] = re.compile(regex)
    return list(found.items())


def find(patterns: list[re.Pattern[str]], text: FoldedText) -> list[tuple[int, int]]:
    """Return the spans of every author match in a folded text, in text order, none inside another."""
    return _outer([(m.start(), m.end()) for pattern in patterns for m in pattern.finditer(text.folded)])


def _outer(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Return the spans in text order, without a span that starts inside an earlier one."""
    outer: list[tuple[int, int]] = []
    for span in sorted(spans, key=lambda span: (span[0], -span[1])):
        if not outer or span[0] >= outer[-1][1]:
            outer.append(span)
    return outer


def _fold_name(name: str) -> str:
    plain = LATEX_ACCENT.sub(r"\1", name or "").replace("{", "").replace("}", "")
    return fold(plain).replace("\n", " ")


def _words(folded: str) -> str:
    return r"\s".join(re.escape(word) for word in re.split("[ \n]+", folded) if word)


def is_placeholder(identity: str) -> bool:
    """Tell whether a name or an email is a placeholder, such as Anonymous Author(s) or john.doe@example.org."""
    if ACM_PERMISSIONS.search(identity):
        return True
    for token in re.split(r"[\W_]+", identity.lower()):
        word = re.sub(r"[0-9]+$", "", token)
        if word and PLACEHOLDER.fullmatch(word):
            return True
    return False


def links_in_text(text: str) -> list[str]:
    """Return the web links in a text, such as https://example.org/a or github.com/user, without trailing marks."""
    return [link for link, _ in _placed_links(text)]


def _placed_links(text: str) -> list[tuple[str, int]]:
    """Return the web links in a text with the place where each starts."""
    placed = []
    for match in URL.finditer(text):
        link = match[0].rstrip(TRAILING_PUNCTUATION)
        if link:
            placed.append((link, match.start()))
    return placed


def allowed_hosts(options: dict) -> list[str]:
    """Return the hosts of the option allowed_hosts of the check, each entry also a list split at commas."""
    hosts = [item for entry in options.get("allowed_hosts") or [] for item in str(entry).split(",")]
    return [name for name in map(host, hosts) if name]


def host(link: str) -> str:
    """Return the host of a link in lower case, without scheme, user, port, or a final dot."""
    rest = SCHEME.sub("", link.strip(), count=1)
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    authority = authority[authority.rfind("@") + 1:].split(":", 1)[0]
    return authority.rstrip(".").lower()


def link_kind(link: str, allowed_hosts: list[str]) -> str | None:
    """Return the kind of a link that can reveal an author, or None for an allowed or harmless link."""
    trimmed = link.strip()
    scheme = SCHEME.match(trimmed)
    if scheme and not re.fullmatch("https?://", scheme[0].lower()):
        return None
    name = host(trimmed)
    if not name or _is_under(name, allowed_hosts):
        return None
    bare = name.removeprefix("www.")
    segments = _path_segments(trimmed)
    if bare in CODE_HOSTS:
        return CODE_HOST_ACCOUNT if _is_account(segments) else None
    if _is_under(bare, CODE_HOST_PAGES) and bare not in CODE_HOST_PAGES:
        return CODE_HOST_ACCOUNT
    if _is_personal_page(bare, segments, trimmed):
        return PERSONAL_PAGE
    if _is_under(bare, CLOUD_HOSTS) and segments:
        return CLOUD_SHARE
    return None


def _is_under(name: str, domains) -> bool:
    return any(name == domain or name.endswith("." + domain) for domain in domains)


def _is_account(segments: list[str]) -> bool:
    if not segments:
        return False
    first = segments[0].lower()
    if first in CODE_HOST_ACCOUNT_PREFIXES:
        return len(segments) > 1
    return first not in CODE_HOST_RESERVED


def _is_personal_page(name: str, segments: list[str], link: str) -> bool:
    if any(segment.startswith("~") or segment.lower().startswith("%7e") for segment in segments):
        return True
    if name[:max(name.find("."), 0)] in PERSONAL_HOST_LABELS and segments:
        return True
    if any(segment.lower() in PERSONAL_PATH_SEGMENTS for segment in segments[:-1]):
        return True
    if name in PROFILE_HOSTS:
        return bool(segments)
    path = "/".join(segments).lower()
    return bool(SCHOLAR_HOST.fullmatch(name) and "user=" in link.lower()
                or DBLP_HOST.fullmatch(name) and path.startswith(("pid/", "pers/"))
                or name.endswith("linkedin.com") and path.startswith("in/")
                or name.endswith("researchgate.net") and path.startswith("profile/")
                or name.endswith("semanticscholar.org") and path.startswith("author/"))


def _path_segments(link: str) -> list[str]:
    rest = SCHEME.sub("", link, count=1)
    if "/" not in rest:
        return []
    path = re.split(r"[?#]", rest.split("/", 1)[1], maxsplit=1)[0]
    return [segment for segment in path.split("/") if segment]


def _link_key(link: str) -> str:
    key = LINK_SCHEME.sub("", link.strip().lower(), count=1).removeprefix("www.")
    return key.removesuffix("/")


def page_text(page: pymupdf.Page) -> str:
    """Return the text of a page as PDFBox reads it: in the order of the content stream, a line break where a glyph
    leaves the height of the line, and a space where a gap is wider than a part of a space."""
    lines: list[str] = []
    line: list[str] = []
    last: Glyph | None = None
    max_y = max_height = end_x = None
    average = word_spacing = -1.0
    for glyph in _glyphs(page):
        if last is not None and (glyph.font != last.font or glyph.size != last.size):
            average = -1.0
        space = glyph.size * glyph.space
        delta_space = space * SPACING_TOLERANCE if word_spacing < 0 else (space + word_spacing) / 2 * SPACING_TOLERANCE
        width = glyph.width / max(len(glyph.text), 1)
        average = width if average < 0 else (average + width) / 2
        expected = None if end_x is None else end_x + min(delta_space, average * AVERAGE_CHAR_TOLERANCE)
        if last is not None:
            if not _overlap(glyph.y, glyph.height, max_y, max_height):
                lines.append("".join(line))
                line, expected, max_y, max_height = [], None, None, None
            if expected is not None and expected < glyph.x - ROUNDING and not last.text.endswith(" "):
                line.append(" ")
        max_y = glyph.y if max_y is None else max(max_y, glyph.y)
        end_x = glyph.x + glyph.width
        line.append(glyph.text)
        max_height = glyph.height if max_height is None else max(max_height, glyph.height)
        last, word_spacing = glyph, space
    if last is not None:
        lines.append("".join(line))
    text = "".join(row + "\n" for row in lines)
    return PRESENTATION_FORMS.sub(lambda form: unicodedata.normalize("NFKC", form[0]), text)


def _font_metrics(page: pymupdf.Page) -> dict[str, tuple[float, float]]:
    """Return the width of a space and the height of a glyph of each font of a page, as shares of the font size, as
    PDFBox takes them: the width of code 32 or the average width, and half the font box or the cap height."""
    document, metrics = page.parent, {}
    for xref, _, _, name, _, _ in page.get_fonts():
        widths = _numbers(document, xref, "Widths")
        first = document.xref_get_key(xref, "FirstChar")[1]
        offset = int(first) if first.isdigit() else 0
        code = _space_code(document, xref)
        space = widths[code - offset] if code is not None and 0 <= code - offset < len(widths) else 0.0
        drawn = [width for width in widths if width > 0]
        if space <= 0:
            space = sum(drawn) / len(drawn) if drawn else SPACE_WIDTH * 1000
        descriptor = "FontDescriptor"
        if document.xref_get_key(xref, "DescendantFonts")[0] != "null":
            descriptor = "DescendantFonts/0/FontDescriptor"
        box = _numbers(document, xref, f"{descriptor}/FontBBox")
        height = (box[3] - box[1]) / 2 if len(box) == 4 else GLYPH_HEIGHT * 1000
        cap, ascent, descent = (_number(document, xref, f"{descriptor}/{key}")
                                for key in ("CapHeight", "Ascent", "Descent"))
        if cap and (cap < height or not height):
            height = cap
        if cap > ascent > 0 > descent and ((ascent - descent) / 2 < height or not height):
            height = (ascent - descent) / 2
        metrics[name.partition("+")[2] or name] = (space / 1000, height / 1000)
    return metrics


def _space_code(document: pymupdf.Document, xref: int) -> int | None:
    """Return the code whose width PDFBox takes as the space of a font: the code that its ToUnicode map reads as a
    space, else 32 when the font has no such map or its encoding names code 32."""
    kind, value = document.xref_get_key(xref, "ToUnicode")
    if kind != "xref":
        return 32
    mapped = SPACE_MAPPING.search(document.xref_stream(int(value.split()[0])) or b"")
    if mapped:
        return int(mapped[1], 16)
    # PDFBox then reads the width of code 32 from the font program, which holds it only if the encoding names it.
    return 32 if DIFFERENCE_32.search(document.xref_get_key(xref, "Encoding/Differences")[1]) else None


def _numbers(document: pymupdf.Document, xref: int, key: str) -> list[float]:
    kind, value = document.xref_get_key(xref, key)
    if kind == "xref":
        value = document.xref_object(int(value.split()[0]), compressed=True)
    elif kind != "array":
        return []
    return [float(number) for number in NUMBER.findall(value)]


def _number(document: pymupdf.Document, xref: int, key: str) -> float:
    kind, value = document.xref_get_key(xref, key)
    return float(value) if kind in ("int", "float") else 0.0


def _glyphs(page: pymupdf.Page) -> list[Glyph]:
    """Return the glyphs of a page in content order, without a glyph drawn again on itself, as for bold type, and
    with each spacing accent merged into the letter it stands over."""
    glyphs: list[Glyph] = []
    drawn: dict[tuple[str, int], list[tuple[float, float]]] = {}
    metrics = _font_metrics(page)
    previous: Glyph | None = None
    previous_mark = False
    for span in page.get_texttrace():
        size, font = span["size"], span["font"]
        space, height = metrics.get(font, (SPACE_WIDTH, GLYPH_HEIGHT))
        for code, glyph_id, (x, y), box in span["chars"]:
            text = chr(code)
            if glyph_id < 0 and previous is not None:
                # A glyph with several characters, such as a ligature that ToUnicode spells as fi.
                previous.text += text
                continue
            width = abs(box[2] - box[0])
            tolerance = width / 3
            # Only a glyph that does not run on from the one before can stand on an earlier one.
            flowing = previous is not None and y == previous.y and x >= previous.x + previous.width - tolerance
            if not flowing and _drawn_before(drawn, text, x, y, tolerance):
                continue
            drawn.setdefault((text, math.floor(y)), []).append((x, y))
            glyph = Glyph(text, x, y, width, size * height, size, font, space)
            mark = _is_diacritic(text)
            if previous is not None and mark and _contains(previous, glyph):
                previous.text += _combining(text)
                continue
            if previous is not None and previous_mark and _contains(glyph, previous):
                glyph.text += _combining(previous.text)
                glyphs[-1] = glyph
            else:
                glyphs.append(glyph)
            previous, previous_mark = glyph, mark
    return glyphs


def _drawn_before(drawn: dict[tuple[str, int], list[tuple[float, float]]], text: str, x: float, y: float,
                  tolerance: float) -> bool:
    """Tell whether the same character was drawn within the tolerance of a place."""
    for row in range(math.floor(y - tolerance), math.floor(y + tolerance) + 1):
        for px, py in drawn.get((text, row), ()):
            if abs(px - x) < tolerance and abs(py - y) < tolerance:
                return True
    return False


def _is_diacritic(text: str) -> bool:
    return len(text) == 1 and not (text.isascii() and text.isalnum()) and unicodedata.category(text) in ("Mn", "Sk", "Lm")


def _combining(text: str) -> str:
    return COMBINING.get(text) or unicodedata.normalize("NFKC", text).strip()


def _contains(base: Glyph, mark: Glyph) -> bool:
    """Tell whether a glyph stands mostly over another, as TextPosition.contains in PDFBox decides."""
    base_end, mark_end = base.x + base.width, mark.x + mark.width
    if mark_end <= base.x or mark.x >= base_end:
        return False
    if mark.y + mark.height < base.y or mark.y > base.y + base.height:
        return False
    if mark.x > base.x and mark_end > base_end:
        return base.width > 0 and (base_end - mark.x) / base.width > 0.15
    if mark.x < base.x and mark_end < base_end:
        return base.width > 0 and (mark_end - base.x) / base.width > 0.15
    return True


def _overlap(y: float, height: float, line_y: float | None, line_height: float | None) -> bool:
    if line_y is None or line_height is None:
        return False
    return (line_y - SAME_BASELINE < y < line_y + SAME_BASELINE or y - height <= line_y <= y
            or line_y - line_height <= y <= line_y)


class PaperReader:
    """The pages, the metadata, the figures, and the annotations of one open PDF, each read once."""

    def __init__(self, document: pymupdf.Document):
        self.document = document
        self.problems: list[str] = []
        self._texts: dict[int, str] = {}
        self._folded: dict[int, FoldedText] = {}
        self._annotations: dict[int, list[Source]] = {}
        self._xmp: tuple[str, list[str]] | None = None
        self._figures: tuple[list[Source], list[Source], list[int]] | None = None
        self.cited_links: set[str] = set()

    @property
    def page_count(self) -> int:
        return len(self.document)

    def text(self, number: int) -> str:
        """Return the text of a page, numbered from 1, or an empty text that the problems name."""
        if number not in self._texts:
            try:
                self._texts[number] = page_text(self.document[number - 1])
            except Exception as exc:  # noqa: BLE001 - a damaged page must not hide the other pages
                self.problems.append(f"text of page {number} not extracted ({type(exc).__name__})")
                self._texts[number] = ""
        return self._texts[number]

    def folded(self, number: int) -> FoldedText:
        """Return the folded text of a page, numbered from 1."""
        if number not in self._folded:
            self._folded[number] = FoldedText(self.text(number))
        return self._folded[number]

    def info(self, key: str) -> str:
        """Return an entry of the document information, or an empty text."""
        return string_value(self.document, -1, f"Info/{key}")

    def metadata_authors(self) -> list[Source]:
        """Return the Author of the document information, the creators of the XMP, and the authors of the figures."""
        authors = _sources(INFO, "document information Author", None, [self.info("Author")])
        authors += _sources(XMP, "XMP dc:creator", None, self.xmp()[1])
        return authors + self.figures()[1]

    def embedded_sources(self) -> list[Source]:
        """Return the document information, the XMP, the figure metadata and file names, and the annotations."""
        sources = [source for key, text in string_entries(self.document, -1, "Info")
                   for source in _sources(INFO, f"document information {key}", None, [text])]
        xmp_text = self.xmp()[0]
        if xmp_text.strip():
            sources.append(Source(XMP, "XMP metadata", None, xmp_text))
        sources += self.figures()[0]
        for number in range(1, self.page_count + 1):
            sources += self.annotations(number)
        return sources

    def link_targets(self, number: int) -> list[str]:
        """Return the targets of the web links on a page."""
        return [source.text for source in self.annotations(number) if source.label == "link target"]

    def xmp(self) -> tuple[str, list[str]]:
        """Return the text values and the creators of the XMP metadata of the document."""
        if self._xmp is None:
            self._xmp = ("", [])
            try:
                metadata = referenced_xref(self.document, self.document.pdf_catalog(), "Metadata")
                if metadata:
                    self._xmp = xmp_values(stream_data(self.document, metadata))
            except Exception as exc:  # noqa: BLE001 - damaged metadata must not hide the rest of the PDF
                self.problems.append(f"XMP metadata not read ({type(exc).__name__})")
        return self._xmp

    def figures(self) -> tuple[list[Source], list[Source], list[int]]:
        """Return the metadata and file names of the PDF figures that the pages show, their authors, and their
        objects."""
        if self._figures is None:
            sources: list[Source] = []
            authors: list[Source] = []
            seen: list[int] = []
            for number in range(1, self.page_count + 1):
                try:
                    owner = _resources_owner(self.document, self.document[number - 1].xref)
                    if owner:
                        self._collect_figures(owner, number, sources, authors, seen)
                except Exception as exc:  # noqa: BLE001 - a damaged page must not hide the other pages
                    self.problems.append(f"figures of page {number} not read ({type(exc).__name__})")
            self._figures = (sources, authors, seen)
        return self._figures

    def _collect_figures(self, owner: int, number: int, sources: list[Source], authors: list[Source],
                         seen: list[int]) -> None:
        document = self.document
        for xref in _xobjects(document, owner):
            if xref in seen or document.xref_get_key(xref, "Subtype")[1] != "/Form":
                continue
            seen.append(xref)
            for key, text in string_entries(document, xref, "PTEX.InfoDict"):
                label = f"figure metadata (PTEX.InfoDict {key})"
                sources += _sources(FIGURE_INFO, label, number, [text])
                if key == "Author":
                    authors += _sources(FIGURE_INFO, label, number, [text])
            sources += _sources(FIGURE_FILE, "figure file name (PTEX.FileName)", number,
                                [string_value(document, xref, "PTEX.FileName")])
            metadata = referenced_xref(document, xref, "Metadata")
            if metadata:
                text, creators = xmp_values(stream_data(document, metadata))
                sources += _sources(XMP, "figure XMP metadata", number, [text])
                authors += _sources(XMP, "figure XMP dc:creator", number, creators)
            self._collect_figures(xref, number, sources, authors, seen)

    def annotations(self, number: int) -> list[Source]:
        """Return the link targets, the texts, and the authors of the annotations of a page."""
        if number not in self._annotations:
            found: list[Source] = []
            try:
                for xref, _, _ in self.document[number - 1].annot_xrefs():
                    if xref > 0:
                        found += _annotation_sources(self.document, xref, number)
            except Exception as exc:  # noqa: BLE001 - a damaged annotation must not hide the rest of the PDF
                self.problems.append(f"annotations of page {number} not read ({type(exc).__name__})")
            self._annotations[number] = found
        return self._annotations[number]


def _sources(kind: str, label: str, page: int | None, texts: list[str]) -> list[Source]:
    return [Source(kind, label, page, text.strip()) for text in texts if text and text.strip()]


def _annotation_sources(document: pymupdf.Document, xref: int, page: int) -> list[Source]:
    subtype = document.xref_get_key(xref, "Subtype")[1]
    found = []
    if subtype == "/Link" and document.xref_get_key(xref, "A/S")[1] == "/URI":
        found += _sources(ANNOTATION, "link target", page, [string_value(document, xref, "A/URI")])
    found += _sources(ANNOTATION, "annotation text", page, [string_value(document, xref, "Contents")])
    if subtype in MARKUP:
        found += _sources(ANNOTATION, "annotation author", page, [string_value(document, xref, "T")])
    return found


def _resources_owner(document: pymupdf.Document, xref: int) -> int:
    """Return the page or the page tree node whose resources a page uses, since a page may inherit them."""
    for _ in range(64):
        if document.xref_get_key(xref, "Resources")[0] != "null":
            return xref
        parent = referenced_xref(document, xref, "Parent")
        if not parent:
            return 0
        xref = parent
    return 0


def _xobjects(document: pymupdf.Document, owner: int) -> list[int]:
    """Return the objects that the XObject resources of a page or a form name, in their order."""
    kind, value = document.xref_get_key(owner, "Resources/XObject")
    if kind == "xref":
        value = document.xref_object(int(value.split()[0]), compressed=True)
    elif kind != "dict":
        return []
    return [int(xref) for _, xref in DICT_REFERENCE.findall(value)]


def string_value(document: pymupdf.Document, xref: int, key: str) -> str:
    """Return the text of a string entry of an object, or an empty text for an entry of another type."""
    kind, value = document.xref_get_key(xref, key)
    return value if kind == "string" else ""


def referenced_xref(document: pymupdf.Document, xref: int, key: str) -> int:
    """Return the object number that an entry refers to, or 0 for an entry of another type."""
    kind, value = document.xref_get_key(xref, key)
    return int(value.split()[0]) if kind == "xref" else 0


def string_entries(document: pymupdf.Document, xref: int, key: str) -> list[tuple[str, str]]:
    """Return the string entries of the dictionary at the key, held in the object or referenced from it."""
    kind, value = document.xref_get_key(xref, key)
    if kind == "xref":
        names = document.xref_get_keys(int(value.split()[0]))
    elif kind == "dict":
        names = DICT_NAME.findall(value)
    else:
        return []
    return [(name, text) for name in dict.fromkeys(names) if (text := string_value(document, xref, f"{key}/{name}"))]


def stream_data(document: pymupdf.Document, xref: int) -> bytes:
    """Return the data of a stream without a filter or in FlateDecode, at most STREAM_LIMIT bytes of it."""
    raw = document.xref_stream_raw(xref) or b""
    kind, value = document.xref_get_key(xref, "Filter")
    if kind == "null":
        return raw[:STREAM_LIMIT]
    if value.strip("[] ") != "/FlateDecode":
        return b""
    try:
        return zlib.decompressobj().decompress(raw, STREAM_LIMIT)
    except zlib.error:
        return b""


def xmp_values(packet: bytes) -> tuple[str, list[str]]:
    """Return the text values of an XMP packet, one per line, and the names it lists as creators (dc:creator)."""
    if not packet.strip():
        return "", []
    try:
        if b"<!DOCTYPE" in packet:
            raise ElementTree.ParseError("a document type declaration")
        root = ElementTree.fromstring(packet)
    except ElementTree.ParseError:
        return XML_TAG.sub("\n", packet.decode("utf-8", "replace")), []
    values: list[str] = []
    _collect_text(root, values)
    creators = []
    for creator in root.iter(f"{DUBLIN_CORE}creator"):
        items = [item for item in creator.iter() if item is not creator and item.tag.rpartition("}")[2] == "li"]
        for item in items or [creator]:
            text = "".join(item.itertext()).strip()
            if text:
                creators.append(text)
    return "".join(value + "\n" for value in values), creators


def _collect_text(element: ElementTree.Element, values: list[str]) -> None:
    # XMP may write a simple property as an attribute, such as pdf:Producer="...".
    values += [value.strip() for name, value in element.attrib.items() if name not in XMP_SYNTAX and value.strip()]
    if element.text and element.text.strip():
        values.append(element.text.strip())
    for child in element:
        _collect_text(child, values)
        if child.tail and child.tail.strip():
            values.append(child.tail.strip())


def check(paper: Paper, profile: Profile, _workdir: Path | None = None) -> list[Finding]:
    """Return the anonymity findings of one paper: its template, author names, emails, and affiliations, metadata,
    links, self-citations, and acknowledgments. The check writes no file, so the folder of the run goes unused."""
    try:
        document = pymupdf.open(paper.pdf, filetype="pdf")
    except Exception as exc:  # noqa: BLE001 - one PDF that MuPDF cannot read must not stop the run over all papers
        return [_error(f"The anonymity check could not read the PDF ({type(exc).__name__}).")]
    with document:
        if document.needs_pass and not document.authenticate(""):
            return [_error("The anonymity check could not read the PDF, since it needs a password.")]
        if not len(document):
            return [_error("The anonymity check could not read the PDF, since it holds no page.")]
        reader = PaperReader(document)
        failures: list[str] = []
        issues = _issues(reader, paper, profile, failures)
        problems = reader.problems + failures
    found = [_error(f"The anonymity check could not read part of the PDF: {'; '.join(problems)}.")] if problems else []
    return found + _findings(issues, paper.authors, reader.cited_links)


def _issues(reader: PaperReader, paper: Paper, profile: Profile, failures: list[str]) -> list[tuple[str, str, int | None]]:
    """Run each part of the check, as BatchChecker.paperIssues does, and return the code, detail, and page of each
    issue. A part that fails is named in failures while the other parts run."""
    rules, options = profile.format, profile.options("anonymity")
    allowed = allowed_hosts(options)
    parts: list[tuple[str, Callable[[], list[tuple[str, str, int | None]]]]] = []
    # A style that only the batch gives is no rule of the venue, and the font check reports it.
    if rules.style and "style" not in rules.from_batch:
        parts.append(("template", lambda: _template(reader, rules.style)))
    if rules.main_pages is not None:
        parts.append(("page count", lambda: _very_short(reader, rules.main_pages)))
    parts += [("emails", lambda: _page_email(reader, paper.authors, allowed)),
              ("metadata authors", lambda: _metadata_authors(reader)),
              ("previous work", lambda: _previous_work(reader)),
              ("author list", lambda: _author_data(reader, paper.authors)),
              ("links", lambda: _identity_links(reader, allowed))]
    if options.get("flag_acknowledgments", True):
        parts.append(("acknowledgments", lambda: _acknowledgments(reader)))
    issues: list[tuple[str, str, int | None]] = []
    for name, part in parts:
        try:
            issues += part()
        except Exception as exc:  # noqa: BLE001 - one part that fails must not stop the other parts
            failures.append(f"{name} check failed ({type(exc).__name__})")
    return issues


def _template(reader: PaperReader, style: str) -> list[tuple[str, str, int | None]]:
    if (style == "ACM") == is_acm(reader):
        return []
    return [(WRONG_TEMPLATE, f"must-be-{style}", None)]


def is_acm(reader: PaperReader) -> bool:
    """Tell whether a paper was made with acmart: by its Creator, its first page, or the line numbers there."""
    creator = reader.info("Creator")
    first = reader.text(1)
    if creator and ACM_SIGNS[0].search(creator) or any(sign.search(first) for sign in ACM_SIGNS[1:]):
        return True
    return count_line_numbers(first.split("\n")) > NUMBERED_LINES


def count_line_numbers(lines: list[str]) -> int:
    """Return how many lines at the start are consecutive numbers alone, such as the line numbers of a review copy."""
    count, previous = 0, None
    for line in lines:
        number = int(line) if LINE_NUMBER.fullmatch(line) and -2**31 <= int(line) < 2**31 else None
        if number is None or previous is not None and number != previous + 1:
            break
        previous, count = number, count + 1
    return count


def _very_short(reader: PaperReader, main_pages: int) -> list[tuple[str, str, int | None]]:
    if reader.page_count <= max(2, main_pages // 2):
        return [(VERY_SHORT, str(reader.page_count), None)]
    return []


def _page_email(reader: PaperReader, authors: tuple[Person, ...],
                allowed: list[str]) -> list[tuple[str, str, int | None]]:
    """Return the first email on the first page that can belong to a person, an address of an author before others.

    A placeholder, an address under an allowed host, and an address of a role, such as support@, are left out."""
    found = [match[0].strip() for match in PAGE_EMAIL.finditer(reader.text(1))]
    personal = [address for address in found if not is_placeholder(address) and not is_service_address(address, allowed)]
    owned = [address for address in personal if _belongs_to_author(address, authors)]
    return [(EMAIL, (owned or personal)[0], 1)] if personal else []


def _address_parts(address: str) -> tuple[list[str], str]:
    """Return the local parts of an address, one or a group such as {anna, bob}, and its domain, in lower case."""
    local, _, domain = address.rpartition("@")
    names = [name.strip().lower() for name in local.strip().strip("{}").split(",")]
    return [name for name in names if name], domain.strip().lower()


def is_service_address(address: str, allowed: list[str]) -> bool:
    """Tell whether an address is under an allowed host or names only roles, such as support@ or noreply@."""
    names, domain = _address_parts(address)
    return _is_under(domain, allowed) or all(ROLE_ADDRESS.fullmatch(name) for name in names)


def _belongs_to_author(address: str, authors: tuple[Person, ...]) -> bool:
    """Tell whether an address holds the email, a name, or the email domain of an author, a subdomain included."""
    names, domain = _address_parts(address)
    for person in authors:
        own_name, _, own_domain = person.email.strip().lower().rpartition("@")
        if own_domain and (own_name in names or _is_under(domain, [own_domain]) or _is_under(own_domain, [domain])):
            return True
    return any(_holds_author_name(fold(name), authors) or _names_person(fold(name), authors) for name in names)


def _names_person(local: str, authors: tuple[Person, ...]) -> bool:
    """Tell whether a word of a folded local part is a name of an author, a name with the initial of the other, as
    in ygao or gaoy, or starts with the first NAME_START letters of a name, as aggar138 for Aggarwal."""
    words = [word for word in re.split("[^a-z]+", local) if word]
    for person in authors:
        given = re.sub("[^a-z]", "", next(iter(_fold_name(person.first).split()), ""))
        family = re.sub("[^a-z]", "", _fold_name(person.last))
        forms = {name for name in (given, family) if len(name) >= SHORT_NAME}
        if given and family:
            forms |= {given[0] + family, family + given[0], given + family, family + given}
        starts = [name[:NAME_START] for name in (given, family) if len(name) >= NAME_START]
        if any(word in forms or word.startswith(tuple(starts)) for word in words):
            return True
    return False


def _metadata_authors(reader: PaperReader) -> list[tuple[str, str, int | None]]:
    return [(META_AUTHOR, source.text if source.kind == INFO else f"{source.text} ({source.label})", source.page)
            for source in reader.metadata_authors() if not is_placeholder(source.text)]


def _previous_work(reader: PaperReader) -> list[tuple[str, str, int | None]]:
    starts, parts, length = [], [], 0
    for number in range(1, reader.page_count + 1):
        starts.append(length)
        parts.append(reader.text(number) + "\n")
        length += len(parts[-1])
    text = FoldedText("".join(parts))
    return [(PREVIOUS_WORK, text.evidence(m.start(), m.end()), bisect.bisect_right(starts, text.start(m.start())))
            for m in PREVIOUS_WORK_FORMS.finditer(text.folded)]


def _acknowledgments(reader: PaperReader) -> list[tuple[str, str, int | None]]:
    return [(ACKNOWLEDGMENTS, text.evidence(m.start(), m.end()), number)
            for number in range(1, reader.page_count + 1)
            for text in [reader.folded(number)] for m in ACKNOWLEDGMENT_HEADING.finditer(text.folded)]


def _reference_headings(text: str) -> list[int]:
    """Return the place of each line of a text that is the heading of a reference list."""
    places, place = [], 0
    for line in text.split("\n"):
        if is_references_heading(line):
            places.append(place)
        place += len(line) + 1
    return places


def _references_start(reader: PaperReader) -> tuple[int, int]:
    """Return the last page with a heading of the reference list and the place of the heading there, or 0 and -1."""
    for number in range(reader.page_count, 0, -1):
        places = _reference_headings(reader.text(number))
        if places:
            return number, places[0]
    return 0, -1


def _author_data(reader: PaperReader, authors: tuple[Person, ...]) -> list[tuple[str, str, int | None]]:
    """Return each author name, email, and affiliation on the pages and in the texts outside them, once per place."""
    if not authors:
        return []
    patterns = (author_patterns(authors), people_patterns(authors), word_affiliations(authors))
    references, offset = _references_start(reader)
    issues: dict[tuple[str, str, int | None], None] = {}
    for number in range(1, reader.page_count + 1):
        text = reader.folded(number)
        for start, end in _identity_spans(text, *patterns, number == 1):
            cited = references and (number > references or number == references and text.start(start) >= offset)
            issues[(IDENTITY_IN_REFERENCES if cited else IDENTITY_DATA, text.evidence(start, end), number)] = None
    for source in reader.embedded_sources():
        readings = [source.text]
        if source.kind == FIGURE_FILE:
            # A path such as /home/anna_lindqvist/plot.pdf separates the names by other characters.
            readings.append(FILE_NAME_SEPARATORS.sub(" ", source.text))
        for reading in map(FoldedText, readings):
            for start, end in _identity_spans(reading, *patterns, False):
                excerpt = clean(source.text[reading.start(start):reading.end(end)])
                issues[(IDENTITY_DATA, f"{excerpt} ({source.label})", source.page)] = None
    return list(issues)


def _identity_spans(text: FoldedText, patterns: list[re.Pattern[str]], people: list[re.Pattern[str]],
                    words: list[tuple[str, re.Pattern[str]]], first_page: bool) -> list[tuple[int, int]]:
    """Return the spans of the author names, emails, and affiliations in a folded text.

    An affiliation of one word, such as Meta, counts only as the authors wrote it, outside a hyphenated word, and near
    the people of the paper: in the block of the title and the authors, in the acknowledgments, or close to an author
    name or email. Elsewhere such a word is too often a common word or a product."""
    spans = find(patterns, text)
    if not words:
        return spans
    places = [(start - NEAR_AUTHOR, end + NEAR_AUTHOR) for start, end in find(people, text)]
    title_end = TITLE_BLOCK_END.search(text.folded) if first_page else None
    if title_end:
        places.append((0, title_end.start()))
    for heading in ACKNOWLEDGMENT_HEADING.finditer(text.folded):
        ends = [place for place in _reference_headings(text.folded) if place > heading.start()]
        places.append((heading.start(), ends[0] if ends else len(text.folded)))
    folded = text.folded
    for written, pattern in words:
        for match in pattern.finditer(folded):
            start, end = match.span()
            hyphenated = folded[start - 1:start] == "-" or folded[end:end + 1] == "-"
            if (not hyphenated and text.evidence(start, end) == written
                    and any(low < end and start < high for low, high in places)):
                spans.append((start, end))
    return _outer(spans)


def _identity_links(reader: PaperReader, allowed: list[str]) -> list[tuple[str, str, int | None]]:
    """Return each link of the annotations and the page text that can reveal an author, once, with its first page.

    The reader keeps the links that stand only in the reference list or after it, as the repository of a cited tool
    does."""
    issues, seen, outside = [], set(), set()
    references, offset = _references_start(reader)
    for number in range(1, reader.page_count + 1):
        targets = reader.link_targets(number)
        keys = [_link_key(target) for target in targets]
        placed = _placed_links(reader.text(number))
        cited = {_link_key(link) for link, start in placed
                 if references and (number > references or number == references and start >= offset)}
        candidates = [(target, references and (number > references or _link_key(target) in cited))
                      for target in targets]
        candidates += [(link, references and (number > references or number == references and start >= offset))
                       for link, start in placed if not any(key.startswith(_link_key(link)) for key in keys)]
        for link, in_references in candidates:
            kind = link_kind(link, allowed)
            if not kind:
                continue
            if not in_references:
                outside.add(_link_key(link))
            if _link_key(link) not in seen:
                seen.add(_link_key(link))
                issues.append((IDENTITY_LINK, f"{link} ({kind})", number))
    reader.cited_links = seen - outside
    return issues


def _findings(issues: list[tuple[str, str, int | None]], authors: tuple[Person, ...],
              cited_links: set[str]) -> list[Finding]:
    """Turn the issues into findings, with one finding for the names that one place of the metadata gives and one
    for the links to one repository or host. A metadata name that another issue gives is left out.

    A repository on a code host that only the reference list links and that no author name or email names, such as
    that of a cited tool, is a note."""
    names = [text for code, detail, _ in issues if code == IDENTITY_DATA for text, label in [_labeled(detail)] if label]
    merged: dict[object, dict] = {}
    for number, (code, detail, page) in enumerate(issues):
        text, label = _labeled(detail)
        if code == META_AUTHOR:
            if _repeats(text, names):
                continue
            names.append(text)
            key: object = (code, label)
        elif code == IDENTITY_LINK:
            key = (code, label, _link_group(text, label))
        else:
            merged[number] = {"code": code, "page": page, "detail": detail}
            continue
        group = merged.setdefault(key, {"code": code, "page": page, "texts": [], "label": label})
        group["texts"].append(text)
    found = []
    for issue in merged.values():
        code = issue["code"]
        detail = _joined(code, issue["texts"], issue["label"]) if "texts" in issue else issue["detail"]
        severity, message = SEVERITY[code], MESSAGES[code]
        if code == EMAIL and authors and not _belongs_to_author(detail, authors):
            severity, message = Severity.WARNING, "email of no author of this paper"
        if code == IDENTITY_LINK and issue["label"] == CODE_HOST_ACCOUNT and authors and all(
                _link_key(link) in cited_links and not _holds_author_name(_account(link), authors)
                for link in issue["texts"]):
            severity = Severity.INFO
        found.append(Finding(f"{CHECK}.{code}", severity, message, page=issue["page"], evidence=detail))
    return found


def _holds_author_name(account: str, authors: tuple[Person, ...]) -> bool:
    """Tell whether a folded account on a code host or local part of an email, such as brandt-lab, holds a name of an
    author or a part of an email."""
    words = set(ACCOUNT_PARTS.split(account))
    for person in authors:
        local = person.email.partition("@")[0] if "@" in person.email else ""
        parts = {word for text in (person.first, person.last, local) for word in ACCOUNT_PARTS.split(fold(text))
                 if len(word) >= SHORT_NAME}
        if words & parts or any(len(part) > SHORT_NAME and part in account for part in parts):
            return True
    return False


def _account(link: str) -> str:
    """Return the account of a link to a code host, such as brandt-lab for github.com/brandt-lab/tool, folded."""
    name = host(link).removeprefix("www.")
    segments = _path_segments(link.strip())
    if name not in CODE_HOSTS:
        return fold(name.split(".")[0])
    if segments and segments[0].lower() in CODE_HOST_ACCOUNT_PREFIXES:
        segments = segments[1:]
    return fold(segments[0]) if segments else ""


def _labeled(detail: str) -> tuple[str, str]:
    match = LABELED.fullmatch(detail)
    return (match[1], match[2]) if match else (detail, "")


def _joined(code: str, texts: list[str], label: str) -> str:
    """Return the detail of merged issues: every name, or the first link with the number of the other links."""
    text = "; ".join(texts) if code == META_AUTHOR else texts[0] + (f" and {len(texts) - 1} more" if len(texts) > 1
                                                                    else "")
    return f"{text} ({label})" if label else text


def _repeats(name: str, names: list[str]) -> bool:
    """Tell whether each name of a metadata string stands in a name that another issue gives, whatever its case."""
    parts = [part for part in NAME_SEPARATOR.split(name.casefold()) if part]
    return bool(parts) and all(any(re.search(rf"(?<!\w){re.escape(part)}(?!\w)", other.casefold())
                                   for other in names) for part in parts)


def _link_group(link: str, kind: str) -> str:
    """Return the host of a link, and for a code host also the account and the repository."""
    name, *path = LINK_START.sub("", link.strip().lower()).split("/")
    return "/".join([name, *path[:2]]) if kind == CODE_HOST_ACCOUNT else name


def _error(message: str) -> Finding:
    return Finding(f"{CHECK}.error", Severity.WARNING, message)
