"""Tests of the CSV files and the HTML pages of the reports."""

import csv
import html
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from peercheck import report
from peercheck.findings import Finding, Severity
from peercheck.models import Paper
from peercheck.papers.pipeline import PaperResult, PapersRun


def _run(titles=None, missing=()):
    titles = titles or {}
    results = [PaperResult(Paper(7, Path("CONF_2026_paper_7.pdf"), titles.get(7, "")),
                           findings=[Finding("layout.main-pages", Severity.ERROR, "11 pages of main text, limit 10")]),
               PaperResult(Paper(9, Path("CONF_2026_paper_9.pdf")),
                           findings=[Finding("input.not-in-sheet", Severity.WARNING,
                                             "PDF has no row in the submissions file")]),
               PaperResult(Paper(10, Path("odd name.pdf")))]
    return PapersRun(results, titles, {10: "odd name.pdf"}, [], ("layout",), list(missing))


def _rows(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


# A stand-in for the browser: the elements that the script of the page reads, built from the rows of the page.
PAGE_IN_NODE = """
const fs = require('fs');
class Element {
  constructor(fields) {
    Object.assign(this, {dataset: {}, hidden: false, checked: false, value: '', textContent: '', listeners: {},
                         attributes: {}}, fields);
  }
  addEventListener(type, listener) { (this.listeners[type] ||= []).push(listener); }
  fire(type) { (this.listeners[type] || []).forEach(listener => listener()); }
  setAttribute(name, value) { this.attributes[name] = value; }
}
const page = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const byId = Object.fromEntries(['theme', 'q', 'only', 'not-run', 'sev', 'shown'].map(id => [id, new Element()]));
const codeButtons = page.codes.map(code => new Element({dataset: {code}}));
const sortButtons = page.headers.map(() => new Element({parentElement: new Element()}));
const tbody = new Element({rows: page.rows.map(row => new Element({
  textContent: row.cells.map(cell => cell.text).join(''),
  classList: {contains: name => name === row.state},
  dataset: row.data,
  cells: row.cells.map(cell => new Element({textContent: cell.text, dataset: cell.sort === null ? {} : {sort: cell.sort}})),
}))});
tbody.append = (...elements) => { tbody.rows = elements; };
let pending = null;
globalThis.setTimeout = (callback, delay) => (pending = {callback, delay});
globalThis.clearTimeout = () => { pending = null; };
globalThis.localStorage = {getItem: () => 'dark', setItem() {}};
globalThis.matchMedia = () => ({matches: true});
globalThis.document = {
  documentElement: new Element(),
  getElementById: id => byId[id],
  querySelector: () => tbody,
  querySelectorAll: selector => (selector === '#triage button' ? codeButtons : sortButtons),
};
new Function(fs.readFileSync(process.argv[3], 'utf8'))();
const states = [];
for (const [action, target, value] of page.actions) {
  if (action === 'type') { byId.q.value = target; byId.q.fire('input'); }
  if (action === 'wait') { pending.callback(); pending = null; }
  if (action === 'set') { byId[target][typeof value === 'boolean' ? 'checked' : 'value'] = value; byId[target].fire('change'); }
  if (action === 'code') codeButtons[page.codes.indexOf(target)].fire('click');
  if (action === 'sort') sortButtons[target].fire('click');
  const ids = rows => rows.map(row => row.cells[0].textContent);
  states.push({shown: ids(tbody.rows.filter(row => !row.hidden)), order: ids(tbody.rows), delay: pending && pending.delay});
}
console.log(JSON.stringify(states));
"""
NODE = shutil.which("node")


def _page_script(page: str) -> str:
    return page.split("<script>")[1].split("</script>")[0]


def _page_rows(page: str) -> list[dict]:
    """Return each row of the table of a page with its class, its data attributes, and its cells."""
    rows = []
    body = page.split("<tbody>")[1].split("</tbody>")[0]
    for state, attributes, inner in re.findall(r'<tr class="([\w-]+)"([^>]*)>(.*?)</tr>', body):
        data = {re.sub(r"-(\w)", lambda m: m[1].upper(), name): html.unescape(value)
                for name, value in re.findall(r' data-([\w-]+)(?:="([^"]*)")?', attributes)}
        cells = [{"text": html.unescape(re.sub(r"<[^>]+>", "", text)), "sort": sort or None}
                 for sort, text in re.findall(r'<td(?: data-sort="(\d+)")?>(.*?)</td>', inner)]
        rows.append({"state": state, "data": data, "cells": cells})
    return rows


def _triage(page: str) -> list[tuple[str, str, str]]:
    """Return the badge, the code, and the row count of each button above the table, in the order of the page."""
    return re.findall(r'<span class="badge">([\w ]+)</span> <code>([^<]+)</code> ([\d,]+) rows?</button>', page)


def _browse(tmp_path, page: str, actions: list) -> list[dict]:
    """Run the script of a page in node and return the rows shown and their order after each action."""
    data = tmp_path / "page.json"
    data.write_text(json.dumps({"rows": _page_rows(page), "codes": [code for _, code, _ in _triage(page)],
                                "headers": re.findall(r"<th[ >]", page), "actions": actions}))
    script = tmp_path / "page.js"
    script.write_text(_page_script(page))
    harness = tmp_path / "harness.js"
    harness.write_text(PAGE_IN_NODE)
    result = subprocess.run([NODE, str(harness), str(data), str(script)], capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


def _reviews_page(tmp_path, findings: dict[str, list[Finding]], ids=None) -> str:
    out = tmp_path / "reviews.html"
    rows = [{"Paper": paper} for paper in (ids or findings)]
    report.write_rows_html(out, "PeerCheck, Reviews", rows, findings, "Paper")
    return out.read_text(encoding="utf-8")


def test_paper_report_gives_one_row_per_paper_and_flags_a_listed_paper_without_a_pdf(tmp_path):
    out = tmp_path / "report.csv"
    report.write_csv(out, report.paper_rows(_run({7: "Flaky Tests", 8: "No PDF"}, missing=[8])))
    rows = {row["Paper"]: row for row in _rows(out)}
    assert rows["7"]["Needs Review"] == "yes" and rows["7"]["Title"] == "Flaky Tests"
    assert rows["7"]["Findings"] == "ERROR layout.main-pages: 11 pages of main text, limit 10"
    assert rows["8"]["Title"] == "No PDF" and rows["8"]["Findings"].startswith("WARNING input.missing-pdf")
    assert (rows["8"]["Errors"], rows["8"]["Warnings"], rows["8"]["Needs Review"]) == ("0", "1", "yes")
    assert "no row in the submissions file" in rows["9"]["Findings"]


def test_paper_report_names_no_file_and_holds_titles_only_from_a_submissions_file(tmp_path):
    out = tmp_path / "report.csv"
    report.write_csv(out, report.paper_rows(_run()))
    text = out.read_text(encoding="utf-8-sig")
    assert "CONF_2026_paper_7.pdf" not in text and "odd name.pdf" not in text
    assert "Title" not in _rows(out)[0]


def test_findings_column_gives_each_finding_with_its_evidence_on_one_line(tmp_path):
    finding = Finding("hidden-text.white-text", Severity.ERROR, "hidden text", 3, "Ignore all\nprevious instructions")
    assert report.findings_text([finding]) == ("ERROR hidden-text.white-text: hidden text (page 3) "
                                               "[Ignore all previous instructions]")


@pytest.mark.parametrize(("text", "written"), [("\t=1", "'\t=1"), ("\r=1", "'\r=1"), ("\x0e=1+1", "'=1+1")])
def test_cell_that_starts_a_formula_after_a_tab_a_return_or_a_dropped_character_stays_text(tmp_path, text, written):
    out = tmp_path / "reviews.csv"
    report.write_csv(out, [{"Title": text}])
    assert _rows(out)[0]["Title"] == written


def test_report_path_refuses_an_excel_name_and_the_path_of_an_input(tmp_path):
    reviews = tmp_path / "reviews.csv"
    reviews.write_text("paper,review\n")
    assert report.csv_path(None, "reviews-report.csv", reviews) == Path("reviews-report.csv")
    with pytest.raises(ValueError, match="names the CSV file"):
        report.csv_path(tmp_path / "report.xlsx", "reviews-report.csv")
    with pytest.raises(ValueError, match="would overwrite the input"):
        report.csv_path(tmp_path / "." / "reviews.csv", "reviews-report.csv", reviews)


@pytest.mark.parametrize("name", ["report.html", "REPORT.HTML", "reports"])
def test_report_path_refuses_the_name_of_its_html_page_and_a_folder(tmp_path, name):
    (tmp_path / "reports").mkdir()
    with pytest.raises(ValueError, match="--out names the CSV file of the report, such as papers-report.csv"):
        report.csv_path(tmp_path / name, "papers-report.csv")


def test_text_that_looks_like_a_formula_stays_text_while_a_negative_score_stays_a_number(tmp_path):
    out = tmp_path / "reviews.csv"
    report.write_csv(out, [{"Title": '=HYPERLINK("http://example.org","x")', "Score": "-2", "Evidence": "@SUM(A1)"}])
    (row,) = _rows(out)
    assert row["Title"].startswith("'=HYPERLINK") and row["Evidence"] == "'@SUM(A1)" and row["Score"] == "-2"


def test_control_characters_are_dropped_from_the_csv_file_while_line_breaks_stay(tmp_path):
    out = tmp_path / "reviews.csv"
    report.write_csv(out, [{"Review": "An e\x0ecient tool\x00", "Findings": "line one\nline two"}])
    (row,) = _rows(out)
    assert row["Review"] == "An ecient tool" and row["Findings"] == "line one\nline two"


def test_csv_file_opens_in_excel_as_utf8_and_goes_into_a_new_folder(tmp_path):
    out = tmp_path / "new" / "reviews.csv"
    report.write_csv(out, [{"Reviewer": "Jürgen Müller"}])
    assert out.read_bytes().startswith(b"\xef\xbb\xbf") and _rows(out) == [{"Reviewer": "Jürgen Müller"}]


def test_text_that_utf8_cannot_hold_never_stops_the_csv_file_or_the_page(tmp_path):
    rows = [{"Review ID": "r1", "Reviewer": "half \ud835 of a character"}]
    report.write_csv(tmp_path / "reviews.csv", rows)
    report.write_rows_html(tmp_path / "reviews.html", "PeerCheck, Reviews", rows, {}, "Review ID")
    assert _rows(tmp_path / "reviews.csv") == [{"Review ID": "r1", "Reviewer": "half ? of a character"}]
    assert "half ? of a character" in (tmp_path / "reviews.html").read_text(encoding="utf-8")


def test_csv_file_without_rows_says_so(tmp_path):
    out = tmp_path / "conflicts.csv"
    report.write_csv(out, [])
    assert out.read_text(encoding="utf-8-sig").strip() == "No rows"


def test_html_page_escapes_text_from_pdfs_and_loads_nothing_from_the_web(tmp_path):
    out = tmp_path / "report.html"
    run = _run()
    run.results[0].findings.append(Finding("hidden-text.white-text", Severity.ERROR, "hidden text",
                                           evidence="<script>alert(1)</script>"))
    report.write_papers_html(out, run)
    page = out.read_text()
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page and "<script>alert(1)" not in page
    assert 'src="http' not in page and 'href="http' not in page
    assert "3 rows, 2 need review" in page


def test_html_page_of_reviews_lists_each_review_with_its_findings(tmp_path):
    out = tmp_path / "reviews.html"
    finding = Finding("duplicates.near-duplicate", Severity.WARNING, "paragraph also in review r2")
    report.write_rows_html(out, "PeerCheck, Reviews", [{"Review ID": "r1"}, {"Review ID": "r2"}], {"r1": [finding]},
                           "Review ID")
    page = out.read_text()
    assert "paragraph also in review r2" in page and "2 rows, 1 need review" in page


def test_html_page_of_conflicts_flags_each_conflict_with_its_reasons(tmp_path):
    out = tmp_path / "conflicts.html"
    rows = [{"Rank": "5", "Paper": "2", "PC member": "Ana Ruiz", "PC member email": "ana@riverside.example",
             "With": "Jun Takeda", "Kinds": "email domain; affiliation", "DBLP": "",
             "Reasons": "email domain: Ana Ruiz and Jun Takeda share the email domain riverside.example\n"
                        "affiliation: Ana Ruiz and Jun Takeda share the words riverside"}]
    reasons = [(("email domain", "Ana Ruiz and Jun Takeda share the email domain riverside.example"),
                ("affiliation", "Ana Ruiz and Jun Takeda share the words riverside"))]
    report.write_conflicts_html(out, rows, reasons, ["1 possible conflict: 1 email domain.", "DBLP was not used."])
    page = out.read_text()
    assert "PeerCheck, Conflicts of interest" in page and "1 rows, 1 need review" in page and "2 finding(s)" in page
    assert "share the email domain riverside.example" in page and "share the words riverside" in page
    assert "1 possible conflict: 1 email domain." in page and "DBLP was not used." in page
    assert page.index("1 possible conflict: 1 email domain.") < page.index("<table>")


def test_html_page_of_conflicts_marks_authors_and_coauthors_as_errors_under_the_code_of_their_kind(tmp_path):
    out = tmp_path / "conflicts.html"
    rows = [{"Rank": "2", "Paper": "1", "PC member": "Ana Ruiz", "With": "Jun Takeda", "Kinds": "co-author; same name",
             "DBLP": "Ana Ruiz: dblp 12/1 by name", "Reasons": "co-author: Ana Ruiz and Jun Takeda wrote 1 dblp paper "
             "together since 2023: A Study (2024, dblp conf/x/1)\nsame name: Ana Ruiz has the same name as an author"}]
    reasons = [tuple(tuple(line.split(": ", 1)) for line in rows[0]["Reasons"].splitlines())]
    report.write_conflicts_html(out, rows, reasons, [])
    page = out.read_text()
    assert 'data-sev="error warning" data-codes="conflict.co-author conflict.same-name"' in page
    assert "<td>Ana Ruiz: dblp 12/1 by name</td>" in page and "<button type=\"button\">Rank</button>" in page
    assert "wrote 1 dblp paper together since 2023: A Study" in page


def test_html_page_of_conflicts_marks_a_possible_coauthor_as_a_warning_under_its_own_code(tmp_path):
    out = tmp_path / "conflicts.html"
    rows = [{"Rank": "7", "Paper": "1", "PC member": "Ana Ruiz", "With": "Jun Takeda", "Kinds": "possible co-author",
             "DBLP": "Ana Ruiz: 3 dblp records of this name", "Reasons": "possible co-author: Ana Ruiz bears a name "
             "that 3 dblp person records hold, and one of them, dblp 12/1 (Ana Ruiz 0001), wrote 1 dblp paper with "
             "Jun Takeda since 2023: A Study (2024, dblp conf/x/1); confirm whether Ana Ruiz is that person"}]
    reasons = [(("possible co-author", rows[0]["Reasons"].removeprefix("possible co-author: ")),)]
    report.write_conflicts_html(out, rows, reasons, [])
    page = out.read_text()
    assert 'data-sev="warning" data-codes="conflict.possible-co-author"' in page
    assert "one of them, dblp 12/1 (Ana Ruiz 0001), wrote 1 dblp paper" in page


def test_html_page_of_conflicts_takes_each_kind_from_its_reason_and_never_from_the_text(tmp_path):
    out = tmp_path / "conflicts.html"
    reason = "Ana Ruiz (School of Computing\nNorthgate: University) and Jun Takeda share the words northgate"
    rows = [{"Rank": "6", "Paper": "1", "PC member": "Ana Ruiz", "With": "Jun Takeda", "Kinds": "affiliation",
             "DBLP": "", "Reasons": f"affiliation: {reason}"}]
    report.write_conflicts_html(out, rows, [(("affiliation", reason),)], [])
    page = out.read_text()
    assert 'data-codes="conflict.affiliation"' in page and "1 finding(s)" in page
    assert 'data-code="conflict.affiliation"' in page and "conflict.Northgate" not in page


def test_html_page_offers_a_dark_theme_and_shows_no_file_names(tmp_path):
    out = tmp_path / "report.html"
    report.write_papers_html(out, _run())
    page = out.read_text()
    assert "data-theme=dark" in page and 'id="theme"' in page
    assert "CONF_2026_paper_7.pdf" not in page


def test_html_page_counts_the_skipped_pdfs_without_naming_them(tmp_path):
    out = tmp_path / "report.html"
    run = _run()
    run.duplicates.extend(["CONF_2026_paper_7 (1).pdf", "CONF_2026_paper_9 (1).pdf"])
    report.write_papers_html(out, run)
    page = out.read_text()
    assert "odd name.pdf" not in page and "(1).pdf" not in page
    assert "Numbered 1 PDF(s) whose names hold no paper number" in page
    assert "Skipped 2 PDF(s) that repeat a paper number" in page


def test_html_page_of_papers_is_titled_papers_without_the_venue(tmp_path):
    out = tmp_path / "report.html"
    report.write_papers_html(out, _run())
    page = out.read_text()
    assert "PeerCheck, Papers" in page and "Research Track" not in page


def test_html_page_of_reviews_hides_file_names_titles_and_empty_columns(tmp_path):
    out = tmp_path / "reviews.html"
    rows = [{"Source File": "reviews.csv", "Review ID": "r1", "Title": "A Secret Title", "Confidence": None}]
    report.write_rows_html(out, "PeerCheck, Reviews", rows, {}, "Review ID")
    page = out.read_text()
    assert "reviews.csv" not in page and "A Secret Title" not in page and "Confidence" not in page


def test_html_page_leaves_out_the_columns_it_is_given(tmp_path):
    out = tmp_path / "reviews.html"
    rows = [{"Review ID": "r1", "CoCoDet Verdict": "AI", "Content Sources": "gpt4o"}]
    report.write_rows_html(out, "PeerCheck, Reviews", rows, {}, "Review ID", ("Content Sources",))
    page = out.read_text()
    assert "CoCoDet Verdict" in page and "Content Sources" not in page and "gpt4o" not in page


def test_report_module_loads_without_the_paper_checks():
    code = "import sys, peercheck.report; sys.exit('peercheck.papers.pipeline' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


def test_paper_rows_name_the_checks_that_could_not_run_and_leave_them_out_of_the_warnings(tmp_path):
    run = _run()
    run.results[1].findings.extend([Finding("references.error", Severity.WARNING, "the lookups did not finish"),
                                    Finding("fonts.error", Severity.WARNING, "PyMuPDF could not read the fonts")])
    out = tmp_path / "report.csv"
    report.write_csv(out, report.paper_rows(run))
    rows = {row["Paper"]: row for row in _rows(out)}
    assert (rows["9"]["Warnings"], rows["9"]["Checks Not Run"]) == ("1", "references, fonts")
    assert rows["7"]["Checks Not Run"] == "" and rows["10"]["Warnings"] == "0"


def test_html_page_of_papers_leaves_the_checks_that_could_not_run_out_of_the_warnings(tmp_path):
    run = _run()
    run.results[2].findings.append(Finding("layout.error", Severity.WARNING, "banal could not read the PDF"))
    out = tmp_path / "report.html"
    report.write_papers_html(out, run)
    paper_10 = _page_rows(out.read_text(encoding="utf-8"))[2]
    assert [cell["text"] for cell in paper_10["cells"][4:6]] == ["0", "0"] and paper_10["state"] == "not-run"


def test_html_page_counts_the_rows_with_a_check_that_could_not_run_and_gives_their_findings_a_badge(tmp_path):
    failed = [Finding("references.error", Severity.WARNING, "the reference check did not run")]
    findings = {"r0": failed, "r1": failed, "r2": failed, "r3": [Finding("canary.hit", Severity.WARNING, "hit")]}
    page = _reviews_page(tmp_path, findings, [f"r{i}" for i in range(1000)])
    assert "1,000 rows, 1 need review, 3 with a check that could not run." in page
    assert '<li class="not-run"><span class="badge">not run</span> <code>references.error</code>' in page
    assert 'id="not-run" type="checkbox"' in page


def test_html_page_lists_each_finding_code_by_severity_then_by_the_rows_that_carry_it(tmp_path):
    findings = {"1": [Finding("margins.narrow", Severity.WARNING, "left"), Finding("margins.narrow", Severity.WARNING,
                                                                                   "right"),
                      Finding("fonts.type3", Severity.WARNING, "Type 3 font")],
                "2": [Finding("fonts.type3", Severity.WARNING, "Type 3 font"),
                      Finding("layout.main-pages", Severity.ERROR, "11 pages")],
                "3": [Finding("images.low-resolution", Severity.INFO, "72 dpi"),
                      Finding("references.error", Severity.WARNING, "no reference list")]}
    assert _triage(_reviews_page(tmp_path, findings)) == [
        ("error", "layout.main-pages", "1"), ("warning", "fonts.type3", "2"), ("warning", "margins.narrow", "1"),
        ("info", "images.low-resolution", "1"), ("not run", "references.error", "1")]


def test_html_page_of_papers_shows_the_notes_of_the_run_above_the_table_and_its_other_notes_below(tmp_path):
    run = _run()
    run.notes.append("Most papers use the IEEE format.")
    out = tmp_path / "report.html"
    report.write_papers_html(out, run)
    page = out.read_text(encoding="utf-8")
    assert page.index("Most papers use the IEEE format.") < page.index("<table") < page.index("Checks run: layout.")


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_script_of_the_page_is_valid_javascript(tmp_path):
    script = tmp_path / "page.js"
    script.write_text(_page_script(_reviews_page(tmp_path, {"1": [Finding("fonts.type3", Severity.WARNING, "x")]})))
    result = subprocess.run([NODE, "--check", str(script)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_filters_of_the_page_combine_and_the_text_filter_waits_for_the_last_keystroke(tmp_path):
    failed = Finding("references.error", Severity.WARNING, "the reference check did not run")
    findings = {"100": [Finding("images.low-resolution", Severity.INFO, "72 dpi")],
                "9": [Finding("margins.narrow", Severity.WARNING, "left margin")],
                "7": [Finding("layout.main-pages", Severity.ERROR, "11 pages"), failed], "10": [failed]}
    states = _browse(tmp_path, _reviews_page(tmp_path, findings), [
        ["type", "Margins"], ["wait"], ["type", ""], ["wait"], ["set", "only", True], ["code", "references.error"],
        ["set", "only", False], ["code", "references.error"], ["set", "not-run", True], ["set", "not-run", False],
        ["set", "sev", "warning"]])
    shown = [state["shown"] for state in states]
    assert states[0]["delay"] == 150 and shown[0] == ["100", "9", "7", "10"] and shown[1] == ["9"]
    assert shown[2] == ["9"] and shown[3] == ["100", "9", "7", "10"]
    assert shown[4:10] == [["9", "7"], ["7"], ["7", "10"], ["100", "9", "7", "10"], ["7", "10"], ["100", "9", "7", "10"]]
    assert shown[10] == ["9"]


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_a_click_on_a_column_header_sorts_numbers_as_numbers_and_a_second_click_reverses(tmp_path):
    findings = {"100": [], "9": [Finding("fonts.type3", Severity.WARNING, "x")] * 3, "7": [], "10": []}
    states = _browse(tmp_path, _reviews_page(tmp_path, findings), [["sort", 0], ["sort", 0], ["sort", 1]])
    assert [state["order"] for state in states] == [["7", "9", "10", "100"], ["100", "10", "9", "7"],
                                                    ["100", "10", "7", "9"]]


def test_findings_cell_keeps_the_order_of_the_checks_when_every_finding_fits():
    findings = [Finding("citations.requests", Severity.INFO, "asks for 2 citations"),
                Finding("citations.many-requests", Severity.WARNING, "asks for many citations")]
    assert report.findings_text(findings).splitlines() == [f.as_text() for f in findings]


def test_findings_cell_stays_under_the_excel_limit_with_errors_first_and_counts_what_it_leaves_out():
    findings = [Finding(f"check.{severity.value}", severity, "a made-up message " * 8, evidence="quoted text " * 10)
                for severity in (Severity.INFO, Severity.WARNING, Severity.ERROR) for _ in range(100)]
    text = report.findings_text(findings)
    *kept, last = text.splitlines()
    assert len(text) <= 32_767 and all(line.startswith(("ERROR", "WARNING", "INFO")) for line in kept)
    assert kept == sorted(kept, key=lambda line: ("ERROR", "WARNING", "INFO").index(line.split()[0]))
    assert kept[0].startswith("ERROR") and kept[-1].startswith("WARNING")
    assert last == f"This cell leaves out {300 - len(kept)} findings, and the HTML page shows all of them."
