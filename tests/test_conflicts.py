"""Tests of the conflict check on synthetic people and the database of the tiny dblp dump."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from pathlib import Path

import pytest

from peercheck import cli, conflicts, dblp, dblp_database, tools
from peercheck.models import Person
from peercheck.papers import reference_setup

DUMP = Path(__file__).parent / "fixtures" / "dblp" / "dblp.xml"
# The setup of the database, which the command tests replace with a stand-in.
SETUP = reference_setup.dblp_database
MULLER = Person("Jürgen", "Müller", "j.mueller@testville.example", "University of Testville")
OKAFOR = Person("Robin", "Okafor", "robin@riverside.example", "Riverside Research Lab")
PEREZ = Person("Ana", "Pérez", "ana@ejemplo.example", "Universidad de Ejemplo")
GROSS = Person("Søren", "Groß", "soren@gmail.com", "Independent")
UNRELATED = Person("Unrelated", "Person", "u@nowhere.example", "Nowhere Institute")
KIM = Person("Kim", "Doe", "kim.doe@cs.testville.example", "Testville University")
LEMAITRE = Person("François", "Lemaître", "f.lemaitre@ejemplo.example", "Example Labs Inc.")
BRANDT = Person("Lena", "Brandt", "lena@delft.example", "Synthetic University of Delft")
PAT = Person("Pat", "Webmail", "pat@gmail.com", "")
PC_MULLER = Person("Jürgen", "Müller", "J.Mueller@testville.example", "University of Testville")
AUTHORS = {1: [MULLER, OKAFOR], 2: [PEREZ, GROSS], 3: [UNRELATED]}
COMMITTEE = [KIM, LEMAITRE, BRANDT, PAT, PC_MULLER]
OPTIONS = {"reference_year": 2026}
ADVISOR_OPTIONS = {**OPTIONS, "advisor_papers": 3}


def index_of(dump: Path, people: list[Person]) -> dblp.DblpIndex:
    """Return the index of the people from a DBLP database built from the dump."""
    with tempfile.TemporaryDirectory() as folder:
        dblp_database.build(dump, Path(folder) / "dblp.sqlite")
        with dblp_database.Database(Path(folder) / "dblp.sqlite") as database:
            return database.index(people)


@pytest.fixture(scope="module")
def index() -> dblp.DblpIndex:
    people = [person for group in AUTHORS.values() for person in group] + COMMITTEE + [Person("Lena", "Brandt")]
    return index_of(DUMP, people)


@pytest.fixture(scope="module")
def found(index) -> dict[tuple[int, str], conflicts.Conflict]:
    result = conflicts.find_conflicts(AUTHORS, COMMITTEE, index, options=OPTIONS)
    return {(c.paper_id, c.member.name): c for c in result}


class TestAffiliations:
    @pytest.mark.parametrize("first, second, words", [
        ("University of Manchester", "The University of Manchester, UK", "manchester"),
        ("TU Delft", "Delft University of Technology, The Netherlands", "delft"),
        ("Stanford University", "Stanford University, CA, USA", "stanford university"),
        ("Univeristy of Stutgart", "University of Stuttgart", "stutgart"),
        ("Microsoft Research", "Microsoft", "microsoft"),
        ("Example Labs; University of Testville", "Testville University", "testville"),
    ])
    def test_affiliations_of_one_organization_match(self, first, second, words):
        assert conflicts.affiliation_match(first, second) == words

    @pytest.mark.parametrize("first, second", [
        ("University of California, Berkeley", "University of California, Los Angeles"),
        ("Universidad de Ejemplo, Spain", "Universitat Politecnica, Spain"),
        ("", "University of Testville"),
    ])
    def test_affiliations_of_different_organizations_do_not_match(self, first, second):
        assert conflicts.affiliation_match(first, second) == ""

    @pytest.mark.parametrize("first, second, words", [
        ("CMU", "Carnegie Mellon University", "cmu (carnegie mellon)"),
        ("Massachusetts Institute of Technology", "MIT", "massachusetts (mit)"),
        ("TU Darmstadt", "Technische Universität Darmstadt", "darmstadt tu (technische universitat)"),
        ("UIUC", "University of Illinois at Urbana-Champaign", "uiuc (university illinois urbana champaign)"),
        ("UIUC", "University of Illinois Urbana–Champaign", "uiuc (university illinois urbana champaign)"),
        ("University of Pennsylvania", "UPenn", "pennsylvania (upenn)"),
        ("UW", "University of Washington", "uw (university washington)"),
        ("Chinese University of Hong Kong", "CUHK", "kong (cuhk)"),
        ("CUHK", "Chinese University of Hong Kong", "cuhk (chinese university hong kong)"),
    ])
    def test_abbreviations_match_through_the_alternates_of_hotcrp(self, first, second, words):
        assert conflicts.affiliation_match(first, second) == words

    @pytest.mark.parametrize("first, second", [
        ("Arizona State University", "University of Arizona"),
        ("York University", "New York University"),
        ("The Chinese University of Hong Kong", "The University of Hong Kong"),
        ("Hong Kong Polytechnic University", "The University of Hong Kong"),
        ("Washington University in St. Louis", "University of Washington"),
        ("Michigan State University", "University of Michigan"),
        ("Columbia University", "University of British Columbia"),
        ("Pennsylvania State University", "University of Pennsylvania"),
        ("University of Chicago", "University of Illinois Chicago"),
        ("Boston College", "Boston University"),
        ("UW Madison", "University of Washington"),
        ("UIUC", "University of Illinois Chicago"),
    ])
    def test_sync_words_of_hotcrp_keep_organizations_of_one_name_apart(self, first, second):
        assert conflicts.affiliation_match(first, second) == ""

    @pytest.mark.parametrize("first, second", [
        ("Technical University of Munich", "University of Munich"),
        ("Toronto Metropolitan University", "University of Toronto"),
        ("Politecnico di Milano", "Università degli Studi di Milano"),
    ])
    def test_a_shared_city_word_never_joins_institutions_of_different_kinds(self, first, second):
        assert conflicts.affiliation_match(first, second) == ""

    @pytest.mark.parametrize("first, second, words", [
        ("University of Toronto", "Univ. of Toronto, Canada", "toronto"),
        ("Technical University of Munich", "TU Munich", "munich"),
    ])
    def test_one_institution_written_two_ways_still_matches(self, first, second, words):
        assert conflicts.affiliation_match(first, second) == words

    @pytest.mark.parametrize("first, second", [
        ("Universty of Toronto", "Stanford University"),
        ("German Aerospace Center", "Technical University of Munich, Germany"),
        ("Karolinska Institutet", "Massachusetts Institute of Technology"),
        ("Dipartimento di Informatica, Università di Pisa", "School of Informatics, University of Edinburgh"),
    ])
    def test_a_strong_word_never_matches_a_weak_word_by_spelling(self, first, second):
        assert conflicts.affiliation_match(first, second) == ""

    @pytest.mark.parametrize("first, second", [
        ("Independent Researcher", "Independent Researcher"),
        ("N/A", "N/A"),
        ("No affiliation", "No affiliation"),
        ("Student", "Student"),
        ("PhD Student", "PhD student"),
        ("Independent", "Independent"),
        ("Universidad Politécnica de Madrid", "Universitat Politècnica de Catalunya"),
        ("Università degli Studi di Milano", "Università degli Studi di Napoli Federico II"),
        ("Lunds universitet", "Uppsala universitet"),
        ("Pontifícia Universidade Católica do Rio de Janeiro", "Pontifícia Universidade Católica do Rio Grande do Sul"),
        ("Universidad Nacional de Colombia", "Universidad Nacional Autónoma de México"),
        ("Department of Electrical and Computer Engineering, University of Waterloo",
         "Department of Electrical Engineering, Stanford University"),
        ("Data Science Institute, Imperial College London", "Center for Data Science, New York University"),
    ])
    def test_placeholders_and_generic_words_make_no_match(self, first, second):
        assert conflicts.affiliation_match(first, second) == ""

    @pytest.mark.parametrize("first, second", [
        ("Northgate Normal University", "Eastfield Normal University"),
        ("Vrije Universiteit Northgate", "Vrije Universiteit Eastfield"),
        ("Hogeschool Northgate", "Hogeschool van Eastfield"),
        ("Northgate University, State Key Laboratory of Software",
         "Eastfield University, State Key Laboratory of Networks"),
        ("Northgate University, School of Big Data", "Eastfield University, Center for Big Data"),
        ("Northgate University of Posts and Telecommunications",
         "Eastfield University of Posts and Telecommunications"),
        ("Northgate University, Laboratory of Image Processing", "Eastfield University, Signal Processing Group"),
        ("Northgate University, School of Communication", "Eastfield University, Communication Networks Group"),
        ("Northgate Communications", "Eastfield University, Communications Laboratory"),
        ("Northgate University, School of Telecommunication", "Eastfield University, Telecommunication Networks Group"),
        ("Northgate Innovation", "Eastfield University, Innovation Center"),
        ("Northgate University, Laboratory of Space Information", "Eastfield Space Center"),
    ])
    def test_a_word_that_many_institutions_share_never_joins_institutions_of_different_names(self, first, second):
        assert conflicts.affiliation_match(first, second) == ""

    @pytest.mark.parametrize("first, second, words", [
        ("Northgate Normal University", "Northgate Normal Univ., School of Computing, Eastfield", "normal northgate"),
        ("East China Normal University, School of Music", "East China Normal University, Department of Astronomy",
         "normal"),
        ("Key Laboratory of Networks, Northgate University", "Key Lab of Networks, Northgate University",
         "key northgate"),
        ("University of Hong Kong, Key Laboratory of Networks", "University of Hong Kong, Key Laboratory of Compilers",
         "key"),
        ("Vrije Universiteit", "Vrije Universiteit Northgate", "vrije"),
        ("Shangai Normal University", "Shanghai Normal University, School of Music", "normal"),
        ("East China Normal University II", "East China Normal University Minhang", "normal"),
        ("Central China Normal University / East China Normal University", "East China Normal University Minhang",
         "normal"),
    ])
    def test_such_a_word_still_matches_within_one_institution(self, first, second, words):
        assert conflicts.affiliation_match(first, second) == words

    @pytest.mark.parametrize("first, second, words", [
        ("Key Laboratory of Networks", "Key Lab of Networks", "key"),
        ("Big Data Research Lab", "Big Data Research Laboratory", "big"),
        ("China Mobile Communications Corporation", "China Mobile Communications Corp.", "communications"),
        ("China Telecommunications Corporation", "China Telecommunications Group", "telecommunications"),
        ("Communications Research Centre Canada", "Communications Research Center, Ottawa", "communications"),
        ("National Space Science Center", "National Space Science Centre, Beijing", "space"),
    ])
    def test_such_a_word_still_matches_two_spellings_of_one_organization(self, first, second, words):
        assert conflicts.affiliation_match(first, second) == words

    @pytest.mark.parametrize("word", [
        "Center", "Centre", "Company", "Corp.", "Corporation", "Group", "Lab", "Laboratories", "Laboratory", "Labs",
        "Limited", "Ltd.", "Japan", "Laboratoire",
    ])
    def test_a_unit_a_legal_form_a_country_or_a_generic_word_is_no_name_of_an_institution(self, word):
        assert conflicts.affiliation_match(f"Big Data {word}", "Big Data") == "big"

    @pytest.mark.parametrize("first, second, words", [
        ("Department of Computer Science, Stanford University", "School of Computing, Stanford University",
         "stanford university"),
        ("School of Computing, National University of Singapore",
         "Department of Mathematics, National University of Singapore", "national singapore university"),
        ("Department of Computer Science, University of Washington", "School of Computing, University of Washington",
         "university washington"),
        ("Stanford University, Stanford, CA, USA", "Department of Computer Science, Stanford University",
         "stanford university"),
    ])
    def test_two_departments_of_a_university_named_by_common_words_match(self, first, second, words):
        assert conflicts.affiliation_match(first, second) == words

    @pytest.mark.parametrize("first, second", [
        ("College of Computer Science, Northgate University", "College of Computer Science, Eastfield University"),
        ("University of California, San Diego", "University of California, Berkeley"),
        ("Department of Computer Science, Stanford University", "Department of Computer Science, Purdue University"),
    ])
    def test_common_words_of_a_department_never_join_two_universities(self, first, second):
        assert conflicts.affiliation_match(first, second) == ""

    @pytest.mark.parametrize("first, second", [
        ("University of Northgate, Northgate, Eastshire, China", "Eastshire University, Northgate, Eastshire, China"),
        ("Northgate Research, Menlo Park, USA", "University of Eastfield, College Park, MD, USA"),
        ("International Research, Menlo Park, USA", "University of Eastfield, College Park, MD, USA"),
        ("Westbrook Labs, Northgate, Eastshire", "Northgate University"),
        ("Department of Physics, Westbrook University, Northgate", "Northgate Normal University, Northgate"),
    ])
    def test_a_place_of_an_address_never_joins_two_institutions(self, first, second):
        assert conflicts.affiliation_match(first, second) == ""

    @pytest.mark.parametrize("first, second, words", [
        ("Northgate University, School of Music, Eastfield, China", "Northgate University, Westbrook", "northgate"),
        ("University of Eastfield, Eastfield", "Eastfield University", "eastfield"),
        ("Department of Physics, Northgate", "Northgate University", "northgate"),
        ("National University of Northgate (NUN), Westbrook", "NUN, Eastfield", "nun"),
    ])
    def test_the_name_of_an_institution_still_matches_beside_an_address(self, first, second, words):
        assert conflicts.affiliation_match(first, second) == words

    def test_a_weak_word_that_many_institutions_share_parts_no_short_form_from_its_long_form(self):
        words = conflicts.affiliation_match("Penn State University", "Pennsylvania State University")
        assert words == "penn (pennsylvania) state university"

    def test_a_name_joins_two_institutions_that_hold_further_names_of_their_own(self):
        assert conflicts.affiliation_match("Northgate Alpha University", "Northgate Beta University") == "northgate"

    @pytest.mark.parametrize("first, second", [
        ("Harvard Medical School, Department of Pathology, Boston, MA, USA",
         "Southern Medical University, School of Biomedical Engineering, China"),
        ("Chongqing University of Education, Key Laboratory of Machine Perception, China",
         "Software Education, Sydney, Australia"),
        ("Linyi Central Hospital, Linyi, Shandong, China", "Xiangya Hospital of Central South University, Changsha, China"),
        ("European Molecular Biology Laboratory, Cambridge, UK", "European Space Agency, The Netherlands"),
        ("China Meteorological Administration, Chengdu, China",
         "National College of Business Administration and Economics, Lahore, Pakistan"),
        ("U.S. Air Force Research Lab, Rome, USA", "Air Force Research Institute, Beijing, China"),
    ])
    def test_a_word_of_a_field_or_a_kind_of_body_joins_no_two_institutions(self, first, second):
        assert conflicts.affiliation_match(first, second) == ""

    @pytest.mark.parametrize("first, second", [
        ("Nanjing University, Nanjing, Jiangsu, China", "Nanjing Medical University, Changzhou, China"),
        ("Beijing University, China", "Beijing University of Civil Engineering and Architecture, China"),
        ("Hubei University of Chinese Medicine, Wuhan, China", "Hubei Province Key Lab of Molecular Imaging, Wuhan, China"),
        ("Chinese Academy of Sciences, Beijing, China", "Chinese Academy of Agricultural Sciences, Beijing, China"),
    ])
    def test_a_place_that_many_institutions_bear_joins_only_one_name(self, first, second):
        assert conflicts.affiliation_match(first, second) == ""

    @pytest.mark.parametrize("first, second", [
        ("Philipps Universität Marburg, Germany", "Philips Electronics Ltd., Hong Kong"),
        ("Anhui Medial University, Hefei, China", "Capital Medical University, Beijing, China"),
    ])
    def test_a_near_spelling_joins_no_institutions_whose_names_differ(self, first, second):
        assert conflicts.affiliation_match(first, second) == ""

    @pytest.mark.parametrize("first, second", [
        ("Indian Institute of Technology, Hyderabad", "Indian Institute of Technology, Jammu, India"),
        ("University of California San Diego, Department of Psychology, La Jolla, CA, USA",
         "University of California, Department of Geography, Santa Barbara, CA, USA"),
    ])
    def test_campuses_of_one_system_stay_apart(self, first, second):
        assert conflicts.affiliation_match(first, second) == ""

    @pytest.mark.parametrize("first, second, words", [
        ("Nanjing University, Department of Mathematics, Nanjing, China",
         "Nanjing University, School of Computer Science, China", "nanjing"),
        ("Nanjing University", "Nanjing University, Nanjing, Jiangsu, China", "nanjing"),
        ("Nanjing Forestry University (NJFU), College of Science, Jiangsu, China",
         "Nanjing Forestry University, Nanjing, China", "forestry nanjing"),
        ("Chinese Academy of Sciences, Institute of Software, Beijing, China",
         "Academy of Mathematics and Systems Science, Chinese Academy of Sciences, Beijing, China",
         "academy chinese sciences"),
        ("First Affiliated Hospital of Xi'an Jiaotong University, Xi'an, China",
         "Xi'an Jiaotong University, School of Software, China", "jiaotong"),
        ("Tsinghua University, Department of Automation, Beijing, China",
         "Tsinghua Shenzhen International Graduate School, Department of Automation, China", "tsinghua"),
        ("Pennsylvania State University, Computer Science and Engineering, PA, USA",
         "Penn State University, Department of Statistics, University Park, PA, USA",
         "pennsylvania (penn) state university"),
        ("Pennsylvania Univ., Philadelphia, PA, USA", "University of Pennsylvania, USA", "pennsylvania university (univ)"),
    ])
    def test_one_institution_with_other_departments_or_an_address_still_matches(self, first, second, words):
        assert conflicts.affiliation_match(first, second) == words

    @pytest.mark.parametrize("first, second, words", [
        ("IBM Tokyo Research Laboratory, Kanagawa, Japan", "IBM Austin Research Laboratory, Austin, TX, USA", "ibm"),
        ("Huawei Technologies, Shenzhen, China", "Huawei Research Lab, Munich, Germany", "huawei"),
        ("MIT Lincoln Lab, Lexington, USA", "Massachusetts Institute of Technology, MIT Media Lab, Cambridge, MA, USA",
         "mit"),
        ("Massachusetts Institute of Technology (MIT), Cambridge, MA, USA",
         "Massachusetts Institute of Technology Media Lab, Cambridge, MA, USA", "mit (massachusetts institute technology)"),
    ])
    def test_one_organization_at_two_sites_or_units_still_matches(self, first, second, words):
        assert conflicts.affiliation_match(first, second) == words

    @pytest.mark.parametrize("first, second, words", [
        ("Xidan University, School of Cyber Engineering, Xian, China", "Xidian University, Hangzhou Institute, China",
         "xidan"),
        ("Harbin Eingineering University, Harbin, China",
         "Harbin Engineering University, College of Shipbuilding Engineering, China", "harbin"),
        ("Xi'an JiaoTong University, Xi'an, China", "Xian Jiaotong University, School of Mechanical Engineering, China",
         "jiaotong"),
        ("Peking University, School of Software, Beijing, China", "Peking Universit, China", "peking"),
    ])
    def test_a_near_spelling_still_matches_where_the_rest_of_the_name_agrees(self, first, second, words):
        assert conflicts.affiliation_match(first, second) == words


class TestDomains:
    @pytest.mark.parametrize("email, domain", [
        ("a@cs.ox.ac.uk", "ox.ac.uk"), ("b@mail.tsinghua.edu.cn", "tsinghua.edu.cn"), ("c@cs.ubc.ca", "ubc.ca"),
        ("d@gmail.com", "gmail.com"), ("e@US.IBM.com", "ibm.com"),
    ])
    def test_org_domain_keeps_the_registered_name(self, email, domain):
        assert conflicts.org_domain(email) == domain

    @pytest.mark.parametrize("email, domain", [
        ("a@etri.re.kr", "etri.re.kr"), ("b@anssi.gouv.fr", "anssi.gouv.fr"), ("c@inegi.gob.mx", "inegi.gob.mx"),
        ("d@smith.me.uk", "smith.me.uk"), ("e@gns.cri.nz", "gns.cri.nz"), ("f@a.b.test.ck", "b.test.ck"),
        ("g@www.www.ck", "www.ck"), ("h@ac.uk", ""),
    ])
    def test_org_domain_keeps_one_label_below_the_public_suffix(self, email, domain):
        assert conflicts.org_domain(email) == domain

    def test_webmail_domains_of_any_country_never_make_a_conflict(self):
        authors = {1: [Person("A", "One", "a@yahoo.co.uk")]}
        assert conflicts.find_conflicts(authors, [Person("B", "Two", "b@yahoo.co.uk")], options=OPTIONS) == []

    @pytest.mark.parametrize("domain", ["mail.com", "seznam.cz", "wp.pl", "uol.com.br", "tuta.io", "189.cn"])
    def test_common_webmail_providers_never_make_a_conflict(self, domain):
        authors = {1: [Person("A", "One", f"a@{domain}")]}
        assert conflicts.find_conflicts(authors, [Person("B", "Two", f"b@{domain}")], options=OPTIONS) == []

    @pytest.mark.parametrize("domain", ["ieee.org", "acm.org", "computer.org"])
    def test_member_addresses_of_societies_never_make_a_conflict(self, domain):
        authors = {1: [Person("A", "One", f"a@{domain}")]}
        assert conflicts.find_conflicts(authors, [Person("B", "Two", f"b@{domain}")], options=OPTIONS) == []

    @pytest.mark.parametrize("email", ["a@alumni.northgate.example", "a@alum.northgate.example",
                                       "123+a@users.noreply.northgate.example"])
    def test_alumni_and_noreply_addresses_make_no_domain_conflict(self, email):
        authors = {1: [Person("A", "One", email)]}
        assert conflicts.find_conflicts(authors, [Person("B", "Two", "b@northgate.example")], options=OPTIONS) == []

    def test_webmail_option_adds_a_domain(self):
        authors = {1: [Person("A", "One", "a@mail.example")]}
        committee = [Person("B", "Two", "b@mail.example")]
        assert len(conflicts.find_conflicts(authors, committee, options=OPTIONS)) == 1
        assert conflicts.find_conflicts(authors, committee, options={**OPTIONS, "webmail": ["mail.example"]}) == []

    def test_webmail_option_takes_a_single_domain(self):
        authors = {1: [Person("A", "One", "a@mail.example")]}
        committee = [Person("B", "Two", "b@mail.example")]
        assert conflicts.find_conflicts(authors, committee, options={**OPTIONS, "webmail": "mail.example"}) == []


class TestFindConflicts:
    def test_conflicts_cover_the_expected_pairs_only(self, found):
        assert sorted(found) == [
            (1, "Jürgen Müller"), (1, "Kim Doe"), (1, "Lena Brandt"), (2, "François Lemaître"),
        ]

    def test_shared_domain_and_affiliation_give_two_reasons(self, found):
        conflict = found[1, "Kim Doe"]
        assert conflict.kinds == ("email domain", "affiliation")
        assert conflict.others == (MULLER,)
        assert conflict.reasons == (
            ("email domain", "Kim Doe and Jürgen Müller share the email domain testville.example"),
            ("affiliation",
             "Kim Doe (Testville University) and Jürgen Müller (University of Testville) share the words testville"),
        )

    def test_recent_joint_paper_gives_a_coauthor_conflict(self, found):
        conflict = found[1, "Lena Brandt"]
        assert conflict.kinds == ("co-author",)
        assert conflict.reasons == (("co-author", (
            "Lena Brandt and Jürgen Müller wrote 1 dblp paper together since 2023: "
            "Regression Test Selection for Synthetic Builds (2025, dblp conf/icse/Brandt25)"
        )),)

    def test_pc_member_among_the_authors_is_reported_with_the_other_reasons(self, found):
        conflict = found[1, "Jürgen Müller"]
        assert conflict.kinds == ("author", "co-author")
        assert conflict.reasons[0] == ("author", "Jürgen Müller is an author of the paper (same email)")
        assert "Flaky Tests in Synthetic Projects (2024, dblp conf/icse/MullerO24)" in conflict.reasons[1][1]

    def test_joint_paper_before_the_window_is_no_conflict(self, found):
        assert (2, "Jürgen Müller") not in found

    def test_affiliation_keeps_a_homonym_from_making_a_false_coauthor_conflict(self, found):
        assert found[2, "François Lemaître"].kinds == ("email domain",)

    def test_window_follows_the_options(self, index):
        older = conflicts.find_conflicts({2: [PEREZ]}, [PC_MULLER], index, options={"reference_year": 2022})
        assert [c.kinds for c in older] == [("co-author",)]

    def test_member_whose_name_several_dblp_people_hold_is_only_a_possible_coauthor(self, index):
        found = conflicts.find_conflicts({1: [MULLER]}, [Person("Lena", "Brandt")], index, options=OPTIONS)
        assert [(c.kinds, c.rank) for c in found] == [(("possible co-author",), len(conflicts.KIND_ORDER))]
        assert found[0].reasons[0][1].startswith("Lena Brandt bears a name that 2 dblp person records hold, and one "
                                                 "of them, dblp 88/8801 (Lena Q. Brandt), wrote 1 dblp paper with Jürgen")

    def test_people_with_different_dblp_ids_are_not_one_author(self):
        author = Person("Ana", "Pérez", "ana.perez@ejemplo.example", "Universidad de Ejemplo", dblp="22/2001")
        member = Person("Ana", "Pérez", "aperez@labs.example", "Example Labs Inc.", dblp="https://dblp.org/pid/22/2002")
        assert conflicts.find_conflicts({1: [author]}, [member], options=OPTIONS) == []

    def test_two_names_that_match_one_dblp_person_by_name_alone_are_a_same_name_pair_and_no_coauthors(self):
        author = Person("Robin", "Okafor", "robin.okafor@gmail.com")
        member = Person("Robin X.", "Okafor", "r.okafor@riverside.example")
        index = index_of(DUMP, [author, member])
        found = conflicts.find_conflicts({1: [author]}, [member], index, options=OPTIONS)
        assert [(c.kinds, c.reasons) for c in found] == [(("same name",), (("same name", (
            "Robin X. Okafor and the author Robin Okafor match one dblp person, 44/4444, by name alone; confirm "
            "whether they are one person")),))]

    def test_member_who_only_bears_the_name_of_an_author_is_a_same_name_pair(self):
        author = Person("Yara", "Quell", "yara@northgate.example", "Northgate University")
        member = Person("Yara", "Quell", "yq@eastfield.example", "Eastfield Institute", dblp="12/0001")
        found = conflicts.find_conflicts({1: [author]}, [member], options=OPTIONS)
        assert [(c.kinds, c.reasons) for c in found] == [(("same name",), (("same name", (
            "Yara Quell has the same name as an author of the paper, while no email, ORCID, dblp person ID, or "
            "affiliation ties the two, and their email domains differ (northgate.example, eastfield.example); "
            "confirm whether they are one person")),))]

    @pytest.mark.parametrize("member, how", [
        (Person("Yara", "Quell", "yara.q@gmail.com", "Northgate University, School of Computing"),
         "name and affiliation"),
        (Person("Yara", "Quell", "yq@cs.northgate.example"), "name and email domain"),
        (Person("Y.", "Quell", "yq@gmail.com", dblp="https://orcid.org/0000-0002-1825-0097"), "ORCID"),
    ])
    def test_name_with_an_affiliation_a_domain_or_an_orcid_ties_the_member_to_the_author(self, member, how):
        author = Person("Yara", "Quell", "yara@northgate.example", "Northgate University",
                        dblp="0000-0002-1825-0097")
        found = conflicts.find_conflicts({1: [author]}, [member], options=OPTIONS)
        assert [c.reasons for c in found] == [(("author", f"{member.name} is an author of the paper (same {how})"),)]

    def test_different_orcids_part_two_people_of_one_name(self):
        author = Person("Yara", "Quell", "yara@gmail.com", dblp="0000-0002-1825-0097")
        member = Person("Yara", "Quell", "yq@gmail.com", dblp="0000-0001-0000-0002")
        assert conflicts.find_conflicts({1: [author]}, [member], options=OPTIONS) == []

    def test_different_institutional_domains_never_remove_an_affiliation_match(self):
        author = Person("Ada", "One", "ada@u.northgate.example", "Northgate University")
        member = Person("Bo", "Two", "bo@comp.ngu.example", "Northgate University (NGU)")
        found = conflicts.find_conflicts({1: [author]}, [member], options=OPTIONS)
        assert [c.kinds for c in found] == [("affiliation",)]

    def test_one_person_under_two_institutional_addresses_stays_an_author(self):
        author = Person("Ada", "One", "ada@u.northgate.example", "Northgate University")
        member = Person("Ada", "One", "ada@comp.ngu.example", "Northgate University")
        found = conflicts.find_conflicts({1: [author]}, [member], options=OPTIONS)
        assert [c.reasons[0] for c in found] == [
            ("author", "Ada One is an author of the paper (same name and affiliation)")]

    def test_domain_of_a_colleague_never_removes_the_affiliation_match_of_a_webmail_author(self):
        webmail = Person("Ada", "One", "ada@gmail.com", "Northgate University")
        colleague = Person("Cy", "Three", "cy@u.northgate.example", webmail.affiliation)
        member = Person("Bo", "Two", "bo@comp.ngu.example", "Northgate University (NGU)")
        found = conflicts.find_conflicts({1: [webmail], 2: [colleague]}, [member], options=OPTIONS)
        assert [(c.paper_id, c.kinds) for c in found] == [(1, ("affiliation",)), (2, ("affiliation",))]

    def test_each_pair_of_affiliations_is_compared_once(self, monkeypatch):
        calls = []
        original = conflicts.affiliation_match
        monkeypatch.setattr(conflicts, "affiliation_match", lambda *args: calls.append(args[:2]) or original(*args))
        authors = {paper: [Person("Ada", f"One{paper}", affiliation="Northgate University")] for paper in range(1, 6)}
        committee = [Person("Bo", "Two", affiliation="Eastfield University"),
                     Person("Cy", "Three", affiliation="Northgate University")]
        assert len(conflicts.find_conflicts(authors, committee, options=OPTIONS)) == 5
        assert sorted(calls) == [("Northgate University", "Eastfield University"),
                                 ("Northgate University", "Northgate University")]

    def test_blank_emails_do_not_make_two_people_one_author(self):
        found = conflicts.find_conflicts({1: [Person("A", "One", " ")]}, [Person("B", "Two", " ")], options=OPTIONS)
        assert found == []

    def test_people_listed_twice_give_one_row_with_one_set_of_reasons(self):
        author = Person("Robin", "Okafor", "robin@riverside.example", "Riverside Research Lab")
        member = Person("Ana", "Ruiz", "ana@riverside.example", "Riverside Research Lab")
        found = conflicts.find_conflicts({1: [author, author]}, [member, member], options=OPTIONS)
        assert [(c.others, c.kinds, len(c.reasons)) for c in found] == [((author,), ("email domain", "affiliation"), 2)]


def papers_dump(folder: Path, papers: list[tuple[int | None, list[str]]], pages: tuple[str, ...] = ()) -> Path:
    """Write a dblp dump with one person record per author, a disambiguation page for the names in pages, and one
    article per year and list of authors."""
    people = sorted({author for _, authors in papers for author in authors})
    page = ' publtype="disambiguation"'
    records = [f'<www key="homepages/{number}"{page if name in pages else ""}><author>{name}</author>'
               "<title>Home Page</title></www>" for number, name in enumerate(people)]
    records += [f'<article key="journals/x/{number:03}">{"".join(f"<author>{a}</author>" for a in authors)}'
                f"<title>Synthetic Study {number}.</title>{'' if year is None else f'<year>{year}</year>'}</article>"
                for number, (year, authors) in enumerate(papers)]
    shutil.copyfile(DUMP.with_name("dblp.dtd"), folder / "dblp.dtd")
    path = folder / "dblp.xml"
    lines = ['<?xml version="1.0"?>', '<!DOCTYPE dblp SYSTEM "dblp.dtd">', "<dblp>", *records, "</dblp>"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class TestHomonyms:
    AUTHOR = Person("Tavi", "Quellmar", "tavi@northgate.example")
    COAUTHOR = Person("Ilka", "Varn", "ilka@eastfield.example")
    PELL = Person("Orin", "Pell", "orin@harbor.example")
    MORROW = Person("Dax", "Morrow", "dax@westbrook.example")

    def found(self, folder: Path, papers: list[tuple[int, list[str]]]) -> list[tuple[str, tuple[str, ...], str]]:
        """Return the member, the kinds, and the dblp matches of each conflict of the two authors."""
        committee = [self.PELL, self.MORROW]
        index = index_of(papers_dump(folder, papers), [self.AUTHOR, self.COAUTHOR, *committee])
        found = conflicts.find_conflicts({1: [self.AUTHOR, self.COAUTHOR]}, committee, index, options=OPTIONS)
        return [(c.member.name, c.kinds, c.matches) for c in found]

    def test_coauthor_of_the_submission_picks_the_dblp_person_of_an_ambiguous_author(self, tmp_path):
        papers = [(2019, ["Tavi Quellmar 0001", "Ilka Varn"]), (2025, ["Tavi Quellmar 0002", "Orin Pell"]),
                  (2025, ["Tavi Quellmar 0001", "Dax Morrow"])]
        assert self.found(tmp_path, papers) == [("Dax Morrow", ("co-author",), (
            "Dax Morrow: dblp 0 by name; Tavi Quellmar: dblp 3 by name and co-authors"))]

    def test_second_dblp_person_under_a_longer_form_of_the_name_stays_out(self, tmp_path):
        papers = [(2024, ["Tavi R. Quellmar", "Orin Pell"]), (2025, ["Tavi Quellmar", "Ilka Varn"])]
        assert self.found(tmp_path, papers) == []

    def test_ambiguous_author_whose_dblp_people_wrote_with_members_gives_possible_coauthors(self, tmp_path):
        papers = [(2025, ["Tavi Quellmar 0001", "Orin Pell"]), (2025, ["Tavi Quellmar 0002", "Dax Morrow"]),
                  (2020, ["Ilka Varn"])]
        assert self.found(tmp_path, papers) == [
            ("Orin Pell", ("possible co-author",), "Orin Pell: dblp 2 by name; Tavi Quellmar: 2 dblp records of this name"),
            ("Dax Morrow", ("possible co-author",),
             "Dax Morrow: dblp 0 by name; Tavi Quellmar: 2 dblp records of this name"),
        ]

    def reasons(self, folder: Path, papers, authors: list[Person], committee: list[Person]) -> list[tuple]:
        """Return the member, the kinds, and the reasons of each conflict of one paper."""
        index = index_of(papers_dump(folder, papers), [*authors, *committee])
        found = conflicts.find_conflicts({1: authors}, committee, index, options=OPTIONS)
        return [(c.member.name, c.kinds, c.reasons) for c in found]

    def test_possible_coauthor_names_the_dblp_person_the_joint_paper_and_the_number_of_records(self, tmp_path):
        papers = [(2025, ["Tavi Quellmar 0001", "Orin Pell"]), (2024, ["Tavi Quellmar 0002"])]
        assert self.reasons(tmp_path, papers, [self.AUTHOR], [self.PELL]) == [
            ("Orin Pell", ("possible co-author",), (("possible co-author", (
                "Tavi Quellmar bears a name that 2 dblp person records hold, and one of them, dblp 1 (Tavi Quellmar "
                "0001), wrote 1 dblp paper with Orin Pell since 2023: Synthetic Study 0 (2025, dblp journals/x/000); "
                "confirm whether Tavi Quellmar is that person")),)),
        ]

    def test_ambiguous_member_who_may_have_written_with_a_certain_author_gives_a_possible_coauthor(self, tmp_path):
        papers = [(2024, ["Dax Morrow 0002", "Ilka Varn"]), (2024, ["Dax Morrow 0001"])]
        assert self.reasons(tmp_path, papers, [self.COAUTHOR], [self.MORROW]) == [
            ("Dax Morrow", ("possible co-author",), (("possible co-author", (
                "Dax Morrow bears a name that 2 dblp person records hold, and one of them, dblp 1 (Dax Morrow 0002), "
                "wrote 1 dblp paper with Ilka Varn since 2023: Synthetic Study 0 (2024, dblp journals/x/000); "
                "confirm whether Dax Morrow is that person")),)),
        ]

    def test_several_dblp_people_of_the_name_who_wrote_with_the_member_are_each_named(self, tmp_path):
        papers = [(2025, ["Tavi Quellmar 0001", "Orin Pell"]), (2024, ["Tavi Quellmar 0002", "Orin Pell"]),
                  (2023, ["Tavi Quellmar 0002", "Orin Pell"])]
        assert self.reasons(tmp_path, papers, [self.AUTHOR], [self.PELL])[0][2][0][1] == (
            "Tavi Quellmar bears a name that 2 dblp person records hold, and 2 of them wrote with Orin Pell since "
            "2023: dblp 1 (Tavi Quellmar 0001), 1 dblp paper, the latest Synthetic Study 0 (2025, dblp journals/x/000); "
            "dblp 2 (Tavi Quellmar 0002), 2 dblp papers, the latest Synthetic Study 1 (2024, dblp journals/x/001); "
            "confirm whether Tavi Quellmar is one of them")

    def test_name_that_more_dblp_people_hold_than_the_limit_gives_no_possible_coauthor(self, tmp_path, monkeypatch):
        papers = [(2025, ["Tavi Quellmar 0001", "Orin Pell"]), (2024, ["Tavi Quellmar 0002"]),
                  (2024, ["Tavi Quellmar 0003"])]
        monkeypatch.setattr(conflicts, "POSSIBLE_MAX_RECORDS", 2)
        assert self.reasons(tmp_path, papers, [self.AUTHOR], [self.PELL]) == []
        monkeypatch.setattr(conflicts, "POSSIBLE_MAX_RECORDS", 3)
        assert [kinds for _member, kinds, _reasons in self.reasons(tmp_path, papers, [self.AUTHOR], [self.PELL])
                ] == [("possible co-author",)]

    def test_name_limit_counts_only_the_dblp_people_whose_names_fit(self, tmp_path, monkeypatch):
        papers = [(2025, ["Jae-Hoon Quellmar 0001", "Orin Pell"]), (2024, ["Jae-Hoon Quellmar 0002"]),
                  (2024, ["Jae-Hyun Quellmar"]), (2024, ["Jae-Ho Quellmar"])]
        monkeypatch.setattr(conflicts, "POSSIBLE_MAX_RECORDS", 2)
        author = Person("Jae-Hoon", "Quellmar", "jae@northgate.example")
        assert [kinds for _member, kinds, _reasons in self.reasons(tmp_path, papers, [author], [self.PELL])] == [
            ("possible co-author",)]

    def test_member_whom_only_a_disambiguation_page_holds_may_be_a_coauthor(self, tmp_path):
        papers = [(2024, ["Dax Morrow", "Ilka Varn"])]
        index = index_of(papers_dump(tmp_path, papers, pages=("Dax Morrow",)), [self.COAUTHOR, self.MORROW])
        found = conflicts.find_conflicts({1: [self.COAUTHOR]}, [self.MORROW], index, options=OPTIONS)
        assert [(c.member.name, c.reasons) for c in found] == [("Dax Morrow", (("possible co-author", (
            "Dax Morrow bears a name that 1 dblp person record holds, and that record, the dblp disambiguation page 0 "
            "(Dax Morrow) of several people, lists 1 dblp paper with Ilka Varn since 2023: Synthetic Study 0 (2024, "
            "dblp journals/x/000); confirm whether Dax Morrow wrote it")),))]

    def test_disambiguation_page_beside_dblp_people_of_the_name_gives_no_possible_coauthor(self, tmp_path):
        papers = [(2024, ["Dax Morrow", "Ilka Varn"]), (2024, ["Dax Morrow 0001"])]
        index = index_of(papers_dump(tmp_path, papers, pages=("Dax Morrow",)), [self.COAUTHOR, self.MORROW])
        assert conflicts.find_conflicts({1: [self.COAUTHOR]}, [self.MORROW], index, options=OPTIONS) == []

    def test_author_whom_only_a_disambiguation_page_holds_is_never_that_page(self, tmp_path):
        papers = [(2024, ["Tavi Quellmar", "Ilka Varn"]), (2025, ["Tavi Quellmar", "Orin Pell"])]
        index = index_of(papers_dump(tmp_path, papers, pages=("Tavi Quellmar",)),
                         [self.AUTHOR, self.COAUTHOR, self.PELL])
        found = conflicts.find_conflicts({1: [self.AUTHOR, self.COAUTHOR]}, [self.PELL], index, options=OPTIONS)
        assert [c.kinds for c in found] == [("possible co-author",)]

    def test_note_counts_the_people_whose_name_too_many_dblp_people_hold(self, tmp_path, monkeypatch):
        papers = [(2025, ["Tavi Quellmar 0001", "Orin Pell"]), (2024, ["Tavi Quellmar 0002"]),
                  (2024, ["Tavi Quellmar 0003"])]
        monkeypatch.setattr(conflicts, "POSSIBLE_MAX_RECORDS", 2)
        index = index_of(papers_dump(tmp_path, papers), [self.AUTHOR, self.PELL])
        notes = conflicts.dblp_notes({1: [self.AUTHOR]}, [self.PELL], index)
        assert notes[1] == ("1 person bears a name that several dblp people hold, so that a joint paper counts only "
                            "as a possible co-author. 1 of them bears a name of more than 2 dblp people and stays "
                            "out of the co-author check.")

    def test_joint_paper_of_a_homonym_before_the_window_gives_no_possible_coauthor(self, tmp_path):
        papers = [(2020, ["Tavi Quellmar 0001", "Orin Pell"]), (2024, ["Tavi Quellmar 0002"])]
        assert self.reasons(tmp_path, papers, [self.AUTHOR], [self.PELL]) == []

    def test_dblp_person_of_the_name_who_is_the_member_gives_no_possible_coauthor(self, tmp_path):
        shutil.copyfile(DUMP.with_name("dblp.dtd"), tmp_path / "dblp.dtd")
        (tmp_path / "dblp.xml").write_text(
            '<?xml version="1.0"?>\n<!DOCTYPE dblp SYSTEM "dblp.dtd">\n<dblp>'
            '<www key="homepages/17/0001"><author>Tavi Quellmar 0001</author></www>'
            '<www key="homepages/17/0002"><author>Tavi Quellmar 0002</author></www>'
            '<article key="journals/x/1"><author>Tavi Quellmar 0001</author><title>One.</title><year>2025</year></article>'
            "</dblp>\n", encoding="utf-8")
        member = Person("Tavi", "Quellmar", "tq@harbor.example", dblp="17/0001")
        index = index_of(tmp_path / "dblp.xml", [self.AUTHOR, member])
        found = conflicts.find_conflicts({1: [self.AUTHOR]}, [member], index, options=OPTIONS)
        assert [c.kinds for c in found] == [("same name",)]

    def test_two_ambiguous_names_give_no_row_and_the_notes_count_the_pair(self, tmp_path):
        papers = [(2025, ["Tavi Quellmar 0001", "Dax Morrow 0002"]), (2024, ["Tavi Quellmar 0002"]),
                  (2024, ["Dax Morrow 0001"])]
        index = index_of(papers_dump(tmp_path, papers), [self.AUTHOR, self.MORROW])
        assert conflicts.find_conflicts({1: [self.AUTHOR]}, [self.MORROW], index, options=OPTIONS) == []
        notes = conflicts.dblp_notes({1: [self.AUTHOR]}, [self.MORROW], index, options=OPTIONS)
        assert notes[2] == ("1 pair of a paper and a committee member stays out of the report, where an author and the "
                            "member both bear a name that several dblp people hold and two of those people wrote "
                            "together since 2023.")

    def test_notes_count_the_dblp_matches_and_name_the_ambiguous_members(self, tmp_path):
        papers = [(2019, ["Tavi Quellmar 0001", "Ilka Varn"]), (2025, ["Tavi Quellmar 0002", "Orin Pell"]),
                  (2024, ["Dax Morrow 0001"]), (2024, ["Dax Morrow 0002"])]
        committee = [self.PELL, self.MORROW, Person("Nobody", "Here", dblp="12/34")]
        people = [self.AUTHOR, self.COAUTHOR, Person("Una", "Known"), *committee]
        index = index_of(papers_dump(tmp_path, papers), people)
        notes = conflicts.dblp_notes({1: [self.AUTHOR, self.COAUTHOR], 2: [Person("Una", "Known")]}, committee, index)
        assert notes == [
            "DBLP matched 3 of 6 people: 2 by name, 1 by name and co-authors.",
            ("1 person bears a name that several dblp people hold, so that a joint paper counts only as a possible "
             "co-author. Committee members among them: Dax Morrow (2 dblp records). A dblp person ID in the dblp "
             "column of the committee file brings each in."),
            "The dblp person ID 12/34 of Nobody Here is not in DBLP.",
            "1 person is not in DBLP.",
        ]

    def test_no_notes_without_dblp(self):
        assert conflicts.dblp_notes({1: [self.AUTHOR]}, [self.PELL], None) == []


class TestAdvisor:
    SENIOR = Person("Ines", "Varga", "ines@northgate.example")
    JUNIOR = Person("Tomas", "Lind", "tomas@harbor.example")

    def index(self, folder, start=2000, alone=13, joint=3, senior="Ines Varga", more=()) -> dblp.DblpIndex:
        """Return the index of a senior with papers alone from a year on and a junior with four papers from 2010 on."""
        papers = [(start + number, [senior]) for number in range(alone)] + list(more)
        papers += [(2010, ["Tomas Lind", senior])] * joint + [(2011, ["Tomas Lind"])] * (4 - joint)
        return index_of(papers_dump(folder, papers), [self.SENIOR, self.JUNIOR])

    def test_senior_coauthor_of_the_first_papers_is_a_possible_advisor(self, tmp_path):
        found = conflicts.find_conflicts(
            {1: [self.JUNIOR]}, [self.SENIOR], self.index(tmp_path), options=ADVISOR_OPTIONS)
        assert [(c.kinds, c.reasons) for c in found] == [(("advisor",), (("advisor", (
            "Ines Varga may have advised Tomas Lind: Ines Varga wrote 3 of the first 4 dblp papers of Tomas Lind, "
            "began publishing 10 years earlier, and has 12 more dblp papers; confirm the relation"
        )),))]

    def test_author_who_may_have_advised_the_member_is_reported_as_well(self, tmp_path):
        found = conflicts.find_conflicts(
            {1: [self.SENIOR]}, [self.JUNIOR], self.index(tmp_path), options=ADVISOR_OPTIONS)
        assert [c.kinds for c in found] == [("advisor",)]
        assert found[0].reasons[0][1].startswith("Ines Varga may have advised Tomas Lind")

    @pytest.mark.parametrize("change", [{"joint": 2}, {"start": 2006, "alone": 11}, {"alone": 10}])
    def test_fewer_joint_papers_a_later_start_or_too_few_papers_make_no_advisor(self, tmp_path, change):
        index = self.index(tmp_path, **change)
        assert conflicts.find_conflicts({1: [self.JUNIOR]}, [self.SENIOR], index, options=ADVISOR_OPTIONS) == []

    def test_template_without_the_key_reports_no_advisor(self, tmp_path):
        assert conflicts.find_conflicts({1: [self.JUNIOR]}, [self.SENIOR], self.index(tmp_path), options=OPTIONS) == []

    def test_name_of_several_dblp_people_makes_no_advisor(self, tmp_path):
        index = self.index(tmp_path, senior="Ines Varga 0001", more=[(2001, ["Ines Varga 0002"])])
        assert conflicts.find_conflicts({1: [self.JUNIOR]}, [self.SENIOR], index, options=ADVISOR_OPTIONS) == []

    def test_start_of_five_years_earlier_and_ten_papers_more_are_enough(self, tmp_path):
        index = self.index(tmp_path, start=2005, alone=11)
        found = conflicts.find_conflicts({1: [self.JUNIOR]}, [self.SENIOR], index, options=ADVISOR_OPTIONS)
        assert "began publishing 5 years earlier, and has 10 more dblp papers" in found[0].reasons[0][1]

    def career(self, folder, papers) -> list[conflicts.Conflict]:
        """Return the conflicts of the junior with the senior, who wrote a paper alone each year from 2000 to 2023."""
        papers = papers + [(2000 + number, ["Ines Varga"]) for number in range(24)]
        index = index_of(papers_dump(folder, papers), [self.SENIOR, self.JUNIOR])
        return conflicts.find_conflicts({1: [self.JUNIOR]}, [self.SENIOR], index, options=ADVISOR_OPTIONS)

    def test_joint_papers_after_the_first_ten_papers_make_no_advisor(self, tmp_path):
        assert self.career(tmp_path, [(2012, ["Tomas Lind", "Ines Varga"])] * 3 + [(2010, ["Tomas Lind"])] * 10) == []

    def test_first_papers_follow_the_years_and_not_the_dblp_keys(self, tmp_path):
        found = self.career(tmp_path, [(2015, ["Tomas Lind"])] * 10 + [(2010, ["Tomas Lind", "Ines Varga"])] * 3)
        assert found[0].reasons[0][1].startswith(
            "Ines Varga may have advised Tomas Lind: Ines Varga wrote 3 of the first 10")

    def test_person_without_dblp_papers_has_no_advisor_and_advised_no_one(self, tmp_path):
        committee = [Person("Nobody", "Here"), self.SENIOR]
        found = conflicts.find_conflicts({1: [self.JUNIOR]}, committee, self.index(tmp_path), options=ADVISOR_OPTIONS)
        assert [(c.member, c.kinds) for c in found] == [(self.SENIOR, ("advisor",))]

    def test_paper_without_a_year_counts_for_no_rule(self, tmp_path):
        index = self.index(tmp_path, more=[(None, ["Tomas Lind", "Ines Varga"])])
        found = conflicts.find_conflicts({1: [self.JUNIOR]}, [self.SENIOR], index, options=ADVISOR_OPTIONS)
        assert [c.kinds for c in found] == [("advisor",)]
        assert "wrote 3 of the first 4 dblp papers" in found[0].reasons[0][1]


class TestRows:
    def test_rows_hold_the_columns_of_a_sheet(self, found):
        row = conflicts.rows([found[1, "Kim Doe"]])[0]
        assert tuple(row) == conflicts.COLUMNS
        assert (row["Rank"], row["Paper"], row["PC member"], row["With"], row["Kinds"]) == (
            "5", "1", "Kim Doe", "Jürgen Müller", "email domain; affiliation",
        )
        assert row["DBLP"] == "Kim Doe: dblp 33/3333 by name; Jürgen Müller: dblp 11/1001 by name"
        assert row["Reasons"].splitlines() == [
            "email domain: Kim Doe and Jürgen Müller share the email domain testville.example",
            ("affiliation: Kim Doe (Testville University) and Jürgen Müller (University of Testville) share the words "
            "testville"),
        ]

    def test_line_breaks_of_an_input_cell_fold_to_spaces_in_the_rows(self):
        author = Person("Ada", "One", affiliation="Department of Computer Science\nNorthgate University")
        member = Person("Bo", "Two\nThree", affiliation="School of Computing\r\nNorthgate University")
        row = conflicts.rows(conflicts.find_conflicts({1: [author]}, [member], options=OPTIONS))[0]
        assert (row["PC member"], row["Reasons"]) == ("Bo Two Three", (
            "affiliation: Bo Two Three (School of Computing Northgate University) and Ada One (Department of Computer "
            "Science Northgate University) share the words northgate"))

    def test_conflicts_come_strongest_first_and_then_by_paper(self, index):
        ordered = conflicts.find_conflicts(AUTHORS, COMMITTEE, index, options=OPTIONS)
        assert [(c.rank, c.paper_id, c.member.name) for c in ordered] == [
            (1, 1, "Jürgen Müller"), (2, 1, "Lena Brandt"), (5, 1, "Kim Doe"), (5, 2, "François Lemaître"),
        ]

    def test_summary_counts_the_conflicts_by_their_strongest_kind(self, index):
        ordered = conflicts.find_conflicts(AUTHORS, COMMITTEE, index, options=OPTIONS)
        assert conflicts.summary(ordered) == "4 possible conflicts: 1 author, 1 co-author, 2 email domain."
        assert conflicts.summary(ordered[:1]) == "1 possible conflict: 1 author."
        possible = conflicts.find_conflicts({1: [MULLER]}, [Person("Lena", "Brandt")], index, options=OPTIONS)
        assert conflicts.summary(possible) == "1 possible conflict: 1 possible co-author."
        assert conflicts.summary([]) == "No possible conflicts."

    def test_rows_without_dblp_leave_the_dblp_column_empty(self):
        found = conflicts.find_conflicts({1: [Person("A", "One", "a@north.example")]},
                                         [Person("B", "Two", "b@north.example")], options=OPTIONS)
        assert conflicts.rows(found)[0]["DBLP"] == ""


class TestCommand:
    @pytest.fixture
    def command(self, tmp_path, monkeypatch) -> list[str]:
        # An empty cache of its own keeps each run from the DBLP copy of the machine, and no run goes online.
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        monkeypatch.setattr(cli.reference_setup, "dblp_database", self._offline, raising=False)
        (tmp_path / "authors.csv").write_text(
            "paper,first,last,email,affiliation\n1,Robin,Okafor,robin@riverside.example,Riverside Research Lab\n",
            encoding="utf-8")
        (tmp_path / "pc.csv").write_text(
            "first,last,email,affiliation\nJürgen,Müller,j.mueller@testville.example,University of Testville\n",
            encoding="utf-8")
        return ["--conflicts", "--authors", str(tmp_path / "authors.csv"), "--pc", str(tmp_path / "pc.csv"),
                "--out", str(tmp_path / "conflicts.csv")]

    def test_committee_list_is_required(self, command):
        assert cli.main([part for part in command if part not in command[command.index("--pc"):command.index("--pc") + 2]]) == 2

    def test_window_of_the_venue_file_reaches_the_check(self, command, monkeypatch, tmp_path):
        venue = tmp_path / "venue.yaml"
        venue.write_text("name: Test\nsource: https://example.org\nformat:\n  style: IEEE\n  paper_size: [792, 612]\n"
                         "  columns: 2\n  main_pages: 10\n  reference_pages: 2\n"
                         "checks:\n  conflicts:\n    coauthor_years: 0\n", encoding="utf-8")
        options = []
        monkeypatch.setattr(conflicts, "find_conflicts", lambda *args, **kwargs: options.append(args[-1]) or [])
        assert cli.main(["--template", str(venue), *command]) == 0
        assert options[0]["coauthor_years"] == 0

    @staticmethod
    def _database(tmp_path, monkeypatch) -> list[Path]:
        """Let the DBLP database of setup be one built from the fixture dump; return the caches it was asked for."""
        database = tmp_path / "database" / "dblp.sqlite"
        dblp_database.build(DUMP, database)
        asked = []
        monkeypatch.setattr(cli.reference_setup, "dblp_database", lambda cache: asked.append(cache) or database,
                            raising=False)
        return asked

    @staticmethod
    def _dblp_row(tmp_path) -> str:
        page = (tmp_path / "conflicts.html").read_text(encoding="utf-8")
        return "used" if "DBLP matched" in page else "not used" if "DBLP was not used" in page else "unknown"

    @staticmethod
    def _offline(cache):
        raise tools.ToolError("the download stopped")

    def test_conflict_check_reads_the_dblp_database_of_the_cache(self, command, tmp_path, monkeypatch):
        asked = self._database(tmp_path, monkeypatch)
        assert cli.main(command) == 0
        assert asked == [tools.cache_dir()]
        assert self._dblp_row(tmp_path) == "used"

    def test_failed_setup_of_the_database_leaves_coauthorship_out_of_the_run(self, command, tmp_path, monkeypatch,
                                                                              capsys):
        monkeypatch.delenv(cli.tools.OFFLINE)
        assert cli.main(command) == 0
        assert ("Co-authorship stays out of the check, since the DBLP database could not be set up (the download "
                "stopped). The next run of --conflicts tries again.") in capsys.readouterr().err
        assert self._dblp_row(tmp_path) == "not used"

    def test_offline_switch_names_itself_where_the_database_is_missing(self, command, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(cli.reference_setup, "dblp_database", SETUP)
        assert cli.main(command) == 0
        assert "PEERCHECK_OFFLINE keeps PeerCheck from downloads" in capsys.readouterr().err
        assert self._dblp_row(tmp_path) == "not used"

    def test_database_of_another_version_leaves_coauthorship_out_and_names_the_fix(self, command, tmp_path,
                                                                                    monkeypatch, capsys):
        self._database(tmp_path, monkeypatch)
        with sqlite3.connect(tmp_path / "database" / "dblp.sqlite") as connection:
            connection.execute(f"pragma user_version={dblp_database.SCHEMA - 1}")
        assert cli.main(command) == 0
        assert "Run peercheck --setup --refresh to build it again." in capsys.readouterr().err
        assert self._dblp_row(tmp_path) == "not used"
