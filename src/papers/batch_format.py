"""The format that most papers of a batch use, which stands in for the format rules that a template leaves out: the
style, the paper size, and the columns."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pymupdf

from peercheck.papers import fonts

# The most papers read for the format, spread evenly over the batch.
SAMPLE = 60
# The part of the read papers that must agree on a value before it stands in for a rule.
AGREEMENT = 2 / 3
# The pages read per paper, from the second one on, since the title and the abstract may cross the columns.
PAGES = 3
# The fewest characters of a line that counts for the columns, which leaves out captions, headings, and labels.
LINE_CHARACTERS = 30
# The part of the page width on each side of the middle that a line of one column stays out of.
GUTTER = 0.01
# The most lines across the middle of a page in two columns, and the fewest in one column, as parts of its lines.
ACROSS_IN_TWO, ACROSS_IN_ONE = 0.15, 0.6
# The fewest lines of the emptier half of a page in two columns, as a part of its lines.
EMPTIER_HALF = 0.25
READ_ERRORS = (OSError, RuntimeError, ValueError, pymupdf.mupdf.FzErrorBase)
# The main-text fonts that tell the templates apart: acmart sets the Libertine fonts, and IEEEtran a Times clone.
STYLE_FONTS = {"ACM": ("LinLibertine", "LinBiolinum"), "IEEE": fonts.TEMPLATE_FONTS["IEEE"]}
SIZE_NAMES = {(792, 612): "US Letter", (842, 595): "A4"}


@dataclass(frozen=True)
class PaperFormat:
    """The format of one paper, with None for each value that its PDF does not show."""

    style: str | None = None
    paper_size: tuple[float, float] | None = None
    columns: int | None = None


def sample(papers: list) -> list:
    """Return at most SAMPLE papers, spread evenly over the batch."""
    return papers[::math.ceil(len(papers) / SAMPLE)] if papers else []


def read(pdf: Path) -> PaperFormat:
    """Return the style, the paper size, and the columns that a PDF shows on its first pages."""
    try:
        with pymupdf.open(pdf) as document:
            if document.needs_pass or not document.page_count:
                return PaperFormat()
            pages = [document[number] for number in range(document.page_count)][1:1 + PAGES] or [document[0]]
            lines = [[_line(line) for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]
                      for line in block.get("lines", ())] for page in pages]
            sizes = Counter((round(page.rect.height), round(page.rect.width)) for page in pages)
            return PaperFormat(_style(lines), tuple(map(float, sizes.most_common(1)[0][0])),
                               _columns(lines, [page.rect for page in pages]))
    except READ_ERRORS:
        return PaperFormat()


def majority(formats: list[PaperFormat], names: tuple[str, ...]) -> dict[str, object]:
    """Return the value of each named rule that enough of the readable papers agree on.

    A readable paper without a value, such as one in the fonts of no known template, counts against the value of
    the others."""
    readable = [paper for paper in formats if paper.paper_size is not None]
    rules = {}
    for name in names:
        values = [getattr(paper, name) for paper in readable if getattr(paper, name) is not None]
        if values:
            value, count = Counter(values).most_common(1)[0]
            if count >= AGREEMENT * len(readable):
                rules[name] = value
    return rules


def describe(rules: dict[str, object], names: tuple[str, ...], papers: int) -> str:
    """Return one sentence on the rules that the batch gave and on the ones that it left open."""
    words = {"style": lambda value: f"the {value} style",
             "paper_size": lambda value: SIZE_NAMES.get((int(value[0]), int(value[1])),
                                                        f"{value[0]:g} x {value[1]:g} pt") + " pages",
             "columns": lambda value: "one column" if value == 1 else f"{value} columns"}
    found = [words[name](rules[name]) for name in names if name in rules]
    open_rules = [name.replace("_", " ") for name in names if name not in rules]
    parts = []
    if found:
        who = "The one paper read for the format uses" if papers == 1 else (
            f"Most of the {papers} papers read for the format use")
        parts.append(f"{who} {_listed(found)}, which the format check takes as the rule.")
    if open_rules:
        gap = "The paper does not show its" if papers == 1 else "The papers do not agree on the"
        parts.append(f"{gap} {_listed(open_rules)}, which {'stays' if len(open_rules) == 1 else 'stay'} unchecked.")
    return " ".join(parts)


def _listed(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + (", and " if len(items) > 2 else " and ") + items[-1]


def _line(line: dict) -> tuple[float, float, int, list[tuple[str, float, int]]]:
    """Return the left and right edges of a line, its characters, and its spans by font, size, and characters."""
    spans = [(fonts.SUBSET_TAG.sub("", span["font"]), span["size"], len("".join(span["text"].split())))
             for span in line["spans"]]
    return line["bbox"][0], line["bbox"][2], sum(count for _font, _size, count in spans), spans


def _style(pages: list[list[tuple]]) -> str | None:
    """Return the template whose font holds most of the main text, or None for a font that names no template."""
    spans = [span for lines in pages for _left, _right, _count, line in lines for span in line]
    sizes = Counter()
    for _font, size, count in spans:
        sizes[round(size, 1)] += count
    if not sizes:
        return None
    # The body size is the one whose range holds the most text, as in the font check, since a paper may hold more
    # characters of a listing in one size than of its body text in two sizes that lie close.
    within = {size: sum(count for other, count in sizes.items() if abs(other - size) <= fonts.SIZE_RANGE)
              for size in sizes}
    body = max(within, key=lambda size: (within[size], sizes[size]))
    families = Counter()
    for font, size, count in spans:
        if abs(size - body) <= fonts.SIZE_RANGE:
            families[font.casefold().replace(" ", "")] += count
    by_style = Counter()
    for family, count in families.items():
        style = next((style for style, names in STYLE_FONTS.items()
                      if family.startswith(tuple(name.casefold() for name in names))), None)
        by_style[style] += count
    style, count = by_style.most_common(1)[0]
    return style if count > sum(by_style.values()) / 2 else None


def _columns(pages: list[list[tuple]], rects: list[pymupdf.Rect]) -> int | None:
    """Return 1 or 2 for the columns of the text, or None where the lines show neither clearly."""
    across = left = right = 0
    for lines, rect in zip(pages, rects):
        middle, gutter = (rect.x0 + rect.x1) / 2, rect.width * GUTTER
        for start, end, count, _spans in lines:
            if count < LINE_CHARACTERS:
                continue
            if start < middle - gutter and end > middle + gutter:
                across += 1
            elif end <= middle + gutter:
                left += 1
            else:
                right += 1
    total = across + left + right
    if not total:
        return None
    if across >= ACROSS_IN_ONE * total:
        return 1
    if across <= ACROSS_IN_TWO * total and min(left, right) >= EMPTIER_HALF * total:
        return 2
    return None
