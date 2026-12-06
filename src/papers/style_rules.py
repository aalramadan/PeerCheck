"""The format rules that the IEEE and ACM styles imply, from sample papers of IEEEtran and acmart that layout.py
measured, for the rules that a template leaves out. A rule that only the style implies gives a warning."""

from __future__ import annotations

import dataclasses
from typing import NamedTuple

from peercheck.profile import PAPER_SIZES, FormatRules

LETTER, A4 = PAPER_SIZES["letter"], PAPER_SIZES["a4"]
ACMSMALL = (720.0, 486.0)
# Each sample holds six sections of made-up text and 45 made-up references, built with pdflatex, bibtex, and pdflatex
# twice in TeX Live 2026 (IEEEtran 1.8b, acmart 2.22) and measured with banal through layout.measure.
BUILD = "pdflatex, bibtex, pdflatex, pdflatex"
# The page measures give font sizes in steps of a third of a point, and half a point below the sample is the next
# size down.
FONT_TOLERANCE = 0.5
# A Word paper of the IEEE template sets its lines about 11.6 pt apart where IEEEtran sets them 12 pt apart.
LEADING_TOLERANCE = 1.0
SIZE_TOLERANCE = 5.0


class Sample(NamedTuple):
    """The measures of a sample paper of one class and its options, with the class line that made it."""

    style: str
    paper_size: tuple[float, float]
    margins: tuple[float, float, float, float]
    body_font: float
    reference_font: float
    leading: float
    command: str


# acmart sets its own paper size for each format and ignores the option a4paper, so ACM has no A4 sample.
SAMPLES = (
    Sample("IEEE", LETTER, (52, 48, 72, 48), 10.0, 8.0, 12.0, rf"{BUILD} on \documentclass[conference]{{IEEEtran}}"),
    Sample("IEEE", A4, (52, 39, 122, 40), 10.0, 8.0, 12.0,
           rf"{BUILD} on \documentclass[conference,a4paper]{{IEEEtran}}"),
    Sample("ACM", LETTER, (60, 52, 80, 52), 9.0, 7.0, 11.0, rf"{BUILD} on \documentclass[sigconf]{{acmart}}"),
    Sample("ACM", LETTER, (48, 52, 72, 52), 10.0, 8.0, 12.0, rf"{BUILD} on \documentclass[sigplan]{{acmart}}"),
    Sample("ACM", LETTER, (80, 76, 112, 80), 10.0, 8.0, 12.0, rf"{BUILD} on \documentclass[acmlarge]{{acmart}}"),
    Sample("ACM", LETTER, (52, 48, 72, 48), 9.0, 7.0, 11.0, rf"{BUILD} on \documentclass[acmtog]{{acmart}}"),
    Sample("ACM", LETTER, (68, 72, 124, 72), 9.0, 7.0, 13.7, rf"{BUILD} on \documentclass[manuscript]{{acmart}}"),
    Sample("ACM", ACMSMALL, (60, 42, 36, 44), 10.0, 8.0, 12.0, rf"{BUILD} on \documentclass[acmsmall]{{acmart}}"),
    Sample("ACM", ACMSMALL, (84, 42, 36, 44), 10.0, 8.0, 12.0,
           rf"{BUILD} on \documentclass[acmsmall,screen,review,anonymous]{{acmart}}"),
)


def implied(style: str | None, paper_size: tuple[float, float] | None) -> dict[str, object]:
    """Return the margin, font, and line spacing rules that every sample of the style on the paper size meets.

    Only smaller type and narrower margins gain space, so a style implies no largest font size. The font and spacing
    rules of a paper size without a sample come from every sample of the style, and its margins stay unchecked.
    """
    samples = [sample for sample in SAMPLES if sample.style == style]
    sized = [sample for sample in samples if paper_size is not None and max(
        abs(want - got) for want, got in zip(sample.paper_size, paper_size)) <= SIZE_TOLERANCE]
    chosen = sized or samples
    if not chosen:
        return {}
    rules: dict[str, object] = {
        "body_font_min": round(min(sample.body_font for sample in chosen) - FONT_TOLERANCE, 1),
        "reference_font_min": round(min(sample.reference_font for sample in chosen) - FONT_TOLERANCE, 1),
        "leading_min": round(min(sample.leading for sample in chosen) - LEADING_TOLERANCE, 1),
    }
    if sized:
        rules["margins"] = tuple(float(min(sides)) for sides in zip(*(sample.margins for sample in sized)))
    return rules


def completed(rules: FormatRules) -> tuple[FormatRules, frozenset[str]]:
    """Return the rules with those that the template leaves out and the style implies, and the names of these."""
    added = {name: value for name, value in implied(rules.style, rules.paper_size).items()
             if getattr(rules, name) is None}
    return dataclasses.replace(rules, **added), frozenset(added)
