"""Tests of the page measures on PyMuPDF against the reports of banal on the made-up papers."""

import json
from pathlib import Path

import pymupdf
import pytest

from peercheck import profile
from peercheck.papers import layout, page_measures

FIXTURES = Path(__file__).parent / "fixtures"
# Reports that banal gave on these PDFs through pdftohtml of poppler 26.07.
BANAL_REPORTS = json.loads((FIXTURES / "layout" / "banal-reports.json").read_text())
TURNED = "papers/ieee-refs-start-p10.pdf, page 5 turned"
LINE = "The tables list the measured values of each run in the order of the study and its results. "


def _pdf_with_fonts(path: Path, objects: list[str], fonts: list[int], content: bytes) -> Path:
    """Write a one-page PDF that draws the content with fonts F1, F2, ..., the objects at the given positions.

    An object names an earlier one by its position in braces, such as {0}.
    """
    with pymupdf.open() as document:
        page = document.new_page(width=612, height=792)
        references = []
        for text in objects:
            xref = document.get_new_xref()
            document.update_object(xref, text.format(*references))
            references.append(f"{xref} 0 R")
        resources = " ".join(f"/F{number} {references[index]}" for number, index in enumerate(fonts, 1))
        document.xref_set_key(page.xref, "Resources", f"<</Font<<{resources}>>>>")
        stream = document.get_new_xref()
        document.update_object(stream, "<<>>")
        document.update_stream(stream, content)
        document.xref_set_key(page.xref, "Contents", f"{stream} 0 R")
        document.save(path)
    return path


@pytest.mark.parametrize("name", sorted(name for name in BANAL_REPORTS if name != TURNED))
def test_report_equals_the_report_of_banal(name):
    assert page_measures.report(FIXTURES / name) == BANAL_REPORTS[name]


def test_page_turned_for_reading_reports_its_own_paper_size_as_banal_does(tmp_path):
    with pymupdf.open(FIXTURES / "papers" / "ieee-refs-start-p10.pdf") as document:
        document[4].set_rotation(90)
        document.save(tmp_path / "turned.pdf")
    assert page_measures.report(tmp_path / "turned.pdf") == BANAL_REPORTS[TURNED]


def test_report_gives_the_findings_of_banal_under_the_icse_profile():
    pdf = FIXTURES / "papers" / "ieee-9pt-option.pdf"
    rules = profile.load("icse-2027").format
    with pymupdf.open(pdf) as document:
        text = document[0].get_text()
    port = layout.evaluate(layout.measure(page_measures.report(pdf)), rules, text)
    banal = layout.evaluate(layout.measure(BANAL_REPORTS["papers/ieee-9pt-option.pdf"]), rules, text)
    assert port == banal
    assert "layout.body-font" in {finding.check for finding in port}


def test_ten_point_body_font_reads_as_banal_reads_it_and_the_layout_gives_its_true_size(tmp_path):
    with pymupdf.open() as document:
        page = document.new_page(width=612, height=792)
        for line in range(56):
            page.insert_text((72, 72 + 12 * line), LINE, fontname="tiro", fontsize=10)
        document.save(tmp_path / "ten-point.pdf")
    report = page_measures.report(tmp_path / "ten-point.pdf")
    measured = layout.measure(report)
    assert report["bodyfontsize"] == 10.3
    assert (measured.body_font, measured.leading) == (10, 12)


def test_unreadable_pdf_raises_the_error_of_banal():
    with pytest.raises(page_measures.UnreadablePdf):
        page_measures.report(FIXTURES / "papers" / "corrupt.pdf")


def test_pdf_with_a_user_password_raises_the_error_of_banal():
    with pytest.raises(page_measures.UnreadablePdf, match="password"):
        page_measures.report(FIXTURES / "integrity" / "user-password.pdf")


def test_ligature_stays_inside_its_word():
    with pymupdf.open(FIXTURES / "active" / "clean.pdf") as document:
        _, _, runs = page_measures.page_runs(document[0])
    text = " ".join(run.content for run in runs)
    assert "flaky tests confirms 47" in text
    assert "fl aky" not in text


def test_fonts_of_one_family_in_two_subsets_give_two_runs_as_in_poppler(tmp_path):
    fonts = [f"<</Type/Font/Subtype/Type1/BaseFont/{tag}+Times-Roman/Encoding/WinAnsiEncoding>>"
             for tag in ("AAAAAA", "BBBBBB")]
    content = b"BT /F1 10 Tf 72 700 Td (Keywords:) Tj /F2 10 Tf ( more words here) Tj ET"
    with pymupdf.open(_pdf_with_fonts(tmp_path / "subsets.pdf", fonts, [0, 1], content)) as document:
        _, _, runs = page_measures.page_runs(document[0])
    assert [run.content for run in runs] == ["Keywords:", " more words here"]


def test_one_subset_joins_the_text_of_two_operators_into_one_run(tmp_path):
    font = "<</Type/Font/Subtype/Type1/BaseFont/AAAAAA+Times-Roman/Encoding/WinAnsiEncoding>>"
    content = b"BT /F1 10 Tf 72 700 Td (Keywords:) Tj /F2 10 Tf ( more words here) Tj ET"
    with pymupdf.open(_pdf_with_fonts(tmp_path / "subset.pdf", [font], [0, 0], content)) as document:
        _, _, runs = page_measures.page_runs(document[0])
    assert [run.content for run in runs] == ["Keywords: more words here"]


def test_line_ends_where_the_widths_of_the_pdf_put_it_though_mupdf_rounds_them(tmp_path):
    widths = " ".join(["277.8"] * 95)
    font = f"<</Type/Font/Subtype/Type1/BaseFont/Times-Roman/FirstChar 32/LastChar 126/Widths[{widths}]>>"
    content = b"BT /F1 10 Tf 72 700 Td (" + b"i" * 100 + b") Tj ET"
    with pymupdf.open(_pdf_with_fonts(tmp_path / "widths.pdf", [font], [0], content)) as document:
        _, _, (run,) = page_measures.page_runs(document[0])
    assert (run.left + run.width) / page_measures.ZOOM == pytest.approx(72 + 100 * 2.778, abs=0.001)


def test_composite_font_takes_the_ascent_and_descent_of_its_descendant_as_in_poppler(tmp_path):
    objects = [
        ("<</Type/FontDescriptor/FontName/AAAAAA+Serif/Flags 6/FontBBox[0 -250 1000 750]/ItalicAngle 0"
         "/Ascent 750/Descent -250/CapHeight 700/StemV 80>>"),
        ("<</Type/Font/Subtype/CIDFontType2/BaseFont/AAAAAA+Serif"
         "/CIDSystemInfo<</Registry(Adobe)/Ordering(Identity)/Supplement 0>>/FontDescriptor {0}/DW 500>>"),
        "<</Type/Font/Subtype/Type0/BaseFont/AAAAAA+Serif-Identity-H/Encoding/Identity-H/DescendantFonts[{1}]>>",
    ]
    content = b"BT /F1 10 Tf 72 700 Td <0024002500260027> Tj ET"
    with pymupdf.open(_pdf_with_fonts(tmp_path / "composite.pdf", objects, [2], content)) as document:
        _, _, (run,) = page_measures.page_runs(document[0])
    # pdftohtml gives top 253.5 and height 30 for this page, from 10 pt times 3 times 0.75 above the baseline.
    assert (run.top, run.height) == (253.5, 30.0)
