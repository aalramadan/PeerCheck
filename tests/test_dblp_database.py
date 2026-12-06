"""Tests of the offline DBLP database on tiny made-up dumps that use the entities of dblp.dtd."""

from __future__ import annotations

import gzip
import shutil
import sqlite3
from pathlib import Path

import pytest
from lxml import etree

from peercheck import dblp, dblp_database
from peercheck.dblp_database import Database, DatabaseError
from peercheck.models import Person

FIXTURES = Path(__file__).parent / "fixtures" / "dblp"
DUMP = FIXTURES / "dblp.xml"
# Every person of the tests of the dblp index on the fixture dump, by pid, by name, and by name and affiliation.
PEOPLE = (
    Person("Ana", "Pérez", dblp="https://dblp.org/pid/22/2001.html"), Person("Ana", "Pérez"),
    Person("Ana", "Perez", affiliation="Universidad de Ejemplo"), Person("Robin", "Okafor"), Person("Lena", "Brandt"),
    Person("Lena", "Brandt", affiliation="Synthetic University of Delft"), Person("Juergen", "Mueller"),
    Person("Jürgen", "Müller", affiliation="University of Testville"), Person("François", "Lemaître"),
    Person("Kimberly", "Doe", dblp="99/9999"), Person("Nobody", "Here", dblp="12/34"), Person("Nobody", "Here"),
)


@pytest.fixture(scope="module")
def database(tmp_path_factory) -> Database:
    target = tmp_path_factory.mktemp("database") / "dblp.sqlite"
    dblp_database.build(DUMP, target)
    with Database(target) as opened:
        yield opened


def write_dump(folder: Path, records: str) -> Path:
    """Write a dump of the given records beside a copy of the DTD and return its path."""
    shutil.copy(FIXTURES / "dblp.dtd", folder / "dblp.dtd")
    (folder / "dblp.xml").write_text(
        f'<?xml version="1.0" encoding="ISO-8859-1"?>\n<!DOCTYPE dblp SYSTEM "dblp.dtd">\n<dblp>{records}</dblp>\n',
        encoding="ISO-8859-1",
    )
    return folder / "dblp.xml"


def built(folder: Path, dump: Path) -> Database:
    dblp_database.build(dump, folder / "dblp.sqlite")
    return Database(folder / "dblp.sqlite")


def titled(database: Database, title: str) -> dblp_database.Record:
    """Return the record of a title, found by its words."""
    words = dblp_database.title_words(title).split()
    return next(record for record in database.sharing_rare_words(words, 6, 1_000_000, 50) if record.title == title)


def assert_same_index(database: Database, dump: Path, people) -> None:
    from_database, from_dump = database.index(people), dblp.build_index(dump, people)
    assert from_database.identities == from_dump.identities
    assert from_database.publications == from_dump.publications
    assert from_database.names == from_dump.names


class TestBuild:
    def test_publication_keeps_title_year_venue_doi_and_authors(self, database):
        record = titled(database, "Flaky Tests in Synthetic Projects")
        assert (record.key, record.year, record.venue, record.doi, record.authors) == (
            "conf/icse/MullerO24", 2024, "ICSE", "10.1145/1111111.1111112",
            ("Jürgen Müller", "Robin X. Okafor"))

    def test_editors_stand_apart_from_the_authors(self, tmp_path):
        dump = write_dump(tmp_path, '<proceedings key="conf/x/2024"><editor>Mia Quell</editor><editor>Ida Quell</editor>'
                                    '<title>Proceedings of a Synthetic Venue.</title><year>2024</year></proceedings>')
        with built(tmp_path, dump) as opened:
            record = titled(opened, "Proceedings of a Synthetic Venue")
            assert (record.authors, record.editors) == ((), ("Mia Quell", "Ida Quell"))

    def test_editors_have_no_publications_under_their_names(self, database):
        assert "conf/icse/2024" not in {record.key for record in database.publications(["Jürgen Müller"])}

    def test_arxiv_link_gives_the_arxiv_doi(self, database):
        assert titled(database, "Mining Synthetic Repositories").doi == "10.48550/arxiv.2401.01234"

    def test_words_of_no_title_find_nothing(self, database):
        assert database.sharing_rare_words(["unheard", "nowhere"], 6, 1_000_000, 50) == []

    def test_dump_date_is_the_date_of_the_newest_record(self, database):
        assert database.dump_date.isoformat() == "2026-01-10"

    def test_schema_number_stands_in_the_file(self, database):
        with sqlite3.connect(database.path) as connection:
            assert connection.execute("pragma user_version").fetchone()[0] == dblp_database.SCHEMA

    def test_gzip_dump_builds_with_a_dtd_elsewhere(self, tmp_path):
        (tmp_path / "dump").mkdir()
        dump = tmp_path / "dump" / "dblp.xml.gz"
        dump.write_bytes(gzip.compress(DUMP.read_bytes()))
        dblp_database.build(dump, tmp_path / "dblp.sqlite", dtd=FIXTURES / "dblp.dtd")
        with Database(tmp_path / "dblp.sqlite") as opened:
            assert titled(opened, "An Old Study of Build Logs").authors == ("Ana Pérez 0001", "Jürgen Müller")

    def test_progress_tells_the_share_read_and_each_later_step(self, tmp_path):
        lines = []
        dblp_database.build(DUMP, tmp_path / "dblp.sqlite", progress=lines.append)
        assert "100% of the dump read" in lines[-3]
        assert [line.split(": ")[1] for line in lines[-2:]] == [
            "indexing the names and the title words.", "merging the index of the title words."]

    def test_failed_build_keeps_the_old_file_and_leaves_no_partial_file(self, tmp_path):
        target = tmp_path / "dblp.sqlite"
        dblp_database.build(DUMP, target)
        before = target.read_bytes()
        broken = write_dump(tmp_path, "<article key='journals/x/Y'><author>Unclosed</article>")
        with pytest.raises(etree.XMLSyntaxError):
            dblp_database.build(broken, target)
        assert target.read_bytes() == before
        assert sorted(path.name for path in tmp_path.iterdir()) == ["dblp.dtd", "dblp.sqlite", "dblp.xml"]

    def test_rows_of_person_records_go_to_sqlite_in_batches_without_publications(self, tmp_path, monkeypatch):
        monkeypatch.setattr(dblp_database, "ROWS", 2)
        held = []
        original = dblp_database._Writer.add

        def add(writer, element):
            original(writer, element)
            held.append(max(map(len, writer.rows.values())))

        monkeypatch.setattr(dblp_database._Writer, "add", add)
        people = "".join(f'<www key="homepages/16/{n:04d}"><author>Ada Quell{n}</author></www>' for n in range(6))
        dblp_database.build(write_dump(tmp_path, people), tmp_path / "dblp.sqlite")
        assert max(held) <= 2 * 3

    def test_missing_dtd_names_the_file(self, tmp_path):
        (tmp_path / "dblp.xml").write_bytes(DUMP.read_bytes())
        with pytest.raises(FileNotFoundError, match="dblp.dtd is missing"):
            dblp_database.build(tmp_path / "dblp.xml", tmp_path / "dblp.sqlite")


class TestOpen:
    def test_missing_file_names_the_fix(self, tmp_path):
        with pytest.raises(DatabaseError, match="is missing. Run peercheck --setup --refresh"):
            Database(tmp_path / "dblp.sqlite")

    def test_cut_off_file_names_the_fix(self, database, tmp_path):
        cut = tmp_path / "dblp.sqlite"
        cut.write_bytes(database.path.read_bytes()[:-4096])
        with pytest.raises(DatabaseError, match="is cut off. Run peercheck --setup --refresh"):
            Database(cut)

    def test_file_of_another_schema_names_the_fix(self, database, tmp_path):
        older = tmp_path / "dblp.sqlite"
        shutil.copy(database.path, older)
        with sqlite3.connect(older) as connection:
            connection.execute(f"pragma user_version={dblp_database.SCHEMA - 1}")
        with pytest.raises(DatabaseError, match="another version of PeerCheck. Run peercheck --setup --refresh"):
            Database(older)

    def test_file_that_is_no_database_names_the_fix(self, tmp_path):
        (tmp_path / "dblp.sqlite").write_bytes(b"<html>Please wait</html>" * 400)
        with pytest.raises(DatabaseError, match="is damaged. Run peercheck --setup --refresh"):
            Database(tmp_path / "dblp.sqlite")

    def test_file_in_a_read_only_folder_opens_twice_at_once(self, database, tmp_path):
        folder = tmp_path / "read-only"
        folder.mkdir()
        shutil.copy(database.path, folder / "dblp.sqlite")
        (folder / "dblp.sqlite").chmod(0o444)
        folder.chmod(0o555)
        try:
            with Database(folder / "dblp.sqlite") as first, Database(folder / "dblp.sqlite") as second:
                assert first.publications(["Unrelated Person"]) == second.publications(["Unrelated Person"])
            assert sorted(path.name for path in folder.iterdir()) == ["dblp.sqlite"]
        finally:
            folder.chmod(0o755)


class TestTitles:
    def test_two_rare_words_find_the_title(self, database):
        found = database.sharing_rare_words(["flaky", "synthetic", "projects"], 6, 1_000_000, 50)
        assert [record.key for record in found] == ["conf/icse/MullerO24"]

    def test_one_rare_word_alone_finds_the_titles_that_hold_it(self, database):
        found = database.sharing_rare_words(["synthetic", "unheard"], 6, 1_000_000, 50)
        assert {record.key for record in found} == {
            "conf/icse/MullerO24", "journals/corr/abs-2401-01234", "conf/icse/2024", "conf/icse/Brandt25"}

    def test_word_that_too_many_titles_hold_is_passed_over(self, database):
        assert database.sharing_rare_words(["synthetic"], 6, 4, 50) == []

    def test_only_the_rarest_words_count(self, database):
        found = database.sharing_rare_words(["synthetic", "flaky", "repositories"], 2, 1_000_000, 50)
        assert {record.key for record in found} == set()

    def test_limit_caps_the_records(self, database):
        assert len(database.sharing_rare_words(["synthetic"], 6, 1_000_000, 2)) == 2

    @pytest.mark.parametrize("title, words", [
        ("Über Flaky Tests: A Study", "uber flaky tests a study"),
        ("Søren's Łódź Benchmark", "soren s lodz benchmark"),
        ("Bounds of n^2 Sorting", "bounds of n2 sorting"),
    ])
    def test_title_words_fold_as_the_reference_check_folds(self, title, words):
        assert dblp_database.title_words(title) == words

    def test_accented_title_is_found_by_its_plain_words(self, tmp_path):
        dump = write_dump(tmp_path, '<article key="journals/x/Q1"><author>Mia Quell</author>'
                                    '<title>Na&iuml;ve Caf&eacute; Schedulers.</title><year>2021</year></article>')
        with built(tmp_path, dump) as opened:
            assert [r.key for r in opened.sharing_rare_words(["naive", "cafe"], 6, 1_000_000, 50)] == ["journals/x/Q1"]

    def test_title_that_holds_more_rare_words_comes_first(self, tmp_path):
        titles = [f"Filler Title {n}" for n in range(20)] + [
            "Quellar Zentrix", "Zentrix Morvane", "Quellar Zentrix Morvane: A Long Study of Scheduling in Toy Settings"]
        records = "".join(f'<article key="journals/x/R{n}"><author>Mia Quell</author><title>{title}</title></article>'
                          for n, title in enumerate(titles))
        with built(tmp_path, write_dump(tmp_path, records)) as opened:
            found = opened.sharing_rare_words(["quellar", "zentrix", "morvane"], 6, 1_000_000, 1)
            assert [record.key for record in found] == ["journals/x/R22"]


class TestPersons:
    def test_persons_of_a_name_keep_homonyms_apart(self, database):
        found = database.persons("Ana Perez")
        assert [(p.pid, p.names, p.disambiguation) for p in found] == [
            ("22/2000", ("Ana Pérez",), True), ("22/2001", ("Ana Pérez 0001",), False),
            ("22/2002", ("Ana Pérez 0002",), False)]
        assert found[1].affiliations == ("Universidad de Ejemplo, Spain",)

    def test_persons_of_a_name_include_the_records_with_a_middle_name(self, database):
        assert [p.pid for p in database.persons("Lena Brandt")] == ["88/8801", "88/8802"]

    def test_person_of_a_merged_record_is_its_target(self, database):
        assert database.person("https://dblp.org/pid/99/9999.html").names == ("Kim Doe",)

    def test_unknown_person_gives_none(self, database):
        assert database.person("12/34") is None

    def test_publications_of_names_give_coauthors_and_years(self, database):
        found = database.publications(["Robin X. Okafor"])
        assert [(r.key, r.year, r.authors) for r in found] == [
            ("conf/icse/MullerO24", 2024, ("Jürgen Müller", "Robin X. Okafor"))]

    def test_publications_of_several_names_come_once_each_by_key(self, database):
        found = database.publications(["François Lemaître", "Franz Lemaitre", "Kim Doe"])
        assert [r.key for r in found] == ["conf/sigsoft/Lemaitre23", "journals/corr/abs-2401-01234"]


class TestIndex:
    @pytest.mark.parametrize("person", PEOPLE, ids=lambda person: f"{person.name}|{person.affiliation}|{person.dblp}")
    def test_index_of_one_person_equals_the_index_read_from_the_dump(self, database, person):
        assert_same_index(database, DUMP, [person])

    def test_index_of_every_person_equals_the_index_read_from_the_dump(self, database):
        assert_same_index(database, DUMP, PEOPLE)

    @pytest.mark.parametrize("records, people", [
        (('<www key="homepages/10/0001"><author>Wei Zhang 0001</author>'
         '<note type="affiliation">Delft University of Technology, The Netherlands</note></www>'
         '<www key="homepages/10/0002"><author>Wei Zhang 0002</author></www>'),
         [Person("Wei", "Zhang", affiliation="ETH"), Person("Wei", "Zhang", affiliation="Delft University")]),
        (('<www key="homepages/12/0001"><author>Joerg Quellmar</author></www>'
         '<www key="homepages/12/0002"><author>Jorg Quellmar</author></www>'),
         [Person("Joerg", "Quellmar"), Person("Jorg", "Quellmar")]),
        ('<www key="homepages/12/0001"><author>Tavi Quellmuller</author></www>',
         [Person("Tavi", "Quellmueller"), Person("Lei", "Quellxue")]),
        (('<www key="homepages/13/0001"><author>Mona Reza Farid</author></www>'
         '<www key="homepages/13/0002"><author>Mona Amin Farid</author></www>'),
         [Person("Mona Reza", "Farid"), Person("Mona R.", "Farid"), Person("Mona A. K.", "Farid"),
          Person("Mona", "Farid")]),
        (('<www key="homepages/14/0001"><author>Rui Quell Jr.</author></www>'
         '<article key="journals/x/Q2"><author>Rui Quell Jr.</author><title>One.</title><year>2020</year></article>'),
         [Person("Rui", "Quell"), Person("Rui", "Quell Jr.")]),
        (('<www key="homepages/15/0002"><crossref>homepages/15/0001</crossref></www>'
         '<www key="homepages/15/0001"><author>Ida Quell</author></www>'
         '<article key="journals/x/Q3"><author>Ida Quell</author><title>Two.</title><year>2019</year></article>'),
         [Person("Ida", "Quell", dblp="15/0002")]),
        (('<www key="homepages/10/0001"><author>Wei Zhang 0001</author>'
          "<url>https://orcid.org/0000-0002-1825-009X</url></www>"
          '<www key="homepages/10/0002"><author>Wei Zhang 0002</author>'
          "<url>https://orcid.org/0000-0002-1825-009X</url><url>https://orcid.org/</url></www>"
          '<article key="journals/x/Q4"><author>Wei Zhang 0001</author><title>Three.</title><year>2024</year></article>'),
         [Person("W.", "Zhang", dblp="https://orcid.org/0000-0002-1825-009X"), Person("Wei", "Zhang"),
          Person("Wei", "Zhang", dblp="0000-0001-0000-0002")]),
    ], ids=["affiliations", "umlaut-spellings", "umlaut-plain", "middle-names", "generation", "merged-later",
            "orcid"])
    def test_index_on_a_dump_of_homonyms_and_spellings_equals_the_index_read_from_the_dump(
            self, tmp_path, records, people):
        dump = write_dump(tmp_path, records)
        with built(tmp_path, dump) as opened:
            assert_same_index(opened, dump, people)

    def test_index_names_its_database_as_the_source(self, database):
        assert database.index([PEOPLE[0]]).source == str(database.path)
