"""Format check of a submission PDF on the page measures of PeerCheck, which follow banal, the format analyzer of HotCRP.

The page measures report what banal reports: the paper size, the margins, the columns, the fonts, the headings, and
a type for each page (body, bib, appendix, figure, or blank). This module turns that report into page counts and
checks them against the format rules of the template. Pages of the type bib from the start of the
references on count as reference-only pages, and every other page but an empty one after them counts toward the
main text, as in the ICSE 2027 rule of 10 pages plus up to 2 pages that contain only references.
"""

from __future__ import annotations

import itertools
import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

from peercheck.findings import Finding, Severity
from peercheck.models import Paper
from peercheck.papers import page_measures, style_rules
from peercheck.papers.page_measures import READ_ERRORS
from peercheck.profile import FormatRules, Profile

# The heading of a reference list with an optional number, as 9. References, Bibliography, or R E F E R E N C E S.
REFERENCES_HEADING = re.compile(
    r"(?:(?:[ivxlcdm]+|\d+(?:\.\d+)*|[a-z])[.)]?\s+)?(?:references|bibliography|r e f e r e n c e s)", re.IGNORECASE)
NUMBERING = re.compile(r"^\s*(?:[ivxlcdm]+|\d+(?:\.\d+)*|[a-z])[.)]?\s+", re.IGNORECASE)
ABSTRACT = re.compile(r"\babstract\b", re.IGNORECASE)
# What follows the abstract on a first page: the first section or the top matter of acmart, whose one-column formats
# print the abstract without a label.
AFTER_ABSTRACT = re.compile(r"^(?:CCS Concepts|Additional Key Words and Phrases|ACM Reference Format|"
                            r"(?:(?:\d+|I)\.?\s+)?Introduction\s*$)", re.IGNORECASE | re.MULTILINE)
# The heading of a first section of any name: 1, 1., or I. before its title, or 1 on a line above a title in capitals.
# A title holds no digit, unlike a date such as 1 December 2026.
FIRST_HEADING = re.compile(r"^(?:(?:1\.?|I\.)[ \t]+(?P<title>[^\W\d_][^\n,\d]*)|1\.?[ \t]*\n(?P<capitals>[^\W\d_][^\n,\d]*))$",
                           re.MULTILINE)
# A numbered line above an abstract that names an institution, as 1 Example University or 4 Example Research.
AFFILIATION = re.compile(r"universit|institut|laborator|\blabs?\b|college|school|academy|department|\bcent(?:er|re)\b|"
                         r"research\s*$|\binc\b|\bltd\b|corporation|company|hospital|foundation", re.IGNORECASE)
MAX_HEADING_WORDS = 8
# A section opens with a line of text, while a numbered label of a figure, as 1 Grain, stands above more labels.
MIN_FOLLOWING_WORDS = 4
WORD = re.compile(r"[^\W\d_]+")
# An abstract runs in full lines, a title with its authors in short ones. Of 74 arXiv papers, the 23 without the label
# hold 205 words or more on lines of 8 words or more above the first section, and 49 of the 50 others at most 69.
MIN_LINE_WORDS = 8
MIN_WORDS_BEFORE = 130
# Two forms of a long word differ in their last four letters, as conclusion and concluding do. A word that would keep
# fewer than six letters counts only as written, so that Threat Model is no heading of threats.
ENDING = 4
STEM = 6
# IEEEtran prints a section heading as a Roman number, a period, and a title in capital letters. A table caption
# stands in capital letters as well, without the number.
SECTION_LINE = re.compile(r"[IVXL]+\.\s+[^a-z]+")
# A mark that some journals set before a heading, such as a square.
HEADING_MARK = re.compile(r"^[\u25a0-\u25ff\u2022\u2023\u2043\u2219\u00b7*]+\s*")
# A reference list follows a heading where this many years stand in this many lines after it.
LIST_YEARS, LIST_LINES = 3, 40
YEAR = re.compile(r"\b(?:19|20)\d\d[a-z]?\b")
# A heading among this many first lines of a page opens the page, below a running head and a page number.
TOP_LINES = 3
# A page of a reference list holds a year in this many words or fewer, where other text holds far fewer years.
WORDS_PER_YEAR = 50
# The characters that banal reads as a page number, such as 2, - 2 -, or 2/4, where the first number counts.
PAGE_NUMBER = re.compile(r"[- ,.:/]*(\d+)[- ,.:/\d]*")
SAME_LINE = 2.0
# A page that banal types as blank shows content where this share of its pixels, rendered at INK_DPI, is not white.
INK_SHARE = 0.01
INK_DPI = 24
NEAR_WHITE = 250
# Fewer words per page than this marks slides, scans, or a draft; banal counts about 900 on an IEEE page.
MIN_WORDS_PER_PAGE = 150
# A paper this long with no references section is likely missing its bibliography.
MIN_PAGES_WITH_REFERENCES = 6
REPORT_COLUMNS = (
    "Total Pages", "Main Pages", "Reference-only Pages", "References Start Page", "Blank Pages",
    "Appendix Pages", "Figure Pages", "Words", "Characters", "Body Font (pt)", "Reference Font (pt)",
    "Line Spacing (pt)", "Margins (top, right, bottom, left)", "Columns", "Paper Size (height x width, pt)",
    "Page Number Margin", "Exempt Pages",
)


@dataclass
class Layout:
    """The page counts and the measures of one PDF."""

    total_pages: int = 0
    main_pages: int = 0
    reference_pages: int = 0
    references_start: int | None = None
    exempt_start: int | None = None
    exempt_pages: int = 0
    blank_pages: int = 0
    appendix_pages: int = 0
    figure_pages: int = 0
    words: int = 0
    characters: int = 0
    body_font: float | None = None
    reference_font: float | None = None
    leading: float | None = None
    margins: tuple[float, ...] | None = None
    columns: int | None = None
    paper_size: tuple[float, float] | None = None
    page_number_margin: float | None = None
    mixed_paper_sizes: bool = False
    headings: list[str] = field(default_factory=list)
    # The banal type of each page (body, bib, appendix, figure, cover, or blank) and its characters in the body size.
    page_types: list[str] = field(default_factory=list)
    page_characters: list[int] = field(default_factory=list)

    def row(self) -> dict[str, object]:
        """Return the measures under the report column names."""
        values = (
            self.total_pages, self.main_pages, self.reference_pages, self.references_start, self.blank_pages,
            self.appendix_pages, self.figure_pages, self.words, self.characters, self.body_font,
            self.reference_font, self.leading, _join(self.margins), self.columns,
            None if self.paper_size is None else f"{self.paper_size[0]:g} x {self.paper_size[1]:g}",
            self.page_number_margin, self.exempt_pages,
        )
        return dict(zip(REPORT_COLUMNS, values))


@dataclass
class LayoutResult:
    """The layout of one PDF, if its pages could be read, and the findings of the format rules."""

    layout: Layout | None
    findings: list[Finding]


def measure(report: dict, exempt: tuple[str, ...] = (), heading_page: int | None = None) -> Layout:
    """Turn a banal JSON report into page counts and measures, leaving out pages after an exempt section heading.

    heading_page is the page of a references heading that the report lacks, for a report without any other sign."""
    pages = report.get("pages") or []
    layout = Layout(total_pages=len(pages))
    for number, page in enumerate(pages, start=1):
        names = [_normalize(h) for h in page.get("headings", [])]
        layout.headings.extend(names)
        if layout.references_start is None and any(map(is_references_heading, page.get("headings", []))):
            layout.references_start = number
    if layout.references_start is None:
        layout.references_start = heading_page or next(
            (n for n, p in enumerate(pages, 1) if p.get("type") == "bib"), None)
    if layout.references_start is None:
        layout.references_start = next((n for n, p in enumerate(pages, 1) if "reffontsize" in p), None)
    start = layout.references_start or len(pages) + 1
    layout.reference_pages = sum(1 for n, p in enumerate(pages, 1) if n >= start and p.get("type") == "bib")
    if exempt:
        layout.exempt_start = next((n for n, p in enumerate(pages, 1) if n < start and any(
            _normalize(h).startswith(exempt) for h in p.get("headings", []))), None)
    if layout.exempt_start:
        # The page of the heading may still hold main text, therefore only the pages after it are exempt.
        layout.exempt_pages = start - layout.exempt_start - 1
    layout.blank_pages = sum(1 for p in pages if p.get("type") == "blank")
    blank_after = sum(1 for n, p in enumerate(pages, 1) if n >= start and p.get("type") == "blank")
    layout.main_pages = layout.total_pages - layout.reference_pages - layout.exempt_pages - blank_after
    layout.appendix_pages = sum(1 for p in pages if p.get("type") == "appendix")
    layout.figure_pages = sum(1 for p in pages if p.get("type") == "figure")
    layout.words = int(report.get("w") or 0)
    layout.page_types = [str(p.get("type", "body")) for p in pages]
    layout.page_characters = [int(p.get("c", 0)) for p in pages]
    layout.characters = sum(layout.page_characters)
    layout.body_font = _points(report.get("bodyfontsize"))
    layout.reference_font = next((_points(p["reffontsize"]) for p in pages if "reffontsize" in p), layout.body_font)
    layout.leading = _main_text_leading(pages, start, report.get("leading"))
    margins = report.get("margin")
    layout.margins = tuple(margins) if margins and any(margins) else None
    layout.columns = report.get("columns") or None
    size = report.get("papersize")
    layout.paper_size = (float(size[0]), float(size[1])) if size and len(size) == 2 else None
    layout.page_number_margin = report.get("nummargin")
    # A page turned for reading, such as a wide table, keeps the paper size with height and width swapped.
    turned = size[::-1] if size else None
    layout.mixed_paper_sizes = any("papersize" in p and p["papersize"] != turned for p in pages)
    return layout


def evaluate(layout: Layout, rules: FormatRules, first_page_text: str | None) -> list[Finding]:
    """Check a layout against the format rules of a venue, with those that its style implies as warnings."""
    findings = []
    rules, implied = style_rules.completed(rules)

    def add(check: str, severity: Severity, message: str, rule: str = "") -> None:
        if rule in implied:
            severity, message = Severity.WARNING, f"{message}, which the {rules.style} style implies"
        elif rule in rules.from_batch:
            severity, message = Severity.WARNING, f"{message}, as most papers of the batch have it"
        findings.append(Finding(f"layout.{check}", severity, message))

    if layout.paper_size:
        height, width = layout.paper_size
        expected_height, expected_width = rules.paper_size or layout.paper_size
        if width > height:
            add("paper-size", Severity.ERROR, f"landscape pages ({height:g} x {width:g} pt), possibly slides")
        elif abs(height - expected_height) > rules.paper_size_tolerance or \
                abs(width - expected_width) > rules.paper_size_tolerance:
            add("paper-size", Severity.ERROR,
                f"paper size {height:g} x {width:g} pt, expected {expected_height:g} x {expected_width:g} pt",
                "paper_size")
    if layout.mixed_paper_sizes:
        add("mixed-paper-sizes", Severity.WARNING, "pages of different sizes")
    if rules.main_pages is not None and layout.main_pages > rules.main_pages:
        add("main-pages", Severity.ERROR, f"{layout.main_pages} pages of main text, limit {rules.main_pages}")
    if rules.exempt_pages_max is not None and layout.exempt_pages > rules.exempt_pages_max:
        add("exempt-pages", Severity.WARNING,
            f"{layout.exempt_pages} pages after the heading of a section outside the page limit, such as "
            f"{rules.exempt_sections[0]}, where {rules.exempt_pages_max:g} would be expected")
    if rules.reference_pages is not None and layout.reference_pages > rules.reference_pages:
        add("reference-pages", Severity.ERROR,
            f"{layout.reference_pages} reference-only pages, limit {rules.reference_pages}")
    if layout.references_start is None and layout.main_pages > MIN_PAGES_WITH_REFERENCES:
        add("no-references", Severity.WARNING, "no references section found")
    if layout.body_font and rules.body_font_max and layout.body_font > rules.body_font_max:
        add("body-font", Severity.ERROR, f"body font {layout.body_font:g} pt, limit {rules.body_font_max:g} pt")
    if layout.body_font and rules.body_font_min and layout.body_font < rules.body_font_min:
        add("body-font", Severity.ERROR, f"body font {layout.body_font:g} pt, minimum {rules.body_font_min:g} pt",
            "body_font_min")
    if layout.leading and rules.leading_min and layout.leading < rules.leading_min:
        add("line-spacing", Severity.ERROR, f"line spacing {layout.leading:g} pt, minimum {rules.leading_min:g} pt",
            "leading_min")
    if layout.reference_font and rules.reference_font_min and layout.reference_font < rules.reference_font_min:
        add("reference-font", Severity.ERROR,
            f"reference font {layout.reference_font:g} pt, minimum {rules.reference_font_min:g} pt",
            "reference_font_min")
    if layout.columns and rules.columns and layout.columns != rules.columns:
        add("columns", Severity.ERROR, f"{layout.columns} column(s), expected {rules.columns}", "columns")
    # Only a narrower margin gains space for text, therefore a wider one breaks no rule.
    if rules.margins and layout.margins and len(layout.margins) == 4 and any(
            want - got > rules.margin_tolerance for got, want in zip(layout.margins, rules.margins)):
        source = "of the template" if "margins" not in implied else f"that the {rules.style} style implies"
        findings.append(Finding("layout.margins", Severity.WARNING if "margins" in implied else Severity.ERROR,
                                f"margins {_join(layout.margins)} pt, narrower than the {_join(rules.margins)} pt "
                                f"{source} by more than {rules.margin_tolerance:g} pt"))
    if layout.page_number_margin is not None and rules.page_numbers != "ignore":
        severity = Severity.ERROR if rules.page_numbers == "error" else Severity.WARNING
        add("page-numbers", severity, "page numbers present")
    if layout.total_pages > 2 and layout.words < layout.total_pages * MIN_WORDS_PER_PAGE:
        add("low-word-density", Severity.WARNING,
            f"{layout.words} words on {layout.total_pages} pages, possibly slides or a scan")
    if layout.blank_pages:
        add("blank-pages", Severity.WARNING, f"{layout.blank_pages} blank page(s)")
    if layout.headings:
        for heading in rules.required_headings:
            if not _holds(heading, layout.headings):
                add("missing-heading", Severity.WARNING, f"no heading containing {heading!r}")
    elif rules.required_headings:
        add("no-headings", Severity.INFO, "no section headings found")
    if rules.require_abstract and first_page_text is not None and not _has_abstract(first_page_text):
        add("missing-abstract", Severity.WARNING, "no abstract on the first page")
    return findings


def inspect(paper: Paper, profile: Profile) -> LayoutResult:
    """Measure the layout of a paper and check it against the profile."""
    rules = profile.format
    try:
        report = page_measures.report(paper.pdf)
    except page_measures.UnreadablePdf as exc:
        return LayoutResult(None, [Finding("layout.error", Severity.WARNING,
                                           f"The format check could not read the PDF: {exc}")])
    pages = report.get("pages") or []
    for number in _drawn_pages(paper.pdf, [n for n, page in enumerate(pages, 1) if page.get("type") == "blank"]):
        pages[number - 1]["type"] = "figure"
    layout = measure(report, rules.exempt_sections)
    if layout.references_start is None and (found := _references_by_text(paper.pdf)):
        number, list_pages = found
        for page in (pages[listed - 1] for listed in list_pages if listed <= len(pages)):
            if page.get("type", "body") in ("body", "figure"):
                page["type"] = "bib"
        layout = measure(report, rules.exempt_sections, number)
    top = rules.margins[0] if rules.margins else 0
    if layout.exempt_start and opens_page(paper.pdf, layout.exempt_start, rules.exempt_sections, top):
        layout.exempt_pages += 1
        layout.main_pages -= 1
    if layout.page_number_margin is not None and rules.page_numbers != "ignore" and not _numbers_pages(paper.pdf):
        layout.page_number_margin = None
    if layout.headings and not all(_holds(heading, layout.headings) for heading in rules.required_headings):
        layout.headings += _section_lines(paper.pdf)
    return LayoutResult(layout, evaluate(layout, rules, _first_page_text(paper.pdf)))


def is_references_heading(line: str) -> bool:
    """Tell whether a line is the heading of a reference list, with or without a section number."""
    return bool(REFERENCES_HEADING.fullmatch(" ".join(line.split())))


def _drawn_pages(pdf: Path, numbers: list[int]) -> list[int]:
    """Return the pages among the numbers that hold text or show an image or a drawing over a real part of the page.

    banal types a page without text of the body size as blank, also a page of images such as a scanned appendix.
    """
    if not numbers:
        return []
    try:
        with pymupdf.open(pdf) as document:
            return [number for number in numbers if _shows_content(document[number - 1])]
    except READ_ERRORS:
        return []


def _shows_content(page: pymupdf.Page) -> bool:
    """Tell whether a page holds text or renders more than INK_SHARE of its area in a color other than white."""
    if page.get_text().strip():
        return True
    pixmap = page.get_pixmap(dpi=INK_DPI, colorspace=pymupdf.csGRAY)
    inked = sum(value < NEAR_WHITE for value in pixmap.samples)
    return inked >= INK_SHARE * pixmap.width * pixmap.height


def opens_page(pdf: Path, number: int, sections: tuple[str, ...], top: float) -> bool:
    """Tell whether the first text below the top margin of a page is the heading of one of the sections."""
    try:
        with pymupdf.open(pdf) as document:
            blocks = sorted(document[number - 1].get_text("blocks"), key=lambda block: (block[1], block[0]))
    except (*READ_ERRORS, IndexError):
        return False
    # Running heads sit in the top margin, above the text block of the template.
    body = [block[4] for block in blocks if block[1] >= top - 1 and block[4].strip()]
    return bool(body) and _normalize(body[0].splitlines()[0]).startswith(sections)


def _points(size: float | None) -> float | None:
    """Return a font size of banal in points.

    banal adds 1 to the size that pdftohtml gives in thirds of a point, so that it reports 10 pt as 10.3.
    """
    return None if size is None else round((round(3 * size) - 1) / 3, 1)


def _main_text_leading(pages: list[dict], start: int, leading: float | None) -> float | None:
    """Return the most common line spacing of the pages that count toward the main text.

    banal gives a page its own line spacing only where it differs from the most common one of the whole PDF, which
    the reference-only pages, set in a smaller font, may decide in a short paper.
    """
    values = [page.get("leading", leading) for number, page in enumerate(pages, 1)
              if number < start or page.get("type") != "bib"]
    return statistics.mode(values) if values else leading


def _has_abstract(first_page: str) -> bool:
    """Tell whether a first page holds the label Abstract or the lines of an abstract above its first section."""
    if ABSTRACT.search(first_page):
        return True
    lines = [len(WORD.findall(line)) for line in first_page[:_first_section(first_page)].splitlines()]
    return sum(words for words in lines if words >= MIN_LINE_WORDS) >= MIN_WORDS_BEFORE


def _first_section(first_page: str) -> int:
    """Return where the first section of a first page starts, or its end where the page shows no section heading."""
    follows = AFTER_ABSTRACT.search(first_page)
    headings = (match.start() for match in FIRST_HEADING.finditer(first_page) if _is_heading(match, first_page))
    return min(follows.start() if follows else len(first_page), next(headings, len(first_page)))


def _is_heading(match: re.Match, first_page: str) -> bool:
    """Tell whether a numbered line reads as a section title, not as an affiliation, a label, or a line of text."""
    title = (match["title"] or match["capitals"]).strip()
    following = next((line for line in first_page[match.end():].splitlines() if line.strip()), "")
    return (title[0].isupper() and len(title.split()) <= MAX_HEADING_WORDS and not AFFILIATION.search(title)
            and (match["title"] is not None or title.isupper())
            and len(WORD.findall(following)) >= MIN_FOLLOWING_WORDS)


def _holds(required: str, headings: list[str]) -> bool:
    """Tell whether a heading holds the required words, a long word also in another form, as Concluding Remarks."""
    stems = [word[:-ENDING] if len(word) >= STEM + ENDING else word for word in required.split()]
    return any(required in heading or all(any(word.startswith(stem) for word in heading.split()) for stem in stems)
               for heading in headings)


def _references_by_text(pdf: Path) -> tuple[int, list[int]] | None:
    """Return the page of the heading of the reference list, which banal missed, and the pages that the list fills.

    The heading is the last line of the text that reads as one and that a list follows. Therefore, a table cell, a
    line of the contents, or a label of a figure is no heading. The list fills the pages after the heading, and the
    page of a heading that opens it, up to the first page that does not read as a list, such as an appendix."""
    try:
        with pymupdf.open(pdf) as document:
            pages = [[text.strip() for text in page.get_text().splitlines() if text.strip()] for page in document]
    except READ_ERRORS:
        return None
    lines = [(number, row, line) for number, page in enumerate(pages, 1) for row, line in enumerate(page)]
    for index in range(len(lines) - 1, -1, -1):
        number, row, line = lines[index]
        if is_references_heading(HEADING_MARK.sub("", line)):
            after = " ".join(text for _number, _row, text in lines[index + 1:index + 1 + LIST_LINES])
            if len(YEAR.findall(after)) >= LIST_YEARS:
                first = number if row < TOP_LINES else number + 1
                filled = itertools.takewhile(lambda page: _reads_as_list(pages[page - 1]),
                                             range(first, len(pages) + 1))
                return number, list(filled)
    return None


def _reads_as_list(lines: list[str]) -> bool:
    """Tell whether the text of a page holds the years of the entries of a reference list."""
    text = " ".join(lines)
    return len(YEAR.findall(text)) * WORDS_PER_YEAR >= len(text.split()) > 0


def _section_lines(pdf: Path) -> list[str]:
    """Return the numbered lines of a PDF in capital letters, among them the section headings that banal missed."""
    try:
        with pymupdf.open(pdf) as document:
            lines = [line for page in document for line in page.get_text().splitlines()]
    except READ_ERRORS:
        return []
    return [_normalize(line) for line in lines if SECTION_LINE.fullmatch(line.strip())]


def _numbers_pages(pdf: Path) -> bool:
    """Tell whether the lowest lines of the pages are numbers that count up with the pages.

    banal also takes a number that ends a page, such as a year or a table cell, for a page number. Printed page
    numbers stand on more than half of the pages, where a title page may carry none, and one alone is the number of
    its page.
    """
    try:
        with pymupdf.open(pdf) as document:
            lowest = [_lowest_number(page) for page in document]
    except READ_ERRORS:
        return True
    starts = Counter(number - index for index, number in enumerate(lowest) if number is not None)
    if not starts:
        return False
    start, numbered = starts.most_common(1)[0]
    return 2 * numbered > len(lowest) - (lowest[0] is None) and (numbered > 1 or start == 1)


def _lowest_number(page: pymupdf.Page) -> int | None:
    """Return the first number of the lowest line of a page if the line holds only numbers and marks, or None."""
    words = page.get_text("words")
    bottom = max((word[3] for word in words), default=0.0)
    alone = PAGE_NUMBER.fullmatch(" ".join(word[4] for word in words if word[3] > bottom - SAME_LINE))
    return int(alone.group(1)) if alone else None


def _first_page_text(pdf: Path) -> str | None:
    try:
        with pymupdf.open(pdf) as document:
            return document[0].get_text() if document.page_count else None
    except READ_ERRORS:
        return None


def _normalize(heading: str) -> str:
    return re.sub(r"\s+", " ", NUMBERING.sub("", heading.strip())).lower()


def _join(values) -> str | None:
    return None if values is None else ", ".join(f"{v:g}" for v in values)
