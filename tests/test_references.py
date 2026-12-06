"""Tests of the reference check on made-up reference lists, a tiny made-up DBLP database, and stand-ins for the
registries and the open indexes, since no test reaches the network."""

from __future__ import annotations

import dataclasses
import datetime
import http.client
import os
import shutil
from pathlib import Path
from xml.sax.saxutils import escape

import pytest

from peercheck import profile as profile_module
from peercheck import tools
from peercheck.dblp_database import build
from peercheck.findings import Finding, Severity, failed_checks
from peercheck.models import Paper
from peercheck.papers import open_indexes, reference_entry, reference_list, reference_setup, references
from peercheck.papers.open_indexes import Work
from peercheck.papers.paper_processes import Failed

FIXTURES = Path(__file__).parent / "fixtures"
CSV = FIXTURES / "references" / "retraction_watch.csv"
SPLIT_PDF = FIXTURES / "reference-list" / "ieee-split-entries.pdf"
TITLE = "A made-up title on the porting of patches"
VENUE = "in Proc. Int. Conf. Softw. Eng., 2021, pp. 101–112."
ENTRY = f"A. Quill and B. Reed, “{TITLE},” {VENUE}"
QUILL_REED = ["Ada Quill", "Ben Reed"]
OTHERS = ["Petra Zeller", "Hana Novak"]
QUESTION_TITLE = "Do stable branches receive the fixes they need?"
QUESTION = (f"C. Marsh, D. Okafor, and E. Lindqvist, “{QUESTION_TITLE}” in Proc. Int. Conf. Softw. Eng., 2022, "
            "pp. 44–55.")
BOOK_TITLE = "Maintaining Stable Releases: A Field Guide"
BOOK = f"P. Zeller, {BOOK_TITLE}. Springfield: Meadow Press, 2019."
SHORT = "A. Quill, “Deep patch search,” in Proc. Int. Conf. Softw. Eng., 2021, doi: 10.5555/1."
DOI = "10.5555/3377811.3380362"
WITH_DOI = f"{ENTRY[:-1]}, doi: {DOI}."
OTHER_WORK = Work("Another made-up title on flaky builds", ("Petra Zeller", "Hana Novak"))
TECH_REPORT = f"A. Quill, “{TITLE},” Meadow Univ., Springfield, Tech. Rep. 12, 2021, doi: {DOI}."
WEB_PAGE = ("Made-up Kernel Organization, “The made-up kernel documentation,” 2021. [Online]. Available: "
            "http://www.example.org/doc")
RETRACTED_DOI = "10.1109/ASWEC.2008.4483193"
NOT_FOUND_IN_DBLP = "was not found in DBLP"
NOT_FOUND_ANYWHERE = "was not found in DBLP, CrossRef, DataCite, OpenAlex"


class FakeIndexes:
    """Stands in for the registries and the open indexes with the records that a test gives, and keeps what each
    one was asked.

    dois and crossref_dois hold the records of DataCite and of Crossref by DOI, and agencies the registration agency
    of a DOI. The title searches hold records by the title that an index is asked for."""

    def __init__(self):
        self.dois: dict[str, Work] = {}
        self.crossref_dois: dict[str, Work] = {}
        self.agencies: dict[str, str] = {}
        self.titles: dict[str, dict[str, list[Work]]] = {name: {} for name in open_indexes.TITLE_SEARCHES}
        self.asked: dict[str, list] = {name: [] for name in ("dois", "crossref_dois", "agencies",
                                                             *open_indexes.TITLE_SEARCHES)}
        self.questions: list[open_indexes.Question] = []
        self.down: set[str] = set()

    def doi_agencies(self, dois):
        return self._answer("agencies", list(dois), {doi: self.agencies[doi] for doi in dois if doi in self.agencies})

    def datacite_doi_works(self, dois):
        return self._answer("dois", list(dois), {doi: self.dois[doi] for doi in dois if doi in self.dois})

    def crossref_doi_works(self, dois):
        return self._answer("crossref_dois", list(dois),
                            {doi: self.crossref_dois[doi] for doi in dois if doi in self.crossref_dois})

    def title_search(self, source):
        def search(question):
            if source == "CrossRef":
                self.questions.append(question)
            return self._answer(source, question.title, self.titles[source].get(question.title, []))
        return search

    def nothing_asked(self) -> bool:
        return not any(self.asked.values())

    def _answer(self, index, question, answer):
        self.asked[index].append(question)
        if index in self.down:
            raise OSError("made-up outage")
        return answer


@pytest.fixture(autouse=True)
def indexes(monkeypatch):
    """Indexes that hold no work until a test adds one, one thread in place of the processes, breakers that do not
    wait, and an environment without the keys of the sources."""
    fake = FakeIndexes()
    for name in ("datacite_doi_works", "crossref_doi_works", "doi_agencies"):
        monkeypatch.setattr(open_indexes, name, getattr(fake, name))
    for source in open_indexes.TITLE_SEARCHES:
        monkeypatch.setitem(open_indexes.TITLE_SEARCHES, source, fake.title_search(source))
    monkeypatch.setattr(open_indexes, "PAUSES", (0.0, 0.0, 0.0))
    monkeypatch.setattr(references, "WORKERS", 1)
    for name in ("CROSSREF_MAILTO", "OPENALEX_KEY", tools.OFFLINE):
        monkeypatch.delenv(name, raising=False)
    return fake


@pytest.fixture
def cache(tmp_path):
    """A cache with a DBLP database of one unrelated record and the tiny Retraction Watch CSV."""
    folder = tmp_path / "cache"
    folder.mkdir()
    shutil.copyfile(CSV, folder / "retraction_watch.csv")
    dblp(folder, ("An unrelated made-up study of compilers", ["Kim Doe"]))
    return folder


def dblp(cache: Path, *records: tuple) -> None:
    """Build the DBLP database of a cache from records, each a title, its authors, and an optional DOI."""
    folder = cache / "dump"
    folder.mkdir(exist_ok=True)
    shutil.copyfile(FIXTURES / "dblp" / "dblp.dtd", folder / "dblp.dtd")
    rows = []
    for number, (title, authors, *doi) in enumerate(records, start=1):
        names = "".join(f"<author>{escape(name)}</author>" for name in authors)
        link = f"<ee>https://doi.org/{doi[0]}</ee>" if doi else ""
        rows.append(f'<article mdate="2026-11-01" key="journals/madeup/{number}">{names}<title>{escape(title)}</title>'
                    f"<year>2021</year><journal>Made-up J.</journal>{link}</article>")
    (folder / "dblp.xml").write_text('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE dblp SYSTEM "dblp.dtd">\n'
                                     f"<dblp>{''.join(rows)}</dblp>\n", encoding="utf-8")
    build(folder / "dblp.xml", reference_setup.database_path(cache))


def profile_with(cache, **options):
    profile = profile_module.load("icse-2027")
    return dataclasses.replace(profile, checks={**profile.checks, "references": {"cache": str(cache), **options}})


def lists(monkeypatch, entries: dict[Path, tuple[str, ...]]) -> None:
    """Let the reader of reference lists give the entries of each PDF."""
    monkeypatch.setattr(reference_list, "read", lambda pdf: [reference_list.Entry(number, text)
                                                            for number, text in enumerate(entries.get(pdf, ()), 1)])


def run(tmp_path, cache, monkeypatch, *entries: str, **options):
    lists(monkeypatch, {tmp_path / "paper.pdf": entries})
    paper = Paper(paper_id=7, pdf=tmp_path / "paper.pdf")
    return references.check_batch([paper], profile_with(cache, **options), tmp_path / "work")[7]


def batch(tmp_path, cache, monkeypatch, *papers: tuple[str, ...], **options):
    lists(monkeypatch, {tmp_path / f"{number}.pdf": entries for number, entries in enumerate(papers, start=1)})
    found = [Paper(paper_id=number, pdf=tmp_path / f"{number}.pdf") for number in range(1, len(papers) + 1)]
    return references.check_batch(found, profile_with(cache, **options), tmp_path / "work")


def by_check(findings, check):
    return [f for f in findings if f.check == check]


def summary(findings) -> str:
    return by_check(findings, "references.summary")[0].message


def cited(text: str = ENTRY, title: str | None = None, authors: tuple[str, ...] | None = None):
    """Return a reference of an entry as the splitter reads it, with the title or the authors that a test gives."""
    fields = reference_entry.split(text)
    fields = dataclasses.replace(fields, title=fields.title if title is None else title,
                                 authors=fields.authors if authors is None else authors)
    return references._reference(1, text, fields)


def test_references_that_no_source_holds_are_reported_as_not_found(tmp_path, cache, monkeypatch):
    second = "A second made-up title on the review of fixes"
    dblp(cache, (TITLE, QUILL_REED))
    findings = run(tmp_path, cache, monkeypatch, ENTRY, ENTRY.replace(TITLE, second))
    [missing] = by_check(findings, "references.not-found")
    assert missing.severity is Severity.WARNING
    assert missing.message == f'Reference [2] "{second}" {NOT_FOUND_ANYWHERE}'


def test_reference_that_dblp_lacks_while_the_online_lookups_are_off_gets_a_note_and_no_warning(tmp_path, cache,
                                                                                                monkeypatch):
    second = "A second made-up title on the review of fixes"
    dblp(cache, (TITLE, QUILL_REED))
    findings = run(tmp_path, cache, monkeypatch, ENTRY, ENTRY.replace(TITLE, second), online=False)
    assert not by_check(findings, "references.not-found")
    [note] = by_check(findings, "references.unconfirmed")
    assert note.severity is Severity.INFO
    assert note.message == "The local DBLP copy does not hold reference [2], and the online sources were not asked about it."
    assert note.evidence == f"[2] {second}"


def test_title_that_dblp_holds_under_other_authors_while_the_online_lookups_are_off_gets_a_note_and_no_warning(
        tmp_path, cache, monkeypatch):
    dblp(cache, (TITLE, OTHERS))
    findings = run(tmp_path, cache, monkeypatch, ENTRY, online=False)
    assert not by_check(findings, "references.author-mismatch")
    [note] = by_check(findings, "references.unconfirmed")
    assert note.severity is Severity.INFO
    assert note.message == ("The local DBLP copy holds the title of reference [1] under other authors, and the online "
                            "sources were not asked about it.")
    assert note.evidence == f"[1] {TITLE} (DBLP: Petra Zeller, Hana Novak)"


def test_offline_switch_turns_what_dblp_alone_does_not_confirm_into_notes(tmp_path, cache, monkeypatch, indexes):
    monkeypatch.setenv(tools.OFFLINE, "1")
    second = "A second made-up title on the review of fixes"
    dblp(cache, (TITLE, OTHERS))
    findings = run(tmp_path, cache, monkeypatch, ENTRY, ENTRY.replace(TITLE, second))
    assert indexes.nothing_asked()
    assert [(finding.check, finding.message.split(",")[0]) for finding in findings[:-1]] == [
        ("references.unconfirmed", "The local DBLP copy does not hold reference [2]"),
        ("references.unconfirmed", "The local DBLP copy holds the title of reference [1] under other authors")]


def test_reference_without_an_identifier_gets_a_note_and_no_warning_while_the_title_lookups_are_off(
        tmp_path, cache, monkeypatch, indexes):
    findings = run(tmp_path, cache, monkeypatch, ENTRY, online_titles=False)
    assert not by_check(findings, "references.not-found")
    assert by_check(findings, "references.unconfirmed")[0].message.startswith(
        "The local DBLP copy does not hold reference [1]")


def test_summary_counts_the_references_that_dblp_alone_does_not_confirm(tmp_path, cache, monkeypatch):
    second, third = "A second made-up title on the review of fixes", "A third made-up title on flaky builds"
    dblp(cache, (TITLE, QUILL_REED), (third, OTHERS))
    findings = run(tmp_path, cache, monkeypatch, ENTRY, ENTRY.replace(TITLE, second), ENTRY.replace(TITLE, third),
                   WEB_PAGE, online=False)
    assert summary(findings) == ("4 references checked offline: 1 found, 2 not confirmed by DBLP alone, 0 not found, "
                                 "0 with other authors or identifiers, 1 not looked up")


def _waiting(*sources: str) -> Finding:
    message = "Reference [2] was " + references.FAILED_LOOKUP.format(sources=", ".join(sources))
    return Finding("references.unchecked", Severity.INFO, message)


def test_note_of_the_run_counts_the_papers_whose_references_wait_for_a_source(monkeypatch):
    monkeypatch.delenv("OPENALEX_KEY", raising=False)
    passed_over = Finding("references.unchecked", Severity.INFO, "Reference [1] was " + references.PASSED_OVER)
    found = {1: [_waiting("OpenAlex")], 2: [passed_over], 3: [_waiting("OpenAlex"), _waiting("CrossRef", "OpenAlex")]}
    assert references.waiting_note(found) == (
        "2 of the 3 papers cite works that got no answer from CrossRef and OpenAlex and have no verdict yet. A later "
        "run repeats only these lookups. A free key in OPENALEX_KEY raises the daily limit of OpenAlex from 100 to "
        "1,000 searches.")


def test_note_on_waiting_references_leaves_out_the_key_where_one_is_set_or_openalex_answered(monkeypatch):
    monkeypatch.setenv("OPENALEX_KEY", "made-up")
    assert references.waiting_note({1: [_waiting("OpenAlex")]}) == (
        "1 of the 1 papers cite works that got no answer from OpenAlex and have no verdict yet. A later run repeats "
        "only these lookups.")
    monkeypatch.delenv("OPENALEX_KEY")
    assert references.waiting_note({1: [_waiting("DataCite")]}).endswith("A later run repeats only these lookups.")


def test_run_in_which_every_source_answered_gets_no_note_on_waiting_references():
    assert references.waiting_note({1: [], 2: [Finding("references.summary", Severity.INFO, "made-up")]}) == ""


@pytest.mark.parametrize(("options", "note"), [
    ({"online": False}, ("The online lookups of the reference check are off. The check therefore compares each "
                         "reference with the local DBLP copy alone, leaves the DOIs, the arXiv IDs, and the works that "
                         "DBLP does not index unchecked, and gives a note in place of a warning for each reference "
                         "that this copy does not confirm.")),
    ({"online_titles": False}, ("The online title lookups of the reference check are off. The check therefore asks "
                                "the online sources only about DOIs and arXiv IDs and gives a note in place of a "
                                "warning for each reference without them that the local DBLP copy does not confirm.")),
    ({}, "")])
def test_note_of_the_run_says_what_the_lookups_that_are_off_leave_unchecked(options, note):
    assert references.offline_note(options) == note


def test_real_title_with_false_authors_is_reported_as_an_author_mismatch(tmp_path, cache, monkeypatch):
    dblp(cache, (TITLE, OTHERS))
    findings = run(tmp_path, cache, monkeypatch, ENTRY)
    [mismatch] = by_check(findings, "references.author-mismatch")
    assert mismatch.message == f'Reference [1] "{TITLE}" matches a title in DBLP whose authors differ: Petra Zeller, Hana Novak'
    assert mismatch.evidence == ENTRY
    assert not by_check(findings, "references.not-found")


def test_evidence_holds_at_most_200_characters_of_the_reference_text(tmp_path, cache, monkeypatch):
    long = ENTRY.replace("A. Quill and B. Reed", ", ".join(f"A. Quill{number}" for number in range(30)) + ", and B. Reed")
    [missing] = by_check(run(tmp_path, cache, monkeypatch, long), "references.not-found")
    assert len(missing.evidence) <= 200 and missing.evidence.endswith("...")


def test_summary_counts_the_references_of_the_run(tmp_path, cache, monkeypatch):
    dblp(cache, (TITLE, QUILL_REED))
    findings = run(tmp_path, cache, monkeypatch, ENTRY, BOOK, WEB_PAGE)
    assert by_check(findings, "references.summary")[0].severity is Severity.INFO
    assert summary(findings) == ("3 references checked with online title lookups: 1 found, 1 not found, 0 with other "
                                 "authors or identifiers, 1 not looked up")


def test_dblp_record_whose_title_and_authors_stand_in_a_reference_confirms_it(tmp_path, cache, monkeypatch):
    dblp(cache, (QUESTION_TITLE, ["Carla Marsh", "Dele Okafor", "Erik Lindqvist 0002"]))
    findings = run(tmp_path, cache, monkeypatch, QUESTION, online=False)
    assert summary(findings).startswith("1 reference checked offline: 1 found")


def test_dblp_record_of_an_author_whose_family_name_is_a_word_after_the_title_does_not_confirm_a_reference(
        tmp_path, cache, monkeypatch):
    dblp(cache, (QUESTION_TITLE, ["Hoh Peter In", "Petra Zeller"]))
    findings = run(tmp_path, cache, monkeypatch, QUESTION, online=False)
    assert summary(findings).startswith("1 reference checked offline: 0 found")


@pytest.mark.parametrize(("title", "found"), [(TITLE, 1), (f"{TITLE}: A field study", 0)])
def test_dblp_record_without_authors_confirms_only_a_reference_under_nearly_its_whole_title(tmp_path, cache,
                                                                                           monkeypatch, title, found):
    dblp(cache, (TITLE, []))
    findings = run(tmp_path, cache, monkeypatch, ENTRY.replace(TITLE, title), online=False)
    assert summary(findings).startswith(f"1 reference checked offline: {found} found")


def test_dblp_record_of_the_cited_authors_confirms_beside_a_record_of_other_authors(tmp_path, cache, monkeypatch):
    dblp(cache, (TITLE, OTHERS), (TITLE, QUILL_REED))
    findings = run(tmp_path, cache, monkeypatch, ENTRY, online=False)
    assert summary(findings).startswith("1 reference checked offline: 1 found")


def test_dblp_search_finds_a_title_whose_words_are_more_common_than_the_words_of_its_venue(tmp_path, cache,
                                                                                         monkeypatch):
    # Each word of the venue stands in one title of the database, and each word of the cited title in two.
    dblp(cache, (QUESTION_TITLE, ["Carla Marsh", "Dele Okafor", "Erik Lindqvist"]),
         ("They need the fixes that stable branches receive", ["Hana Novak"]),
         ("Proc IEEE ACM 44th int conf softw eng", ["Petra Zeller"]))
    venue = "in Proc. IEEE/ACM 44th Int. Conf. Softw. Eng. (ICSE), Pittsburgh, PA, USA, May 2022, pp. 44–55."
    findings = run(tmp_path, cache, monkeypatch, QUESTION.split("in Proc.")[0] + venue, online=False)
    assert summary(findings).startswith("1 reference checked offline: 1 found")


def test_dblp_search_takes_the_words_of_the_entry_where_the_title_was_read_from_another_part_of_it(tmp_path, cache):
    dblp(cache, (TITLE, QUILL_REED), ("The url of an arxiv preprint", ["Hana Novak"]),
         ("The quill of a porcupine", ["Petra Zeller"]))
    text = f"A. Quill and B. Reed. {TITLE}. arXiv preprint arXiv:2101.00001 (2021). URL https://arxiv.org/abs/2101"
    misread = cited(text, title="URL https://arxiv.org/abs/2101", authors=("A. Quill", "B. Reed"))
    [answer] = references._dblp_answers(reference_setup.database_path(cache), [misread])
    assert (answer.status, answer.answered) == ("verified", ("DBLP",))


@pytest.mark.parametrize(("authors", "found"), [(["Carla Marsh", "Dele Okafor", "Erik Lindqvist"], 1), (OTHERS, 0)])
def test_dblp_record_with_the_cited_words_in_another_order_confirms_a_reference_only_of_the_cited_authors(
        tmp_path, cache, monkeypatch, authors, found):
    dblp(cache, ("The Effect of Mislabeled Patches by Bisection on Stable-Branch Selection.", authors))
    title = "The effect of patches mislabeled by bisection on stablebranch selection"
    entry = f"C. Marsh, D. Okafor, and E. Lindqvist, “{title},” IEEE Trans. Softw. Eng., 2021."
    findings = run(tmp_path, cache, monkeypatch, entry, online=False)
    assert summary(findings).startswith(f"1 reference checked offline: {found} found")
    assert not by_check(findings, "references.author-mismatch")


def test_dblp_title_that_is_a_part_of_the_cited_title_does_not_confirm_a_reference(tmp_path, cache, monkeypatch):
    dblp(cache, ("Stable branches receive the fixes", ["Carla Marsh", "Dele Okafor"]))
    findings = run(tmp_path, cache, monkeypatch, QUESTION)
    assert len(by_check(findings, "references.not-found")) == 1


@pytest.mark.parametrize(("authors", "found"), [(["Ada Quill"], 1), (["Petra Zeller"], 0)])
def test_short_dblp_title_confirms_a_reference_only_of_the_cited_authors(tmp_path, cache, monkeypatch, authors, found):
    dblp(cache, ("Deep patch search", authors))
    findings = run(tmp_path, cache, monkeypatch, SHORT, online=False)
    assert summary(findings).startswith(f"1 reference checked offline: {found} found")


@pytest.mark.parametrize("record", [f"{TITLE} in Rust", f"Portkit: {TITLE}"])
def test_dblp_record_of_the_cited_authors_under_a_title_with_a_word_more_confirms_a_reference(tmp_path, cache,
                                                                                              monkeypatch, record):
    dblp(cache, (record, QUILL_REED))
    findings = run(tmp_path, cache, monkeypatch, ENTRY, online=False)
    assert summary(findings).startswith("1 reference checked offline: 1 found")


@pytest.mark.parametrize(("record", "title"), [
    ("Learning to represent stable programs with graphs", "Learning to represent stable proofs with graphs"),
    ("Learning to represent stable patches with graphs", "Learning to represent stable patches with trees"),
    ("Stablebench: a database of real backports to enable controlled testing studies",
     "Stablebench: a database of real faults to enable controlled testing studies"),
    ("PatchBERT: a pretrained model for programming and natural languages",
     "PatchBERT: a pretrained model for programming and formal languages"),
    ("Backfix: a generic method for automatic software repair", "Backfix: a generic method for automatic hardware repair"),
    ("Distributed representations of patches and phrases and their compositionality",
     "Distributed representations of commits and phrases and their compositionality")])
def test_dblp_record_of_the_cited_authors_under_a_title_with_a_replaced_word_does_not_confirm_a_reference(
        tmp_path, cache, monkeypatch, record, title):
    dblp(cache, (record, QUILL_REED))
    findings = run(tmp_path, cache, monkeypatch, ENTRY.replace(TITLE, title))
    assert by_check(findings, "references.not-found")[0].message.endswith(NOT_FOUND_ANYWHERE)


@pytest.mark.parametrize(("identifier", "authors", "found"), [
    (f"doi: {DOI.upper()}", QUILL_REED, 1), ("arXiv:2101.00001v2", QUILL_REED, 1), (f"doi: {DOI}", OTHERS, 0)])
def test_dblp_record_of_the_cited_doi_and_authors_under_an_earlier_title_confirms_a_reference(
        tmp_path, cache, monkeypatch, identifier, authors, found):
    doi = "10.48550/arxiv.2101.00001" if identifier.startswith("arXiv") else DOI
    dblp(cache, ("A made-up survey of porting techniques for patches", authors, doi))
    entry = f"A. Quill and B. Reed, “A made-up survey of patch porting techniques,” 2021, {identifier}."
    findings = run(tmp_path, cache, monkeypatch, entry, online=False)
    assert summary(findings).startswith(f"1 reference checked offline: {found} found")


def test_dblp_record_of_other_authors_under_a_title_with_a_word_more_does_not_confirm_a_reference(tmp_path, cache,
                                                                                                 monkeypatch):
    dblp(cache, (f"{TITLE} in Rust", OTHERS))
    findings = run(tmp_path, cache, monkeypatch, ENTRY)
    assert by_check(findings, "references.not-found")[0].message.endswith(NOT_FOUND_ANYWHERE)


def test_year_that_the_splitter_leaves_after_an_lncs_title_is_no_part_of_the_title(tmp_path, cache, monkeypatch):
    dblp(cache, (TITLE, QUILL_REED))
    findings = run(tmp_path, cache, monkeypatch, f"Quill, A., Reed, B.: {TITLE} (2 2021), https://doi.org/{DOI}",
                   online=False)
    assert summary(findings).startswith("1 reference checked offline: 1 found")


def test_word_cut_at_a_line_end_still_finds_the_dblp_title(tmp_path, cache, monkeypatch):
    # Every other word of the title stands in too many titles to search for.
    monkeypatch.setattr(references, "TITLE_SEARCHES", ((3, 2), (6, 2)))
    dblp(cache, ("Backporting considered harmful", ["Ada Quill"]), ("Mocking considered harmful", ["Hana Novak"]),
         ("Refactoring considered harmful", ["Petra Zeller"]))
    entry = "A. Quill, “Back- porting considered harmful,” in Proc. Int. Conf. Softw. Eng., 2021."
    assert summary(run(tmp_path, cache, monkeypatch, entry, online=False)).startswith(
        "1 reference checked offline: 1 found")


def test_entries_of_one_title_in_several_papers_cost_one_search_of_that_title(tmp_path, cache, monkeypatch):
    dblp(cache, (TITLE, QUILL_REED))
    searches = []
    search = references.Database.sharing_rare_words

    def counted(database, words, most, common, limit):
        searches.append((frozenset(words), most))
        return search(database, words, most, common, limit)

    monkeypatch.setattr(references.Database, "sharing_rare_words", counted)
    batch(tmp_path, cache, monkeypatch, (ENTRY,), (ENTRY, BOOK), (ENTRY,), online=False)
    assert len(searches) == len(set(searches))


def test_dblp_lookups_show_one_progress_line_on_the_standard_error_stream(tmp_path, cache, monkeypatch, capsys):
    run(tmp_path, cache, monkeypatch, ENTRY, BOOK, online=False)
    lines = capsys.readouterr().err.splitlines()
    assert lines == ["Reading reference lists: 1 of 1", "Looking up references in DBLP: 2 of 2"]


def test_missing_dblp_database_is_reported_as_an_error_for_each_paper(tmp_path, cache, monkeypatch):
    reference_setup.database_path(cache).unlink()
    findings = batch(tmp_path, cache, monkeypatch, (ENTRY,), (ENTRY,))
    assert [[(f.check, f.severity) for f in found] for found in findings.values()] == [
        [("references.error", Severity.WARNING)]] * 2
    assert findings[1][0].message == (f"The reference check did not run: The DBLP database "
                                      f"{reference_setup.database_path(cache)} is missing. Run peercheck --setup "
                                      "--refresh to build it again.")


def test_entry_that_opens_with_a_dash_takes_the_authors_of_the_entry_before(tmp_path, cache, monkeypatch):
    second = "A second made-up title on the review of fixes"
    dblp(cache, (second, QUILL_REED))
    findings = run(tmp_path, cache, monkeypatch, BOOK.replace("P. Zeller", "A. Quill and B. Reed"),
                   f"——, “{second},” {VENUE}", online=False)
    assert not by_check(findings, "references.not-found")


@pytest.mark.parametrize("authors", ["Anon. 2021", "Own work (authors redacted)", "Author names removed"])
def test_hidden_entry_goes_to_no_online_source(tmp_path, cache, monkeypatch, indexes, authors):
    findings = run(tmp_path, cache, monkeypatch, f"{authors}. {TITLE}. In Proc. Int. Conf. Softw. Eng., doi: {DOI}.")
    assert indexes.nothing_asked()
    assert by_check(findings, "references.unchecked")[0].message == (
        "Reference [1] was not looked up. Such an entry hides a work for the review, names a web page, or bears no "
        "title of four words or more")


def test_hidden_entry_whose_title_dblp_holds_gets_the_note_and_no_author_mismatch(tmp_path, cache, monkeypatch,
                                                                                   indexes):
    dblp(cache, (TITLE, QUILL_REED))
    findings = run(tmp_path, cache, monkeypatch, f"Anonymous. {TITLE}. In Proc. Int. Conf. Softw. Eng., 2021.")
    assert [finding.check for finding in findings] == ["references.unchecked", "references.summary"]
    assert indexes.nothing_asked()


def test_web_page_and_short_title_get_one_note_and_go_to_no_online_source(tmp_path, cache, monkeypatch, indexes):
    short = "A. Quill, “Deep patch search,” 2021."
    findings = run(tmp_path, cache, monkeypatch, WEB_PAGE, short)
    assert indexes.nothing_asked()
    note = ("References [1] and [2] were not looked up. Such an entry hides a work for the review, names a web page, "
            "or bears no title of four words or more")
    assert [(finding.check, finding.message) for finding in findings[:-1]] == [("references.unchecked", note)]
    assert findings[0].evidence == "[1] The made-up kernel documentation; [2] Deep patch search"


def test_web_page_that_dblp_holds_counts_as_found(tmp_path, cache, monkeypatch):
    dblp(cache, ("The made-up kernel documentation", ["Made-up Kernel Organization"]))
    findings = run(tmp_path, cache, monkeypatch, WEB_PAGE, online=False)
    assert summary(findings).startswith("1 reference checked offline: 1 found")


def test_article_with_a_web_address_is_looked_up_online(tmp_path, cache, monkeypatch, indexes):
    findings = run(tmp_path, cache, monkeypatch, f"{ENTRY} [Online]. Available: http://www.example.org/stable/2282330")
    assert indexes.asked["OpenAlex"][0] == TITLE
    assert by_check(findings, "references.not-found")[0].message.endswith(
        "was not found in DBLP, CrossRef, DataCite, OpenAlex")


@pytest.mark.parametrize("venue", [
    "in Proceedings of the Made-up Meeting, 2021", "in Proc. Made-up Meeting, 2021", "Made-up Transactions, 2021",
    "Made-up Trans., 2021", "Made-up Review, vol. 3, 2021", "Made-up Review, 2021, pp. 3",
    "Made-up Review, 2021, Article 12", "Made-up Review, 2021, 101–112", "Made-up Journal, 2021, doi: 10.5555/1",
    "Made-up Journal, 2021, arXiv:2101.00001", "Made-up Softw. Eng. 26(3), 1-34 (2021)"])
def test_entry_with_a_web_address_and_a_mark_of_a_published_article_is_no_web_page(venue):
    ref = cited(f"A. Quill, “{TITLE},” {venue}. [Online]. Available: https://www.example.org/quill")
    assert not references._is_web_page(ref) and references._passed_over(ref).status == "not_found"


@pytest.mark.parametrize("venue", [
    "Made-up Developer Conference, 2021", "in Int. Conf. Made-up Patches, 2021", "Made-up Symposium, 2021",
    "Made-up Symp., 2021", "Made-up Kernel Workshop, 2021", "The Made-up Street Journal, Mar. 2021",
    "Made-up Magazine, 2021", "Made-up Letters, 2021", "CoRR, 2021", "arXiv preprint, 2021", "in ICSE, 2021",
    "Made-up Journal, release range: 14.1.1–15.0.0"])
def test_entry_with_a_web_address_and_only_the_name_of_an_event_or_a_periodical_is_a_web_page(venue):
    ref = cited(f"A. Quill, “{TITLE},” {venue}. [Online]. Available: https://www.example.org/quill")
    assert references._is_article(ref) and references._passed_over(ref).status == "skipped"


@pytest.mark.parametrize("address", ["https://doi.org/10.5555/1", "https://dl.acm.org/doi/10.5555/1",
                                     "https://ieeexplore.ieee.org/document/1", "https://arxiv.org/abs/2101.00001",
                                     "https:// openreview.net/forum?id=made-up"])
def test_address_of_a_publisher_registry_or_index_names_no_web_page(address):
    assert not references._is_web_page(cited(f"A. Quill, “{TITLE},” Made-up Magazine, 2021. {address}"))


def test_word_of_a_published_article_in_the_title_of_an_entry_with_a_web_address_leaves_it_a_web_page():
    title = "A thousand transactions per second, vol. 2"
    ref = cited(f"A. Quill, “{title},” Made-up Magazine, 2021. https://www.example.org/quill", title=title)
    assert references._is_web_page(ref)


@pytest.mark.parametrize("entry", [
    "Anonymous. Artifact of a made-up tool. https://doi.org/10.5555/zenodo.0000000",
    "Anonymous Author(s), “A made-up title on the porting of patches,” in Proc. Int. Conf. Softw. Eng., 2021.",
    "[Details omitted for double-blind reviewing], in Proc. Int. Conf. Softw. Eng., 2021.",
    "A made-up title on the porting of patches. Anonymized for review. In Proc. Int. Conf. Softw. Eng., 2021.",
    "Anon. 2021. A made-up title on the porting of patches. In Proc. Int. Conf. Softw. Eng.",
    "Author(s) anonymized. A made-up title on the porting of patches. In Proc. Int. Conf. Softw. Eng., 2021.",
    "Removed for double blind review. A made-up title on the porting of patches. In Proc. Int. Conf. Softw. Eng.",
    "Omitted for the double-blind review. A made-up title on the porting of patches. In Proc. Int. Conf. Softw. Eng.",
    "Details omitted due to double-blind reviewing. A made-up title on the porting of patches, 2021.",
    "Suppressed for anonymity. A made-up title on the porting of patches. In Proc. Int. Conf. Softw. Eng., 2021.",
    "Withheld to preserve anonymity. A made-up title on the porting of patches. In Proc. Int. Conf. Softw. Eng.",
    "Hidden for submission. A made-up title on the porting of patches. In Proc. Int. Conf. Softw. Eng., 2021.",
    "Redacted for anonymity. A made-up title on the porting of patches. In Proc. Int. Conf. Softw. Eng., 2021.",
    "XXX and YYY, “A made-up title on the porting of patches,” in Proc. Int. Conf. Softw. Eng., 2021 (anonymized).",
    "Blinded, “A made-up title on the porting of patches,” in Proc. Int. Conf. Softw. Eng., 2021.",
    "[Blinded for review], “A made-up title on the porting of patches,” in Proc. Int. Conf. Softw. Eng., 2021.",
    "Self-reference hidden. A made-up title on the porting of patches. In Proc. Int. Conf. Softw. Eng., 2021.",
    "Self-citation. A made-up title on the porting of patches. In Proc. Int. Conf. Softw. Eng., 2021.",
    "A replication package of the authors (link removed to keep anonymity), 2021, pp. 1–2.",
    "A made-up title on the porting of patches. Omitted to ensure anonymity. In Proc. Int. Conf. Softw. Eng., 2021.",
    "A made-up title on the porting of patches. Removed to maintain anonymity. In Proc. Int. Conf. Softw. Eng.",
    "A made-up title on the porting of patches. Withheld because of the blind review. In Proc. Int. Conf. Softw. Eng.",
    "A made-up title on the porting of patches. Omitted for blind reviewing. In Proc. Int. Conf. Softw. Eng., 2021.",
    "A. Quill, [redacted], in Proc. Int. Conf. Softw. Eng., 2021.",
    "A. Quill, (blinded), in Proc. Int. Conf. Softw. Eng., 2021.",
    "Own work (authors redacted). A made-up title on the porting of patches. In Proc. Int. Conf. Softw. Eng., 2021.",
    "Author names removed. A made-up title on the porting of patches. In Proc. Int. Conf. Softw. Eng., 2021.",
    "Author details omitted. A made-up title on the porting of patches. In Proc. Int. Conf. Softw. Eng., 2021.",
    "Authors’ own work, anonymized. A made-up title on the porting of patches. In Proc. Int. Conf. Softw. Eng., 2021.",
    "Names withheld, “A made-up title on the porting of patches,” in Proc. Int. Conf. Softw. Eng., 2021.",
    "[Anonymous], “A made-up title on the porting of patches,” in Proc. ICSE, 2021 [anonymous submission].",
    "XXX and YYY, “A made-up title on the porting of patches,” in Proc. Int. Conf. Softw. Eng., 2021. Names hidden.",
    "Our earlier work, “A made-up title on the porting of patches,” in Proc. ICSE, 2021, citation anonymized.",
    "Our earlier work. A made-up title on the porting of patches. Citation suppressed. In Proc. Int. Conf. Softw. Eng.",
    "Under double-blind review, “A made-up title on the porting of patches,” in Proc. Int. Conf. Softw. Eng., 2021.",
    "Under blind review. A made-up title on the porting of patches. In Proc. Int. Conf. Softw. Eng., 2021."])
def test_entry_by_anonymous_or_with_its_details_left_out_hides_a_work_for_the_review(entry):
    assert references._is_hidden(cited(entry, title=TITLE))


@pytest.mark.parametrize("verb", ["omitted", "anonymized", "anonymised", "blinded", "removed", "hidden", "redacted",
                                  "withheld", "suppressed"])
def test_entry_whose_authors_are_left_out_in_any_of_the_words_for_it_hides_a_work_for_the_review(verb):
    assert references._is_hidden(cited(f"Authors {verb}, “{TITLE},” in Proc. Int. Conf. Softw. Eng., 2021."))


@pytest.mark.parametrize("entry", [
    "A. Quill, “Anonymous functions in practice,” in Proc. Int. Conf. Softw. Eng., 2021.",
    "A. Quill, “Double-blinded review at venues of software engineering,” in Proc. Int. Conf. Softw. Eng., 2021.",
    "A. Quill, “Anonymized traces for the review of patches,” in Proc. Int. Conf. Softw. Eng., 2021.",
    "A. Quill, “Patches (hidden Markov models) in practice,” in Proc. Int. Conf. Softw. Eng., 2021.",
    "A. Quill, “Hidden technical debt in made-up build systems,” in Proc. Int. Conf. Softw. Eng., 2021.",
    "Ada Quill. 2021. Hidden technical debt in made-up build systems. In Proceedings of the Made-up Meeting. 1–12.",
    "A. Quill, “Anonymized trace data for the reproducible study of patches,” in Proc. Int. Conf. Softw. Eng., 2021.",
    "Ada Quill. 2021. Anonymized trace data for the reproducible study of patches. In Proc. Made-up Meeting. 1–12.",
    "A. Quill, “Patches that the maintainers withheld,” in Proc. Int. Conf. Softw. Eng., 2021.",
    "A. Quill, “A made-up trial of the review of patches (double-blinded),” in Proc. Int. Conf. Softw. Eng., 2021.",
    "A. Quill, “Reviews of patches with the names of the authors hidden,” Made-up Softw. Eng., vol. 26, 2021.",
    "A. Quill and B. Reed, “Patches under double-blind review,” in Proc. Int. Conf. Softw. Eng., 2021.",
    "Anon Quill and Ben Reed. 2021. A made-up title on the porting of patches. In Proceedings of the Made-up Meeting."])
def test_entry_that_names_a_hidden_thing_in_its_title_hides_no_work(entry):
    assert not references._is_hidden(cited(entry))


@pytest.mark.parametrize("authors", ["authors", "au- thors"])
def test_title_that_ends_a_sentence_with_a_word_for_left_out_hides_no_work(authors):
    title = "How the review of patches changes once the names of the authors are removed"
    entry = (f"Ada Quill and Ben Reed. 2021. {title.replace('authors', authors)}. In Proceedings of the Made-up "
             "Meeting. 101–112.")
    assert not references._is_hidden(cited(entry, title=title))


def test_note_on_what_the_authors_left_out_hides_an_entry_without_a_title():
    assert references._is_hidden(cited("XXX and YYY, 2021. Names hidden.", title=""))


@pytest.mark.parametrize(("entry", "recent"), [
    ("A. Quill, “A made-up title,” in Proc. Int. Conf. Softw. Eng., {this}, pp. 1–12.", True),
    ("A. Quill, “A made-up title,” in Proc. Int. Conf. Softw. Eng., {last}.", True),
    ("A. Quill, “A made-up title,” in Proc. Int. Conf. Softw. Eng.", True),
    ("A. Quill, “A made-up title,” in Proc. Int. Conf. Softw. Eng., {old}.", False),
    ("A. Quill, “A made-up title,” {old}, doi: 10.5555/tse.{this}.1234567, arXiv:{this}.01234.", False)])
def test_newest_year_of_an_entry_says_whether_it_is_recent(entry, recent):
    this = datetime.date.today().year
    assert references._is_recent(cited(entry.format(this=this, last=this - 1, old=this - 2))) is recent


@pytest.mark.parametrize("venue", [
    "in Proceedings of the Made-up Meeting, 2021", "in Proc. Made-up Meeting, 2021", "in Made-up Conference, 2021",
    "in Int. Conf. Made-up Patches, 2021", "in Made-up Symposium, 2021", "in Made-up Symp., 2021",
    "in Made-up Workshop, 2021", "Made-up Journal, 2021", "Made-up Transactions, 2021", "Made-up Trans., 2021",
    "Made-up Letters, 2021", "Made-up Magazine, 2021", "arXiv:2101.00001", "CoRR, 2021", "preprint, 2021",
    "Made-up Review, vol. 3, 2021", "Made-up Review, 2021, pp. 3", "Made-up Review, 2021, Article 12",
    "Made-up Review, 2021, doi: 10.5555/1", "Made-up Review, 2021, 101–112", "Made-up Review, 2021, 101--112",
    "Made-up Review 3, 2021, 12:1–12:25", "in Proc. 3rd Edition of the Made-up Meeting, 2021"])
def test_entry_with_a_venue_a_volume_pages_or_an_identifier_names_an_article(venue):
    assert references._is_article(cited(f"T. Iso and A. Quill, “{TITLE},” {venue}."))


@pytest.mark.parametrize("entry", [
    f"A. Quill and B. Reed, “{TITLE},” in ICSE, 2021.", f"A. Quill and B. Reed, “{TITLE},” in NeurIPS, 2021.",
    f"A. Quill and B. Reed, “{TITLE},” in ICSE’21, pp. 1–12.", f"A. Quill and B. Reed, “{TITLE},” in ESEC/FSE 2021.",
    f"Ada Quill and Ben Reed. 2021. {TITLE}. In ICSE. 2021.", f"Ada Quill and Ben Reed. 2021. {TITLE}. In ICSE ’21.",
    f"Quill, A., Reed, B.: {TITLE}. In: ASE (2021)", f"Ada Quill and Ben Reed. {TITLE}. In ICSE"])
def test_entry_that_goes_on_after_its_title_with_the_short_name_of_a_venue_names_an_article(entry):
    assert references._is_article(cited(entry, title=TITLE))


@pytest.mark.parametrize("venue", [
    "Made-up Softw. Eng. 26(3), 1-34 (2021)", "Made-up Review 26, 3 (2021), 101-112", "Made-up Softw Eng 26(3):1-34",
    "Made-up Review 26 (2021) 101-112", "Made-up Review 26, 101-112, 2021"])
def test_hyphen_between_two_numbers_after_a_volume_an_issue_or_a_year_marks_pages(venue):
    assert references._is_article(cited(f"A. Quill and B. Reed, “{TITLE},” {venue}."))


@pytest.mark.parametrize("rest", [
    "Made-up Review, accessed 2024-03-01", "Made-up Review, accessed: 2024-03-01", "Made-up Review, 2024-03",
    "Made-up Review, 2019-2023", "Made-up Review, 1999–2001", "Made-up Review, 1999--2001",
    "Meadow Press, ISBN 978-3-16-148410-0", "Meadow Press, ISBN: 1-4020-7653-8", "Made-up Review, ISSN: 1573-7616",
    "Made-up Review, ISSN 1573-7616", "Made-up Advisory, CVE-2022-2730", "Made-up Publication 800-162",
    "Made-up Meeting, Springfield, March 21-24, 2022", "Made-up Meeting, Springfield, 3-5 June 2021",
    "Made-up Meeting, Springfield, Sept. 3-5, 2021", "Made-up Survey, 1,993-2,100 developers",
    "Made-up Hub dataset, release range: 14.1.1–15.0.0", "Made-up registry, snapshot for 2026-09-24–2026-09-30",
    "Made-up Review, sections 3.1–3.4", "2021. Implemented in OCaml", "2021. In preparation"])
def test_number_range_that_is_no_range_of_pages_and_a_word_in_capitals_after_other_words_name_no_article(rest):
    assert not references._is_article(cited(f"A. Quill and B. Reed, “{TITLE},” {rest}.", title=TITLE))


def test_word_in_capitals_after_in_inside_a_title_is_no_short_name_of_a_venue():
    title = "An empirical made-up study of bugs in GCC"
    assert not references._is_article(cited(f"A. Quill, “{title},” 2021.", title=title))


@pytest.mark.parametrize(("entry", "title"), [
    (f"A. Quill, “{TITLE},” Made-up Review, 2021.", TITLE),
    ("A. Quill, “Deep patch search,” in Proc. Int. Conf. Softw. Eng., 2021, pp. 101–112.", "Deep patch search"),
    ("D. Kneath, The Art of Made-up Programming, vol. 1, 3rd ed. Springfield: Meadow Press, 1997.",
     "The Art of Made-up Programming"),
    (f"P. Zeller, {BOOK_TITLE}, 2nd ed. Springfield: Meadow Press, 2019, ch. 3, pp. 45–67.", BOOK_TITLE),
    ("Made-up Kernel Organization, “The made-up kernel documentation,” 2019–2023.",
     "The made-up kernel documentation"),
    ("Software and systems engineering — Software testing — Part 1, ISO/IEC/IEEE Std. 29119–1, 2013.",
     "Software and systems engineering — Software testing — Part 1"),
    (("A. Quill, “A made-up doctoral thesis on patches,” Ph.D. dissertation, Dept. Comput. Sci., Meadow Univ., "
     "Springfield, 2019, 1–210."), "A made-up doctoral thesis on patches"),
    (f"A. Quill, “{TITLE},” Meadow Univ., Springfield, Tech. Rep. 12, 2021, pp. 1–20.", TITLE),
    (f"A. Quill, “{TITLE},” RFC 9999, 2021, pp. 1–20.", TITLE),
    (f"A. Quill, “{TITLE},” Zenodo, 2021, doi: 10.5555/1.", TITLE)])
def test_entry_of_a_book_a_web_page_a_standard_a_thesis_a_report_or_an_upload_names_no_article(entry, title):
    assert not references._is_article(cited(entry, title=title))


@pytest.mark.parametrize("publisher", [
    "Chichester: John Wiley & Sons, 2006. DOI: 10.1002/0470023554", "Wiley, 2006, doi: 10.5555/1",
    "Springer, 2019, doi: 10.5555/1", "Springer-Verlag, Berlin, 2019, doi: 10.5555/1",
    "MIT Press, 2006. https://doi.org/10.5555/1", "Cambridge University Press, 2009. DOI: 10.5555/1",
    "Oxford University Press, 2021, doi: 10.5555/1", "O’Reilly Media, 2017, doi: 10.5555/1",
    "Routledge, 1992. doi:10.5555/1"])
def test_entry_that_names_a_publisher_of_books_beside_its_title_names_no_article(publisher):
    assert not references._is_article(cited(f"P. Zeller. {BOOK_TITLE}. {publisher}.", title=BOOK_TITLE))


@pytest.mark.parametrize("venue", [
    "In: Proc. Int. Conf. Softw. Eng., Springer, 2021, pp. 101–112", "Made-up J. Softw., vol. 3, Wiley, 2021",
    "Made-up Journal, Wiley, 2021, doi: 10.5555/1", "In ICSE, Springer, 2021", "LNCS 12076, Springer, 2021, 1–20"])
def test_entry_with_a_publisher_of_books_and_a_venue_a_volume_or_pages_names_an_article(venue):
    assert references._is_article(cited(f"A. Quill, “{TITLE},” {venue}.", title=TITLE))


def test_book_whose_title_dblp_holds_under_other_authors_gets_no_author_mismatch_with_the_online_sources(
        tmp_path, cache, monkeypatch):
    dblp(cache, (BOOK_TITLE, ["Hana Novak"]))
    findings = run(tmp_path, cache, monkeypatch, f"P. Zeller. {BOOK_TITLE}. MIT Press, 2006. doi: 10.5555/1.")
    assert not by_check(findings, "references.author-mismatch")


@pytest.mark.parametrize("mark", [
    "3rd ed.", "second edition", "Revised Ed.", "new edition", "ch. 3", "chap. 3", "Chapter 3", "IEEE Std 1012-2016",
    "Standard 1012", "ISO 26262", "RFC 9999", "Master’s thesis", "Ph.D. dissertation", "Tech. Rep. 12",
    "Technical Report 12", "Zenodo", "figshare", "Dryad", "Harvard Dataverse", "Software Heritage"])
def test_each_mark_of_a_work_that_the_databases_often_lack_makes_an_entry_with_pages_no_article(mark):
    assert not references._is_article(cited(f"{ENTRY[:-1]}, {mark}.", title=TITLE))


@pytest.mark.parametrize("venue", [
    "presented at the Made-up Developer Conference, Springfield, 2021, Paper 12",
    "keynote at the Made-up Kernel Workshop, 2021", "invited talk, Made-up Symposium, 2021",
    "talk at the Made-up Symposium, 2021", "Made-up Engineering Blog, vol. 3, 2021, pp. 1–3",
    "in ICLR Blog Track, 2022"])
def test_entry_of_a_talk_or_a_blog_post_names_no_article(venue):
    assert not references._is_article(cited(f"A. Quill, “{TITLE},” {venue}.", title=TITLE))


@pytest.mark.parametrize("title", [
    "A thesis on the standard 2 of patches", "Lessons presented at a keynote and an invited talk on a blog"])
def test_word_such_as_thesis_in_the_title_of_an_article_leaves_it_an_article(title):
    assert references._is_article(cited(ENTRY.replace(TITLE, title), title=title))


def test_word_such_as_thesis_in_a_title_that_a_line_end_cut_in_the_entry_leaves_an_article():
    title = "A thesis on the backporting of patches"
    cut = ENTRY.replace(TITLE, "A thesis on the back- porting of patches")
    assert references._is_article(cited(cut, title=title))


def test_short_name_of_a_venue_after_a_title_that_a_line_end_cut_in_the_entry_names_an_article():
    title = "A made-up title on the backporting of patches"
    cut = "A. Quill and B. Reed, “A made-up title on the back- porting of patches,” in ICSE, 2021."
    assert references._is_article(cited(cut, title=title))


def test_online_false_asks_no_online_source(tmp_path, cache, monkeypatch, indexes):
    run(tmp_path, cache, monkeypatch, WITH_DOI, ENTRY, online=False, online_titles=True)
    assert indexes.nothing_asked()


def test_titles_off_asks_the_registries_about_the_identifiers_and_sends_no_title(tmp_path, cache, monkeypatch,
                                                                                indexes):
    run(tmp_path, cache, monkeypatch, WITH_DOI, f"{ENTRY[:-1]}, arXiv:1706.03762.", BOOK, online_titles=False)
    assert indexes.asked["dois"] == [["10.48550/arxiv.1706.03762", DOI]]
    assert not any(indexes.asked[source] for source in open_indexes.TITLE_SEARCHES)


def test_datacite_gets_an_old_arxiv_id_without_its_subject_class_as_arxiv_registers_it(tmp_path, cache, monkeypatch,
                                                                                       indexes):
    indexes.dois["10.48550/arxiv.cs/0601001"] = Work(TITLE, ("Ada Quill", "Ben Reed"))
    findings = run(tmp_path, cache, monkeypatch, f"A. Quill and B. Reed, “{TITLE},” 2006, arXiv:cs.SE/0601001.",
                   online_titles=False)
    assert indexes.asked["dois"] == [["10.48550/arxiv.cs/0601001"]]
    assert summary(findings).endswith("1 found, 0 not found, 0 with other authors or identifiers, 0 not looked up")


def test_crossref_gets_the_dois_that_datacite_does_not_hold_and_confirms_a_reference(tmp_path, cache, monkeypatch,
                                                                                     indexes):
    indexes.dois["10.5555/zenodo.1"] = Work("A made-up data set on patches", ("Ada Quill",))
    indexes.crossref_dois[DOI] = Work(TITLE.upper(), ("Ada Quill", "Ben Reed"))
    data = "A. Quill, A made-up data set on patches. Zenodo, 2021, doi: 10.5555/zenodo.1."
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI, data, online_titles=False)
    assert indexes.asked["dois"] == [[DOI, "10.5555/zenodo.1"]]
    assert indexes.asked["crossref_dois"] == [[DOI]]
    assert indexes.asked["agencies"] == []
    assert summary(findings).startswith("2 references checked with DOI and arXiv ID lookups: 2 found")


def test_crossref_that_does_not_answer_leaves_the_records_of_datacite(tmp_path, cache, monkeypatch, indexes):
    indexes.down = {"crossref_dois"}
    indexes.dois[DOI] = Work(TITLE, ("Ada Quill",))
    other = ("C. Marsh, “A second made-up title on the porting of patches,” in Proc. Int. Conf. Softw. Eng., 2021, "
             "doi: 10.5555/1.")
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI, other, online_titles=False)
    [missing] = by_check(findings, "references.not-found")
    assert missing.message.startswith("Reference [2] ") and missing.message.endswith(NOT_FOUND_IN_DBLP)


def test_doi_of_another_registration_agency_gets_a_note_and_no_warning(tmp_path, cache, monkeypatch, indexes):
    indexes.agencies[DOI] = "ISTIC"
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI, online_titles=False)
    assert indexes.asked["agencies"] == [[DOI]]
    assert not by_check(findings, "references.not-found")
    assert by_check(findings, "references.unconfirmed")[0].message.startswith("Reference [1] was not found, as is")
    assert summary(findings).endswith("0 found, 1 not found, 0 with other authors or identifiers, 0 not looked up")


def test_reference_with_a_doi_of_another_registration_agency_goes_on_to_the_title_lookups(tmp_path, cache, monkeypatch,
                                                                                         indexes):
    indexes.agencies[DOI] = "JaLC"
    indexes.titles["OpenAlex"][TITLE] = [Work(TITLE, ("Ada Quill", "Ben Reed"))]
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI)
    assert indexes.asked["OpenAlex"] == [TITLE]
    assert summary(findings).startswith("1 reference checked with online title lookups: 1 found")


@pytest.mark.parametrize("record", [
    Work("机器学习软件工程的虚构标题", ("张伟", "陈丽")), Work("Заголовок статьи о переносе исправлений", ("Иван Иванов",)),
    Work("", ("Petra Zeller",))])
def test_record_of_a_doi_without_a_title_or_under_a_title_in_another_script_gets_a_note_and_no_warning(
        tmp_path, cache, monkeypatch, indexes, record):
    indexes.crossref_dois[DOI] = record
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI, online_titles=False)
    assert not by_check(findings, "references.not-found")
    assert len(by_check(findings, "references.unconfirmed")) == 1


def test_reference_whose_doi_crossref_holds_is_not_looked_up_while_crossref_does_not_answer(tmp_path, cache,
                                                                                           monkeypatch, indexes):
    indexes.down = {"crossref_dois"}
    indexes.dois["10.5555/zenodo.1"] = Work("A made-up data set on patches", ("Ada Quill",))
    indexes.agencies[DOI] = "Crossref"
    data = "A. Quill, A made-up data set on patches. Zenodo, 2021, doi: 10.5555/zenodo.1."
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI, data, online_titles=False)
    assert indexes.asked["agencies"] == [[DOI]]
    assert not by_check(findings, "references.not-found")
    assert by_check(findings, "references.unchecked")[0].message == (
        "Reference [1] was not looked up, since the lookup failed at CrossRef. A later run repeats the lookup")
    assert summary(findings).endswith("1 found, 0 not found, 0 with other authors or identifiers, 1 not looked up")


def test_reference_with_a_doi_is_not_looked_up_while_no_registry_answers(tmp_path, cache, monkeypatch, indexes):
    indexes.down = {"dois", "crossref_dois", "agencies"}
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI, online_titles=False)
    assert not by_check(findings, "references.not-found")
    assert by_check(findings, "references.unchecked")[0].message.startswith(
        "Reference [1] was not looked up, since the lookup failed at DataCite, CrossRef, doi.org.")


def test_note_on_failed_lookups_names_for_each_reference_the_sources_that_failed_for_it(tmp_path, cache, monkeypatch,
                                                                                        indexes):
    indexes.down = {"crossref_dois", "OpenAlex"}
    indexes.agencies[DOI] = "Crossref"
    second = ENTRY.replace(TITLE, "A second made-up title on the review of fixes")
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI, second, WITH_DOI)
    notes = by_check(findings, "references.unchecked")
    assert [note.message.removesuffix(". A later run repeats the lookup") for note in notes] == [
        "References [1] and [3] were not looked up, since the lookup failed at CrossRef, OpenAlex",
        "Reference [2] was not looked up, since the lookup failed at OpenAlex"]
    assert [note.evidence for note in notes] == [f"[1] {TITLE}; [3] {TITLE}",
                                                 "[2] A second made-up title on the review of fixes"]


def test_data_set_with_a_doi_of_datacite_is_not_looked_up_while_datacite_does_not_answer(tmp_path, cache, monkeypatch,
                                                                                        indexes):
    indexes.down = {"dois", "DataCite"}
    indexes.agencies["10.5555/zenodo.1"] = "DataCite"
    data = ("A. Quill, “A made-up data set on patches of stable branches,” in Proc. Int. Conf. Softw. Eng., 2021, "
            "doi: 10.5555/zenodo.1.")
    findings = run(tmp_path, cache, monkeypatch, data)
    assert not by_check(findings, "references.not-found")
    assert by_check(findings, "references.unchecked")[0].message.startswith(
        "Reference [1] was not looked up, since the lookup failed at DataCite.")


def test_doi_that_no_agency_holds_leaves_a_warning_also_while_a_registry_does_not_answer(tmp_path, cache, monkeypatch,
                                                                                        indexes):
    indexes.down = {"dois", "crossref_dois"}
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI, online_titles=False)
    assert by_check(findings, "references.not-found")[0].message.endswith(NOT_FOUND_IN_DBLP)
    assert not by_check(findings, "references.unchecked")


def test_registry_keeps_the_records_of_the_requests_that_it_answered():
    def lookup(dois):
        if "10.5555/100" in dois:
            raise OSError("made-up outage")
        return {doi: Work(TITLE, ()) for doi in dois}

    dois = [f"10.5555/{number}" for number in range(120)]
    found, unanswered = references._registry_answer(lookup, dois)
    assert (sorted(found), sorted(unanswered)) == (sorted(dois[:100]), sorted(dois[100:]))


def test_registry_gets_no_further_request_once_three_requests_stay_without_an_answer():
    asked = []

    def lookup(dois):
        asked.append(len(dois))
        raise OSError("made-up outage")

    found, unanswered = references._registry_answer(lookup, [f"10.5555/{number}" for number in range(230)])
    assert (asked, found, len(unanswered)) == ([50, 50, 50], {}, 230)


def test_registry_is_asked_on_while_its_requests_fail_only_now_and_then():
    asked = []

    def lookup(dois):
        asked.append(len(dois))
        if len(asked) % 2:
            raise OSError("made-up outage")
        return {}

    _found, unanswered = references._registry_answer(lookup, [f"10.5555/{number}" for number in range(400)])
    assert (len(asked), len(unanswered)) == (8, 200)


def test_record_of_a_doi_under_another_title_confirms_a_reference_that_names_half_of_its_authors(tmp_path, cache,
                                                                                                 monkeypatch, indexes):
    indexes.crossref_dois[DOI] = Work("A made-up title of the journal version", ("Ada Quill", "Hana Novak"))
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI, online_titles=False)
    assert not by_check(findings, "references.not-found")


@pytest.mark.parametrize(("registry", "source"), [("dois", "DataCite"), ("crossref_dois", "CrossRef")])
def test_record_of_a_doi_under_the_cited_title_with_other_authors_is_reported_as_an_author_mismatch(
        tmp_path, cache, monkeypatch, indexes, registry, source):
    getattr(indexes, registry)[DOI] = Work(TITLE, ("Petra Zeller", "Hana Novak"))
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI)
    [mismatch] = by_check(findings, "references.author-mismatch")
    assert mismatch.message.endswith(f"matches a title in {source} whose authors differ: Petra Zeller, Hana Novak")
    assert not by_check(findings, "references.not-found")
    assert not by_check(findings, "references.identifier-mismatch")


def test_record_of_a_doi_under_the_main_title_of_the_entry_with_other_authors_is_an_author_mismatch(
        tmp_path, cache, monkeypatch, indexes):
    title = f"{TITLE}: A field study"
    indexes.crossref_dois[DOI] = Work(TITLE, ("Petra Zeller",))
    findings = run(tmp_path, cache, monkeypatch, f"A. Quill, “{title},” in Proc. Int. Conf. Softw. Eng., doi: {DOI}.")
    assert by_check(findings, "references.author-mismatch")[0].message.endswith("whose authors differ: Petra Zeller")


def test_record_of_a_doi_with_other_authors_leaves_the_mismatch_that_dblp_gave(tmp_path, cache, monkeypatch, indexes):
    dblp(cache, (TITLE, OTHERS))
    indexes.crossref_dois[DOI] = Work(TITLE, ("Carla Marsh",))
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI)
    [mismatch] = by_check(findings, "references.author-mismatch")
    assert mismatch.message.endswith("matches a title in DBLP whose authors differ: Petra Zeller, Hana Novak")


@pytest.mark.parametrize("authors", [("Ada Quill", "Ben Reed"), ()])
def test_record_of_a_doi_of_the_cited_authors_or_of_none_confirms_an_article_that_dblp_holds_under_other_authors(
        tmp_path, cache, monkeypatch, indexes, authors):
    dblp(cache, (TITLE, OTHERS))
    indexes.crossref_dois[DOI] = Work(TITLE, authors)
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI, online_titles=False)
    assert [finding.check for finding in findings] == ["references.summary"]


@pytest.mark.parametrize(("title", "found"), [(TITLE, 1), (f"{TITLE}: A field study", 0)])
def test_record_of_a_doi_without_authors_confirms_only_a_reference_under_nearly_its_whole_title(
        tmp_path, cache, monkeypatch, indexes, title, found):
    indexes.crossref_dois[DOI] = Work(TITLE, ())
    findings = run(tmp_path, cache, monkeypatch, f"A. Quill, “{title},” in Proc. Int. Conf. Softw. Eng., doi: {DOI}.",
                   online_titles=False)
    assert summary(findings).endswith(f"{found} found, {1 - found} not found, 0 with other authors or identifiers, "
                                      "0 not looked up")
    assert not by_check(findings, "references.identifier-mismatch")


def test_record_of_the_journal_under_a_doi_does_not_confirm_a_reference(tmp_path, cache, monkeypatch, indexes):
    # In this style the name of the journal is a field of the entry, as its title is.
    journal = "Made-up Journal of Software Maintenance"
    indexes.crossref_dois["10.5555/mjsm"] = Work(journal, (), container=True)
    entry = f"Quill, A., & Reed, B. (2021). {TITLE}. {journal}, 26(3), 1–34. https://doi.org/10.5555/mjsm"
    findings = run(tmp_path, cache, monkeypatch, entry, online_titles=False)
    assert by_check(findings, "references.not-found")[0].message.endswith("was not found in DBLP, CrossRef")


@pytest.mark.parametrize("authors", [("Petra Zeller",), ()])
def test_record_of_a_whole_publication_under_a_doi_confirms_a_reference_to_that_publication(
        tmp_path, cache, monkeypatch, indexes, authors):
    indexes.crossref_dois[DOI] = Work(BOOK_TITLE, authors, container=True)
    findings = run(tmp_path, cache, monkeypatch, f"{BOOK[:-1]}, doi: {DOI}.", online_titles=False)
    assert [finding.check for finding in findings] == ["references.summary"]


def test_reference_not_found_names_the_work_that_its_doi_belongs_to(tmp_path, cache, monkeypatch, indexes):
    indexes.crossref_dois[DOI] = OTHER_WORK
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI, online_titles=False)
    [missing] = by_check(findings, "references.not-found")
    assert missing.message == (f'Reference [1] "{TITLE}" was not found in DBLP, CrossRef. Its DOI or arXiv ID belongs '
                               'to "Another made-up title on flaky builds"')
    assert not by_check(findings, "references.identifier-mismatch")


def test_doi_of_another_work_is_reported_for_a_reference_that_a_source_holds(tmp_path, cache, monkeypatch, indexes):
    indexes.crossref_dois[DOI] = OTHER_WORK
    indexes.titles["CrossRef"][TITLE] = [Work(TITLE, ("Ada Quill", "Ben Reed"))]
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI)
    [found] = by_check(findings, "references.identifier-mismatch")
    assert found.severity is Severity.WARNING
    assert found.message == (f'Reference [1] "{TITLE}" gives the DOI or arXiv ID of another work, "Another made-up '
                             'title on flaky builds"')
    assert not by_check(findings, "references.not-found") and not by_check(findings, "references.author-mismatch")
    assert summary(findings).endswith("0 found, 0 not found, 1 with other authors or identifiers, 0 not looked up")


STANDARD = "Example std 802.1XYbw-2013: Media access control (MAC) safety — amendment 2: Extended packet numbering"


@pytest.mark.parametrize(("record", "reported"), [
    (("Example Standard for Local and metropolitan area networksMedia Access Control (MAC) Safety Amendment 2: "
      "Extended Packet Numbering"), False),
    ("Example Standard for the Extended Numbering of Garden Tools", True)])
def test_doi_record_under_another_form_of_a_title_that_a_source_holds_is_no_other_work(tmp_path, cache, monkeypatch,
                                                                                       indexes, record, reported):
    indexes.crossref_dois[DOI] = Work(record, ())
    indexes.titles["CrossRef"][STANDARD] = [Work(STANDARD, ())]
    findings = run(tmp_path, cache, monkeypatch, f"Example Body. {STANDARD}, 2013. URL https://doi.org/{DOI}.")
    assert bool(by_check(findings, "references.identifier-mismatch")) is reported
    assert not by_check(findings, "references.not-found")


def test_doi_of_a_work_of_other_authors_under_a_twin_title_is_reported(tmp_path, cache, monkeypatch, indexes):
    cited = "An empirical study of flaky tests in Python"
    indexes.crossref_dois[DOI] = Work("An empirical study of flaky tests in JavaScript", ("Petra Zeller",))
    indexes.titles["CrossRef"][cited] = [Work(cited, ("Ada Quill",))]
    findings = run(tmp_path, cache, monkeypatch, f"A. Quill. {cited}. 2021. https://doi.org/{DOI}.")
    assert len(by_check(findings, "references.identifier-mismatch")) == 1


@pytest.mark.parametrize(("entry", "title"), [
    (TECH_REPORT, TITLE), (f"A. Quill, “{TITLE},” Zenodo, 2021, doi: {DOI}.", TITLE),
    (f"A. Quill, “Deep patch search,” Meadow Press, 2021, doi: {DOI}.", "Deep patch search")])
def test_doi_of_a_work_under_a_title_of_other_words_is_reported_for_a_reference_that_is_no_article(
        tmp_path, cache, monkeypatch, indexes, entry, title):
    indexes.crossref_dois[DOI] = Work("Compiler warnings in an unrelated study", ("Petra Zeller",))
    findings = run(tmp_path, cache, monkeypatch, entry, online_titles=False)
    [found] = by_check(findings, "references.identifier-mismatch")
    assert found.message.endswith('gives the DOI or arXiv ID of another work, "Compiler warnings in an unrelated study"')
    assert not by_check(findings, "references.unconfirmed") and not by_check(findings, "references.not-found")
    assert summary(findings).endswith("0 found, 0 not found, 1 with other authors or identifiers, 0 not looked up")


def test_doi_of_a_record_that_shares_words_with_the_title_of_a_report_gives_the_note_alone(tmp_path, cache,
                                                                                           monkeypatch, indexes):
    indexes.crossref_dois[DOI] = Work("Data on the porting of patches to stable branches", ("Petra Zeller",))
    findings = run(tmp_path, cache, monkeypatch, TECH_REPORT, online_titles=False)
    assert [finding.check for finding in findings] == ["references.unconfirmed", "references.summary"]
    assert findings[1].message.endswith("0 found, 1 not found, 0 with other authors or identifiers, 0 not looked up")


@pytest.mark.parametrize("record", [
    Work("Proc. Int. Conf. Softw. Eng.", ("Petra Zeller",)),
    Work("Proceedings of the 43rd International Conference on Software Engineering", (), container=True),
    Work("机器学习软件工程的虚构标题", ("Petra Zeller",)), Work("", ("Petra Zeller",))])
def test_doi_of_the_volume_or_under_a_title_in_another_script_is_no_other_work(tmp_path, cache, monkeypatch, indexes,
                                                                               record):
    indexes.crossref_dois[DOI] = record
    indexes.titles["CrossRef"][TITLE] = [Work(TITLE, ("Ada Quill", "Ben Reed"))]
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI)
    assert not by_check(findings, "references.identifier-mismatch")
    assert summary(findings).startswith("1 reference checked with online title lookups: 1 found")


def test_arxiv_record_that_bears_the_cited_title_confirms_a_reference(tmp_path, cache, monkeypatch, indexes):
    indexes.dois["10.48550/arxiv.2101.00001"] = Work(TITLE, ("The Made-up Collaboration",))
    findings = run(tmp_path, cache, monkeypatch, f"{ENTRY[:-1]}, arXiv:2101.00001.", online_titles=False)
    assert summary(findings).endswith("1 found, 0 not found, 0 with other authors or identifiers, 0 not looked up")


def test_arxiv_record_of_the_cited_authors_under_another_title_confirms_a_reference(tmp_path, cache, monkeypatch,
                                                                                   indexes):
    indexes.dois["10.48550/arxiv.2101.00001"] = Work("Porting patches between made-up branches", ("Ada Quill",
                                                                                                 "Ben Reed"))
    findings = run(tmp_path, cache, monkeypatch, f"{ENTRY[:-1]}, arXiv:2101.00001.", online_titles=False)
    assert not by_check(findings, "references.not-found")


def test_record_of_the_cited_authors_under_a_title_of_other_words_neither_confirms_nor_counts_as_another_work(
        tmp_path, cache, monkeypatch, indexes):
    indexes.crossref_dois[DOI] = Work("A real work on something else entirely", ("Ada Quill",))
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI, online_titles=False)
    assert by_check(findings, "references.not-found")[0].message.endswith("was not found in DBLP, CrossRef")


def test_record_without_authors_under_a_title_of_other_words_is_another_work(tmp_path, cache, monkeypatch, indexes):
    indexes.crossref_dois[DOI] = Work("A real work on something else entirely", ())
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI, online_titles=False)
    assert by_check(findings, "references.not-found")[0].message.endswith(
        'Its DOI or arXiv ID belongs to "A real work on something else entirely"')


def test_preprint_under_its_earlier_title_cited_with_et_al_is_found(tmp_path, cache, monkeypatch, indexes):
    indexes.dois["10.48550/arxiv.2101.00001"] = Work("Porting patches: an earlier made-up title", (
        "Ada Quill", "Ben Reed", "Carla Marsh", "Dele Okafor", "Erik Lindqvist", "Hana Novak", "Petra Zeller"))
    entry = f"A. Quill et al., “{TITLE},” {VENUE[:-1]}, arXiv:2101.00001."
    findings = run(tmp_path, cache, monkeypatch, entry, online_titles=False)
    assert summary(findings).endswith("1 found, 0 not found, 0 with other authors or identifiers, 0 not looked up")


def test_doi_cut_after_a_period_is_compared_with_the_record_of_the_paper_beside_that_of_its_volume(
        tmp_path, cache, monkeypatch, indexes):
    cut = f"{ENTRY[:-1]}, doi: 10.5555/3377811. 3380362."
    assert cited(cut).dois == ("10.5555/3377811", "10.5555/3377811.3380362")
    indexes.crossref_dois["10.5555/3377811"] = Work("Proceedings of a made-up meeting on patches", (), container=True)
    indexes.crossref_dois["10.5555/3377811.3380362"] = Work(TITLE, ("Ada Quill", "Ben Reed"))
    findings = run(tmp_path, cache, monkeypatch, cut, online_titles=False)
    assert [finding.check for finding in findings] == ["references.summary"]


def test_record_of_a_doi_without_the_cited_subtitle_confirms_a_reference(tmp_path, cache, monkeypatch, indexes):
    indexes.crossref_dois[DOI] = Work(TITLE, ("Ada Quill",))
    entry = f"A. Quill, “{TITLE}: A field study,” in Proc. Int. Conf. Softw. Eng., doi: {DOI}."
    findings = run(tmp_path, cache, monkeypatch, entry, online_titles=False)
    assert [finding.check for finding in findings] == ["references.summary"]


def test_doi_of_another_work_is_reported_also_while_openalex_does_not_answer(tmp_path, cache, monkeypatch, indexes):
    indexes.crossref_dois[DOI] = OTHER_WORK
    indexes.down = {"OpenAlex"}
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI)
    assert len(by_check(findings, "references.identifier-mismatch")) == 1
    assert not by_check(findings, "references.unchecked") and not by_check(findings, "references.not-found")


def test_reference_with_an_arxiv_id_is_not_looked_up_while_datacite_does_not_answer(tmp_path, cache, monkeypatch,
                                                                                   indexes):
    indexes.down = {"dois"}
    findings = run(tmp_path, cache, monkeypatch, f"{ENTRY[:-1]}, arXiv:2101.00001.", online_titles=False)
    assert not by_check(findings, "references.not-found")
    assert by_check(findings, "references.unchecked")[0].message == (
        "Reference [1] was not looked up, since the lookup failed at DataCite. A later run repeats the lookup")


def test_crossref_gets_the_title_of_each_article_with_its_first_cited_author_and_its_year(tmp_path, cache,
                                                                                          monkeypatch, indexes):
    run(tmp_path, cache, monkeypatch, ENTRY, BOOK)
    assert indexes.questions == [open_indexes.Question(TITLE, "quill", "2021")]


def test_crossref_record_with_the_title_and_the_cited_authors_confirms_a_reference(tmp_path, cache, monkeypatch,
                                                                                   indexes):
    indexes.titles["CrossRef"][TITLE] = [Work("A made-up title on flaky builds", ("Ada Quill",)),
                                         Work(TITLE, ("Ada Quill", "Ben Reed"))]
    findings = run(tmp_path, cache, monkeypatch, ENTRY)
    assert [finding.check for finding in findings] == ["references.summary"]
    assert indexes.asked["DataCite"] == [] and indexes.asked["OpenAlex"] == []


def test_crossref_record_of_one_of_three_cited_authors_is_an_author_mismatch(tmp_path, cache, monkeypatch, indexes):
    entry = ENTRY.replace("A. Quill and B. Reed", "A. Quill, T. Brennan, and K. Ito")
    indexes.titles["CrossRef"][TITLE] = [Work(TITLE, ("Ada Quill", "Petra Zeller"))]
    findings = run(tmp_path, cache, monkeypatch, entry)
    [mismatch] = by_check(findings, "references.author-mismatch")
    assert mismatch.message.endswith("matches a title in CrossRef whose authors differ: Ada Quill, Petra Zeller")


def test_reference_whose_crossref_lookup_failed_gets_a_note_and_no_warning(tmp_path, cache, monkeypatch, indexes):
    indexes.down = {"CrossRef"}
    findings = run(tmp_path, cache, monkeypatch, ENTRY)
    [note] = by_check(findings, "references.unchecked")
    assert note.severity is Severity.INFO
    assert note.message == ("Reference [1] was not looked up, since the lookup failed at CrossRef. A later run repeats "
                            "the lookup")
    assert not by_check(findings, "references.not-found")
    assert summary(findings).endswith("0 found, 0 not found, 0 with other authors or identifiers, 1 not looked up")


def test_datacite_record_with_the_title_and_a_cited_author_confirms_a_reference(tmp_path, cache, monkeypatch, indexes):
    indexes.titles["DataCite"][TITLE] = [Work("Another made-up title on patches", ("Ada Quill",)),
                                         Work(TITLE, ("Ada Quill",))]
    findings = run(tmp_path, cache, monkeypatch, ENTRY)
    assert not by_check(findings, "references.not-found")
    assert indexes.asked["OpenAlex"] == []


def test_openalex_record_with_the_title_and_a_cited_author_confirms_a_reference(tmp_path, cache, monkeypatch, indexes):
    indexes.titles["OpenAlex"][TITLE] = [Work(TITLE.upper(), ("Ben Reed", "Hana Novak"))]
    findings = run(tmp_path, cache, monkeypatch, ENTRY)
    assert summary(findings).startswith("1 reference checked with online title lookups: 1 found")


def test_index_record_of_other_authors_under_the_title_is_reported_as_an_author_mismatch(tmp_path, cache, monkeypatch,
                                                                                        indexes):
    indexes.titles["DataCite"][TITLE] = [Work(TITLE, ("Petra Zeller",))]
    indexes.titles["OpenAlex"][TITLE] = [Work(TITLE, ("Hana Novak",))]
    findings = run(tmp_path, cache, monkeypatch, ENTRY)
    [mismatch] = by_check(findings, "references.author-mismatch")
    assert mismatch.message.endswith("matches a title in DataCite whose authors differ: Petra Zeller")
    assert not by_check(findings, "references.not-found")


@pytest.mark.parametrize(("authors", "entry"), [
    (("Bo An", "Petra Zeller"), ENTRY.replace(TITLE, "An empirical made-up study of ported patches")),
    (("Hoh Peter In", "Petra Zeller"), ENTRY), (("Sindhu A", "Petra Zeller"), ENTRY),
    (("Jonathan May", "Petra Zeller"), ENTRY.replace("2021", "May 2021")),
    (("Petra Zeller", "Hana Novak", "Yan Al"), ENTRY.replace("A. Quill and B. Reed", "A. Quill et al."))])
def test_record_of_other_authors_whose_family_name_is_a_word_of_the_entry_does_not_confirm(
        tmp_path, cache, monkeypatch, indexes, authors, entry):
    title = entry.split("“")[1].split(",”")[0]
    indexes.titles["OpenAlex"][title] = [Work(title, authors)]
    findings = run(tmp_path, cache, monkeypatch, entry)
    assert len(by_check(findings, "references.author-mismatch")) == 1
    assert summary(findings).startswith("1 reference checked with online title lookups: 0 found")


def test_work_cited_under_its_consortium_is_found_in_a_record_that_names_the_members(tmp_path, cache, monkeypatch,
                                                                                    indexes):
    indexes.titles["OpenAlex"][TITLE] = [Work(TITLE, ("Hana Novak", "Petra Zeller", "Carla Marsh"))]
    findings = run(tmp_path, cache, monkeypatch, ENTRY.replace("A. Quill and B. Reed", "The Made-up Collaboration"))
    assert [finding.check for finding in findings] == ["references.summary"]


@pytest.mark.parametrize("author", ["The Made-up Collaboration", "Madeup-AI"])
def test_work_cited_under_its_members_is_found_in_a_record_that_names_the_consortium_or_the_company(
        tmp_path, cache, monkeypatch, indexes, author):
    indexes.titles["OpenAlex"][TITLE] = [Work(TITLE, (author,))]
    assert [finding.check for finding in run(tmp_path, cache, monkeypatch, ENTRY)] == ["references.summary"]


def test_index_record_with_the_family_name_first_confirms_a_reference(tmp_path, cache, monkeypatch, indexes):
    indexes.titles["OpenAlex"][TITLE] = [Work(TITLE, ("Zhang Wei", "Chen Li"))]
    findings = run(tmp_path, cache, monkeypatch, ENTRY.replace("A. Quill and B. Reed", "W. Zhang and L. Chen"))
    assert not by_check(findings, "references.not-found") and not by_check(findings, "references.author-mismatch")


@pytest.mark.parametrize("authors", [(), ("张伟", "陈丽")])
def test_index_record_without_an_author_to_compare_confirms_a_reference_by_its_title(tmp_path, cache, monkeypatch,
                                                                                    indexes, authors):
    indexes.titles["OpenAlex"][TITLE] = [Work(TITLE, authors)]
    findings = run(tmp_path, cache, monkeypatch, ENTRY)
    assert summary(findings).startswith("1 reference checked with online title lookups: 1 found")


def test_index_record_without_an_author_under_the_main_title_alone_does_not_confirm_a_reference(
        tmp_path, cache, monkeypatch, indexes):
    title = f"{TITLE}: A field study"
    indexes.titles["OpenAlex"][title] = [Work(TITLE, ())]
    findings = run(tmp_path, cache, monkeypatch, ENTRY.replace(TITLE, title))
    assert len(by_check(findings, "references.not-found")) == 1


def test_index_record_without_an_author_does_not_confirm_beside_a_record_of_other_authors_under_the_main_title(
        tmp_path, cache, monkeypatch, indexes):
    title = f"{TITLE}: A field study"
    indexes.titles["OpenAlex"][title] = [Work(title, ()), Work(TITLE, ("Petra Zeller",))]
    findings = run(tmp_path, cache, monkeypatch, ENTRY.replace(TITLE, title))
    assert len(by_check(findings, "references.not-found")) == 1
    assert not by_check(findings, "references.author-mismatch")


def test_index_record_without_an_author_does_not_confirm_a_title_that_dblp_holds_under_other_authors(
        tmp_path, cache, monkeypatch, indexes):
    dblp(cache, (TITLE, OTHERS))
    indexes.titles["OpenAlex"][TITLE] = [Work(TITLE, ())]
    findings = run(tmp_path, cache, monkeypatch, ENTRY)
    assert len(by_check(findings, "references.author-mismatch")) == 1


def test_index_record_of_the_cited_authors_confirms_beside_a_record_of_other_authors(tmp_path, cache, monkeypatch,
                                                                                    indexes):
    indexes.titles["OpenAlex"][TITLE] = [Work(TITLE, ("Petra Zeller",)), Work(TITLE, ()), Work(TITLE, ("Ada Quill",))]
    findings = run(tmp_path, cache, monkeypatch, ENTRY)
    assert not by_check(findings, "references.author-mismatch") and not by_check(findings, "references.not-found")


def test_index_record_without_the_cited_subtitle_confirms_a_reference(tmp_path, cache, monkeypatch, indexes):
    title = f"{TITLE}: A field study"
    indexes.titles["OpenAlex"][title] = [Work(TITLE, ("Ada Quill", "Ben Reed"))]
    assert not by_check(run(tmp_path, cache, monkeypatch, ENTRY.replace(TITLE, title)), "references.not-found")


def test_index_record_with_a_subtitle_that_the_entry_leaves_out_confirms_a_reference(tmp_path, cache, monkeypatch,
                                                                                    indexes):
    indexes.titles["OpenAlex"][TITLE] = [Work(f"{TITLE}: A field study", ("Ada Quill", "Ben Reed"))]
    assert not by_check(run(tmp_path, cache, monkeypatch, ENTRY), "references.not-found")


def test_index_record_of_a_cited_author_under_another_title_does_not_confirm_a_reference(tmp_path, cache, monkeypatch,
                                                                                        indexes):
    indexes.titles["DataCite"][TITLE] = [Work("A made-up study on the porting of fixes to stable branches",
                                              ("Ada Quill", "Ben Reed"))]
    assert len(by_check(run(tmp_path, cache, monkeypatch, ENTRY), "references.not-found")) == 1


def test_lookup_that_ends_early_leaves_a_reference_not_looked_up_and_the_check_running(tmp_path, cache, monkeypatch,
                                                                                      indexes):
    def cut(question):
        raise http.client.IncompleteRead(b'{"results": [', 987)

    monkeypatch.setitem(open_indexes.TITLE_SEARCHES, "OpenAlex", cut)
    findings = run(tmp_path, cache, monkeypatch, ENTRY)
    assert by_check(findings, "references.unchecked")[0].message.startswith(
        "Reference [1] was not looked up, since the lookup failed at OpenAlex.")


def test_second_run_asks_no_index_again_for_a_title_that_the_first_run_looked_up(tmp_path, cache, monkeypatch, indexes):
    first = run(tmp_path, cache, monkeypatch, ENTRY)
    asked = {name: list(titles) for name, titles in indexes.asked.items()}
    second = run(tmp_path, cache, monkeypatch, ENTRY)
    assert asked["OpenAlex"] == [TITLE, "A made-up title on", "the porting of patches"]
    assert indexes.asked == asked
    assert [finding.message for finding in first] == [finding.message for finding in second]


def test_lookup_that_failed_is_asked_again_in_the_next_run(tmp_path, cache, monkeypatch, indexes):
    indexes.down = {"OpenAlex"}
    run(tmp_path, cache, monkeypatch, ENTRY)
    failed = len(indexes.asked["OpenAlex"])
    indexes.down = set()
    findings = run(tmp_path, cache, monkeypatch, ENTRY)
    assert indexes.asked["OpenAlex"][failed:] == [TITLE, "A made-up title on", "the porting of patches"]
    assert len(by_check(findings, "references.not-found")) == 1


def test_openalex_and_crossref_get_only_the_references_that_the_check_would_report(tmp_path, cache, monkeypatch,
                                                                                   indexes):
    findings = run(tmp_path, cache, monkeypatch, ENTRY, BOOK, SHORT)
    assert sorted(indexes.asked["DataCite"]) == sorted([TITLE, BOOK_TITLE])
    assert indexes.asked["CrossRef"] == [TITLE]
    assert indexes.asked["OpenAlex"] == [TITLE, "A made-up title on", "the porting of patches"]
    assert [f.message.split('"')[0] for f in by_check(findings, "references.not-found")] == ["Reference [1] "]


def test_openalex_record_under_half_of_a_title_confirms_a_reference_with_one_wrong_word(tmp_path, cache, monkeypatch,
                                                                                        indexes):
    # The first half of the cited title holds the record, while a hyphen that a line end left hides it from the whole.
    title = "A made-up title on the por-ting of patches"
    indexes.titles["OpenAlex"]["A made-up title on"] = [Work("A made-up title on flaky builds", ("Ada Quill",)),
                                                        Work(TITLE, ("Ada Quill", "Ben Reed"))]
    findings = run(tmp_path, cache, monkeypatch, ENTRY.replace(TITLE, title))
    assert indexes.asked["OpenAlex"][:2] == [title, "A made-up title on"]
    assert not by_check(findings, "references.not-found")


def test_answers_for_parts_of_titles_are_read_once_for_all_references():
    class CountedAnswers(list):
        reads = 0

        def __iter__(self):
            CountedAnswers.reads += 1
            return super().__iter__()

    class EmptyIndex:
        def works(self, source, questions, progress=None):
            return CountedAnswers([] for _question in questions)

    refs = [references.Reference(number=number, title=f"A made-up study of topic {number} in eight words",
                                 text=f"A. Quill. A made-up study of topic {number} in eight words. In Proc. ICSE, 2020.",
                                 status="not_found", authors=("A. Quill",)) for number in range(20)]
    answers = references._confirmed_by_title(refs, EmptyIndex(), "OpenAlex", references._is_reported, halves=True)
    assert CountedAnswers.reads == 2
    assert all(answer.status == "not_found" and answer.answered == ("OpenAlex",) for answer in answers)


def test_title_of_five_to_seven_words_goes_to_openalex_also_as_its_first_and_its_last_four_words(tmp_path, cache,
                                                                                                monkeypatch, indexes):
    title = "A made-up title on stable patches"
    run(tmp_path, cache, monkeypatch, ENTRY.replace(TITLE, title))
    assert indexes.asked["OpenAlex"] == [title, "A made-up title on", "title on stable patches"]


def test_title_of_four_words_goes_to_openalex_only_as_a_whole(tmp_path, cache, monkeypatch, indexes):
    title = "Made-up patches of stable"
    run(tmp_path, cache, monkeypatch, ENTRY.replace(TITLE, title))
    assert indexes.asked["OpenAlex"] == [title]


def test_openreview_gets_only_the_articles_of_the_last_two_years_that_the_check_would_report(tmp_path, cache,
                                                                                             monkeypatch, indexes):
    year = datetime.date.today().year
    recent = "A recent made-up title on the porting of patches"
    entries = (ENTRY, BOOK, f"A. Quill, “{recent},” in Proc. Int. Conf. Softw. Eng., {year}.",
               BOOK.replace("2019", str(year)))
    run(tmp_path, cache, monkeypatch, *entries)
    assert indexes.asked["OpenReview"] == [recent]


@pytest.mark.parametrize("authors", [("Ada Quill", "Ben Reed"), ()])
def test_openreview_record_of_the_cited_authors_or_of_a_paper_under_review_confirms_a_recent_paper(
        tmp_path, cache, monkeypatch, indexes, authors):
    indexes.titles["OpenReview"][TITLE] = [Work(TITLE, authors)]
    findings = run(tmp_path, cache, monkeypatch, ENTRY.replace("2021", str(datetime.date.today().year)))
    assert [finding.check for finding in findings] == ["references.summary"]


def test_reference_that_datacite_does_not_answer_is_reported_with_the_sources_that_answered(tmp_path, cache,
                                                                                           monkeypatch, indexes):
    indexes.down = {"DataCite"}
    [missing] = by_check(run(tmp_path, cache, monkeypatch, ENTRY), "references.not-found")
    assert missing.message.endswith("was not found in DBLP, CrossRef, OpenAlex")


def test_reference_that_openalex_does_not_answer_gets_a_note_and_no_warning(tmp_path, cache, monkeypatch, indexes):
    indexes.down = {"OpenAlex"}
    findings = run(tmp_path, cache, monkeypatch, ENTRY)
    assert by_check(findings, "references.unchecked")[0].message == (
        "Reference [1] was not looked up, since the lookup failed at OpenAlex. A later run repeats the lookup")
    assert not by_check(findings, "references.not-found")


@pytest.mark.parametrize(("down", "key", "named"), [
    ({"OpenAlex"}, None, True), ({"OpenAlex"}, "not-a-real-key", False), (set(), None, False)])
def test_run_whose_openalex_lookups_fail_without_a_key_names_the_free_key_in_its_note(tmp_path, cache, monkeypatch,
                                                                                      indexes, down, key, named):
    indexes.down = down
    monkeypatch.delenv("OPENALEX_KEY", raising=False)
    if key:
        monkeypatch.setenv("OPENALEX_KEY", key)
    findings = run(tmp_path, cache, monkeypatch, ENTRY)
    assert ("OPENALEX_KEY" in references.waiting_note({1: findings})) is named


def test_online_lookups_end_with_what_each_index_left_open(tmp_path, cache, monkeypatch, indexes, capsys):
    indexes.down = {"OpenAlex"}
    run(tmp_path, cache, monkeypatch, ENTRY)
    assert "OpenAlex left 1 lookup without an answer. A later run repeats them." in capsys.readouterr().err


def test_online_lookups_show_a_progress_line_for_each_index(tmp_path, cache, monkeypatch, capsys):
    run(tmp_path, cache, monkeypatch, ENTRY, ENTRY.replace(TITLE, "A second made-up title on the review of fixes"))
    lines = capsys.readouterr().err.splitlines()
    assert "Looking up titles in CrossRef: 2 of 2" in lines and "Looking up titles in OpenAlex: 2 of 2" in lines


def test_record_of_other_authors_is_not_reported_while_openalex_does_not_answer(tmp_path, cache, monkeypatch, indexes):
    # OpenAlex may hold the cited work under the same title.
    dblp(cache, (TITLE, OTHERS))
    indexes.down = {"OpenAlex"}
    findings = run(tmp_path, cache, monkeypatch, ENTRY)
    assert not by_check(findings, "references.author-mismatch")
    assert summary(findings).endswith("0 found, 0 not found, 0 with other authors or identifiers, 1 not looked up")


def test_record_of_other_authors_is_not_reported_while_the_registry_of_the_doi_does_not_answer(tmp_path, cache,
                                                                                              monkeypatch, indexes):
    dblp(cache, (TITLE, OTHERS))
    indexes.down = {"crossref_dois"}
    indexes.agencies[DOI] = "Crossref"
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI, online_titles=False)
    assert not by_check(findings, "references.author-mismatch")
    assert by_check(findings, "references.unchecked")[0].message.startswith(
        "Reference [1] was not looked up, since the lookup failed at CrossRef.")


def test_doi_of_another_work_is_reported_without_the_other_authors_while_openalex_does_not_answer(
        tmp_path, cache, monkeypatch, indexes):
    dblp(cache, (TITLE, OTHERS))
    indexes.crossref_dois[DOI] = OTHER_WORK
    indexes.down = {"OpenAlex"}
    findings = run(tmp_path, cache, monkeypatch, WITH_DOI)
    assert len(by_check(findings, "references.identifier-mismatch")) == 1
    assert not by_check(findings, "references.author-mismatch") and not by_check(findings, "references.unchecked")


def test_index_that_does_not_answer_gets_no_further_request_in_the_run(tmp_path, cache, monkeypatch, indexes, capsys):
    indexes.down = {"OpenAlex"}
    entries = [ENTRY.replace(TITLE, f"{TITLE} in made-up project {word}") for word in "abcdefghijkl"]
    findings = run(tmp_path, cache, monkeypatch, *entries)
    assert len(indexes.asked["DataCite"]) == 12
    assert len(indexes.asked["OpenAlex"]) < 24
    assert "OpenAlex gets no further request in this run" in capsys.readouterr().err
    assert summary(findings).endswith("0 not found, 0 with other authors or identifiers, 12 not looked up")


def test_dblp_record_of_other_authors_is_no_mismatch_once_an_online_source_confirms_the_reference(tmp_path, cache,
                                                                                                 monkeypatch, indexes):
    dblp(cache, (TITLE, OTHERS))
    indexes.titles["CrossRef"][TITLE] = [Work(TITLE, ("Ada Quill", "Ben Reed"))]
    findings = run(tmp_path, cache, monkeypatch, ENTRY)
    assert [finding.check for finding in findings] == ["references.summary"]


def test_dblp_record_of_other_authors_stays_a_mismatch_when_no_online_source_holds_the_title(tmp_path, cache,
                                                                                            monkeypatch):
    dblp(cache, (TITLE, OTHERS))
    findings = run(tmp_path, cache, monkeypatch, ENTRY)
    [mismatch] = by_check(findings, "references.author-mismatch")
    assert mismatch.message.endswith("matches a title in DBLP whose authors differ: Petra Zeller, Hana Novak")
    assert not by_check(findings, "references.not-found")


def test_book_whose_title_dblp_holds_under_other_authors_gets_the_note_and_no_warning(tmp_path, cache, monkeypatch):
    dblp(cache, (BOOK_TITLE, ["Hana Novak", "Carla Marsh"]))
    findings = run(tmp_path, cache, monkeypatch, BOOK)
    assert by_check(findings, "references.unconfirmed")[0].message.startswith("Reference [1] was not found, as is")
    assert not by_check(findings, "references.author-mismatch")


def test_book_and_short_title_with_an_identifier_that_are_not_found_get_one_note_and_no_warning(tmp_path, cache,
                                                                                               monkeypatch):
    findings = run(tmp_path, cache, monkeypatch, BOOK, SHORT)
    [note] = by_check(findings, "references.unconfirmed")
    assert note.severity is Severity.INFO
    assert note.message == ("References [1] and [2] were not found, as is common for a book, a report, a talk, a web "
                            "page, a dataset, a title of fewer than four words, or a work registered in another script "
                            "or at another DOI agency")
    assert note.evidence == f"[1] {BOOK_TITLE}; [2] Deep patch search"
    assert not by_check(findings, "references.not-found")


def test_batch_looks_up_the_open_references_of_all_papers_in_one_online_stage(tmp_path, cache, monkeypatch, indexes,
                                                                             capsys):
    second = ENTRY.replace(TITLE, "A second made-up title on the review of fixes")
    dblp(cache, (TITLE, QUILL_REED))
    indexes.titles["CrossRef"]["A second made-up title on the review of fixes"] = [
        Work("A second made-up title on the review of fixes", ("Ada Quill", "Ben Reed"))]
    findings = batch(tmp_path, cache, monkeypatch, (ENTRY, second), (BOOK,))
    assert "Asking the online sources about 2 of 3 references." in capsys.readouterr().err.splitlines()
    assert indexes.asked["CrossRef"] == ["A second made-up title on the review of fixes"]
    assert [finding.check for finding in findings[1]] == ["references.summary"]
    assert by_check(findings[2], "references.unconfirmed")


@pytest.mark.parametrize(("entry", "options"), [(ENTRY, {}), (BOOK, {"online": False})])
def test_batch_that_asks_no_online_source_names_none_on_stderr(tmp_path, cache, monkeypatch, capsys, entry, options):
    dblp(cache, (TITLE, QUILL_REED))
    run(tmp_path, cache, monkeypatch, entry, **options)
    assert "Asking" not in capsys.readouterr().err


def test_paper_whose_list_could_not_be_read_gets_an_error_while_the_other_papers_are_checked(tmp_path, cache,
                                                                                            monkeypatch):
    read = references._listed_references

    def failing(pdf):
        if pdf.name == "1.pdf":
            raise Failed("the checks stopped while they read the PDF")
        return read(pdf)

    monkeypatch.setattr(references, "_listed_references", failing)
    findings = batch(tmp_path, cache, monkeypatch, (ENTRY,), (ENTRY,), online=False)
    assert [f.message for f in findings[1]] == [
        "The reference check did not run: the checks stopped while they read the PDF"]
    assert summary(findings[2]).startswith("1 reference checked")


def test_lists_of_several_papers_are_read_and_looked_up_in_processes(tmp_path, cache, monkeypatch):
    monkeypatch.setattr(references, "WORKERS", 2)
    papers = [Paper(paper_id=number, pdf=SPLIT_PDF) for number in (1, 2)]
    findings = references.check_batch(papers, profile_with(cache, online=False), tmp_path / "work")
    assert summary(findings[1]) == summary(findings[2])
    assert summary(findings[1]).startswith("74 references checked offline: 0 found")


def test_online_option_that_is_no_boolean_stops_the_check_before_anything_is_read(tmp_path, cache, monkeypatch,
                                                                                indexes):
    for option in ("online", "online_titles"):
        for value in ("false", "no", "off", "true", 0, 1, None):
            with pytest.raises(profile_module.ProfileError, match=f"references.{option} must be true or false, not "):
                run(tmp_path, cache, monkeypatch, ENTRY, **{option: value})
    assert indexes.nothing_asked()


@pytest.mark.parametrize(("options", "note"), [
    ({"local_corpus": "~/corpus"}, ("The template sets local_corpus under references, which the reference check no "
                                   "longer reads, so the check runs without it.")),
    ({"local_corpus": "~/corpus", "timeout": 600}, ("The template sets local_corpus and timeout under references, "
                                                   "which the reference check no longer reads, so the check runs "
                                                   "without them."))])
def test_option_of_an_earlier_version_gets_a_note_and_the_check_runs(tmp_path, cache, monkeypatch, capsys, options,
                                                                    note):
    findings = run(tmp_path, cache, monkeypatch, ENTRY, **options)
    assert capsys.readouterr().err.splitlines()[0] == note
    assert len(by_check(findings, "references.not-found")) == 1


def test_run_with_data_older_than_six_months_names_the_command_that_renews_it(tmp_path, cache, monkeypatch, capsys):
    old = (datetime.datetime.now() - datetime.timedelta(days=400)).timestamp()
    os.utime(cache / "retraction_watch.csv", (old, old))
    run(tmp_path, cache, monkeypatch, ENTRY, online=False)
    assert capsys.readouterr().err.splitlines()[0].endswith(
        "more than six months ago. Run peercheck --setup --refresh to renew it.")


def test_dois_are_read_from_the_reference_text():
    ref = cited("A. B, “T,” 2020, doi: 10.1000/abc(1)), see https://doi.org/10.2000/X.Y.")
    assert ref.dois == ("10.1000/abc(1)", "10.2000/X.Y")


def test_doi_followed_by_a_comma_is_read_without_the_comma():
    assert set(references._dois("in Proc. ICSE, doi: 10.1145/3377811.3380362, 2020.")) == {"10.1145/3377811.3380362"}


def test_doi_followed_by_a_year_is_read_without_the_year():
    assert "10.1145/3377811.3380362" in references._dois("ICSE, 2020, doi: 10.1145/3377811.3380362. 2020.")


@pytest.mark.parametrize(("venue", "arxiv_id"), [
    ("arXiv preprint arXiv: 2401.01234v2", "2401.01234v2"),
    ("arXiv e-prints, p. arXiv:2101.00001, 2021", "2101.00001"),
    ("CoRR, vol. abs/2101.00001, 2021", "2101.00001"),
    ("CoRR abs/2101.00001 (2021)", "2101.00001"),
    ("arXiv preprint arXiv:2101. 00001, 2021", "2101.00001"),
    ("CoRR, vol. abs/1207. 7214, 2012", "1207.7214"),
    ("2021. https://arxiv.org/abs/2101.00001", "2101.00001"),
    ("2021. https://arxiv.org/pdf/2101.00001v3", "2101.00001v3"),
    ("2006, arXiv:cs/0601001", "cs/0601001"),
    ("CoRR, vol. abs/hep-th/9901001, 1999", "hep-th/9901001"),
    ("2006, arXiv:cs.SE/0601001v2", "cs/0601001v2"),
    ("arXiv preprint, 2021. https://www.example.org/labs/2101.00001", ""),
    ("arXiv preprint, 2021, pp. 2101. 00001", ""),
    ("Made-up Review, 2021. https://www.example.io/0601001", "")])
def test_arxiv_id_is_read_in_the_forms_of_common_styles(venue, arxiv_id):
    assert cited(f"A. Quill, “{TITLE},” {venue}.").arxiv_id == arxiv_id


def test_entry_without_a_title_or_an_identifier_is_looked_up_nowhere(tmp_path, cache, monkeypatch, indexes):
    findings = run(tmp_path, cache, monkeypatch, "https://www.example.org/made-up-page, 2021.")
    assert indexes.nothing_asked()
    assert summary(findings).endswith("0 found, 0 not found, 0 with other authors or identifiers, 1 not looked up")


def test_cited_work_with_a_retraction_notice_is_reported(tmp_path, cache, monkeypatch):
    dblp(cache, (TITLE, QUILL_REED))
    [retracted] = by_check(run(tmp_path, cache, monkeypatch, f"{ENTRY[:-1]}, doi: {RETRACTED_DOI}.", online=False),
                           "references.retracted")
    assert retracted.severity is Severity.WARNING
    assert retracted.message == f'Reference [1] "{TITLE}" carries a Retraction Watch notice: Retraction of 2008-04-03'
    assert retracted.evidence == "DOI 10.1109/aswec.2008.4483193. Reason: Euphemisms for Plagiarism"


def test_retraction_notice_of_the_doi_of_the_record_that_confirmed_a_reference_is_reported(tmp_path, cache,
                                                                                            monkeypatch):
    dblp(cache, (TITLE, QUILL_REED, RETRACTED_DOI))
    [retracted] = by_check(run(tmp_path, cache, monkeypatch, ENTRY, online=False), "references.retracted")
    assert retracted.message == f'Reference [1] "{TITLE}" carries a Retraction Watch notice: Retraction of 2008-04-03'


def test_retraction_notice_of_a_record_of_other_authors_is_not_reported(tmp_path, cache, monkeypatch):
    dblp(cache, (TITLE, OTHERS, RETRACTED_DOI))
    assert not by_check(run(tmp_path, cache, monkeypatch, ENTRY, online=False), "references.retracted")


@pytest.mark.parametrize("wrapped", ["10.1109/ ASWEC.2008.4483193", "10.1109/ASWEC.2008. 4483193"])
def test_doi_cut_by_a_line_end_still_finds_the_retraction_notice(tmp_path, cache, monkeypatch, wrapped):
    findings = run(tmp_path, cache, monkeypatch, f"{ENTRY[:-1]}, doi: {wrapped}.", online=False)
    assert by_check(findings, "references.retracted")[0].evidence.startswith("DOI 10.1109/aswec.2008.4483193.")


@pytest.mark.parametrize(("doi", "notice"), [
    ("10.9999/sample.1", None), ("10.9999/sample.2", None), ("10.9999/sample.3", "Retraction of 2022-06-01")])
def test_only_a_retraction_or_a_concern_that_is_in_force_is_reported(tmp_path, cache, monkeypatch, doi, notice):
    findings = run(tmp_path, cache, monkeypatch, f"{ENTRY[:-1]}, doi: {doi}.", online=False)
    found = [finding.message.split(" notice: ")[1] for finding in by_check(findings, "references.retracted")]
    assert found == ([notice] if notice else [])


def test_note_names_three_references_with_a_comma_before_the_last(tmp_path, cache, monkeypatch):
    findings = run(tmp_path, cache, monkeypatch, BOOK, BOOK, BOOK)
    assert by_check(findings, "references.unconfirmed")[0].message.startswith(
        "References [1], [2], and [3] were not found, as is")


def test_author_mismatch_names_the_first_four_authors_of_a_record(tmp_path, cache, monkeypatch):
    dblp(cache, (TITLE, ["Petra Zeller", "Hana Novak", "Carla Marsh", "Dele Okafor", "Erik Lindqvist"]))
    findings = run(tmp_path, cache, monkeypatch, ENTRY)
    assert by_check(findings, "references.author-mismatch")[0].message.endswith(
        "whose authors differ: Petra Zeller, Hana Novak, Carla Marsh, Dele Okafor et al.")


def test_finding_names_a_reference_by_at_most_90_characters_of_its_title(tmp_path, cache, monkeypatch):
    findings = run(tmp_path, cache, monkeypatch, ENTRY.replace(TITLE, f"{TITLE} {TITLE} {TITLE}"))
    assert by_check(findings, "references.not-found")[0].message == (
        f'Reference [1] "{TITLE} {TITLE} A m..." {NOT_FOUND_ANYWHERE}')


def test_pdf_without_a_reference_list_gets_one_note_and_no_failed_check(tmp_path, cache, monkeypatch):
    findings = run(tmp_path, cache, monkeypatch)
    assert [(f.check, f.severity, f.message) for f in findings] == [
        ("references.no-list", Severity.INFO, "No reference list was found in the PDF, therefore no reference was checked.")]
    assert not failed_checks(findings)


def test_missing_retraction_data_is_reported_beside_the_lookup_findings(tmp_path, cache, monkeypatch):
    (cache / "retraction_watch.csv").unlink()
    findings = run(tmp_path, cache, monkeypatch, ENTRY)
    assert "Retraction Watch data is missing" in by_check(findings, "references.error")[0].message
    assert len(by_check(findings, "references.not-found")) == 1


def test_cache_defaults_to_the_peercheck_cache_folder(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    settings = references.settings_from({})
    assert settings.database == tmp_path / "peercheck" / "dblp" / "dblp.sqlite"
    assert settings.retraction_csv == tmp_path / "peercheck" / "retraction_watch.csv"
    assert settings.index_cache == tmp_path / "peercheck" / "index-lookups.sqlite"


def test_offline_switch_keeps_the_reference_check_from_its_online_lookups(monkeypatch):
    monkeypatch.setenv(tools.OFFLINE, "1")
    settings = references.settings_from({})
    assert (settings.online, settings.online_titles) == (False, False)
    monkeypatch.delenv(tools.OFFLINE)
    settings = references.settings_from({})
    assert (settings.online, settings.online_titles) == (True, True)
