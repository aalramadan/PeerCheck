"""Tests of the dblp names, identities, and index, read from the database of a tiny dump with the entities of dblp.dtd."""

from __future__ import annotations

import gzip
import json
import shutil
import tempfile
from pathlib import Path

import pytest

from peercheck import dblp, dblp_database
from peercheck.models import Person

FIXTURES = Path(__file__).parent / "fixtures" / "dblp"
DUMP = FIXTURES / "dblp.xml"


def build(*people: Person, dump: Path = DUMP) -> dblp.DblpIndex:
    """Return the index of the people from a database built from the dump."""
    with tempfile.TemporaryDirectory() as folder:
        dblp_database.build(dump, Path(folder) / "dblp.sqlite")
        with dblp_database.Database(Path(folder) / "dblp.sqlite") as database:
            return database.index(people)


def keys(index: dblp.DblpIndex, person: Person, since: int | None = None) -> list[str]:
    return [p.key for p in index.publications_of(person, since)]


def write_dump(folder: Path, records: str) -> Path:
    """Write a dump of the given records beside a copy of the DTD and return its path."""
    shutil.copy(FIXTURES / "dblp.dtd", folder / "dblp.dtd")
    (folder / "dblp.xml").write_text(
        f'<?xml version="1.0" encoding="ISO-8859-1"?>\n<!DOCTYPE dblp SYSTEM "dblp.dtd">\n<dblp>{records}</dblp>\n',
        encoding="ISO-8859-1",
    )
    return folder / "dblp.xml"


def homonyms(folder: Path, note: str) -> Path:
    """Write a dump with two records of Wei Zhang, the first with an affiliation note, and return its path."""
    return write_dump(
        folder,
        f'<www key="homepages/10/0001"><author>Wei Zhang 0001</author><note type="affiliation">{note}</note></www>'
        '<www key="homepages/10/0002"><author>Wei Zhang 0002</author></www>',
    )


class TestNames:
    def test_fold_removes_accents_case_and_punctuation(self):
        assert dblp.fold("Jürgen Müller-Lüdenscheidt") == "jurgen muller ludenscheidt"
        assert dblp.fold("Søren Groß") == "soren gross"

    def test_fold_parts_words_at_dashes_and_quotes_outside_ascii(self):
        assert dblp.fold("University of Wisconsin–Madison") == "university of wisconsin madison"
        assert dblp.fold("King’s College") == dblp.fold("King's College") == "king s college"

    def test_base_name_removes_the_homonym_suffix(self):
        assert dblp.base_name("Ana Pérez 0002") == "Ana Pérez"
        assert dblp.base_name("Robin X. Okafor") == "Robin X. Okafor"

    def test_loose_keys_keep_first_and_last_word(self):
        assert dblp.loose_keys("Robin X. Okafor") == dblp.loose_keys("Robin Okafor") == ("robin okafor",)

    @pytest.mark.parametrize("ascii_name, name", [
        ("Juergen Mueller", "Jürgen Müller"), ("Jurgen Mueller", "Jürgen Müller"), ("Jurgen Muller", "Jürgen Müller"),
        ("Soeren Gross", "Søren Groß"), ("Aase Haugen", "Åse Haugen"),
    ])
    def test_loose_keys_hold_the_ascii_spellings_of_umlauts(self, ascii_name, name):
        assert set(dblp.loose_keys(ascii_name)) <= set(dblp.loose_keys(name))

    @pytest.mark.parametrize("one, other", [
        ("Lei Quellxue", "Lei Quellxu"), ("Yue Quellmar", "Yu Quellmar"), ("Jae Quellmar", "Ja Quellmar"),
        ("Joe Roe", "Jo Ro"), ("Aaron Baar", "Aron Bar"), ("Juergen Mueller", "Jurgen Muller"),
    ])
    def test_loose_keys_keep_two_plain_names_apart(self, one, other):
        assert not set(dblp.loose_keys(one)) & set(dblp.loose_keys(other))

    def test_loose_keys_ignore_a_generational_suffix(self):
        assert dblp.loose_keys("Guy L. Steele Jr.") == dblp.loose_keys("Guy Steele") == ("guy steele",)
        assert dblp.loose_keys("Kim Doe III") == dblp.loose_keys("Kim Doe")

    @pytest.mark.parametrize("text", [
        "22/2001", "homepages/22/2001", "pid/22/2001", "https://dblp.org/pid/22/2001.html",
        "https://dblp.uni-trier.de/pid/22/2001.xml", "dblp.org/pid/22/2001/",
    ])
    def test_parse_pid_reads_ids_keys_and_urls(self, text):
        assert dblp.parse_pid(text) == "22/2001"

    def test_parse_pid_keeps_dashes_and_name_ids(self):
        assert dblp.parse_pid("https://dblp.org/pid/52/2402-2.html") == "52/2402-2"
        assert dblp.parse_pid("https://dblp.org/pid/z/AndreasZeller.html") == "z/AndreasZeller"

    def test_parse_pid_rejects_other_text(self):
        assert dblp.parse_pid("https://dblp.org/pers/hd/z/Zeller:Andreas") == ""
        assert dblp.parse_pid("https://example.org/pid/x") == ""
        assert dblp.parse_pid("https://orcid.org/0000-0002-1825-0097") == ""
        assert dblp.parse_pid("") == ""

    @pytest.mark.parametrize("text", [
        "0000-0002-1825-009X", "https://orcid.org/0000-0002-1825-009X", "orcid.org/0000-0002-1825-009x/",
    ])
    def test_parse_orcid_reads_ids_and_urls(self, text):
        assert dblp.parse_orcid(text) == "0000-0002-1825-009X"

    def test_parse_orcid_rejects_other_text(self):
        assert dblp.parse_orcid("22/2001") == dblp.parse_orcid("0000-0002-1825") == dblp.parse_orcid("") == ""


class TestIdentity:
    def test_pid_selects_the_names_of_its_record_only(self):
        person = Person("Ana", "Pérez", dblp="https://dblp.org/pid/22/2001.html")
        index = build(person)
        identity = index.identity(person)
        assert (identity.names, identity.method, identity.ambiguous) == (("Ana Pérez 0001",), "pid", False)
        assert keys(index, person) == ["journals/tse/PerezM20"]

    def test_homonyms_without_affiliation_stay_ambiguous(self):
        person = Person("Ana", "Pérez")
        identity = build(person).identity(person)
        assert identity.ambiguous
        assert identity.records == 3
        assert set(identity.names) == {"Ana Pérez", "Ana Pérez 0001", "Ana Pérez 0002"}

    def test_affiliation_resolves_a_homonym(self):
        person = Person("Ana", "Perez", affiliation="Universidad de Ejemplo")
        identity = build(person).identity(person)
        assert (identity.names, identity.pid, identity.method) == (("Ana Pérez 0001",), "22/2001", "name and affiliation")

    def test_middle_name_matches_by_first_and_last_name(self):
        person = Person("Robin", "Okafor")
        index = build(person)
        assert index.identity(person).method == "first and last name"
        assert keys(index, person) == ["conf/icse/MullerO24"]

    def test_exact_and_middle_name_records_together_are_ambiguous(self):
        person = Person("Lena", "Brandt")
        index = build(person)
        identity = index.identity(person)
        assert (identity.ambiguous, identity.records, identity.method) == (True, 2, "ambiguous name")
        assert keys(index, person) == ["conf/icse/Brandt25", "journals/corr/abs-2601-00001"]

    def test_affiliation_picks_one_of_the_name_forms(self):
        person = Person("Lena", "Brandt", affiliation="Synthetic University of Delft")
        identity = build(person).identity(person)
        assert (identity.names, identity.method) == (("Lena Q. Brandt",), "name and affiliation")

    @pytest.mark.parametrize("affiliation, note", [
        ("ETH", "Delft University of Technology, The Netherlands"),
        ("Lund", "Lundbeck A/S, Copenhagen, Denmark"),
    ])
    def test_affiliation_inside_a_word_of_a_note_leaves_homonyms_ambiguous(self, tmp_path, affiliation, note):
        person = Person("Wei", "Zhang", affiliation=affiliation)
        assert build(person, dump=homonyms(tmp_path, note)).identity(person).ambiguous

    def test_affiliation_of_three_letters_picks_no_homonym(self, tmp_path):
        person = Person("Wei", "Zhang", affiliation="UW")
        assert build(person, dump=homonyms(tmp_path, "UW Madison, USA")).identity(person).ambiguous

    def test_ascii_spelling_of_umlauts_finds_the_dblp_name(self):
        person = Person("Juergen", "Mueller")
        assert build(person).identity(person).names == ("Jürgen Müller",)

    @pytest.mark.parametrize("first, last, held", [
        ("Lei", "Quellxue", "Lei Quellxu"), ("Yue", "Quellmar", "Yu Quellmar")])
    def test_plain_name_that_ends_in_ue_does_not_find_the_name_without_the_e(self, tmp_path, first, last, held):
        dump = write_dump(tmp_path, f'<www key="homepages/12/0001"><author>{held}</author></www>')
        assert build(Person(first, last), dump=dump).identity(Person(first, last)) == dblp.Identity()

    @pytest.mark.parametrize("first, last, held", [
        ("Joerg", "Quellmar", "Jorg Quellmar"), ("Jorg", "Quellmar", "Joerg Quellmar"),
        ("Tavi", "Quellmueller", "Tavi Quellmuller"), ("Aase", "Quellmar", "Ase Quellmar"),
        ("Tavi", "Quellmaer", "Tavi Quellmar"),
    ])
    def test_plain_spelling_of_an_umlaut_finds_the_other_plain_spelling_where_no_record_holds_its_own(
            self, tmp_path, first, last, held):
        dump = write_dump(tmp_path, f'<www key="homepages/12/0001"><author>{held}</author></www>')
        identity = build(Person(first, last), dump=dump).identity(Person(first, last))
        assert (identity.names, identity.method) == ((held,), "first and last name")

    def test_record_under_the_spelling_of_a_plain_name_keeps_the_other_spelling_out(self, tmp_path):
        dump = write_dump(
            tmp_path,
            '<www key="homepages/12/0001"><author>Joerg Quellmar</author></www>'
            '<www key="homepages/12/0002"><author>Jorg Quellmar</author></www>',
        )
        people = [Person("Joerg", "Quellmar"), Person("Jorg", "Quellmar")]
        index = build(*people, dump=dump)
        assert [index.identity(person).names for person in people] == [("Joerg Quellmar",), ("Jorg Quellmar",)]

    def test_another_middle_name_is_another_person(self, tmp_path):
        dump = write_dump(
            tmp_path,
            '<www key="homepages/13/0001"><author>Mona Reza Farid</author></www>'
            '<www key="homepages/13/0002"><author>Mona Amin Farid</author></www>',
        )
        people = [Person("Mona Reza", "Farid"), Person("Mona R.", "Farid"), Person("Mona A. K.", "Farid"),
                  Person("Mona", "Farid")]
        index = build(*people, dump=dump)
        assert [index.identity(person).names for person in people] == [
            ("Mona Reza Farid",), ("Mona Reza Farid",), ("Mona Amin Farid",), ("Mona Reza Farid", "Mona Amin Farid"),
        ]

    def test_full_name_that_one_record_holds_exactly_is_that_record_beside_shorter_forms(self, tmp_path):
        dump = write_dump(
            tmp_path,
            '<www key="homepages/13/0001"><author>Mona Reza Farid</author></www>'
            '<www key="homepages/13/0002"><author>Mona Farid</author></www>'
            '<www key="homepages/13/0003"><author>Mona R. Farid</author></www>',
        )
        identity = build(Person("Mona Reza", "Farid"), dump=dump).identity(Person("Mona Reza", "Farid"))
        assert (identity.names, identity.method) == (("Mona Reza Farid",), "name")

    def test_alias_of_a_record_excuses_no_other_middle_name(self, tmp_path):
        people = "<author>Mona Amin Farid</author><author>Mona Quellmar</author>"
        dump = write_dump(tmp_path, f'<www key="homepages/13/0002">{people}</www>')
        assert build(Person("Mona Reza", "Farid"), dump=dump).identity(Person("Mona Reza", "Farid")) == dblp.Identity()

    def test_alias_with_another_first_name_brings_the_publications_of_both_names(self):
        person = Person("François", "Lemaître")
        assert keys(build(person), person) == ["conf/sigsoft/Lemaitre23", "journals/corr/abs-2401-01234"]

    def test_merged_record_follows_its_crossref_to_an_earlier_target(self):
        person = Person("Kimberly", "Doe", dblp="99/9999")
        index = build(person)
        assert index.identity(person).names == ("Kim Doe",)
        assert keys(index, person) == ["conf/sigsoft/Lemaitre23"]

    def test_merged_record_follows_its_crossref_to_a_later_target(self, tmp_path):
        dump = write_dump(
            tmp_path,
            '<www key="homepages/15/0002"><crossref>homepages/15/0001</crossref></www>'
            '<www key="homepages/15/0001"><author>Ida Quell</author></www>'
            '<article key="journals/x/Q3"><author>Ida Quell</author><title>Two.</title><year>2019</year></article>',
        )
        person = Person("Ida", "Quell", dblp="15/0002")
        index = build(person, dump=dump)
        assert (index.identity(person).pid, keys(index, person)) == ("15/0001", ["journals/x/Q3"])

    def test_generational_suffix_of_a_dblp_name_matches_the_name_with_or_without_it(self, tmp_path):
        dump = write_dump(tmp_path, '<www key="homepages/14/0001"><author>Rui Quell Jr.</author></www>')
        people = [Person("Rui", "Quell"), Person("Rui", "Quell Jr.")]
        index = build(*people, dump=dump)
        assert [index.identity(person).names for person in people] == [("Rui Quell Jr.",), ("Rui Quell Jr.",)]

    def test_ambiguous_identity_keeps_each_dblp_person_apart(self):
        identity = build(Person("Ana", "Pérez")).identity(Person("Ana", "Pérez"))
        assert identity.candidates == (("22/2001", ("Ana Pérez 0001",)), ("22/2002", ("Ana Pérez 0002",)))

    def test_orcid_selects_the_person_record_that_holds_it(self, tmp_path):
        dump = write_dump(
            tmp_path,
            '<www key="homepages/10/0001"><author>Wei Zhang 0001</author></www>'
            '<www key="homepages/10/0002"><author>Wei Zhang 0002</author>'
            "<url>https://orcid.org/0000-0002-1825-009X</url></www>"
            '<article key="journals/x/1"><author>Wei Zhang 0002</author><title>T.</title><year>2024</year></article>',
        )
        person = Person("W.", "Zhang", dblp="https://orcid.org/0000-0002-1825-009X")
        index = build(person, dump=dump)
        identity = index.identity(person)
        assert (identity.names, identity.pid, identity.method) == (("Wei Zhang 0002",), "10/0002", "orcid")
        assert keys(index, person) == ["journals/x/1"]

    def test_orcid_that_two_records_list_selects_the_first_of_the_dump(self, tmp_path):
        dump = write_dump(
            tmp_path,
            '<www key="homepages/10/0002"><author>Wei Zhang 0002</author><url>https://orcid.org/0000-0002-1825-009X</url>'
            '</www><www key="homepages/10/0001"><author>Wei Zhang 0001</author>'
            "<url>https://orcid.org/0000-0002-1825-009X</url></www>",
        )
        person = Person("Wei", "Zhang", dblp="0000-0002-1825-009X")
        assert build(person, dump=dump).identity(person).pid == "10/0002"

    def test_orcid_link_without_an_id_selects_no_record_for_a_person_without_an_orcid(self, tmp_path):
        dump = write_dump(
            tmp_path,
            '<www key="homepages/10/0001"><author>Wei Zhang 0001</author></www>'
            '<www key="homepages/10/0002"><author>Wei Zhang 0002</author><url>https://orcid.org/</url></www>',
        )
        identity = build(Person("Wei", "Zhang"), dump=dump).identity(Person("Wei", "Zhang"))
        assert (identity.ambiguous, identity.records) == (True, 2)

    def test_orcid_that_no_record_holds_falls_back_to_the_name(self):
        person = Person("Jürgen", "Müller", dblp="0000-0002-1825-009X")
        assert build(person).identity(person).method == "name"

    def test_unknown_pid_reports_pid_not_found(self):
        person = Person("Nobody", "Here", dblp="12/34")
        identity = build(person).identity(person)
        assert (identity.names, identity.method) == ((), "pid not found")

    def test_unknown_name_has_no_match(self):
        person = Person("Nobody", "Here")
        assert build(person).identity(person) == dblp.Identity()

    def test_lookup_without_affiliation_finds_the_only_input_of_that_name(self):
        index = build(Person("Jürgen", "Müller", affiliation="University of Testville"))
        assert index.identity(Person("Jurgen", "Muller")).names == ("Jürgen Müller",)


class TestIndex:
    def test_publications_of_filters_by_year(self):
        person = Person("Jürgen", "Müller")
        assert keys(build(person), person, since=2021) == ["conf/icse/Brandt25", "conf/icse/MullerO24"]

    def test_find_doi_ignores_case(self):
        index = build(Person("Jürgen", "Müller"))
        assert index.find_doi("10.1109/tse.2020.0000001").key == "journals/tse/PerezM20"
        assert index.find_doi("10.9999/none") is None

    def test_index_keeps_only_publications_of_the_people(self):
        assert "conf/msr/Other25" not in build(Person("Jürgen", "Müller")).publications

    def test_missing_lists_the_people_the_index_was_not_built_for(self):
        index = build(Person("Jürgen", "Müller"))
        assert index.missing([Person("Jürgen", "Müller"), Person("Lena", "Brandt")]) == [Person("Lena", "Brandt")]

    def test_cut_off_index_file_raises_an_error_that_asks_for_a_new_build(self, tmp_path):
        path = tmp_path / "index.json.gz"
        path.write_bytes(gzip.compress(b'{"version": 3, "source": "dblp.xml.gz", "publications": []}')[:40])
        with pytest.raises(ValueError, match="damaged"):
            dblp.load_index(path)

    def test_index_of_the_third_version_loads_with_the_candidates_of_an_ambiguous_name(self, tmp_path):
        person = Person("Ana", "Pérez")
        data = {"version": 3, "source": "dblp.xml", "publications": [["journals/x/1", 2024, "T", "", ["Ana Pérez 0001"]]],
                "names": {"ana perez": ["name:ana perez|"]},
                "identities": {"name:ana perez|": [["Ana Pérez 0001", "Ana Pérez 0002"], "", 2, True, "ambiguous name",
                                                   [["22/2001", ["Ana Pérez 0001"]], ["22/2002", ["Ana Pérez 0002"]]]]}}
        with gzip.open(tmp_path / "index.json.gz", "wt", encoding="utf-8") as handle:
            json.dump(data, handle)
        loaded = dblp.load_index(tmp_path / "index.json.gz")
        assert loaded.identity(person).candidates == (("22/2001", ("Ana Pérez 0001",)), ("22/2002", ("Ana Pérez 0002",)))
        assert keys(loaded, person) == ["journals/x/1"]
        assert loaded.missing([person]) == []

    def test_index_of_the_second_version_loads_and_counts_everyone_as_missing(self, tmp_path):
        person = Person("Jürgen", "Müller")
        data = {"version": 2, "source": "dblp.xml", "publications": [],
                "names": {"jurgen muller": ["name:jurgen muller|"]},
                "identities": {"name:jurgen muller|": [["Jürgen Müller"], "11/1001", 1, False, "name"]}}
        with gzip.open(tmp_path / "index.json.gz", "wt", encoding="utf-8") as handle:
            json.dump(data, handle)
        loaded = dblp.load_index(tmp_path / "index.json.gz")
        assert loaded.identity(person).names == ("Jürgen Müller",)
        assert loaded.missing([person]) == [person]

    def test_index_of_the_first_version_loads_and_counts_everyone_as_missing(self, tmp_path):
        person = Person("Jürgen", "Müller")
        data = {"version": 1, "source": "dblp.xml", "publications": [],
                "names": {"jurgen muller": ["name:jurgen muller|"]},
                "identities": {"name:jurgen muller|": [["Jürgen Müller"], "11/1001", 1, False, "name"]}}
        with gzip.open(tmp_path / "index.json.gz", "wt", encoding="utf-8") as handle:
            json.dump(data, handle)
        loaded = dblp.load_index(tmp_path / "index.json.gz")
        assert loaded.identity(person).names == ("Jürgen Müller",)
        assert loaded.missing([person]) == [person]
