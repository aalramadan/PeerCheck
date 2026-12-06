"""Tests of the offline DBLP database on tiny made-up dumps that use the entities of dblp.dtd."""

from __future__ import annotations

import gzip
import shutil
import sqlite3
from pathlib import Path

import pytest
from lxml import etree

from peercheck import dblp_database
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

    def test_second_build_into_the_same_file_leaves_the_first_one_its_own_files(self, tmp_path):
        target = tmp_path / "dblp.sqlite"
        started = []

        def start_another(_line):
            if not started:
                started.append(True)
                dblp_database.build(DUMP, target)

        dblp_database.build(DUMP, target, progress=start_another)
        with Database(target) as opened:
            assert opened.publications(["Unrelated Person"])
        assert sorted(path.name for path in tmp_path.iterdir()) == ["dblp.sqlite"]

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

    def test_entities_of_the_dtd_resolve_in_names(self, database):
        assert [p.names for p in database.persons("Jurgen Muller")] == [("Jürgen Müller",)]

    def test_external_entities_other_than_the_dtd_read_as_empty(self, tmp_path):
        (tmp_path / "secret.txt").write_text("SECRET")
        shutil.copy(FIXTURES / "dblp.dtd", tmp_path / "dblp.dtd")
        (tmp_path / "dblp.xml").write_text(
            '<?xml version="1.0" encoding="ISO-8859-1"?>\n'
            '<!DOCTYPE dblp SYSTEM "dblp.dtd" [<!ENTITY leak SYSTEM "secret.txt">]>\n'
            '<dblp><article key="journals/x/A20"><author>J&uuml;rgen M&uuml;ller</author>'
            "<title>Leak &leak; here.</title><year>2020</year></article></dblp>\n"
        )
        with built(tmp_path, tmp_path / "dblp.xml") as opened:
            assert [record.title for record in opened.publications(["Jürgen Müller"])] == ["Leak here"]

    def test_orcid_links_of_a_person_record_are_kept_with_it(self, tmp_path):
        dump = write_dump(tmp_path, '<www key="homepages/10/0001"><author>Wei Zhang 0001</author>'
                                    "<url>https://orcid.org/0000-0002-1825-009X</url><url>https://orcid.org/</url>"
                                    "<url>https://example.org/wei</url></www>")
        with built(tmp_path, dump) as opened:
            assert opened.person("10/0001").orcids == ("0000-0002-1825-009X",)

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


    @pytest.mark.parametrize("query", [
        lambda opened: opened.sharing_rare_words(["flaky", "synthetic"], 6, 1_000_000, 50),
        lambda opened: opened.publications(["Kim Doe"]), lambda opened: opened.index(PEOPLE)])
    def test_query_that_meets_a_damaged_page_names_the_fix(self, database, tmp_path, query):
        damaged = tmp_path / "dblp.sqlite"
        shutil.copy(database.path, damaged)
        with sqlite3.connect(damaged) as connection:
            page_size = connection.execute("pragma page_size").fetchone()[0]
            pages = [page for (page,) in connection.execute(
                "select rootpage from sqlite_master where name in ('publications', 'titles_data', 'names')")]
        with open(damaged, "r+b") as handle:
            for page in pages:
                handle.seek((page - 1) * page_size)
                handle.write(b"\xff" * page_size)
        with Database(damaged) as opened, pytest.raises(DatabaseError, match="Run peercheck --setup --refresh"):
            query(opened)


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
    def test_index_of_every_person_at_once_equals_the_index_of_each_alone(self, database):
        together = database.index(PEOPLE)
        for person in PEOPLE:
            alone = database.index([person])
            assert together.identity(person) == alone.identity(person)
            assert together.publications_of(person) == alone.publications_of(person)

    def test_index_holds_the_publications_under_the_names_of_the_people(self, database):
        index = database.index([Person("Robin", "Okafor")])
        assert list(index.publications) == ["conf/icse/MullerO24"]
        assert index.publications["conf/icse/MullerO24"].authors == ("Jürgen Müller", "Robin X. Okafor")

    def test_index_names_its_database_as_the_source(self, database):
        assert database.index([PEOPLE[0]]).source == str(database.path)
