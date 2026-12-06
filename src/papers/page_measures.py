"""Page layout measures of a PDF on PyMuPDF, a port of banal, the format analyzer of HotCRP.

banal (external/hotcrp/banal, by Geoffrey M. Voelker and Eddie Kohler) is free software under the GNU GPL version 2 or
later. This port rebuilds the text runs of pdftohtml -xml from the text trace of MuPDF and returns the report of banal.
"""

from __future__ import annotations

import itertools
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf
from pymupdf import mupdf

READ_ERRORS = (RuntimeError, ValueError, OSError, mupdf.FzErrorBase)


class UnreadablePdf(RuntimeError):
    """MuPDF could not read the pages of a PDF."""

# banal runs pdftohtml at zoom 3 and counts in decipoints, 10 per point.
ZOOM = 3
SCALE = 10 / ZOOM
# banal adds 1 to the font size of pdftohtml, so that 10 pt reads as 10.3.
FONT_SIZE_COMPENSATION = 1
INCH = 720
MIN_CHARACTERS = 800
GRID = 4
# pdftohtml breaks a string where the next character stands further away than this share of the string height.
WORD_BREAK = 0.1
# MuPDF rounds the glyph widths of a PDF to thousandths of an em, which poppler keeps as written.
WIDTH_ROUNDING = 0.001
BASELINE_SHIFT = 0.01
MAX_ASCENT = 1.05
MIN_DESCENT = -0.4
DEFAULT_ASCENT = 0.95
DEFAULT_DESCENT = -0.35
DEFAULT_FAMILY = "Times"
# banal skips text this light, such as a watermark, and keeps the light gray of code listings.
LIGHT_TEXT = 220
FILLED, STROKED, INVISIBLE = 0, 1, 3
STYLE_SUFFIXES = ("-Regular", "-Bold", "-BoldOblique", "-BoldItalic", "-Oblique", "-Italic", "-Roman")
REFERENCE = re.compile(r"(\d+) 0 R")
# The ascent and descent of the standard fonts that poppler uses when a PDF does not embed them, by their names.
BASE14 = {
    re.compile(r"Courier(?:New(?:PS)?)?(?:[-,](?:Bold|Italic|Oblique|BoldItalic|BoldOblique))?(?:MT)?"): (0.629, -0.157),
    re.compile(r"(?:Arial|Helvetica)(?:[-,](?:Bold|Italic|Oblique|BoldItalic|BoldOblique))?(?:MT)?"): (0.718, -0.207),
    re.compile(r"Times(?:NewRoman(?:PS)?)?(?:MT)?(?:[-,](?:Roman|Bold|Italic|BoldItalic))?(?:MT)?"): (0.683, -0.217),
    re.compile(r"Symbol(?:MT)?(?:,(?:Bold|Italic|BoldItalic))?"): (1.010, -0.293),
    re.compile(r"ZapfDingbats"): (0.820, -0.143),
}
NUMBER = re.compile(r"[- ,.:/0-9]*")
DIGIT = re.compile(r"\d")
CITATION = re.compile(r"\[[\s\d,-]+\]")
TRAILING_HYPHEN = re.compile(r"([\w()\[\]{}\x80-\xff]+)-\Z")
WORD = re.compile(r"[\w\x80-\xff][\w\[\]{},.\x80-\xff]+(?:\(s\))?")
HEADING_START = re.compile(r"[\dABCDEFGHIRVX]")
HEADING = re.compile(
    r"(?:(?:X*(?:I?[XV]|V?I+))\.? +[^,;()]*|\d\d?\d?(?:\.\d+)*\.? +[A-Za-z_][^,;()]*|"
    r"[ABCDEFGHJKLM](?:\.\d+)*\.? +[A-Z_][^,;()]*|"
    r"(?i:Abstract|Acknowledge?ments?|Contents|References?|Bibliography|Introduction|Appendices|"
    r"Appendix(?:es)?[^,;()]*))\Z")
REFERENCES_HEADING = re.compile(r"(?:References?|Bibliography)\Z", re.IGNORECASE)
TRAILING_SPACE = re.compile(r"\s+\Z")
ARABIC_NUMBER = re.compile(r"(\d+)((?:\.\d+)*)")
ROMAN_NUMBER = re.compile(r"(X*)(I[VX]|I+|VI*|)((?:\.\d+)*)")
BACK_MATTER = re.compile(r"(?:[\dIVX]+\.? *|[ABCDE]\.? *|)(?:Acknowledge?ments?|References?|Bibliography|"
                         r"\AAppendices|\AAppendix(?:es)?)\Z", re.IGNORECASE)
CONCLUSION = re.compile(r"[\dIVX]+\.? *Conclusions?(?: and future work|)\Z", re.IGNORECASE)
APPENDIX_SECTION = re.compile(r"(Appendix\s* |)((?:[A-M]|\d+)(?:\.\d+)*)\.?\s+(Appendices\Z|Appendix(?:es|)\Z|)(.*)\Z",
                              re.IGNORECASE)
APPENDIX = re.compile(r"Appendix", re.IGNORECASE)
NUMBERED_SECTION = re.compile(r"[\dIVX]+[. ]")
SINGLE_LETTER = re.compile(r"[A-Z]")
LEADING_NUMBER = re.compile(r"\s*[-+]?(?:\d+\.?\d*|\.\d+)")


@dataclass
class Run:
    """One text element of pdftohtml -xml, in its units of 3 per point."""

    top: float
    left: float
    width: float
    height: float
    size: int
    color: tuple[int, int, int]
    opacity: float
    content: str


@dataclass
class _Font:
    family: str = DEFAULT_FAMILY
    ascent: float = DEFAULT_ASCENT
    descent: float = DEFAULT_DESCENT
    scale: float = 1.0
    first: int = 0
    widths: list[float] = field(default_factory=list)


@dataclass
class _String:
    xmin: float
    xmax: float
    ymin: float
    ymax: float
    font: tuple
    size: int
    color: tuple[int, int, int]
    opacity: float
    chars: list[str]


@dataclass
class _Text:
    t: float
    l: float
    w: float
    h: float
    sz: int
    content: str
    num: bool
    is_references: bool = False
    heading1: bool = False
    coll: float = 0
    colr: float = 0


@dataclass
class _Page:
    num: int
    width: float
    height: float
    ncols: int | None = None
    colpos: list[float] = field(default_factory=list)
    textbb: tuple[float, float, float, float] | None = None
    nchars: int | None = None
    nwords: int | None = None
    bodyfontsize: int | None = None
    reffontsize: int | None = None
    lead_pt: float | None = None
    lowest_number: float = 0
    headings: list[str] = field(default_factory=list)
    heading_texts: list[_Text] = field(default_factory=list)
    heading1: bool = False
    max_heading_fontsize: int = 0
    first_section: int | None = None
    type: str = "body"


def report(pdf: Path) -> dict:
    """Return the layout report that banal -json -pagenum gives for a PDF, or raise UnreadablePdf."""
    try:
        document = pymupdf.open(pdf)
    except READ_ERRORS as exc:
        raise UnreadablePdf("MuPDF cannot open the PDF.") from exc
    with document:
        if document.needs_pass:
            raise UnreadablePdf("The PDF needs a password.")
        if not document.page_count:
            raise UnreadablePdf("MuPDF read no pages of the PDF.")
        analysis = _Analysis()
        for page in document:
            width, height, runs = page_runs(page)
            analysis.add_page(width, height, runs)
    return analysis.report()


def page_runs(page: pymupdf.Page) -> tuple[int, int, list[Run]]:
    """Return the page width, the page height, and the text runs of a page as pdftohtml -xml gives them."""
    if page.cropbox != page.mediabox:
        # pdftohtml measures from the media box, MuPDF from the crop box.
        try:
            page.set_cropbox(page.mediabox)
        except READ_ERRORS:
            pass
    width, height = int(page.rect.width * ZOOM), int(page.rect.height * ZOOM)
    try:
        rotation = page.rotation_matrix if page.rotation else None
        trace = page.get_texttrace()
        spans = _span_measures(page)
        fonts = _fonts(page)
    except READ_ERRORS:
        return width, height, []
    if len(spans) != len(trace):
        spans = [(span["font"], span["size"], []) for span in trace]
    return width, height, [_run(string) for string in _coalesce(_strings(trace, spans, fonts, rotation))]


class _SpanDevice(mupdf.FzDevice2):
    """A MuPDF device that records the font name, the vertical font size, and the glyphs of each text span.

    The text trace drops the subset tag of the font name, measures the size along the line, which the font expansion
    of microtype stretches, and rounds the widths of the glyphs to thousandths of an em. poppler keeps all three.
    """

    def __init__(self) -> None:
        super().__init__()
        self.use_virtual_fill_text()
        self.use_virtual_stroke_text()
        self.use_virtual_ignore_text()
        self.spans: list[tuple[str, float, list]] = []

    def _add(self, text, ctm) -> None:
        span = text.head
        while span:
            trm = span.trm
            items = mupdf.FzTextSpan(span).items
            glyphs = [items(i) for i in range(span.len)]
            self.spans.append((mupdf.ll_fz_font_name(span.font),
                               math.hypot(trm.c * ctm.a + trm.d * ctm.c, trm.c * ctm.b + trm.d * ctm.d),
                               [(glyph.cid, glyph.adv) for glyph in glyphs]))
            span = span.next

    def fill_text(self, ctx, text, ctm, *args) -> None:
        self._add(text, ctm)

    def stroke_text(self, ctx, text, stroke, ctm, *args) -> None:
        self._add(text, ctm)

    def ignore_text(self, ctx, text, ctm) -> None:
        self._add(text, ctm)


def _span_measures(page: pymupdf.Page) -> list[tuple[str, float, list]]:
    device = _SpanDevice()
    mupdf.fz_run_page(page.this, device, mupdf.FzMatrix(), mupdf.FzCookie())
    mupdf.fz_close_device(device)
    return device.spans


def _fonts(page: pymupdf.Page) -> dict[str, _Font]:
    """Map the names of the fonts of a page to the metrics that poppler reads from the PDF."""
    fonts = {}
    document = page.parent
    for xref, extension, kind, base, *_ in page.get_fonts():
        name = base or f"Type3 ({xref} 0 R)"
        if name in fonts:
            continue
        builtin = next((value for family, value in BASE14.items() if family.fullmatch(base.replace(" ", ""))), None)
        font = _Font(_family(base or DEFAULT_FAMILY), *(builtin or (DEFAULT_ASCENT, DEFAULT_DESCENT)))
        fonts[name] = font
        if kind == "Type3":
            font.scale = _type3_scale(document, xref)
        elif kind != "Type0":
            font.first = int(_number(document.xref_get_key(xref, "FirstChar")) or 0)
            font.widths = _array(document, xref, "Widths")
        if builtin and extension == "n/a":
            continue
        source = xref
        if kind == "Type0":
            entry_kind, entry = document.xref_get_key(xref, "DescendantFonts")
            if entry_kind == "xref":
                entry = document.xref_object(int(entry.split()[0]), compressed=True)
            descendant = REFERENCE.search(entry)
            source = int(descendant.group(1)) if descendant else xref
            # MuPDF names a composite font after its descendant, poppler after the font itself.
            fonts.setdefault(document.xref_get_key(source, "BaseFont")[1].lstrip("/"), font)
        value = _number(document.xref_get_key(source, "FontDescriptor/Ascent"))
        if value and abs(value) < 3000:
            font.ascent = abs(value) / 1000
        value = _number(document.xref_get_key(source, "FontDescriptor/Descent"))
        if value and abs(value) < 3000:
            font.descent = -abs(value) / 1000
    return fonts


def _type3_scale(document: pymupdf.Document, xref: int) -> float:
    """Return the factor by which poppler scales the size of a Type 3 font, the height of its box in text space."""
    box = _array(document, xref, "FontBBox")
    matrix = _array(document, xref, "FontMatrix")
    if len(box) == 4 and len(matrix) == 6 and (box[3] - box[1]) * matrix[3] > 0:
        return (box[3] - box[1]) * matrix[3]
    if len(matrix) == 6 and matrix[0]:
        return abs(matrix[3] / matrix[0])
    return 1.0


def _array(document: pymupdf.Document, xref: int, key: str) -> list[float]:
    kind, value = document.xref_get_key(xref, key)
    if kind == "xref":
        value = document.xref_object(int(value.split()[0]), compressed=True)
    elif kind != "array":
        return []
    try:
        return [float(item) for item in value.strip("[] \n").split()]
    except ValueError:
        return []


def _number(entry: tuple[str, str]) -> float | None:
    kind, value = entry
    if kind not in ("int", "float"):
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _strings(trace: list[dict], spans: list[tuple[str, float, list]], fonts: dict[str, _Font],
             rotation: pymupdf.Matrix | None) -> list[_String]:
    """Build the strings of poppler's HtmlPage from the characters of the text trace, in the order of drawing.

    poppler starts a string at each text operator and where a character stands apart from the one before it. The
    trace merges the operators of one font, therefore a string here also ends where the baseline moves.
    """
    strings = []
    filled = None
    drift, baseline = 0.0, None
    for span, (name, vertical, glyphs) in zip(trace, spans):
        kind = span["type"]
        if kind == INVISIBLE or (kind == STROKED and span["chars"] == filled):
            continue
        if kind == FILLED:
            filled = span["chars"]
        metrics = fonts.get(name) or _Font()
        ascent, descent = min(metrics.ascent, MAX_ASCENT), max(metrics.descent, MIN_DESCENT)
        size = vertical * ZOOM * metrics.scale
        color = tuple(int(int(component * 65535) / 65535 * 255) for component in span["color"])
        opacity = int(span["opacity"] * 255.999) / 255
        font = (metrics.family if name in fonts else _family(name), int(size + 0.5), color, opacity)
        dx, dy = span["dir"]
        if rotation:
            dx, dy = pymupdf.Point(dx, dy) * rotation - pymupdf.Point(0, 0) * rotation
        if len(glyphs) != len(span["chars"]):
            glyphs = [None] * len(span["chars"])
        current = None
        start_x = start_y = 0.0
        for (ucs, gid, (x, y), (x0, y0, x1, y1)), glyph in zip(span["chars"], glyphs):
            if current is not None and gid < 0:
                # The further characters of a ligature, such as the i of fi, stand inside the glyph.
                current.chars.append(chr(ucs))
                continue
            if rotation:
                x, y = pymupdf.Point(x, y) * rotation
                x0, y0, x1, y1 = pymupdf.Rect(x0, y0, x1, y1) * rotation
            x, y = x * ZOOM, y * ZOOM
            if baseline is None or abs(y - baseline) > BASELINE_SHIFT:
                drift, baseline = 0.0, y
            x += drift
            if glyph is None:
                advance = ((x1 - x0) * abs(dx) + (y1 - y0) * abs(dy)) * ZOOM * dx
            else:
                code, width = glyph
                # A width of the PDF replaces the rounded one of MuPDF only where the two agree.
                if 0 <= code - metrics.first < len(metrics.widths) and \
                        abs(metrics.widths[code - metrics.first] / 1000 - width) <= WIDTH_ROUNDING:
                    # MuPDF also moves to the next glyph by the rounded width, so the difference adds up along a line.
                    drift += (metrics.widths[code - metrics.first] / 1000 - width) * span["size"] * ZOOM * dx
                    width = metrics.widths[code - metrics.first] / 1000
                advance = width * span["size"] * ZOOM * dx
            if current is None or abs(x - current.xmax) > WORD_BREAK * (current.ymax - current.ymin) or \
                    abs((x - start_x) * dy - (y - start_y) * dx) > 0.01 * size:
                top, bottom = y - ascent * size, y - descent * size
                if top == bottom:
                    top, bottom = y, y + 1
                current = _String(x, x, top, bottom, font, font[1], color, opacity, [])
                start_x, start_y = x, y
                strings.append(current)
            current.chars.append(chr(ucs))
            current.xmax = x + advance
    return strings


def _family(name: str) -> str:
    for suffix in STYLE_SUFFIXES:
        position = name.rfind(suffix)
        if position >= 0:
            return name[:position]
    return name


def _coalesce(strings: list[_String]) -> list[_String]:
    """Join strings on one line in the same font, as poppler's HtmlPage::coalesce does for XML output."""
    if not strings:
        return []
    joined = []
    first = strings[0]
    for second in strings[1:]:
        space = first.ymax - first.ymin
        gap = second.xmin - first.xmax
        if first.ymin <= second.ymin <= first.ymax:
            overlap = first.ymax - second.ymin
        elif first.ymin <= second.ymax <= first.ymax:
            overlap = second.ymax - first.ymin
        else:
            overlap = 0
        if overlap > 0.5 * space and -0.5 * space < gap < space and first.font == second.font:
            if gap > WORD_BREAK * space:
                first.chars.append(" ")
            first.chars.extend(second.chars)
            first.xmax = max(first.xmax, second.xmax)
            first.ymax = max(first.ymax, second.ymax)
        else:
            joined.append(first)
            first = second
    joined.append(first)
    return joined


def _run(string: _String) -> Run:
    """Return the text element that pdftohtml writes for a string, with its coordinates printed to six decimals."""
    content = "".join(" " if char == "\t" else char for char in string.chars if char >= " " or char == "\t")
    return Run(_printed(string.ymin), _printed(string.xmin), _printed(string.xmax - string.xmin),
               _printed(string.ymax - string.ymin), string.size, string.color, string.opacity, content)


def _printed(value: float) -> float:
    return float(f"{value:f}")


def _rpdf(value: float) -> float:
    return int(value * SCALE * 8 + 0.5) / 8


def _rpdffont(size: int) -> int:
    return int((size + FONT_SIZE_COMPENSATION) * SCALE + 0.5)


def _light(color: tuple[int, int, int], opacity: float) -> bool:
    """Tell whether banal skips text of this color as a watermark."""
    if color == (0, 0, 0) and opacity >= 1:
        return False
    if 0 <= opacity < 1:
        color = tuple(component + (255 - component) * (1 - opacity) for component in color)
    return (min(color) + max(color)) / 2 >= LIGHT_TEXT


def _mode(counts: dict) -> float | None:
    """Return the most common key, the smallest among ties, as banal's modevalkey does."""
    if not counts:
        return None
    return max(counts.items(), key=lambda item: (item[1], -item[0]))[0]


def _perl_true(value) -> bool:
    return value not in (None, "", "0", 0)


def _perl_number(value: str) -> float:
    match = LEADING_NUMBER.match(value)
    return float(match.group()) if match else 0.0


def _overlap(a: float, da: float, b: float, db: float) -> bool:
    return (b <= a + da <= b + db) or (a <= b + db <= a + da)


def _bodyfontsize(alens: Counter, tlens: Counter) -> int:
    """Return the size with the most characters, preferring the text that is not page numbers (banal bodyfontsize)."""
    asize = _mode(alens) or 0
    tsize = _mode(tlens) or 0
    if tsize and (not asize or alens[asize] < 0.6 * tlens[tsize]):
        asize = tsize
    return asize


def _account(text: _Text, alens: Counter, tlens: Counter) -> None:
    length = len(text.content) + 1
    alens[text.sz] += length
    if not text.num:
        tlens[text.sz] += length


class _ExtentMap:
    """Rows of a page with the merged extents of the text in each row, banal's xmap."""

    def __init__(self, length: float, row: float, snap: float) -> None:
        self.row = row
        self.snap = snap
        self.rows: list[list[float]] = [[] for _ in range(math.ceil(length / row))]

    def empty_copy(self) -> _ExtentMap:
        copy = _ExtentMap(0, self.row, self.snap)
        copy.rows = [[] for _ in self.rows]
        return copy

    def add(self, top: float, left: float, width: float, height: float) -> None:
        first = max(0, math.floor(top / self.row))
        last = min(len(self.rows), math.ceil((top + height) / self.row))
        right = left + width
        for z in self.rows[first:last]:
            i = 0
            while i < len(z) and z[i + 1] < left - self.snap:
                i += 2
            j = i
            while j < len(z) and z[j] <= right + self.snap:
                j += 2
            if j > i + 2:
                del z[i + 1:i + 1 + j - i - 2]
            if j == i and (i == len(z) or right < z[i]):
                z[i:i] = [left, right]
            else:
                z[i] = min(z[i], left)
                z[i + 1] = max(z[i + 1], right)

    def close_gaps(self) -> _ExtentMap:
        """Join the extents of a row whose gap the rows above or below cover (banal xmap_close_gaps)."""
        closed = self.empty_copy()
        count = len(self.rows)
        for t, z in enumerate(closed.rows):
            z.extend(self.rows[t])
            pz = [] if t == 0 else self.rows[t - 1]
            nz = [] if t == count - 1 else self.rows[t + 1]
            pi = ni = 0
            if not z:
                continue
            ll, lr = z[0], z[1]
            i = 2
            while i < len(z):
                rl, rr = z[i], z[i + 1]
                while pi < len(pz) and pz[pi + 1] < rl:
                    pi += 2
                while ni < len(nz) and nz[ni + 1] < rl:
                    ni += 2
                if ((pi < len(pz) or ni < len(nz)) and (pi == len(pz) or pz[pi] < lr)
                        and (ni == len(nz) or nz[ni] < lr)) or (rl - rr) * 2.5 > min(lr - ll, rr - rl):
                    del z[i - 1:i + 1]
                    lr = rr
                else:
                    i += 2
                    ll, lr = rl, rr
        return closed

    def strip_overlap(self, left: float, right: float) -> _ExtentMap:
        stripped = self.empty_copy()
        for z, kept in zip(self.rows, stripped.rows):
            i = 0
            while i < len(z) and z[i + 1] < left:
                kept.extend(z[i:i + 2])
                i += 2
            while i < len(z) and z[i] < right:
                i += 2
            kept.extend(z[i:])
        return stripped

    def count_nonempty(self) -> int:
        return sum(1 for z in self.rows if z)

    def bounds(self, fraction: float) -> tuple[float, float]:
        """Return the low and high edges that all but a fraction of the rows reach (banal xmap_find_bounds)."""
        lows = sorted(z[0] for z in self.rows if z)
        highs = sorted(z[-1] for z in self.rows if z)
        skip = math.floor(fraction * len(lows))
        if not lows or skip >= len(lows):
            return 0, 0
        return lows[skip], highs[len(highs) - 1 - skip]

    def mode_columns(self) -> list[float]:
        """Return the column edges of the most common number of extents per row (banal calc_xmap_mode_columns)."""
        counts = Counter(len(z) for z in self.rows if z)
        width = _mode(counts)
        if width is None:
            return []
        colpos = [Counter() for _ in range(width)]
        for z in self.rows:
            if len(z) == width:
                for i in range(0, width, 2):
                    colpos[i][z[i]] += 1
        modes = []
        for i in range(0, width, 2):
            modes += [_mode(colpos[i]), 0]
        for z in self.rows:
            if len(z) == width:
                for i in range(0, width, 2):
                    if z[i + 1] > modes[i]:
                        colpos[i + 1][z[i + 1]] += 1
        for i in range(1, width, 2):
            modes[i] = _mode(colpos[i]) or 0
        columns = []
        for i in range(0, width, 2):
            l1, r1 = modes[i], modes[i + 1]
            overlap = min(INCH * 0.75, r1 - l1 - INCH / 8)
            left, right, n = l1, r1, 0
            for z in self.rows:
                if len(z) == width:
                    l2, r2 = z[i], z[i + 1]
                    if min(r1, r2) - max(l1, l2) >= overlap:
                        if colpos[i].get(l2, 0) > 3:
                            left = min(left, l2)
                        if colpos[i + 1].get(r2, 0) > 3:
                            right = max(right, r2)
                        n += 1
            if n >= 3:
                columns += [left, right]
        return columns


class _Analysis:
    """The state of banal over the pages of one PDF and its report."""

    def __init__(self) -> None:
        self.pages: list[_Page] = []
        self.bodyfont_counts: Counter = Counter()
        self.bodyfontsize: int | None = None
        self.lead_counts: Counter = Counter()
        self.lead_pt: float | None = None
        self.in_references = False
        self.max_section = 0
        self.max_numeric_heading = 0
        self.headings: set[str] = set()
        self.recent_colpos: list[float] = []
        self.alternate_colpos: list[float] = []
        self.ncols = 0

    def add_page(self, width: int, height: int, runs: list[Run]) -> None:
        """Measure one page from its runs and merge it into the document (banal parse_p2h_page and merge_page)."""
        page = _Page(len(self.pages) + 1, _rpdf(width), _rpdf(height))
        if runs:
            self._measure(page, runs)
        self.pages.append(page)
        if page.bodyfontsize is not None:
            self.bodyfont_counts[page.bodyfontsize] += 1
            self.bodyfontsize = _mode(self.bodyfont_counts)
        if page.lead_pt is not None:
            self.lead_counts[page.lead_pt] += 1
            self.lead_pt = _mode(self.lead_counts)

    def _texts(self, page: _Page, runs: list[Run]) -> list[_Text]:
        texts = []
        for run in runs:
            top, left = _rpdf(run.top), _rpdf(run.left)
            bottom, right = top + _rpdf(run.height), left + _rpdf(run.width)
            left, top = max(left, 0), max(top, 0)
            right, bottom = min(right, page.width), min(bottom, page.height)
            if top >= bottom or left >= right or _light(run.color, run.opacity):
                continue
            number = len(run.content) <= 5 and NUMBER.fullmatch(run.content) is not None
            texts.append(_Text(top, left, right - left, bottom - top, _rpdffont(run.size), run.content, number))
        return texts

    def _measure(self, page: _Page, runs: list[Run]) -> None:
        """Measure columns, text region, headings, fonts, leading, characters, and words (banal parse_p2h_text)."""
        texts = self._texts(page, runs)
        alens, tlens = Counter(), Counter()
        for text in texts:
            _account(text, alens, tlens)
            if text.num and DIGIT.search(text.content):
                page.lowest_number = max(page.lowest_number, text.t + text.h)
        bodyfontsize = _bodyfontsize(alens, tlens)
        numfontsize = max(bodyfontsize, self.bodyfontsize or 0) if self.bodyfontsize is not None else bodyfontsize
        xmap = _ExtentMap(page.height, INCH / 4, INCH / 16)
        ymap = _ExtentMap(page.width, INCH / 4, INCH / 16)
        for text in texts:
            if not text.num or text.sz > numfontsize:
                xmap.add(text.t, text.l, text.w, text.h)
                ymap.add(text.l, text.t, text.h, text.w)
        self._columns(page, xmap)
        left, right = xmap.bounds(0.1)
        top, bottom = ymap.bounds(0.1)
        page.textbb = (top, left, right - left, bottom - top)
        if left < right and page.ncols == 0:
            page.colpos = [left, right]
        self._headings(page, texts, bodyfontsize)
        reffontsize = None
        if page.heading_texts:
            was_inref = inref = self.in_references
            refhead = unrefhead = None
            for text in page.heading_texts:
                if text.is_references:
                    inref = True
                    refhead = text
                elif inref:
                    inref = False
                    unrefhead = text
            self.in_references = inref
            if refhead and refhead.heading1:
                was_inref = True
            if unrefhead and unrefhead.heading1:
                was_inref = False
            if (refhead and not was_inref) or (unrefhead and was_inref):
                bodyfontsize, reffontsize = _split_reference_font(texts, refhead, unrefhead)
            elif was_inref:
                reffontsize, bodyfontsize = bodyfontsize, None
        elif self.in_references:
            reffontsize, bodyfontsize = bodyfontsize, None
        if bodyfontsize:
            page.bodyfontsize = bodyfontsize
        if reffontsize:
            page.reffontsize = reffontsize
        fontsize = bodyfontsize or reffontsize or 0
        page.lead_pt = _leading(page.colpos, texts, fontsize)
        page.nchars = sum(length for size, length in alens.items() if fontsize <= size <= 1.5 * fontsize)
        if bodyfontsize:
            page.nwords = _words(page.colpos, texts, bodyfontsize)

    def _columns(self, page: _Page, xmap: _ExtentMap) -> None:
        """Find the column edges of a page (banal calc_page_columns)."""
        remaining = xmap.close_gaps()
        columns: list[float] = []
        while True:
            found = remaining.mode_columns()
            if not found:
                break
            i = j = 0
            while j < len(found):
                if i == len(columns) or found[j] < columns[i]:
                    columns[i:i] = found[j:j + 2]
                    remaining = remaining.strip_overlap(found[j], found[j + 1])
                    j += 2
                else:
                    i += 2
            if remaining.count_nonempty() < len(remaining.rows) / 16:
                break
        page.ncols = len(columns) // 2
        page.colpos = columns
        if len(columns) == 4 and columns[2] - columns[1] <= INCH:
            self.recent_colpos = columns
            self.alternate_colpos = []
        else:
            self.alternate_colpos = self.recent_colpos

    def _headings(self, page: _Page, texts: list[_Text], bodyfontsize: int) -> None:
        """Find the section headings of a page (banal calc_page_headings)."""
        slack = INCH / 8
        top = page.textbb[0] + 0.075 * page.textbb[3]
        near_top = True
        in_refs_top = self.in_references
        min_section = max_section = self.max_section
        skipped = 0
        tpos = 0
        while tpos < len(texts):
            first = tpos
            text = texts[tpos]
            if text.sz < bodyfontsize or text.sz < slack:
                if in_refs_top and not text.num and text.t > top:
                    near_top = in_refs_top = False
                tpos += 1
                continue
            tt, th = text.t, text.h
            was_near_top = near_top
            if near_top and not text.num and tt + th > top:
                near_top = False
            content = text.content
            if not HEADING_START.match(content):
                tpos += 1
                skipped += 1
                continue
            tl, tr = text.l, text.l + text.w
            if skipped > 0 and _line_combine(texts[tpos - 1], tt, th, tl, tr, slack, False):
                tpos += 1
                skipped += 1
                continue
            skipped = 0
            tpos += 1
            while tpos < len(texts) and _line_combine(texts[tpos], tt, th, tl, tr, slack, True):
                if texts[tpos].l - tr > text.sz / 6:
                    content += " "
                content += texts[tpos].content
                tr = texts[tpos].l + texts[tpos].w
                tpos += 1
            small = text.sz <= bodyfontsize
            fit = 0
            if self.alternate_colpos:
                coll, colr, fit = _column_fit(tl, tr, slack, content, small, self.alternate_colpos)
            if not fit:
                coll, colr, fit = _column_fit(tl, tr, slack, content, small, page.colpos)
            if not fit:
                continue
            content = TRAILING_SPACE.sub("", content)
            if not HEADING.match(content) or content[-1:] in (".", ",", ":"):
                continue
            if small and _inside_paragraph(texts, first, tpos, coll, colr, tt, th, bodyfontsize):
                continue
            hnum, hstxt, hisnum = _heading_number(content)
            if hisnum:
                if hnum > 99 and 0 < self.max_numeric_heading < 20:
                    continue
                if hstxt in self.headings:
                    continue
                self.max_numeric_heading = max(self.max_numeric_heading, hnum)
                self.headings.add(hstxt)
            page.headings.append(content)
            text.coll, text.colr = coll, colr
            text.is_references = REFERENCES_HEADING.match(content) is not None
            if was_near_top:
                page.heading1 = text.heading1 = True
            page.heading_texts.append(text)
            page.max_heading_fontsize = max(page.max_heading_fontsize, text.sz)
            if hnum > 0 and hnum > min_section:
                page.first_section = hnum if page.first_section is None else min(page.first_section, hnum)
                max_section = max(max_section, hnum)
            if len(page.headings) == 1 and content.lower() == "contents":
                break
        self.max_section = max_section

    def _page_types(self) -> None:
        """Type each page as body, cover, appendix, bib, figure, or blank (banal calc_doc_page_types)."""
        saw_acks_refs = saw_conclusion = False
        saw_appendix: object = 0
        for page in self.pages:
            see_acks_refs, see_appendix = saw_acks_refs, saw_appendix
            is_first = page.heading1
            for heading in page.headings:
                appendix = APPENDIX_SECTION.match(heading)
                if BACK_MATTER.match(heading):
                    see_acks_refs = True
                    if is_first:
                        saw_acks_refs = True
                    see_appendix = 0
                elif CONCLUSION.match(heading):
                    saw_conclusion = True
                elif appendix and (see_acks_refs or saw_conclusion) and (
                        _version_compare(appendix.group(2), see_appendix) == 1
                        if _perl_true(see_appendix) and see_appendix != "yes"
                        else appendix.group(1) != "" or appendix.group(2)[:1] >= "A" or appendix.group(3) != ""):
                    see_appendix = appendix.group(2)
                    if saw_acks_refs or (is_first and (appendix.group(1) != "" or saw_conclusion
                                                       or appendix.group(3) != "")):
                        saw_appendix = see_appendix
                elif APPENDIX.match(heading):
                    see_appendix = "yes"
                    if saw_acks_refs or is_first:
                        saw_appendix = see_appendix
                elif (not _perl_true(see_appendix) or NUMBERED_SECTION.match(heading)) and (
                        not _perl_true(saw_appendix) or (page.bodyfontsize is not None
                                                         and page.max_heading_fontsize > page.bodyfontsize)):
                    see_acks_refs = saw_acks_refs = saw_conclusion = False
                    saw_appendix = 0
                is_first = False
            if not page.nchars:
                page.type = "blank"
            elif page.num == 1 and page.nchars < MIN_CHARACTERS:
                page.type = "cover"
            elif _perl_true(saw_appendix):
                page.type = "appendix"
            elif saw_acks_refs:
                page.type = "bib"
            elif page.nchars < MIN_CHARACTERS or page.ncols == 0:
                page.type = "figure"
            saw_acks_refs, saw_appendix = see_acks_refs, see_appendix

    def _document_columns(self) -> None:
        counts: Counter = Counter()
        first_page: dict[int, int] = {}
        for page in self.pages:
            if page.ncols:
                counts[page.ncols] += 1
                first_page.setdefault(page.ncols, page.num)
        if counts:
            self.ncols = max(counts, key=lambda ncols: (counts[ncols], -first_page[ncols]))

    def report(self) -> dict:
        """Return the report of banal -json -pagenum (banal report_json)."""
        self._page_types()
        self._document_columns()
        tallies = {key: Counter() for key in ("pw", "ph", "tw", "th", "mt", "ml", "mr", "mb")}
        measures = []
        nummargin = 10000
        words = 0
        for page in self.pages:
            words += page.nwords or 0
            pw, ph = math.floor(page.width / 10 + 0.5), math.floor(page.height / 10 + 0.5)
            measure = {"pw": pw, "ph": ph}
            if page.textbb is not None:
                top, left, width, height = page.textbb
                tl = math.floor(left / 10 / GRID) * GRID
                tt = math.floor(top / 10 / GRID) * GRID
                tr = math.ceil((left + width) / 10 / GRID) * GRID
                tb = math.ceil((top + height) / 10 / GRID) * GRID
                measure.update(mt=tt, ml=tl, mb=ph - tb, mr=pw - tr, tw=tr - tl, th=tb - tt)
                page_margin = math.floor(ph - page.lowest_number / 10)
                if page_margin < ph - tb:
                    nummargin = min(nummargin, page_margin)
            measures.append(measure)
            for key, value in measure.items():
                tallies[key][value] += 1
        modes = {key: _mode(counts) for key, counts in tallies.items()}
        papersize = [modes["ph"], modes["pw"]]
        margin = [modes["mt"], modes["mr"], modes["mb"], modes["ml"]] \
            if modes["mt"] is not None and modes["mr"] is not None else [0, 0, 0, 0]
        bodyfontsize = _g(self.bodyfontsize / 10) if self.bodyfontsize and self.bodyfontsize > 0 else None
        leading = _g(self.lead_pt) if bodyfontsize is not None else None
        result = {"papersize": papersize, "margin": margin, "bodyfontsize": bodyfontsize, "leading": leading,
                  "columns": self.ncols}
        if nummargin < 10000:
            result["nummargin"] = nummargin
        result["w"] = words
        result["pages"] = [self._page_report(page, measure, result) for page, measure in zip(self.pages, measures)]
        return result

    def _page_report(self, page: _Page, measure: dict, document: dict) -> dict:
        entry: dict = {"pageno": str(page.num)}
        size = [measure["ph"], measure["pw"]]
        if size != document["papersize"]:
            entry["papersize"] = size
        if page.type != "body":
            entry["type"] = page.type
        if page.type == "blank":
            return entry
        margin = [measure["mt"], measure["pw"] - (measure["ml"] + measure["tw"]),
                  measure["ph"] - (measure["mt"] + measure["th"]), measure["ml"]]
        if margin != document["margin"]:
            entry["margin"] = margin
        if page.bodyfontsize is not None and _g(page.bodyfontsize / 10) != document["bodyfontsize"]:
            entry["bodyfontsize"] = _g(page.bodyfontsize / 10)
        if page.reffontsize is not None and page.reffontsize != (self.bodyfontsize or 0):
            entry["reffontsize"] = _g(page.reffontsize / 10)
        if page.lead_pt and (document["leading"] is None or _g(page.lead_pt) != document["leading"]):
            entry["leading"] = _g(page.lead_pt)
        if page.ncols != document["columns"] and page.type not in ("figure", "appendix"):
            entry["columns"] = page.ncols
        entry["c"] = page.nchars
        if page.nwords:
            entry["w"] = page.nwords
        if page.headings:
            entry["headings"] = list(page.headings)
        if page.first_section is not None:
            entry["fs"] = page.first_section
        return entry


def _g(value: float) -> float | int:
    """Return a number as banal prints it with %g and JSON reads it back."""
    printed = float(f"{value:g}")
    return int(printed) if printed.is_integer() else printed


def _split_reference_font(texts: list[_Text], refhead: _Text | None, unrefhead: _Text | None) -> tuple[int, int]:
    """Return the body and reference font sizes of a page that the references start or end on."""
    text_alens, text_tlens, ref_alens, ref_tlens = Counter(), Counter(), Counter(), Counter()
    for text in texts:
        left, right, top, bottom = text.l, text.l + text.w, text.t, text.t + text.h
        if (refhead and (left < refhead.coll or right <= refhead.coll
                         or (left <= refhead.colr and bottom <= refhead.t))) \
                or (unrefhead and (left >= unrefhead.colr or (right >= unrefhead.coll and top >= unrefhead.t))):
            _account(text, text_alens, text_tlens)
        else:
            _account(text, ref_alens, ref_tlens)
    return _bodyfontsize(text_alens, text_tlens), _bodyfontsize(ref_alens, ref_tlens)


def _leading(colpos: list[float], texts: list[_Text], fontsize: int) -> float:
    """Return the most common distance between lines of a column (banal calc_page_leading)."""
    leads: Counter = Counter()
    rounded: Counter = Counter()
    for col in range(0, len(colpos), 2):
        x = math.floor(0.8 * colpos[col] + 0.2 * colpos[col + 1])
        ypos = sorted(text.t for text in texts if text.sz >= fontsize and text.l <= x <= text.l + text.w)
        for above, below in itertools.pairwise(ypos):
            lead = below - above
            if lead >= INCH / 16:
                leads[lead] += 1
                rounded[int(lead + 0.5)] += 1
    leads = leads or Counter({0: 1})
    rounded = rounded or Counter({0: 1})
    lead = _mode(leads)
    if rounded[_mode(rounded)] > leads[lead] * 1.75:
        lead = _mode(rounded)
    return int(lead / 10 * 10 + 0.5) / 10


def _words(colpos: list[float], texts: list[_Text], bodyfontsize: int) -> int:
    """Count the words of the body text before the references (banal calc_page_nwords)."""
    slack = INCH / 8
    smallest = bodyfontsize * 0.95
    words = 0
    prehyphen = None
    tpos = 0
    while tpos < len(texts):
        text = texts[tpos]
        if text.is_references:
            break
        if text.sz < smallest:
            tpos += 1
            continue
        content = (prehyphen or "") + text.content
        prehyphen = None
        right = text.l + text.w
        while tpos + 1 < len(texts):
            following = texts[tpos + 1]
            if not (right - slack <= following.l < right + 3 * slack and _overlap(text.t, text.h, following.t,
                                                                                following.h)):
                break
            if following.l - right > text.sz / 6:
                content += " "
            content += following.content
            right = following.l + following.w
            tpos += 1
        content = CITATION.sub("", content)
        if content.endswith("-"):
            edge = text.l + text.w
            i = 1
            while i < len(colpos) and colpos[i] + slack < edge:
                i += 2
            if i < len(colpos) and abs(edge - colpos[i]) < 2 * slack:
                match = TRAILING_HYPHEN.search(content)
                if match:
                    content = content[:match.start()]
                    prehyphen = match.group(1)
        words += len(WORD.findall(content))
        tpos += 1
    if prehyphen is not None:
        words += len(WORD.findall(prehyphen))
    return words


def _line_combine(text: _Text, tt: float, th: float, tl: float, tr: float, slack: float, isright: bool) -> bool:
    left, right = text.l, text.l + text.w
    if isright:
        return _overlap(tt, th, text.t, text.h) and tr - slack <= left < tr + 3 * slack
    return _overlap(tt, th, text.t, text.h) and right - slack <= tl < right + 3 * slack


def _column_fit(tl: float, tr: float, slack: float, content: str, small: bool,
                colpos: list[float]) -> tuple[float, float, int]:
    """Return the column that holds a line and whether the line stands left-aligned or centered in it."""
    colli = 0
    while colli < len(colpos) and colpos[colli] < tl - slack and colpos[colli + 1] < tr and (
            colli + 2 == len(colpos) or colpos[colli + 2] <= tr):
        colli += 2
    if colli == len(colpos):
        return 0, 0, 0
    colri = colli
    while colri + 3 < len(colpos) and colpos[colri + 2] <= tr and colpos[colri + 1] < colpos[colli] + INCH:
        colri += 2
    coll, colr = colpos[colli], colpos[colri + 1]
    if (coll < tl - 2 * slack and abs((tl - coll) - (colr - tr)) > INCH / 4
            and (len(content) != 10 or content.lower() != "references")) or (tr >= colr - slack and small):
        return coll, colr, 0
    return coll, colr, 1


def _inside_paragraph(texts: list[_Text], first: int, after: int, coll: float, colr: float, tt: float, th: float,
                      bodyfontsize: int) -> bool:
    """Tell whether a line in the body size has text right above it in its column, so it is no heading."""
    gaps = 0
    left, right = first - 1, after
    while left >= 0 or right < len(texts):
        if left >= 0:
            gaps |= _column_gap(texts[left], coll, colr, tt, th, bodyfontsize)
            left -= 1
        if right < len(texts):
            gaps |= _column_gap(texts[right], coll, colr, tt, th, bodyfontsize)
            right += 1
        if gaps & 2:
            return True
    return False


def _column_gap(text: _Text, coll: float, colr: float, tt: float, th: float, bodyfontsize: int) -> int:
    gap = 0
    if text.sz <= bodyfontsize and _overlap(coll, colr - coll, text.l, text.w):
        slack = text.sz * 0.5
        if text.t >= tt + th and text.t - (tt + th) < slack:
            gap |= 1
        if tt >= text.t + text.h and tt - (text.t + text.h) < slack:
            gap |= 2
    return gap


def _heading_number(content: str) -> tuple[int, str, bool]:
    """Return the section number of a heading, its full numbering, and whether it is in Arabic numerals."""
    arabic = ARABIC_NUMBER.match(content)
    if arabic:
        return int(arabic.group(1)), arabic.group(1) + arabic.group(2), True
    roman = ROMAN_NUMBER.match(content)
    if roman and (roman.group(1) or roman.group(2)):
        tens, units = roman.group(1), roman.group(2)
        number = len(tens) * 10
        if units == "IX":
            number += 9
        elif units == "IV":
            number += 4
        elif units[:1] == "V":
            number += 5 + len(units) - 1
        else:
            number += len(units)
        return number, tens + units + roman.group(3), False
    return 0, "0", False


def _version_compare(a: str, b: str) -> int:
    """Compare two appendix numbers, such as A.2 and B, as banal's version_compare does."""
    first, second = _perl_split(a), _perl_split(b)
    i = 0
    while i < len(first) and i < len(second):
        aletter = SINGLE_LETTER.fullmatch(first[i]) is not None
        bletter = SINGLE_LETTER.fullmatch(second[i]) is not None
        if aletter != bletter:
            if i == 0:
                if first[0][:1] == "A":
                    return 1
                if second[0][:1] == "A":
                    return -1
            return -100
        if (first[i] < second[i]) if aletter else _perl_number(first[i]) < _perl_number(second[i]):
            return -1
        if (first[i] > second[i]) if aletter else _perl_number(first[i]) > _perl_number(second[i]):
            return 1
        i += 1
    if i == 0:
        return -100
    if i >= len(first) and i < len(second):
        return -1
    if i < len(first) and i >= len(second):
        return 1
    return 0


def _perl_split(value: str) -> list[str]:
    parts = value.split(".")
    while parts and parts[-1] == "":
        parts.pop()
    return parts
