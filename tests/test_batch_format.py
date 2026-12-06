"""Tests of the format that most papers of a batch use."""

from __future__ import annotations

from pathlib import Path

from peercheck.papers import batch_format
from peercheck.papers.batch_format import PaperFormat

FIXTURES = Path(__file__).parent / "fixtures"
RULES = ("style", "paper_size", "columns")


def test_paper_of_a_template_shows_its_style_its_paper_size_and_its_columns():
    assert batch_format.read(FIXTURES / "papers" / "acm-small-review.pdf") == PaperFormat("ACM", (720.0, 486.0), 1)
    two_columns = batch_format.read(FIXTURES / "papers" / "ieee-over-page-limit.pdf")
    assert two_columns == PaperFormat("IEEE", (792.0, 612.0), 2)


def test_paper_in_a_font_of_no_template_shows_no_style():
    assert batch_format.read(FIXTURES / "papers" / "article-a4-12pt.pdf") == PaperFormat(None, (842.0, 595.0), 1)


def test_pdf_that_does_not_open_shows_no_format():
    assert batch_format.read(FIXTURES / "papers" / "corrupt.pdf") == PaperFormat()


def test_value_of_two_thirds_of_the_papers_that_show_one_stands_in_for_the_rule():
    ieee, acm = PaperFormat("IEEE", (792.0, 612.0), 2), PaperFormat("ACM", (720.0, 486.0), 1)
    assert batch_format.majority([ieee, ieee, acm], RULES) == {"style": "IEEE", "paper_size": (792.0, 612.0),
                                                               "columns": 2}
    assert batch_format.majority([ieee, acm], RULES) == {}
    assert batch_format.majority([ieee, ieee, acm, PaperFormat()], ("columns",)) == {"columns": 2}
    assert batch_format.majority([PaperFormat()], RULES) == {}


def test_sentence_names_the_rules_that_the_batch_gave_and_the_ones_it_left_open():
    rules = {"style": "IEEE", "paper_size": (792.0, 612.0)}
    assert batch_format.describe(rules, RULES, 60) == (
        "Most of the 60 papers read for the format use the IEEE style and US Letter pages, which the format check "
        "takes as the rule. The papers do not agree on the columns, which stays unchecked.")
    assert batch_format.describe({"columns": 1, "paper_size": (720.0, 486.0)}, ("paper_size", "columns"), 3) == (
        "Most of the 3 papers read for the format use 720 x 486 pt pages and one column, which the format check "
        "takes as the rule.")


def test_sample_spreads_at_most_sixty_papers_over_the_batch():
    assert batch_format.sample(list(range(10))) == list(range(10))
    picked = batch_format.sample(list(range(1000)))
    assert len(picked) <= batch_format.SAMPLE and picked[0] == 0 and picked[-1] > 900
    assert batch_format.sample([]) == []


def test_paper_in_no_known_template_counts_against_the_style_of_the_others():
    letter = (792.0, 612.0)
    known = [batch_format.PaperFormat("IEEE", letter, 2)] * 4
    other = [batch_format.PaperFormat(None, letter, 2)] * 3
    assert batch_format.majority(known + other, ("style", "paper_size")) == {"paper_size": letter}
    assert batch_format.majority(known + other[:2], ("style",)) == {"style": "IEEE"}


def test_unreadable_paper_counts_for_no_rule_of_the_batch():
    readable = [batch_format.PaperFormat("ACM", (720.0, 486.0), 1)] * 2
    assert batch_format.majority(readable + [batch_format.PaperFormat()] * 5, ("style", "columns")) == {
        "style": "ACM", "columns": 1}


def test_description_of_a_single_paper_speaks_of_one_paper():
    assert batch_format.describe({"style": "IEEE"}, ("style", "columns"), 1) == (
        "The one paper read for the format uses the IEEE style, which the format check takes as the rule. "
        "The paper does not show its columns, which stays unchecked.")
