"""The inputs of a venue that lie in one folder under their usual names: the folder of the PDFs, the reviews file,
and the files of the authors and of the committee. A run without a command checks what it finds there."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

# The names of the folder of the PDFs that win where several folders hold PDFs, such as beside the marked copies.
PDF_FOLDERS = ("submissions", "papers", "pdfs")
REVIEW_FILES = ("reviews.csv",)
AUTHOR_FILES = ("authors.csv",)
COMMITTEE_FILES = ("pc.csv", "committee.csv")


@dataclass(frozen=True)
class VenueFolder:
    """What a folder holds of the inputs of a venue, with None for each input that it lacks."""

    papers: Path | None = None
    pdfs: int = 0
    reviews: Path | None = None
    authors: Path | None = None
    committee: Path | None = None
    # The folders with PDFs among which none bears a usual name, so that the run cannot pick one.
    unclear: tuple[Path, ...] = ()

    def commands(self) -> list[list[str]]:
        """Return the arguments of each command whose inputs the folder holds, in the order of the runs."""
        runs = []
        if self.papers is not None:
            runs.append(["--papers", str(self.papers)])
        if self.reviews is not None:
            runs.append(["--reviews", str(self.reviews)])
        if self.authors is not None and self.committee is not None:
            runs.append(["--conflicts", "--authors", str(self.authors), "--pc", str(self.committee)])
        return runs

    def describe(self) -> str:
        """Return one sentence on what the folder holds and on the checks that follow from it."""
        found, checks = [], []
        if self.papers is not None:
            where = "this folder" if self.papers == Path(".") else str(self.papers)
            found.append(f"{self.pdfs:,} PDF{'' if self.pdfs == 1 else 's'} in {where}")
            checks.append("the papers")
        if self.reviews is not None:
            found.append(str(self.reviews))
            checks.append("the reviews")
        if self.authors is not None and self.committee is not None:
            found.append(f"{self.authors} with {self.committee}")
            checks.append("the conflicts of interest")
        return f"Found {_listed(found)}. PeerCheck checks {_listed(checks)}."


def read(folder: Path) -> VenueFolder:
    """Return the inputs of a venue that a folder holds under their usual names."""
    papers, unclear = _pdf_folder(folder)
    return VenueFolder(papers, _count_pdfs(folder / papers) if papers is not None else 0,
                       _first(folder, REVIEW_FILES), _first(folder, AUTHOR_FILES), _first(folder, COMMITTEE_FILES),
                       unclear)


def _pdf_folder(folder: Path) -> tuple[Path | None, tuple[Path, ...]]:
    """Return the folder of the PDFs as a path from the venue folder: the folder itself, its subfolder of a usual
    name, or its only subfolder with PDFs. Several subfolders with PDFs and no usual name among them come back as
    unclear."""
    if _count_pdfs(folder):
        return Path("."), ()
    holders = sorted(child for child in folder.iterdir()
                     if child.is_dir() and not child.name.startswith(".") and _count_pdfs(child))
    usual = [child for child in holders if child.name.casefold() in PDF_FOLDERS]
    chosen = usual[:1] or (holders if len(holders) == 1 else [])
    if chosen:
        return Path(chosen[0].name), ()
    return None, tuple(Path(child.name) for child in holders)


def _count_pdfs(folder: Path) -> int:
    return sum(1 for entry in folder.iterdir() if entry.suffix.casefold() == ".pdf" and entry.is_file())


def _first(folder: Path, names: tuple[str, ...]) -> Path | None:
    return next((Path(name) for name in names if (folder / name).is_file()), None)


def _listed(items: list[str]) -> str:
    if len(items) < 3:
        return " and ".join(items)
    return ", ".join(items[:-1]) + ", and " + items[-1]
