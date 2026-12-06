"""The inputs of a venue that lie in one folder under their usual names: the folder of the PDFs, the reviews file,
and the files of the authors and of the committee. A run without a command checks what it finds there."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from peercheck import inputs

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
    # The subfolders that hold more PDFs than the venue folder whose own PDFs the run checks, with their counts.
    larger: tuple[tuple[Path, int], ...] = ()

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
        left_out = "".join(f" The folder {folder} holds {count:,} PDFs, which this run leaves out and peercheck "
                           f"--papers {folder} checks." for folder, count in self.larger)
        return f"Found {_listed(found)}. PeerCheck checks {_listed(checks)}.{left_out}"


def read(folder: Path) -> VenueFolder:
    """Return the inputs of a venue that a folder holds under their usual names."""
    holders = {Path(child.name): len(inputs.pdf_names(child)) for child in inputs.pdf_holders(folder)}
    papers, unclear = _pdf_folder(folder, list(holders))
    pdfs = _own_pdfs(folder) if papers == Path(".") else holders.get(papers, 0)
    larger = tuple((child, count) for child, count in holders.items() if count > pdfs) if papers == Path(".") else ()
    return VenueFolder(papers, pdfs, named(folder, REVIEW_FILES), named(folder, AUTHOR_FILES),
                       named(folder, COMMITTEE_FILES), unclear, larger)


def named(folder: Path, names: tuple[str, ...]) -> Path | None:
    """Return the name of the file of a folder that bears the first of some usual names, in any case."""
    files = {entry.name.casefold(): entry.name for entry in sorted(folder.iterdir()) if entry.is_file()}
    return next((Path(files[name]) for name in names if name in files), None)


def _pdf_folder(folder: Path, holders: list[Path]) -> tuple[Path | None, tuple[Path, ...]]:
    """Return the folder of the PDFs as a path from the venue folder: its subfolder of a usual name, the folder
    itself, or its only subfolder with PDFs. Several subfolders with PDFs and no usual name among them come back as
    unclear."""
    usual = [child for child in holders if child.name.casefold() in inputs.PDF_FOLDERS]
    if usual:
        return usual[0], ()
    if _own_pdfs(folder):
        return Path("."), ()
    if len(holders) == 1:
        return holders[0], ()
    return None, tuple(holders)


def _own_pdfs(folder: Path) -> int:
    return sum(1 for entry in folder.iterdir()
               if entry.suffix.casefold() == ".pdf" and entry.is_file() and not entry.name.startswith("."))


def _listed(items: list[str]) -> str:
    if len(items) < 3:
        return " and ".join(items)
    return ", ".join(items[:-1]) + ", and " + items[-1]
