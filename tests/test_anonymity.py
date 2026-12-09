"""Tests of the anonymity check, the port of the SIGSOFT submission checker, with the cases of its JUnit tests on
made-up names and on small PDFs that the tests write."""

import dataclasses
import json
import time
from pathlib import Path

import pymupdf
import pytest

from peercheck.findings import Severity
from peercheck.models import Paper, Person
from peercheck.papers import anonymity
from peercheck.papers.anonymity import FoldedText
from peercheck.profile import load

FIXTURES = Path(__file__).parent / "fixtures"
IDENTITY = FIXTURES / "identity"
PAPERS = FIXTURES / "papers"
SAMPLES = Path(__file__).parents[1] / "examples" / "submissions"
PROFILE = load("icse-2027")
ERROR, WARNING, INFO = Severity.ERROR, Severity.WARNING, Severity.INFO
LENA = Person("Lena", "Brandt", "lena.brandt@nowhere.edu", "University of Nowhere")
JORG = Person("Jörg", "Kessler", "joerg.kessler@tu-nowhere.de", "Technical University of Nowhere")
ALLOWED = ["anonymous.4open.science", "zenodo.org", "figshare.com", "osf.io", "doi.org"]
# The codes of the jar that count pages, which the layout check owns and the port leaves out.
PAGE_CODES = {"anonymity.oversize", "anonymity.reference-page-after-limit", "anonymity.non-references-after-limit"}
# The findings of the jar of the SIGSOFT submission checker on the fixture PDFs, without its page counts.
JAR_FINDINGS = json.loads((IDENTITY / "jar-findings.json").read_text(encoding="utf-8"))


def profile_with(style: str | None = "IEEE", main_pages: int | None = 10, **anonymity_options):
    """Return the ICSE 2027 template with another style, page limit, or anonymity options."""
    options = {**PROFILE.options("anonymity"), **anonymity_options}
    changed = PROFILE.with_format(style=style, main_pages=main_pages)
    return dataclasses.replace(changed, checks={**changed.checks, "anonymity": options})


def write_pdf(path: Path, *pages: list[str], info: dict | None = None, xmp: str = "",
              links: tuple = (), notes: tuple = (), figure: tuple = ()) -> Path:
    """Write a PDF with one text line per entry of each page, metadata, links, notes, and a figure with PTEX keys."""
    with pymupdf.open() as document:
        for lines in pages:
            page = document.new_page(width=612, height=792)
            for row, line in enumerate(lines):
                page.insert_text((72, 72 + 14 * row), line, fontsize=10)
        if info:
            document.set_metadata(info)
        if xmp:
            document.set_xml_metadata(xmp)
        for number, uri in links:
            document[number - 1].insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 500, 200, 512),
                                              "uri": uri})
        for number, contents, author in notes:
            note = document[number - 1].add_text_annot((300, 300), contents)
            note.set_info(title=author)
            note.update()
        if figure:
            show_figure(document, *figure)
        document.save(path)
    return path


def show_figure(document: pymupdf.Document, number: int, info: dict[str, str], file_name: str) -> None:
    """Show a PDF figure on a page and give its form the PTEX keys that pdfTeX writes."""
    page = document[number - 1]
    with pymupdf.open() as figure:
        figure.new_page(width=100, height=50).draw_rect(pymupdf.Rect(5, 5, 95, 45))
        page.show_pdf_page(pymupdf.Rect(72, 300, 272, 400), figure, 0)
    form = next(xref for xref, _, invoker, _ in document.get_page_xobjects(page.number) if invoker == 0)
    entries = "".join(f"/{key} {pymupdf.get_pdf_str(value)}" for key, value in info.items())
    document.xref_set_key(form, "PTEX.InfoDict", f"<<{entries}>>")
    document.xref_set_key(form, "PTEX.FileName", pymupdf.get_pdf_str(file_name))


def xmp_packet(creator: str, email: str) -> str:
    """Return an XMP packet with one creator and one contact email, as hyperxmp writes them."""
    return ('<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>\n<x:xmpmeta xmlns:x="adobe:ns:meta/">'
            '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            '<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/"'
            ' xmlns:Iptc4xmpCore="http://iptc.org/std/Iptc4xmpCore/1.0/xmlns/" xmlns:xmp="http://ns.adobe.com/xap/1.0/"'
            ' xmp:CreatorTool="LaTeX with hyperref">'
            f'<dc:creator><rdf:Seq><rdf:li>{creator}</rdf:li></rdf:Seq></dc:creator>'
            '<Iptc4xmpCore:CreatorContactInfo rdf:parseType="Resource">'
            f'<Iptc4xmpCore:CiEmailWork>{email}</Iptc4xmpCore:CiEmailWork>'
            '</Iptc4xmpCore:CreatorContactInfo></rdf:Description></rdf:RDF></x:xmpmeta>\n<?xpacket end="w"?>')


def run(pdf: Path, *authors: Person, profile=None) -> list:
    """Run the check on a PDF with the given authors."""
    return anonymity.check(Paper(1, pdf, "", authors), profile or profile_with())


def issues(found: list, code: str) -> list[tuple[str, int | None]]:
    """Return the evidence and the page of the findings of one code."""
    return [(f.evidence, f.page) for f in found if f.check == f"anonymity.{code}"]


def scanned(text: str, *authors: Person) -> list[str]:
    """Return the evidence of each author match in a text."""
    folded = FoldedText(text)
    return [folded.evidence(start, end) for start, end in anonymity.find(anonymity.author_patterns(authors), folded)]


def test_folding_removes_case_and_accents():
    assert anonymity.fold("Jörg MÜLLER Søren Łukasz Strauß") == "jorg muller soren lukasz strauss"


@pytest.mark.parametrize(("text", "folded", "places"), [
    ("Lena Brandt", "lena brandt", list(range(11))),
    ("Lena \t BRANDT", "lena brandt", [0, 1, 2, 3, 4, 7, 8, 9, 10, 11, 12]),
    ("Lena  Brandt", "lena brandt", [0, 1, 2, 3, 4, 6, 7, 8, 9, 10, 11]),
    ("Lena\tBrandt", "lena brandt", list(range(11))),
    ("Ka^stner`", "kastner", [0, 1, 3, 4, 5, 6, 7]),
    ("Kästner", "kastner", list(range(7))),
    ("Straße", "strasse", [0, 1, 2, 3, 4, 4, 5]),
])
def test_text_is_folded_to_lower_case_without_accents_and_each_character_keeps_its_place(text, folded, places):
    result = FoldedText(text)
    assert (result.folded, [result.start(index) for index in range(len(result.folded))]) == (folded, places)


def test_folding_drops_the_spacing_accents_of_old_tex_fonts():
    assert anonymity.fold("Ke¨ssler") == "kessler"


def test_folding_reduces_white_space_to_one_space_or_one_line_break():
    assert anonymity.fold("Lena \t Brandt\n \n Nowhere") == "lena brandt\nnowhere"


def test_folding_joins_a_word_that_a_line_break_hyphenated():
    assert anonymity.fold("Bran-\ndt and Jean-\nPaul") == "brandt and jean-paul"


def test_evidence_composes_accents_that_text_extraction_split():
    text = FoldedText("J" + "o\u0308" + "rg")
    assert text.folded == "jorg"
    assert text.evidence(0, 4) == "J\u00f6rg"
    assert FoldedText("Jose\u0301 Garci\u0301a").evidence(0, 4) == "Jos\u00e9"


def test_folding_splits_ligatures():
    assert anonymity.fold("Griﬃn") == "griffin"


def test_match_on_folded_text_maps_back_to_the_original_words():
    text = FoldedText("Thanks to Mr. Jörg  Kes-\nsler today")
    start = text.folded.index("jorg kessler")
    assert text.evidence(start, start + len("jorg kessler")) == "Jörg Kessler"
    assert text.start(start) == 14


@pytest.mark.parametrize("form", ["Lena Brandt", "Brandt, Lena", "L. Brandt", "L.Brandt", "Brandt, L.",
                                  "Lena M. Brandt", "LENA BRANDT", "Lena\nBrandt", "L. M. Brandt"])
def test_author_name_is_found_in_each_usual_form(form):
    assert len(scanned(f"As shown by {form} in 2020.", LENA)) == 1


@pytest.mark.parametrize("text", ["Lenabrandt", "Lena Brandts", "Brandt alone", "Magdalena Brandt", "B. Brandt",
                                  "Lena Berg"])
def test_parts_of_other_words_or_other_people_are_no_author(text):
    assert scanned(text, LENA) == []


def test_accents_are_ignored_in_the_text_and_in_the_author_list():
    assert scanned("We thank Jorg Kessler.", JORG) == ["Jorg Kessler"]
    assert len(scanned("We thank Jörg Kessler.", Person("Jorg", "Kessler"))) == 1


def test_email_matches_as_a_whole_address():
    assert scanned("mail lena.brandt@nowhere.edu now", LENA) == ["lena.brandt@nowhere.edu"]
    assert len(scanned("mail LENA.BRANDT @ NOWHERE.EDU now", LENA)) == 1
    assert scanned("mail xlena.brandt@nowhere.edu.com now", LENA) == []


def test_email_in_a_group_of_local_parts_is_found():
    assert scanned("{omar.haddad, lena.brandt}@nowhere.edu", LENA) == ["{omar.haddad, lena.brandt}@nowhere.edu"]


def test_affiliation_matches_as_a_whole_phrase():
    assert scanned("Work done at Technical University\nof Nowhere, Atlantis.", JORG) == [
        "Technical University of Nowhere"]
    assert scanned("Work done at Technical University.", JORG) == []


def test_missing_affiliation_values_are_skipped():
    assert scanned("n/a and N/A", Person("Lena", "Brandt", "", "N/A")) == []


def test_first_given_name_alone_also_matches():
    assert len(scanned("by Maria Garcia and García, Maria José", Person("Maria José", "García"))) == 2


def test_latex_accents_of_the_author_list_match_the_letters():
    assert scanned("Emil und die Detektive. Erich Kästner", Person("Erich", 'K{\\"a}stner')) == ["Erich Kästner"]


@pytest.mark.parametrize("identity", ["Lena Brandt", "Jennifer Doerr", "Kenneth Anonsen", "Brandt",
                                      "Hannah Exampleton", "lena.brandt@nowhere.edu", "kenneth@reviewboard.org",
                                      "jennifer@domainx.com"])
def test_names_that_hold_a_placeholder_string_are_no_placeholder(identity):
    assert not anonymity.is_placeholder(identity)


@pytest.mark.parametrize("identity", ["Anonymous Author(s)", "Jane Doe", "anonymous@fnerk.com", "blinded@for.review",
                                      "john.doe@example.org", "author1@example.com", "XXXX", "Anonymized for review",
                                      "permissions@acm.org"])
def test_whole_placeholder_words_mark_an_anonymous_identity(identity):
    assert anonymity.is_placeholder(identity)


@pytest.mark.parametrize(("link", "kind"), [
    ("https://github.com/lenabrandt/effort-study", anonymity.CODE_HOST_ACCOUNT),
    ("github.com/lenabrandt", anonymity.CODE_HOST_ACCOUNT),
    ("https://www.github.com/orgs/nowhere-se/repositories", anonymity.CODE_HOST_ACCOUNT),
    ("https://gitlab.com/lbrandt/tool", anonymity.CODE_HOST_ACCOUNT),
    ("https://bitbucket.org/lbrandt/tool", anonymity.CODE_HOST_ACCOUNT),
    ("https://raw.githubusercontent.com/lbrandt/tool/main/data.csv", anonymity.CODE_HOST_ACCOUNT),
    ("https://lenabrandt.github.io/", anonymity.CODE_HOST_ACCOUNT),
    ("https://www.cs.nowhere.edu/~lbrandt/", anonymity.PERSONAL_PAGE),
    ("https://people.nowhere.edu/lbrandt", anonymity.PERSONAL_PAGE),
    ("https://www.nowhere.edu/profile/lbrandt/page", anonymity.PERSONAL_PAGE),
    ("https://orcid.org/0000-0002-1825-0097", anonymity.PERSONAL_PAGE),
    ("https://scholar.google.com/citations?user=abc123", anonymity.PERSONAL_PAGE),
    ("https://dblp.org/pid/12/3456.html", anonymity.PERSONAL_PAGE),
    ("https://www.linkedin.com/in/lenabrandt", anonymity.PERSONAL_PAGE),
    ("https://drive.google.com/file/d/1AbCdEf/view?usp=sharing", anonymity.CLOUD_SHARE),
    ("https://www.dropbox.com/s/abc123/data.zip", anonymity.CLOUD_SHARE),
    ("https://nowhere-my.sharepoint.com/:f:/g/personal/lbrandt/folder", anonymity.CLOUD_SHARE),
    ("https://1drv.ms/u/s!abc", anonymity.CLOUD_SHARE)])
def test_links_that_can_reveal_an_author_get_their_kind(link, kind):
    assert anonymity.link_kind(link, ALLOWED) == kind


@pytest.mark.parametrize("link", ["https://anonymous.4open.science/r/effort-study-1234", "https://zenodo.org/records/1",
                                  "https://sandbox.zenodo.org/records/1", "https://doi.org/10.5281/zenodo.1234567",
                                  "https://osf.io/abcde/?view_only=0123", "https://github.com",
                                  "https://github.com/features/actions", "https://www.example.org/tool",
                                  "mailto:lena.brandt@nowhere.edu", "https://www.dropbox.com"])
def test_other_links_get_no_kind(link):
    assert anonymity.link_kind(link, ALLOWED) is None


def test_allowed_host_covers_its_subdomains():
    allowed = [anonymity.host(" https://GitHub.com/ ")]
    assert anonymity.link_kind("https://github.com/lenabrandt", allowed) is None
    assert anonymity.link_kind("https://gist.github.com/lenabrandt/abc", allowed) is None
    assert anonymity.link_kind("https://gitlab.com/lenabrandt", allowed) == anonymity.CODE_HOST_ACCOUNT


def test_links_in_text_lose_trailing_punctuation():
    text = "See https://github.com/janedoe/mytool. Data at (www.cs.nowhere.edu/~lbrandt), or gitlab.com/x/y;"
    assert anonymity.links_in_text(text) == ["https://github.com/janedoe/mytool", "www.cs.nowhere.edu/~lbrandt",
                                             "gitlab.com/x/y"]


def test_words_with_dots_are_no_links():
    assert anonymity.links_in_text("e.g. Fig. 3/4 and version 2.0/3.0, i.e./et al.") == []


def test_host_is_read_without_scheme_user_port_or_case():
    assert anonymity.host("HTTPS://user@WWW.Example.org:8080/a?b") == "www.example.org"
    assert anonymity.host("zenodo.org.") == "zenodo.org"


@pytest.mark.parametrize(("text", "evidence"), [
    ("In our previous work [2], we built a tool.", "our previous work [2]"),
    ("As we previously proposed in [12], the tool works.", "we previously proposed in [12]"),
    ("We have previously shown this.", "We have previously shown"),
    ("Our prior tool supports Java.", "Our prior tool"),
    ("This extends our earlier paper [3, 4].", "our earlier paper [3, 4]"),
    ("We build on our recent study (Brandt et al., 2021).", "our recent study (Brandt et al., 2021)"),
    ("Unlike our previous approach [5-7], it scales.", "our previous approach [5-7]"),
    ("As described in our [12], it scales.", "in our [12]"),
    ("In [12], we proposed a model.", "In [12], we proposed"),
    ("In previous work [5], we showed the bound.", "previous work [5], we showed"),
    ("Our earlier empirical study [9] found more.", "Our earlier empirical study [9]"),
    ("My prior publications [1] differ.", "My prior publications [1]"),
    ("our previous results [4] hold.", "our previous results [4]")])
def test_self_citation_forms_are_found_with_their_page(tmp_path, text, evidence):
    found = run(write_pdf(tmp_path / "paper.pdf", ["Title", text]))
    assert issues(found, "previous-work-mentioned") == [(evidence, 1)]


@pytest.mark.parametrize("text", ["Previous work [5] shows the bound.", "Our tool supports Java.",
                                  "In previous work, Brandt et al. [5] showed the bound.", "Our results show the bound.",
                                  "our previous results hold.", "The workflow of our approach."])
def test_third_person_citations_and_the_current_work_are_no_self_citation(tmp_path, text):
    assert issues(run(write_pdf(tmp_path / "paper.pdf", ["Title", text])), "previous-work-mentioned") == []


def test_self_citation_broken_across_lines_is_quoted_on_one_line(tmp_path):
    found = run(write_pdf(tmp_path / "paper.pdf", ["Title", "As shown in our", "previous work [3], the tool helps."]))
    assert issues(found, "previous-work-mentioned") == [("our previous work [3]", 1)]


def test_every_self_citation_is_reported_with_its_page(tmp_path):
    pdf = write_pdf(tmp_path / "paper.pdf", ["In our previous work [1] we did A."], ["Body"],
                    ["We previously proposed B [2]."])
    assert issues(run(pdf), "previous-work-mentioned") == [("our previous work [1]", 1),
                                                           ("We previously proposed B [2]", 3)]


@pytest.mark.parametrize(("heading", "evidence"), [
    ("ACKNOWLEDGMENT", "ACKNOWLEDGMENT"), ("Acknowledgments", "Acknowledgments"),
    ("ACKNOWLEDGEMENTS", "ACKNOWLEDGEMENTS"), ("Acknowledgement", "Acknowledgement"),
    ("VIII. ACKNOWLEDGMENTS", "VIII. ACKNOWLEDGMENTS"), ("7 Acknowledgments", "7 Acknowledgments"),
    ("Acknowledgments. We thank the reviewers.", "Acknowledgments."), ("  Acknowledgements:", "Acknowledgements:")])
def test_acknowledgments_heading_is_found_in_each_form(tmp_path, heading, evidence):
    pdf = write_pdf(tmp_path / "paper.pdf", ["Title", "Introduction"],
                    ["Conclusion text.", heading, "This work was funded."])
    assert issues(run(pdf), "acknowledgments-present") == [(evidence, 2)]


@pytest.mark.parametrize("text", ["Acknowledgments are due to the reviewers.", "We acknowledge the funding.",
                                  "The acknowledgments section is missing."])
def test_running_text_is_no_acknowledgments_heading(tmp_path, text):
    assert issues(run(write_pdf(tmp_path / "paper.pdf", ["Title"], [text])), "acknowledgments-present") == []


def test_acknowledgments_heading_is_no_finding_where_the_template_allows_it(tmp_path):
    pdf = write_pdf(tmp_path / "paper.pdf", ["A Study", "Conclusion"], ["ACKNOWLEDGMENT", "We thank the funder."])
    assert issues(run(pdf, profile=profile_with(flag_acknowledgments=False)), "acknowledgments-present") == []
    assert [(f.severity, f.message) for f in run(pdf) if f.check == "anonymity.acknowledgments-present"] == [
        (WARNING, "acknowledgments section")]


@pytest.mark.parametrize("email", ["lena.brandt@nowhere.edu", "{lena, omar}@nowhere.foundation",
                                   "sloppy.sloppy @ with.spaces"])
def test_email_on_the_first_page_is_an_error(tmp_path, email):
    found = run(write_pdf(tmp_path / "paper.pdf", ["TEXT-BEFORE", email, "TEXT-AFTER"]))
    assert [(f.severity, f.evidence, f.page) for f in found if f.check == "anonymity.author-revealing-email"] == [
        (ERROR, email, 1)]


@pytest.mark.parametrize("email", ["anonymous@fnerk.com", "blinded@for.review", "john.doe@example.org"])
def test_placeholder_email_is_no_finding(tmp_path, email):
    assert issues(run(write_pdf(tmp_path / "paper.pdf", ["TEXT-BEFORE", email])), "author-revealing-email") == []


def test_real_email_after_a_placeholder_email_is_reported(tmp_path):
    pdf = write_pdf(tmp_path / "paper.pdf", ["Title", "permissions@acm.org", "kenneth.berg@nowhere.edu"])
    assert issues(run(pdf), "author-revealing-email") == [("kenneth.berg@nowhere.edu", 1)]


@pytest.mark.parametrize("token", ["x" * 20000, "7" * 20000, "." * 20000, "-" * 20000, "@" * 20000, " " * 20000,
                                   "a." * 10000, "a-" * 10000, "a, " * 6667],
                         ids=["letters", "digits", "dots", "hyphens", "at-signs", "spaces", "letters-and-dots",
                              "letters-and-hyphens", "list-of-letters"])
def test_email_search_takes_linear_time_on_a_long_token(token):
    start = time.perf_counter()
    found = [match[0] for match in anonymity.PAGE_EMAIL.finditer(f"{token} lena.brandt@nowhere.edu")]
    assert time.perf_counter() - start < 1
    assert found[-1].endswith("lena.brandt@nowhere.edu")


@pytest.mark.parametrize("token", ["x" * 20000, "a." * 10000, "a-" * 10000],
                         ids=["letters", "letters-and-dots", "letters-and-hyphens"])
def test_link_search_takes_linear_time_on_a_long_token(token):
    start = time.perf_counter()
    links = anonymity.links_in_text(f"{token} github.com/lena-brandt/tool")
    assert time.perf_counter() - start < 1
    assert links == ["github.com/lena-brandt/tool"]


@pytest.mark.parametrize("line", ["For access, write to support@zenodo.org.", "Questions go to help@nowhere-data.org.",
                                  "The data: records@zenodo.org", "{info, noreply}@toolsite.org"])
def test_address_of_a_service_on_the_first_page_is_no_finding(tmp_path, line):
    pdf = write_pdf(tmp_path / "paper.pdf", ["Title", line])
    assert issues(run(pdf, LENA), "author-revealing-email") == []
    assert issues(run(pdf), "author-revealing-email") == []


@pytest.mark.parametrize("email", ["lena.brandt@nowhere.edu", "brandt.l@mailhost.org", "{omar, lena}@lab.org",
                                   "kenneth.berg@cs.nowhere.edu"])
def test_first_page_address_with_the_name_email_or_domain_of_an_author_is_an_error(tmp_path, email):
    pdf = write_pdf(tmp_path / "paper.pdf", ["Title", email])
    assert [(f.severity, f.evidence) for f in run(pdf, LENA) if f.check == "anonymity.author-revealing-email"] == [
        (ERROR, email)]


@pytest.mark.parametrize("email", ["ygao@mailhost.org", "gaoy@mailhost.org", "yangao@mailhost.org",
                                   "brand07@mailhost.org", "{c2301, yan0018}@mailhost.org"])
def test_first_page_address_with_an_initial_or_the_start_of_an_author_name_is_an_error(tmp_path, email):
    pdf = write_pdf(tmp_path / "paper.pdf", ["Title", email])
    found = run(pdf, LENA, Person("Yan", "Gao"))
    assert [(f.severity, f.evidence) for f in found if f.check == "anonymity.author-revealing-email"] == [
        (ERROR, email)]


def test_first_page_address_that_matches_no_author_is_a_warning(tmp_path):
    pdf = write_pdf(tmp_path / "paper.pdf", ["Title", "kenneth.berg@elsewhere.org"])
    assert [(f.severity, f.evidence) for f in run(pdf, LENA) if f.check == "anonymity.author-revealing-email"] == [
        (WARNING, "kenneth.berg@elsewhere.org")]


def test_first_page_address_of_an_author_is_reported_before_another_address(tmp_path):
    pdf = write_pdf(tmp_path / "paper.pdf", ["Title", "kenneth.berg@elsewhere.org", "lena.brandt@nowhere.edu"])
    assert [(f.severity, f.evidence) for f in run(pdf, LENA) if f.check == "anonymity.author-revealing-email"] == [
        (ERROR, "lena.brandt@nowhere.edu")]


def test_metadata_authors_are_warnings_with_their_place_except_placeholders(tmp_path):
    pdf = write_pdf(tmp_path / "paper.pdf", ["Title"], ["Results"], info={"author": "Lena Brandt"},
                    xmp=xmp_packet("Karl Svensson", "anonymous@example.org"),
                    figure=(2, {"Author": "Jennifer Berg"}, "figures/plot.pdf"))
    assert [(f.severity, f.evidence, f.page) for f in run(pdf) if f.check == "anonymity.possibly-author-revealing-meta-data"] == [
        (WARNING, "Lena Brandt", None), (WARNING, "Karl Svensson (XMP dc:creator)", None),
        (WARNING, "Jennifer Berg (figure metadata (PTEX.InfoDict Author))", 2)]
    anonymous = write_pdf(tmp_path / "anonymous.pdf", ["Title"], info={"author": "Anonymous Author(s)"})
    assert issues(run(anonymous), "possibly-author-revealing-meta-data") == []


def test_names_of_one_metadata_string_that_the_xmp_repeats_are_one_warning(tmp_path):
    pdf = write_pdf(tmp_path / "paper.pdf", ["Title"], info={"author": "Lena Brandt; Omar Haddad"},
                    xmp=xmp_packet("Lena Brandt", "anonymous@example.org"))
    assert issues(run(pdf), "possibly-author-revealing-meta-data") == [("Lena Brandt; Omar Haddad", None)]


def test_author_names_on_later_pages_are_errors_with_their_page(tmp_path):
    pdf = write_pdf(tmp_path / "paper.pdf", ["A Study of Maintenance Effort", "Anonymous Author(s)"], ["Background"],
                    ["We thank Jörg Kessler and the Technical University of Nowhere."])
    found = [(f.severity, f.evidence, f.page) for f in run(pdf, LENA, JORG)]
    assert (ERROR, "Jörg Kessler", 3) in found
    assert (ERROR, "Technical University of Nowhere", 3) in found


def test_author_names_in_the_reference_list_are_notes_of_their_own(tmp_path):
    pdf = write_pdf(tmp_path / "paper.pdf", ["A Study", "Anonymous Author(s)", "Lena Brandt wrote this."],
                    ["REFERENCES", "[1] L. Brandt, Mining effort data, 2020."])
    found = [(f.check, f.severity, f.evidence, f.page) for f in run(pdf, LENA)]
    assert ("anonymity.possibly-identity-revealing-data", ERROR, "Lena Brandt", 1) in found
    assert ("anonymity.identity-data-in-references", INFO, "L. Brandt", 2) in found


@pytest.mark.parametrize("heading", ["REFERENCES", "9. References", "8 REFERENCES", "IX. REFERENCES", "Bibliography",
                                     "R E F E R E N C E S"])
def test_author_names_under_each_form_of_the_reference_heading_are_notes(tmp_path, heading):
    pdf = write_pdf(tmp_path / "paper.pdf", ["A Study", "Anonymous Author(s)"],
                    [heading, "[1] L. Brandt and O. Haddad. Earlier tool. Proc. of the Venue, 2020."])
    found = [(f.check, f.severity, f.evidence) for f in run(pdf, LENA, Person("Omar", "Haddad"))
             if "identity" in f.check]
    assert found == [("anonymity.identity-data-in-references", INFO, "L. Brandt"),
                     ("anonymity.identity-data-in-references", INFO, "O. Haddad")]


ABSTRACT_PAGE = ["A Study of Model Repair", "Abstract", "We repair models."]


@pytest.mark.parametrize(("pages", "found"), [
    ([["A Study of Model Repair", "Meta", "Abstract", "We repair models."]], [("Meta", 1)]),
    ([ABSTRACT_PAGE, ["ACKNOWLEDGMENTS", "We thank Meta for a gift."]], [("Meta", 2)]),
    ([ABSTRACT_PAGE, ["Lena Brandt built the first tool at Meta."]], [("Lena Brandt", 2), ("Meta", 2)]),
    ([ABSTRACT_PAGE, ["We build a meta-model and a Meta-model of the repairs."]], []),
    ([ABSTRACT_PAGE, ["The tools of Meta and of other firms repair models."]], []),
    ([ABSTRACT_PAGE, ["The META tool repairs models.", "Lena Brandt"]], [("Lena Brandt", 2)]),
], ids=["title-block", "acknowledgments", "near-a-name", "hyphenated", "far-from-the-authors", "other-capitals"])
def test_affiliation_of_one_word_counts_as_written_near_the_authors(tmp_path, pages, found):
    pdf = write_pdf(tmp_path / "paper.pdf", *pages)
    assert issues(run(pdf, Person("Lena", "Brandt", "", "Meta")), "possibly-identity-revealing-data") == found


def test_document_information_and_xmp_are_scanned_for_authors(tmp_path):
    pdf = write_pdf(tmp_path / "paper.pdf", ["A Study", "Anonymous Author(s)"],
                    info={"subject": "Draft by Brandt, Lena"},
                    xmp=xmp_packet("Anonymous", "joerg.kessler@tu-nowhere.de"))
    found = issues(run(pdf, LENA, JORG), "possibly-identity-revealing-data")
    assert ("Brandt, Lena (document information Subject)", None) in found
    assert ("joerg.kessler@tu-nowhere.de (XMP metadata)", None) in found


def test_figure_metadata_and_file_names_are_scanned_for_authors(tmp_path):
    pdf = write_pdf(tmp_path / "paper.pdf", ["A Study", "Anonymous Author(s)"], ["Results", "Fig. 1 shows the effort."],
                    figure=(2, {"Author": "Jörg Kessler", "Title": "plot"}, "/home/lena_brandt/figs/effort.pdf"))
    found = issues(run(pdf, LENA, JORG), "possibly-identity-revealing-data")
    assert ("Jörg Kessler (figure metadata (PTEX.InfoDict Author))", 2) in found
    assert ("lena_brandt (figure file name (PTEX.FileName))", 2) in found


def test_annotations_and_link_targets_are_scanned_for_authors(tmp_path):
    pdf = write_pdf(tmp_path / "paper.pdf", ["A Study", "Anonymous Author(s)"], ["Data"],
                    links=((2, "mailto:lena.brandt@nowhere.edu"),),
                    notes=((2, "Ask Lena Brandt about the data", "J. Kessler"),))
    found = issues(run(pdf, LENA, JORG), "possibly-identity-revealing-data")
    assert ("lena.brandt@nowhere.edu (link target)", 2) in found
    assert ("Lena Brandt (annotation text)", 2) in found
    assert ("J. Kessler (annotation author)", 2) in found


def test_paper_without_authors_is_not_scanned_for_them(tmp_path):
    found = run(write_pdf(tmp_path / "paper.pdf", ["A Study", "Lena Brandt"]))
    assert not [f for f in found if "identity" in f.check]


def test_link_annotations_and_links_in_the_text_can_reveal_an_author(tmp_path):
    pdf = write_pdf(tmp_path / "paper.pdf", ["A Study", "Anonymous Author(s)",
                                             "Our package is at anonymous.4open.science/r/study-1."],
                    ["Data at https://drive.google.com/file/d/1AbC/view and www.cs.nowhere.edu/~lbrandt."],
                    links=((1, "https://github.com/lenabrandt/effort-study"),))
    assert issues(run(pdf), "identity-link") == [
        ("https://github.com/lenabrandt/effort-study (code host account)", 1),
        ("https://drive.google.com/file/d/1AbC/view (cloud drive share)", 2),
        ("www.cs.nowhere.edu/~lbrandt (personal page)", 2)]


def test_link_text_that_breaks_across_lines_is_covered_by_its_annotation(tmp_path):
    pdf = write_pdf(tmp_path / "paper.pdf", ["A Study", "Code: https://github.com/lenabr", "andt/effort-study"],
                    links=((1, "https://github.com/lenabrandt/effort-study"),))
    assert issues(run(pdf), "identity-link") == [("https://github.com/lenabrandt/effort-study (code host account)", 1)]


def test_same_link_on_two_pages_is_reported_once_with_its_first_page(tmp_path):
    pdf = write_pdf(tmp_path / "paper.pdf", ["A Study", "See github.com/lenabrandt/tool."],
                    ["Again github.com/lenabrandt/tool"])
    assert issues(run(pdf), "identity-link") == [("github.com/lenabrandt/tool (code host account)", 1)]


def test_links_to_an_allowed_host_are_never_reported(tmp_path):
    pdf = write_pdf(tmp_path / "paper.pdf", ["A Study", "See https://github.com/lenabrandt/tool"])
    assert issues(run(pdf, profile=profile_with(allowed_hosts=["github.com"])), "identity-link") == []


def test_links_to_one_repository_form_one_finding_on_their_first_page(tmp_path):
    pdf = write_pdf(tmp_path / "paper.pdf", ["A Study", "https://github.com/quillbuild/quill/issues/412"],
                    ["https://github.com/quillbuild/quill/issues/518"])
    assert issues(run(pdf), "identity-link") == [
        ("https://github.com/quillbuild/quill/issues/412 and 1 more (code host account)", 1)]


def test_repository_of_a_cited_tool_is_a_note_and_one_named_for_an_author_a_warning():
    found = [(f.severity, f.evidence) for f in run(IDENTITY / "cited-repositories.pdf", LENA)
             if f.check == "anonymity.identity-link"]
    assert found == [
        (WARNING, "https://github.com/quillbuild/quill/issues/412 and 1 more (code host account)"),
        (INFO, "https://github.com/tessera-tools/tessera (code host account)"),
        (INFO, "https://github.com/harbor-ci/harbor/releases/tag/v2.1 (code host account)"),
        (WARNING, "https://github.com/brandt-lab/order-flakes (code host account)"),
        (WARNING, "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUv (cloud drive share)")]


def test_repository_links_stay_warnings_where_the_authors_are_unknown():
    found = {f.severity for f in run(IDENTITY / "cited-repositories.pdf") if f.check == "anonymity.identity-link"}
    assert found == {WARNING}


def test_acm_review_copy_passes_the_acm_template_and_fails_the_ieee_one():
    acm = PAPERS / "acm-small-review.pdf"
    assert issues(run(acm, profile=profile_with("ACM")), "wrong-template") == []
    assert [(f.severity, f.evidence) for f in run(acm) if f.check == "anonymity.wrong-template"] == [
        (ERROR, "must-be-IEEE")]


def test_ieee_paper_fails_the_acm_template_only():
    ieee = PAPERS / "ieee-refs-start-p10.pdf"
    assert issues(run(ieee), "wrong-template") == []
    assert issues(run(ieee, profile=profile_with("ACM")), "wrong-template") == [("must-be-ACM", None)]


def test_template_is_left_out_where_the_template_sets_no_style():
    assert issues(run(PAPERS / "acm-small-review.pdf", profile=profile_with(None)), "wrong-template") == []


@pytest.mark.parametrize(("lines", "count"), [(["10", "11", "12", "13", "HELLO WORLD"], 4),
                                              (["10", "11", "14", "15", "HELLO WORLD"], 2), (["HELLO WORLD"], 0)])
def test_line_numbers_count_while_they_run_on(lines, count):
    assert anonymity.count_line_numbers(lines) == count


def test_very_short_paper_is_a_note_only_under_a_page_limit(tmp_path):
    pdf = write_pdf(tmp_path / "paper.pdf", ["A Study"], ["Results"])
    assert [(f.severity, f.evidence) for f in run(pdf) if f.check == "anonymity.paper-very-short"] == [(INFO, "2")]
    assert issues(run(pdf, profile=profile_with(main_pages=None)), "paper-very-short") == []


def test_page_counts_are_left_to_the_layout_check():
    found = run(PAPERS / "ieee-over-page-limit.pdf", profile=profile_with(main_pages=2))
    assert not {f.check for f in found} & PAGE_CODES


def test_broken_pdf_gives_one_warning_that_names_no_file():
    found = run(PAPERS / "corrupt.pdf", LENA)
    assert [(f.check, f.severity) for f in found] == [("anonymity.error", WARNING)]
    assert "corrupt" not in found[0].message and str(PAPERS) not in found[0].message


def test_check_keeps_no_state_between_papers(tmp_path):
    named = write_pdf(tmp_path / "named.pdf", ["A Study", "Lena Brandt"], ["See github.com/lenabrandt/tool."])
    other = write_pdf(tmp_path / "other.pdf", ["A Study", "Anonymous Author(s)"], ["See github.com/lenabrandt/tool."])
    first = run(named, LENA)
    run(other, JORG)
    assert run(named, LENA) == first
    assert issues(run(other, JORG), "identity-link") == [("github.com/lenabrandt/tool (code host account)", 2)]


def test_superscript_mark_stays_on_the_line_of_its_name():
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((72, 100), "Lena Brandt", fontsize=10)
        mark = 72 + pymupdf.get_text_length("Lena Brandt", fontsize=10)
        page.insert_text((mark, 96), "1", fontsize=7)
        page.insert_text((mark + pymupdf.get_text_length("1", fontsize=7), 100), ", Omar Haddad", fontsize=10)
        assert anonymity.page_text(page) == "Lena Brandt1, Omar Haddad\n"


def test_spacing_accent_over_a_letter_joins_the_letter():
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((72, 100), "J", fontsize=10)
        letter = 72 + pymupdf.get_text_length("J", fontsize=10)
        page.insert_text((letter + 0.5, 100), "\u00a8", fontsize=10)
        page.insert_text((letter, 100), "org Kessler", fontsize=10)
        assert anonymity.clean(anonymity.page_text(page)) == "Jörg Kessler"


def test_glyphs_drawn_twice_for_bold_type_are_read_once():
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((72, 100), "Lena Brandt", fontsize=10)
        page.insert_text((72.2, 100), "Lena Brandt", fontsize=10)
        assert anonymity.page_text(page) == "Lena Brandt\n"


def test_gap_as_wide_as_the_expected_space_joins_the_words():
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((72, 100), "LENA", fontsize=10)
        end = 72 + pymupdf.get_text_length("LENA", fontsize=10)
        page.insert_text((end + 10 * anonymity.SPACE_WIDTH / 2 + 5e-4, 100), "BRANDT", fontsize=10)
        assert anonymity.page_text(page) == "LENABRANDT\n"


def two_words_with_widths(unicode_map: bytes) -> str:
    """Return the page text of two words 1.5 points apart in a font with Widths and the given ToUnicode map."""
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((72, 100), "LENA", fontsize=10)
        end = 72 + pymupdf.get_text_length("LENA", fontsize=10)
        page.insert_text((end + 1.5, 100), "BRANDT", fontsize=10)
        font = page.get_fonts()[0][0]
        helvetica = pymupdf.Font("helv")
        widths = " ".join(str(round(helvetica.glyph_advance(code) * 1000)) for code in range(32, 91))
        document.xref_set_key(font, "FirstChar", "32")
        document.xref_set_key(font, "LastChar", "90")
        document.xref_set_key(font, "Widths", f"[{widths}]")
        if unicode_map:
            stream = document.get_new_xref()
            document.update_object(stream, "<<>>")
            document.update_stream(stream, b"begincmap 1 begincodespacerange <00> <FF> endcodespacerange "
                                   + unicode_map + b" endcmap")
            document.xref_set_key(font, "ToUnicode", f"{stream} 0 R")
        return anonymity.page_text(page)


def test_font_without_unicode_map_takes_the_width_of_code_32_as_space():
    assert two_words_with_widths(b"") == "LENA BRANDT\n"


def test_font_whose_unicode_map_has_no_space_takes_the_average_width_as_space():
    assert two_words_with_widths(b"1 beginbfrange <21> <5A> <0021> endbfrange") == "LENABRANDT\n"


@pytest.mark.parametrize("pdf", sorted(IDENTITY.glob("*.pdf")) + sorted(SAMPLES.glob("*.pdf"))
                         + [PAPERS / "acm-small-review.pdf", PAPERS / "ieee-refs-start-p10.pdf"],
                         ids=lambda pdf: pdf.name)
def test_port_gives_the_findings_of_the_jar(pdf):
    port = anonymity.check(Paper(1, pdf, "", (LENA, JORG)), PROFILE)
    assert sorted([f.check, f.evidence] for f in port if f.check != "anonymity.error") == JAR_FINDINGS[pdf.name]


def test_style_that_comes_from_the_batch_leaves_the_template_to_the_font_check():
    ieee = profile_with(style="IEEE")
    from_batch = dataclasses.replace(ieee, format=dataclasses.replace(ieee.format, from_batch=("style",)))
    pdf = PAPERS / "acm-small-review.pdf"
    assert issues(run(pdf, profile=ieee), "wrong-template") != []
    assert issues(run(pdf, profile=from_batch), "wrong-template") == []
