"""Tests of the format rules that the IEEE and ACM styles imply for the rules that a template leaves out."""

from __future__ import annotations

import dataclasses

import pytest

from peercheck.papers import style_rules
from peercheck.profile import FORMAT_KEYS, load

LETTER, A4, ACMSMALL = (792.0, 612.0), (842.0, 595.0), (720.0, 486.0)


def test_ieee_on_letter_implies_the_ieeetran_text_block_and_minimum_sizes():
    assert style_rules.implied("IEEE", LETTER) == {
        "margins": (52.0, 48.0, 72.0, 48.0), "body_font_min": 9.5, "reference_font_min": 7.5, "leading_min": 11.0}


def test_ieee_on_a4_implies_the_margins_of_the_a4_option():
    assert style_rules.implied("IEEE", A4)["margins"] == (52.0, 39.0, 122.0, 40.0)


def test_acm_on_letter_implies_the_loosest_rules_of_its_formats():
    assert style_rules.implied("ACM", LETTER) == {
        "margins": (48.0, 48.0, 72.0, 48.0), "body_font_min": 8.5, "reference_font_min": 6.5, "leading_min": 10.0}


def test_acmsmall_paper_size_implies_the_acmsmall_text_block():
    assert style_rules.implied("ACM", ACMSMALL) == {
        "margins": (60.0, 42.0, 36.0, 44.0), "body_font_min": 9.5, "reference_font_min": 7.5, "leading_min": 11.0}


def test_paper_size_within_five_points_counts_as_the_sample_size():
    assert style_rules.implied("IEEE", (794.0, 610.0)) == style_rules.implied("IEEE", LETTER)


@pytest.mark.parametrize("paper_size", [A4, None], ids=["acm-a4", "no-paper-size"])
def test_paper_size_without_a_sample_implies_font_rules_and_no_margins(paper_size):
    rules = style_rules.implied("ACM", paper_size)
    assert "margins" not in rules and rules["body_font_min"] == 8.5


def test_no_style_implies_no_rule():
    assert style_rules.implied(None, LETTER) == {}


def test_style_implies_no_largest_body_font():
    assert all("body_font_max" not in style_rules.implied(style, size) for style in ("IEEE", "ACM")
               for size in (LETTER, A4, ACMSMALL))


def test_implied_rules_are_format_rules_of_a_template():
    assert set(style_rules.implied("IEEE", LETTER)) <= FORMAT_KEYS


def test_every_sample_names_the_class_line_that_made_it():
    for sample in style_rules.SAMPLES:
        assert "pdflatex" in sample.command and r"\documentclass[" in sample.command
        assert ("IEEEtran" in sample.command) is (sample.style == "IEEE")


def test_completed_keeps_the_rules_of_the_template_and_names_only_the_added_ones():
    rules = dataclasses.replace(load("default").format, style="IEEE", paper_size=LETTER, body_font_min=9.8)
    completed, added = style_rules.completed(rules)
    assert completed.body_font_min == 9.8 and completed.margins == (52.0, 48.0, 72.0, 48.0)
    assert added == {"margins", "reference_font_min", "leading_min"}


def test_template_that_sets_every_rule_gets_none_from_its_style():
    rules = load("icse-2027").format
    assert style_rules.completed(rules) == (rules, frozenset())
