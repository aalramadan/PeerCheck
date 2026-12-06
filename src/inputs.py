"""Readers of the inputs of PeerCheck: the PDFs of a folder and the CSV files of submissions, people, and reviews."""

from __future__ import annotations

import codecs
import csv
import io
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from itertools import chain, repeat
from pathlib import Path

from peercheck.models import Person, Review
from peercheck.profile import Profile, paper_number

# Header names that EasyChair, HotCRP, and the SIGSOFT author CSV use for the same column.
HEADER_ALIASES = {
    "paper": ("paper", "submission", "submission #", "submission id", "paper id", "#", "id"),
    "first": ("first", "first name", "firstname", "given name", "given_name"),
    "last": ("last", "last name", "lastname", "family name", "family_name", "surname"),
    "email": ("email", "e-mail", "email address"),
    "affiliation": ("affiliation", "organization", "organisation", "institution"),
    "dblp": ("dblp", "dblp id", "dblp url", "dblp pid"),
}
# Optional columns, whose header may hold an alias among other words, such as Primary Email or Affiliations.
OPTIONAL_COLUMNS = ("email", "affiliation", "dblp")
# Review fields meant for the program committee only, which never go to the authors: confidential or private fields,
# and fields that name the committee before any author, such as Comments for PC but not Comments for authors and PC.
COMMITTEE_ONLY = re.compile(r"confidential|private|"
                            r"^(?:(?!authors?\b).)*\b(?:program committee|pc|chairs?|ac|area chair)\b", re.IGNORECASE)
# The fixed columns of a review file under the names of the HotCRP review export and their common other names, in
# any case; every other column is a field of the review form.
REVIEW_COLUMNS = {
    "paper": HEADER_ALIASES["paper"],
    "review": ("review", "review id", "review #", "review number", "review no.", "review ordinal"),
    "title": ("title", "paper title", "submission title"),
    "reviewername": ("reviewername", "reviewer", "reviewer name", "member name", "pc member"),
    "email": ("email", "reviewer email", "e-mail", "member email"),
}
# The share of the values of a field that are scores, at or above which the field counts as a score.
SCORE_SHARE = 0.95
# The words of a score without a number, such as Weak Accept or Borderline.
LABEL_SCORE = re.compile(r"(?:(?:strong|weak|clear|borderline)\s+)?(?:accept|reject)|borderline|neutral", re.IGNORECASE)
_NUMBER = r"[-+]?\d+(?:\.\d+)?"
# A score in the forms of the common exports: a number or one or two letters, such as -2, 3.5, or B, with an optional
# description, such as "3. Weak accept", "6: marginally above the acceptance threshold", "2 (accept)", or "3 good",
# or the words of a score. A short sentence, such as "No questions." or "2 questions remain.", stays text.
SCORE_VALUE = re.compile(
    rf"(?:[-+]?[0-9A-Za-z]{{1,2}}|{_NUMBER})(?:\. [^\n]{{0,60}})?"
    rf"|{_NUMBER}(?::\s*[^\n]{{1,250}}|\s*\([^\n()]{{1,60}}\)|\s+[A-Za-z][A-Za-z ,]{{0,40}})"
    rf"|{LABEL_SCORE.pattern}", re.IGNORECASE)
NUMBER_SCORE = re.compile(r"[-+]?[0-9]")
EXCEL_SUFFIXES = (".xlsx", ".xlsm", ".xls")
# A paper ID as a spreadsheet may write it, such as 7, #7, 7.0, or 1,234 and 1 234 with a thousands separator.
PAPER_ID = re.compile(r"#?(\d{1,3}(?:[,\s]\d{3})+|\d+)(?:\.0+)?")
DIGITS = re.compile(r"\d+")
# The names of the folder of the PDFs that win where several folders hold PDFs, such as beside the marked copies.
PDF_FOLDERS = ("submissions", "papers", "pdfs")


class InputError(ValueError):
    """An input file that is missing or lacks a required column."""


@dataclass
class PdfSet:
    """The PDFs of one folder by paper ID, with the IDs that PeerCheck gave and the names of a taken ID."""

    papers: dict[int, Path] = field(default_factory=dict)
    # The file name of each PDF whose name holds no paper number, by the ID that PeerCheck gave the PDF.
    numbered: dict[int, str] = field(default_factory=dict)
    duplicates: list[str] = field(default_factory=list)
    # The names in duplicates by the paper ID that they repeat.
    repeats: dict[int, list[str]] = field(default_factory=dict)


def find_pdfs(folder: Path, profile: Profile | None = None) -> PdfSet:
    """Give each PDF of a folder its paper ID, the number in its name, or the next free ID for a name without one.

    A folder that holds no PDF itself gives the PDFs of its subfolders, such as one folder per submission, or of its
    subfolder of a usual name alone, such as submissions beside the marked copies. Of the PDFs with one number, the
    one with the shortest name is the paper, since an appendix adds to the name."""
    if folder.is_file():
        raise InputError(f"{folder} is a file; give the folder that holds the PDFs")
    if not folder.is_dir():
        raise InputError(f"PDF folder not found: {folder}")
    # An absolute path keeps a name such as -paper2.pdf from reading as an option of an external tool.
    root = folder.resolve()
    names = pdf_names(root)
    if not names:
        packed = " Unpack its .zip file first." if any(root.glob("*.zip")) else ""
        raise InputError(f"no PDF found in {folder}.{packed}")
    pattern = profile.file_pattern if profile else None
    numbers = {name: paper_number(name, pattern) for name in names}
    # Only a folder whose names all follow another form than those of the submission systems gets its numbers by place.
    if not pattern and not any(number is not None for number in numbers.values()):
        numbers.update(_numbers_by_place(names))
    _stop_at_copies(folder, numbers)
    found = PdfSet()
    for name in sorted((name for name in names if numbers[name] is not None), key=lambda name: (len(name), name)):
        if numbers[name] in found.papers:
            found.duplicates.append(name)
            found.repeats.setdefault(numbers[name], []).append(name)
        else:
            found.papers[numbers[name]] = root / name
    unnumbered = [name for name in names if numbers[name] is None]
    for paper_id, name in enumerate(unnumbered, start=max(found.papers, default=0) + 1):
        found.papers[paper_id] = root / name
        found.numbered[paper_id] = name
    return found


def pdf_names(root: Path) -> list[str]:
    """Return the PDFs of a folder by name, or those of its subfolders by their path from the folder.

    Where a subfolder bears a usual name, such as submissions, only its PDFs count."""
    names = _names(root.iterdir(), root)
    if names:
        return names
    holders = pdf_holders(root)
    usual = [holder for holder in holders if holder.name.casefold() in PDF_FOLDERS]
    return sorted(name for holder in usual[:1] or holders for name in _names(holder.rglob("*"), root))


def pdf_holders(folder: Path) -> list[Path]:
    """Return the subfolders of a folder that hold PDFs, themselves or in their own subfolders."""
    return sorted(child for child in folder.iterdir()
                  if child.is_dir() and not child.name.startswith(".") and _names(child.rglob("*"), child))


def _names(paths, root: Path) -> list[str]:
    # A name that starts with a dot, such as a ._ file that macOS writes beside a copy, holds no paper.
    return sorted(path.relative_to(root).as_posix() for path in paths
                  if path.suffix.lower() == ".pdf" and path.is_file()
                  and not any(part.startswith(".") for part in path.relative_to(root).parts))


def _stop_at_copies(folder: Path, numbers: dict[str, int | None]) -> None:
    """Stop where two subfolders hold PDFs of one paper number, such as the submissions and their marked copies,
    since the run cannot tell which folder holds the papers to check."""
    places: dict[int, set[str]] = {}
    for name, number in numbers.items():
        if number is not None and "/" in name:
            places.setdefault(number, set()).add(name.split("/")[0])
    shared = sorted(set().union(*(tops for tops in places.values() if len(tops) > 1)))
    if shared:
        raise InputError(f"the folders {' and '.join(shared)} hold PDFs of the same paper numbers; name the one to "
                         f"check, such as --papers {folder / shared[0]}")


def _numbers_by_place(names: list[str]) -> dict[str, int]:
    """Return the paper number of each name as the one group of digits that differs between the names, such as 12
    in fse27-12.pdf beside fse27-13.pdf, or the only group of the names. Names of other forms give nothing."""
    groups = {name: DIGITS.findall(name[:-len(".pdf")]) for name in names}
    sizes = {len(found) for found in groups.values()}
    if len(sizes) != 1 or sizes == {0}:
        return {}
    size = sizes.pop()
    places = [place for place in range(size) if len({found[place] for found in groups.values()}) > 1] or (
        [0] if size == 1 else [])
    if len(places) != 1:
        return {}
    return {name: int(found[places[0]]) for name, found in groups.items()}


def read_rows(path: Path) -> list[dict[str, str]]:
    """Read a CSV file into rows keyed by lowercase header."""
    # The header is the first row that holds a value, since a blank row may stand above it.
    rows = [row for row in _csv_rows(_csv_file(path)) if any(row)]
    if not rows:
        return []
    header = [name.lower() for name in rows[0]]
    return [_keyed_row(header, row) for row in rows[1:]]


def read_submissions(path: Path, profile: Profile | None = None) -> dict[int, str]:
    """Return the title of each paper of a submissions file, keyed by the paper ID."""
    rows = read_rows(path)
    override = profile.id_column if profile else None
    id_key = id_column(rows, override)
    if rows and id_key is None:
        wanted = repr(override) if override else "of paper IDs, such as # or ID"
        raise InputError(f"{path.name} has no column {wanted}")
    titles = {}
    for row in rows:
        paper_id = _paper_id(row.get(id_key, ""))
        if paper_id is not None:
            titles[paper_id] = row.get("title", "")
    return titles


def read_people(path: Path, with_paper: bool) -> dict[int, list[Person]] | list[Person]:
    """Read authors keyed by paper ID, or a list of committee members, from a CSV file."""
    rows = read_rows(path)
    columns = _columns(rows, path, with_paper)
    lacking = [key for key in ("email", "affiliation") if key not in columns]
    if lacking:
        print(f"{path.name} has no {' or '.join(lacking)} column; the checks of these people run without it",
              file=sys.stderr)
    if with_paper:
        ids = [_paper_id(row.get(columns["paper"], "")) for row in rows]
        if None in ids:
            raise InputError(f"{path.name}: {ids.count(None)} of {len(ids)} rows have no paper ID in the column "
                             f"{columns['paper']!r}")
        authors: dict[int, list[Person]] = {}
        for paper_id, row in zip(ids, rows):
            authors.setdefault(paper_id, []).append(_person(row, columns))
        return authors
    return [_person(row, columns) for row in rows]


def read_reviews(path: Path) -> list[Review]:
    """Read the reviews of a CSV file, one review per row, in the form of the review export of HotCRP.

    The column of the paper numbers, such as paper or Submission #, is required. The review column (the review ID,
    such as A or 12A) is optional, and without it the reviews of each paper are lettered A, B, C in their order. The
    columns title, reviewername, and email, where the reviewer may be named, are optional. Every other column is a field
    of the review form. A field whose values are nearly all short scores, such as 3 or B, counts as a score. Any other
    field counts as text, and the text fields meant for the program committee stay out of the text for the authors.
    """
    if path.is_dir():
        raise InputError(f"{path} is a folder; --reviews takes the CSV file of the reviews")
    _csv_file(path)
    if path.suffix.lower() != ".csv":
        raise InputError(f"{path.name} is no CSV file; --reviews takes the CSV file of the reviews, whose columns the "
                         "README shows")
    lines = [line for line in _csv_rows(path) if any(line)]
    header = _review_header(lines)
    if lines and "paper" not in header:
        raise InputError(f"{path.name} has no column of paper numbers, such as paper or Submission #. Its columns are "
                         f"{', '.join(name for name in lines[0] if name)}.")
    rows = [_keyed_row(header, line) for line in lines[1:]]
    fields = [name for name in header if name and name not in REVIEW_COLUMNS]
    scores = [name for name in fields if _is_score(row[name] for row in rows)]
    letters: Counter[str] = Counter()
    reviews = []
    for number, row in enumerate(rows, start=1):
        letters[row["paper"]] += 1
        texts = {name: _clean(row[name]) for name in fields if name not in scores}
        reviews.append(Review(
            review_id=_review_id(row["paper"], row.get("review") or _letters(letters[row["paper"]]), number),
            paper_id=_paper_id(row["paper"]),
            title=row.get("title", ""),
            source=path.name,
            scores={name: row[name] for name in scores},
            fields=texts,
            author_text="\n\n".join(value for name, value in texts.items() if value and not COMMITTEE_ONLY.search(name)),
            reviewer=_named_person(row.get("reviewername", ""), row.get("email", "")),
        ))
    for name in scores:
        for review in reviews:
            if review.scores[name] and not SCORE_VALUE.fullmatch(review.scores[name]):
                print(f"{path.name}: The value of review {review.review_id} in the column {name} is no score, while "
                      "nearly all others are. It stays out of the review text.", file=sys.stderr)
    _report_merged_rows(path, reviews, len(header))
    if not any(review.author_text for review in reviews) and any(len(row.get("review", "").split()) > 1 for row in rows):
        print(f"{path.name}: the column review holds text, while it is meant for the review ID, such as A; put the "
              "text in a column of its own, such as Comments for authors", file=sys.stderr)
    return reviews


def _review_header(lines: list[list[str]]) -> list[str]:
    """Return the header of a review file with each fixed column under its HotCRP name and the fields as written."""
    names = lines[0] if lines else []
    lowered = [name.strip().lower() for name in names]
    header = list(names)
    taken: set[int] = set()
    for key, aliases in REVIEW_COLUMNS.items():
        places = [place for place, name in enumerate(lowered) if name in aliases and place not in taken]
        # A title column may be named Paper beside the column of the numbers, such as # in an export of EasyChair.
        places.sort(key=lambda place: (key == "paper" and sum(
            _paper_id(line[place] if place < len(line) else "") is None for line in lines[1:]),
            aliases.index(lowered[place])))
        if places:
            header[places[0]] = key
            taken.add(places[0])
    return header


def _is_score(values) -> bool:
    filled = [value for value in values if value]
    scores = [value for value in filled if SCORE_VALUE.fullmatch(value)]
    if not filled or len(scores) == len(filled):
        return bool(filled)
    # Beside a value of another form, only numbers and the words of a score count, since short answers such as No
    # also look like scores.
    return len(scores) >= SCORE_SHARE * len(filled) and all(
        NUMBER_SCORE.match(value) or LABEL_SCORE.fullmatch(value) for value in scores)


def _letters(number: int) -> str:
    """Return the letters of the review of a paper in that place, such as A for 1 and AA for 27."""
    letters = ""
    while number:
        number, rest = divmod(number - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return letters


def _report_merged_rows(path: Path, reviews: list[Review], columns: int) -> None:
    # A text cell whose closing quote is missing takes in the rows below it up to the next quote.
    for review in reviews:
        for value in review.fields.values():
            line = next((line for line in value.splitlines()[1:] if _starts_a_row(line, columns)), None)
            if line is not None:
                print(f"{path.name}: the text of review {review.review_id} holds a line that starts like a row of its "
                      f"own, {line[:40]!r}. A closing quote may be missing, which merges two rows into one review.",
                      file=sys.stderr)
                break


def _starts_a_row(line: str, columns: int) -> bool:
    cells = next(csv.reader([line], delimiter=max(",;\t", key=line.count)))
    # A spreadsheet writes no space after a delimiter, unlike a sentence such as "2, 7, and 9."
    return (len(cells) >= min(columns, 3) and _paper_id(cells[0]) is not None and len(cells[1].split()) <= 1
            and not cells[1][:1].isspace())


def id_column(rows: list[dict[str, str]], override: str | None = None) -> str | None:
    """Return the lowercase name of the column that holds the paper IDs, or None if the file has none."""
    header = list(rows[0]) if rows else []
    if override:
        return override.lower() if override.lower() in header else None
    names = [alias for alias in HEADER_ALIASES["paper"] if alias in header]
    # A title column may be named Paper beside the ID column, such as # in an export of EasyChair.
    names.sort(key=lambda name: sum(_paper_id(row[name]) is None for row in rows))
    return names[0] if names else None


def _columns(rows: list[dict[str, str]], path: Path, with_paper: bool) -> dict[str, str]:
    header = list(rows[0]) if rows else []
    columns = {}
    for key, aliases in HEADER_ALIASES.items():
        names = [alias for alias in aliases if alias in header]
        if not names and key in OPTIONAL_COLUMNS:
            names = [name for name in header if any(alias in name for alias in aliases)]
        if names:
            columns[key] = id_column(rows) if key == "paper" else names[0]
    required = ["first", "last"] + (["paper"] if with_paper else [])
    missing = [key for key in required if key not in columns]
    if missing:
        raise InputError(f"{path.name} lacks the columns {', '.join(missing)}")
    return columns


def _person(row: dict[str, str], columns: dict[str, str]) -> Person:
    return Person(**{key: row.get(column, "") for key, column in columns.items() if key != "paper"})


def _review_id(paper: str, review: str, number: int) -> str:
    # HotCRP writes the paper number and a letter, such as 12A, which other sheets shorten to A. Any other value takes
    # a dash, since 1012 reads as 101-2 or as 10-12.
    letters = review.removeprefix(paper)
    return f"{paper}{letters}" if letters.isalpha() else f"{paper}-{review or number}"


def _csv_file(path: Path) -> Path:
    if not path.is_file():
        raise InputError(f"file not found: {path}")
    if path.suffix.lower() in EXCEL_SUFFIXES:
        raise InputError(f"{path.name} is an Excel file; save it as CSV")
    return path


def _csv_rows(path: Path) -> list[list[str]]:
    text = _csv_text(path)
    # Excel writes a semicolon or a tab between the cells in some languages; the header shows which one.
    header = re.sub(r'"[^"]*"', "", next((line for line in text.splitlines() if line.strip()), ""))
    delimiter = max(",;\t", key=header.count)
    return [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)]


def _csv_text(path: Path) -> str:
    raw = path.read_bytes()
    # Excel saves a CSV file in UTF-8 or in the code page of Windows, and Unicode text in UTF-16.
    encodings = ("utf-16",) if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else ("utf-8-sig", "cp1252")
    for encoding in encodings:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise InputError(f"{path.name} is in an unknown encoding; save it again as CSV UTF-8")


def _keyed_row(header: list[str], row: list[str]) -> dict[str, str]:
    # A row may end early, such as an Excel row whose last cells are empty.
    return {name: value for name, value in zip(header, chain(row, repeat(""))) if name}


def _named_person(name: str, email: str) -> Person | None:
    first, _, last = name.strip().rpartition(" ")
    return Person(first=first, last=last, email=email.strip()) if name.strip() or email.strip() else None


def _paper_id(value) -> int | None:
    match = PAPER_ID.fullmatch(str(value).strip())
    return int(re.sub(r"\D", "", match.group(1))) if match else None


def _clean(text: str) -> str:
    paragraphs = [re.sub(r"[ \t]+", " ", block).strip() for block in re.split(r"\n\s*\n", text)]
    return "\n\n".join(p for p in paragraphs if p)
