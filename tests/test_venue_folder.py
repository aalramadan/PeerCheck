"""Tests of the inputs that a venue folder holds under their usual names."""

from __future__ import annotations

from pathlib import Path

from peercheck import venue_folder


def _pdfs(folder: Path, count: int) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for number in range(1, count + 1):
        (folder / f"paper{number}.pdf").write_bytes(b"%PDF-1.4")


def test_folder_with_every_input_gives_the_three_commands_in_order(tmp_path):
    _pdfs(tmp_path / "submissions", 3)
    for name in ("reviews.csv", "authors.csv", "committee.csv"):
        (tmp_path / name).write_text("header\n", encoding="utf-8")
    found = venue_folder.read(tmp_path)
    assert found.commands() == [["--papers", "submissions"], ["--reviews", "reviews.csv"],
                                ["--conflicts", "--authors", "authors.csv", "--pc", "committee.csv"]]
    assert found.describe() == ("Found 3 PDFs in submissions, reviews.csv, and authors.csv with committee.csv. "
                                "PeerCheck checks the papers, the reviews, and the conflicts of interest.")


def test_pdfs_of_the_folder_itself_win_over_those_of_its_subfolders(tmp_path):
    _pdfs(tmp_path, 2)
    _pdfs(tmp_path / "old", 5)
    found = venue_folder.read(tmp_path)
    assert (found.papers, found.pdfs) == (Path("."), 2)


def test_folder_of_a_usual_name_wins_over_the_marked_copies_beside_it(tmp_path):
    _pdfs(tmp_path / "marked", 2)
    _pdfs(tmp_path / "Papers", 2)
    assert venue_folder.read(tmp_path).papers == Path("Papers")


def test_only_subfolder_with_pdfs_is_taken_whatever_its_name(tmp_path):
    _pdfs(tmp_path / "round-1", 4)
    (tmp_path / "notes").mkdir()
    found = venue_folder.read(tmp_path)
    assert (found.papers, found.pdfs, found.unclear) == (Path("round-1"), 4, ())


def test_several_subfolders_with_pdfs_and_no_usual_name_stay_unclear(tmp_path):
    _pdfs(tmp_path / "round-1", 1)
    _pdfs(tmp_path / "round-2", 1)
    found = venue_folder.read(tmp_path)
    assert found.papers is None and found.unclear == (Path("round-1"), Path("round-2"))
    assert found.commands() == []


def test_authors_without_a_committee_give_no_conflict_check(tmp_path):
    (tmp_path / "authors.csv").write_text("header\n", encoding="utf-8")
    assert venue_folder.read(tmp_path).commands() == []


def test_committee_file_named_pc_wins_over_the_one_named_committee(tmp_path):
    for name in ("authors.csv", "pc.csv", "committee.csv"):
        (tmp_path / name).write_text("header\n", encoding="utf-8")
    assert venue_folder.read(tmp_path).committee == Path("pc.csv")


def test_hidden_folders_are_passed_over(tmp_path):
    _pdfs(tmp_path / ".cache", 3)
    assert venue_folder.read(tmp_path).papers is None


def test_description_names_one_pdf_in_the_singular_and_the_folder_itself_as_this_folder(tmp_path):
    (tmp_path / "paper1.pdf").touch()
    assert venue_folder.read(tmp_path).describe() == "Found 1 PDF in this folder. PeerCheck checks the papers."


def test_folder_of_a_usual_name_wins_over_a_stray_pdf_of_the_folder_itself(tmp_path):
    (tmp_path / "call-for-papers.pdf").touch()
    _pdfs(tmp_path / "submissions", 4)
    found = venue_folder.read(tmp_path)
    assert (found.papers, found.pdfs) == (Path("submissions"), 4)


def test_folder_with_one_subfolder_per_submission_counts_as_the_folder_of_the_pdfs(tmp_path):
    for number in (11, 12):
        _pdfs(tmp_path / "submissions" / str(number), 1)
    found = venue_folder.read(tmp_path)
    assert (found.papers, found.pdfs) == (Path("submissions"), 2)


def test_description_names_a_subfolder_that_holds_more_pdfs_than_the_folder_itself(tmp_path):
    (tmp_path / "call-for-papers.pdf").touch()
    _pdfs(tmp_path / "round-1", 7)
    _pdfs(tmp_path / "marked", 1)
    found = venue_folder.read(tmp_path)
    assert found.papers == Path(".")
    assert found.describe() == ("Found 1 PDF in this folder. PeerCheck checks the papers. The folder round-1 holds "
                                "7 PDFs, which this run leaves out and peercheck --papers round-1 checks.")


def test_files_of_the_usual_names_are_found_in_any_case(tmp_path):
    for name in ("Reviews.csv", "Authors.CSV", "PC.csv"):
        (tmp_path / name).write_text("header\n", encoding="utf-8")
    found = venue_folder.read(tmp_path)
    assert (found.reviews, found.authors, found.committee) == (Path("Reviews.csv"), Path("Authors.CSV"), Path("PC.csv"))
