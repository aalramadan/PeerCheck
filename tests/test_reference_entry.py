"""Tests of the split of one entry of a reference list into its title, its authors, its year, and its venue, on
made-up entries in the IEEE, ACM, plain, natbib, APA, LNCS, and Springer styles."""

from __future__ import annotations

import pytest

from peercheck.papers.reference_entry import Fields, split

TITLE = "A made-up study of patches on stable branches"


def test_ieee_entry_gives_the_quoted_title_the_authors_the_year_and_the_venue():
    entry = (f"A. Quill, B. C. Reed, and D. Marsh, \u201c{TITLE},\u201d in Proc. Int. Conf. Softw. Maint., 2020, "
             "pp. 1\u201310.")
    assert split(entry) == Fields(TITLE, ("A. Quill", "B. C. Reed", "D. Marsh"), 2020,
                                  "Proc. Int. Conf. Softw. Maint")


def test_ieee_journal_entry_gives_the_journal_without_volume_and_pages():
    entry = f"A. Quill, \u201c{TITLE},\u201d IEEE Trans. Softw. Eng., vol. 12, no. 3, pp. 4\u20138, 2019."
    assert split(entry).venue == "IEEE Trans. Softw. Eng"


@pytest.mark.parametrize("opening, closing", [("\u201c", "\u201d"), ('"', '"'), ("\u2018", "\u2019"), ("``", "''"),
                                              ("\u00ab", "\u00bb")])
def test_title_comes_out_of_every_kind_of_quotes(opening, closing):
    entry = f"A. Quill and B. Reed, {opening}{TITLE},{closing} in Proc. Made-up Workshop, 2021."
    assert split(entry).title == TITLE


def test_quoted_title_keeps_its_question_mark_and_a_quoted_phrase_inside():
    entry = ("C. Marsh, \u201cDo \u201cstable\u201d branches receive the fixes they need?\u201d in Proc. Made-up "
             "Symp., 2022, pp. 44\u201355.")
    assert split(entry).title == "Do \u201cstable\u201d branches receive the fixes they need?"


def test_ieee_book_title_follows_the_authors_after_a_comma_and_ends_before_the_edition():
    entry = "A. Quill and B. Reed, Maintaining Branches: A Field Guide, 2nd ed. Made-up Press, 2018."
    fields = split(entry)
    assert (fields.title, fields.authors, fields.year) == ("Maintaining Branches: A Field Guide",
                                                           ("A. Quill", "B. Reed"), 2018)


def test_ieee_web_page_without_author_gives_no_authors_and_never_the_year_of_the_visit():
    entry = "\u201cGizmo toolkit,\u201d https://gizmo.example.org/docs, accessed 2026-01-05."
    assert split(entry) == Fields("Gizmo toolkit", (), None, "")


def test_year_of_a_visit_written_as_a_date_is_not_the_year_of_the_work():
    entry = "Acme Labs, \u201cGizmo release notes,\u201d 2023, accessed Oct. 21, 2025. [Online]. Available: x"
    assert split(entry).year == 2023


def test_repeated_author_dashes_give_no_authors():
    assert split("\u2014\u2014, \u201cGizmo user guide,\u201d Acme Labs, 2024.").authors == ()


def test_et_al_is_no_author():
    entry = f"A. Quill et al., \u201c{TITLE},\u201d arXiv preprint arXiv:2101.00001, 2021."
    assert split(entry).authors == ("A. Quill",)


def test_acm_entry_takes_the_year_after_the_authors_and_the_title_before_the_venue():
    entry = (f"Ann Quill, Ben C. Reed, and Dana Marsh. 2020. {TITLE}. In Proceedings of the Made-up Symposium on "
             "Software (MSS '20). ACM, 1\u201310. doi:10.1145/0000000.0000000")
    assert split(entry) == Fields(TITLE, ("Ann Quill", "Ben C. Reed", "Dana Marsh"), 2020,
                                  "Proceedings of the Made-up Symposium on Software (MSS '20). ACM")


def test_acm_journal_entry_gives_the_journal_without_volume_and_year():
    entry = f"Ann Quill. 2019. {TITLE}. Journal of Made-up Systems 157, 3 (2019), 110397."
    assert split(entry).venue == "Journal of Made-up Systems"


def test_question_mark_inside_a_title_keeps_the_subtitle_after_it():
    entry = ("Ann Quill and Ben Reed. 2015. Is the Fix Worse Than the Bug? Overfitting in Made-up Repair. In "
             "Proceedings of the Made-up Meeting. 532\u2013543.")
    assert split(entry).title == "Is the Fix Worse Than the Bug? Overfitting in Made-up Repair"


@pytest.mark.parametrize("mark", ["?", "!"])
def test_title_ends_at_its_own_mark_when_the_venue_follows(mark):
    entry = f"Ann Quill. 2025. Patches on stable branches: hot or cold{mark} Made-up Computer Science 264 (2025), 1\u20139."
    assert split(entry).title == f"Patches on stable branches: hot or cold{mark}"


@pytest.mark.parametrize("title", ["Python vs. Rust: A Made-up Comparison of Patches",
                                   "Gizmo v2.0: Release Notes of a Made-up Tool",
                                   "Typing Casts in C"])
def test_period_inside_a_title_or_after_a_closing_letter_keeps_the_whole_title(title):
    entry = f"Ann Quill. 2013. {title}. In Proceedings of the Made-up Workshop. 1\u20139."
    assert split(entry).title == title


def test_year_inside_a_title_is_not_the_year_of_the_work():
    entry = "Ann Quill. 2021. Lessons from the 1999 outage of a made-up grid. Journal of Things 3, 2 (2021), 1\u20139."
    assert (split(entry).title, split(entry).year) == ("Lessons from the 1999 outage of a made-up grid", 2021)


def test_corporate_author_with_and_stays_one_author():
    entry = "National Bureau of Gizmos and Widgets. 2022. Gizmo Safety Rules. https://gizmos.example.org/rules"
    assert split(entry).authors == ("National Bureau of Gizmos and Widgets",)


def test_acm_entry_without_date_marks_no_year():
    entry = "Gizmo Project. [n. d.]. Gizmo Architecture. https://gizmo.example.org/architecture. Accessed 2026-11-22."
    assert split(entry) == Fields("Gizmo Architecture", ("Gizmo Project",), None, "")


def test_editors_are_named_without_their_mark():
    entry = "Ann Quill and Ben Reed (Eds.). 2020. Made-up Engineering at Scale. Made-up Media."
    assert split(entry).authors == ("Ann Quill", "Ben Reed")


def test_names_keep_their_particles_and_suffixes():
    entry = f"Carl Marsh Jr., Dirk van der Berg, and Eva Lindqvist. 2021. {TITLE}. Made-up Press."
    assert split(entry).authors == ("Carl Marsh Jr.", "Dirk van der Berg", "Eva Lindqvist")


def test_plain_entry_gives_the_title_after_the_period_that_ends_the_authors():
    entry = f"A. Quill, B. C. Reed, and D. Marsh. {TITLE}. In Proc. Made-up Symp., pages 125\u2013134, 2019."
    assert split(entry) == Fields(TITLE, ("A. Quill", "B. C. Reed", "D. Marsh"), 2019, "Proc. Made-up Symp")


def test_natbib_entry_takes_the_year_after_the_title_out_of_the_title():
    entry = f"Ann Quill and Ben Reed. {TITLE}, 2025. URL https://arxiv.org/abs/2501.00001."
    assert (split(entry).title, split(entry).year) == (TITLE, 2025)


def test_natbib_entry_with_family_names_first_ends_its_authors_after_the_last_initials():
    entry = f"Quill, A., Reed, B. C., and Marsh, D.-E. Gizmo: {TITLE}. In Made-up Learning Workshop, 2024."
    fields = split(entry)
    assert (fields.title, fields.authors) == (f"Gizmo: {TITLE}", ("Quill, A.", "Reed, B. C.", "Marsh, D.-E."))


def test_long_author_list_may_hold_a_name_with_a_lowercase_part():
    names = ", ".join(f"Ann Quill{letter}" for letter in "abcdefghijk")
    entry = f"{names}, Han chung Reed, and Dana Marsh. {TITLE}. arXiv preprint arXiv:2602.00001, 2026."
    assert split(entry).title == TITLE


def test_entry_that_opens_with_its_title_gives_no_authors():
    entry = f"{TITLE}. arXiv preprint arXiv:2101.00001, 2021."
    assert (split(entry).title, split(entry).authors) == (TITLE, ())


def test_apa_entry_takes_the_year_in_parentheses_and_pairs_family_names_with_initials():
    entry = f"Quill, A. B., Reed, C., & Marsh, D. (2020). {TITLE}. Journal of Made-up Studies, 12(3), 45\u201367."
    assert split(entry) == Fields(TITLE, ("Quill, A. B.", "Reed, C.", "Marsh, D."), 2020, "Journal of Made-up Studies")


def test_lncs_entry_ends_its_authors_with_a_colon_and_keeps_particles():
    entry = f"Quill, A., Reed, B., van Marsh, C.D.: {TITLE}. In: Made-up Workshop '07. p. 89\u201398. IEEE (2007)"
    assert split(entry) == Fields(TITLE, ("Quill, A.", "Reed, B.", "van Marsh, C.D."), 2007, "Made-up Workshop '07")


def test_springer_entry_takes_the_year_in_parentheses_after_the_authors():
    entry = f"Quill AB, Reed C, et al (2021) {TITLE}. Empir Softw Eng 26(3):1\u201334. https://doi.org/10.1/x"
    assert split(entry) == Fields(TITLE, ("Quill AB", "Reed C"), 2021, "Empir Softw Eng")


def test_software_entry_with_year_in_parentheses_takes_the_title_before_the_link():
    entry = "Gizmo Labs (2026) Gizmo Kit. https://github.com/example/gizmo-kit. Software repository."
    assert split(entry) == Fields("Gizmo Kit", ("Gizmo Labs",), 2026, "")


def test_report_with_a_lowercase_organization_gives_the_organization_as_author():
    entry = "gizmo contributors. Gizmo: a made-up test runner. GitHub repository, 2025."
    assert split(entry).title == "Gizmo: a made-up test runner"


@pytest.mark.parametrize("cut, joined", [("envi- ronment", "environment"), ("LLM- based", "LLM-based"),
                                         ("Quill- Reed", "Quill-Reed")])
def test_word_cut_at_a_line_end_is_joined_again(cut, joined):
    entry = f"A. Quill, \u201cA made-up {cut} for patches,\u201d Made-up Journal, 2020."
    assert split(entry).title == f"A made-up {joined} for patches"


def test_edition_in_parentheses_is_no_part_of_the_title():
    entry = "Ann Quill and Ben Reed. 2021. Made-up Architecture in Practice (4th ed.). Made-up Press."
    assert split(entry).title == "Made-up Architecture in Practice"


def test_entry_that_holds_only_a_link_has_no_title():
    assert split("https://example.org/gizmo/issues/12, 2019.") == Fields("", (), 2019, "")


def test_long_lncs_author_list_ends_at_the_colon_before_a_title_with_a_colon():
    names = ", ".join(f"Quill{letter}, A." for letter in "abcdefghijklmnop")
    entry = (f"{names}: Gizmo engineering: Roadmap and challenges ahead. Made-up Transactions on Software and "
             "Methodology 34(5) (2025). Article 154, pp. 1\u201348. https://doi.org/10.1/x")
    assert split(entry).title == "Gizmo engineering: Roadmap and challenges ahead"
