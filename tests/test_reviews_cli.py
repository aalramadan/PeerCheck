"""Tests of the review command line: the findings and the columns of each detector, with stand-in detectors that
need no model, the saved verdicts, and the canary column."""

import csv
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from peercheck import canary, dblp_database, tools
from peercheck import profile as profiles
from peercheck.findings import Finding, Severity
from peercheck.models import Review
from peercheck.reviews import cli, labeling

FIXTURES = Path(__file__).parent / "fixtures"
REVIEWS = FIXTURES / "easychair" / "reviews.csv"


def _venue(tmp_path: Path, editlens_on: bool = False, canary_on: bool = True, cocodet_on: bool = False) -> str:
    """Write a template whose only keys are the canary check and the detectors asked for."""
    path = tmp_path / "venue.yaml"
    path.parent.mkdir(exist_ok=True)
    path.write_text("name: Test\nsource: https://example.org\nformat:\n  style: IEEE\n  paper_size: [792, 612]\n"
                    "  columns: 2\n  main_pages: 10\n  reference_pages: 2\nchecks:\n"
                    + ("  canary:\n" if canary_on else "") + ("  cocodet:\n" if cocodet_on else "")
                    + ("  editlens:\n" if editlens_on else ""), encoding="utf-8")
    return str(path)


@dataclass(frozen=True)
class LensVerdict:
    """A verdict with the fields of an EditLens verdict."""

    label: str
    score: float
    notes: tuple[str, ...] = ()


class StandInError(RuntimeError):
    """The error of a stand-in detector that cannot reach its model."""


class ReadError(Exception):
    """A network error that derives from Exception alone, as those of the HTTP client of the Hugging Face Hub."""


def stand_in(labeled: list, gated: bool = False, broken: bool = False) -> SimpleNamespace:
    """Return a stand-in EditLens module that labels every text ai-edited and keeps the texts it labeled."""

    def prepare():
        if gated:
            raise StandInError("EditLens is gated.")
        if broken:
            raise ReadError("connection reset by peer")

    class Detector:
        def label(self, texts):
            labeled.extend(texts)
            return [LensVerdict("ai-edited", 0.5) for _ in texts]

    return SimpleNamespace(verdict_key=lambda: "stand-in@1", prepare=prepare, Detector=Detector, Verdict=LensVerdict,
                           ModelError=StandInError)


def _rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _checks(row: dict) -> list[str]:
    """Return the check of each finding in the Findings column, such as canary.hit."""
    return [line.split()[1].rstrip(":") for line in row["Findings"].splitlines()]


def test_a_cocodet_label_ai_marks_the_review():
    found = cli._detector_findings(SimpleNamespace(label="ai", probabilities={"ai": 0.98}), None)
    assert [(f.check, f.severity) for f in found] == [("cocodet.ai", Severity.WARNING)]
    assert found[0].message == "CoCoDet labels the review as AI-generated"


def test_an_editlens_label_is_a_note_of_its_own():
    found = cli._detector_findings(None, LensVerdict("ai-edited", 0.42))
    assert [(f.check, f.severity) for f in found] == [("editlens.ai-edited", Severity.INFO)]
    assert found[0].message == "EditLens labels the review as AI-edited"


def test_each_detector_reports_its_own_result():
    found = cli._detector_findings(SimpleNamespace(label="ai", probabilities={"ai": 1.0}), LensVerdict("ai", 0.999))
    assert [(f.check, f.severity) for f in found] == [("cocodet.ai", Severity.WARNING), ("editlens.ai", Severity.INFO)]


def test_human_and_mix_labels_give_no_finding():
    assert cli._detector_findings(SimpleNamespace(label="mix", probabilities={}), LensVerdict("human", 0.05)) == []


def test_a_detector_that_cannot_run_leaves_its_columns_empty_and_the_report_is_written(tmp_path, monkeypatch):
    monkeypatch.setattr(labeling, "load", lambda name: stand_in([], gated=True))
    out = tmp_path / "reviews.csv"
    venue = _venue(tmp_path, editlens_on=True, canary_on=False)
    assert cli.main([str(REVIEWS), "--template", venue, "--out", str(out)]) == 0
    page = out.with_suffix(".html").read_text(encoding="utf-8")
    assert "EditLens did not run. EditLens is gated." in page and "Detectors: none." in page
    assert [(row["EditLens Label"], row["EditLens Score"]) for row in _rows(out)] == [("", ""), ("", "")]


def test_summary_of_one_review_takes_the_singular(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(labeling, "load", lambda name: stand_in([]))
    one = tmp_path / "one.csv"
    one.write_text("paper,review,Comments for authors\n3,A,A made-up review of another paper.\n", encoding="utf-8")
    venue = _venue(tmp_path, canary_on=False)
    assert cli.main([str(one), "--template", venue, "--out", str(tmp_path / "reviews.csv")]) == 0
    assert capsys.readouterr().out.startswith("1 review checked, 0 need review. Report: ")


def test_a_download_that_breaks_off_leaves_one_note_and_the_report_is_written(tmp_path, monkeypatch):
    monkeypatch.setattr(labeling, "load", lambda name: stand_in([], broken=True))
    out = tmp_path / "reviews.csv"
    venue = Path(_venue(tmp_path, editlens_on=True, canary_on=False))
    venue.write_text(venue.read_text(encoding="utf-8") + "  short_reviews:\n", encoding="utf-8")
    assert cli.main([str(REVIEWS), "--template", str(venue), "--out", str(out)]) == 0
    page = out.with_suffix(".html").read_text(encoding="utf-8")
    assert page.count("EditLens did not run") == 1 and "(ReadError: connection reset by peer)." in page
    assert [_checks(row) for row in _rows(out)] == [[], ["short_reviews.few-sentences"]]


def test_the_review_process_offline_loads_no_model_that_the_cache_lacks(tmp_path):
    pytest.importorskip("transformers")
    out = tmp_path / "reviews.csv"
    empty = tmp_path / "huggingface"
    empty.mkdir()
    # An endpoint that refuses every connection, so that a request fails at once instead of reaching the network.
    environment = {key: value for key, value in os.environ.items() if key not in ("HF_HUB_OFFLINE", "HF_HOME")}
    environment |= {tools.OFFLINE: "1", "HF_HOME": str(empty), "HF_ENDPOINT": "http://127.0.0.1:9",
                    "XDG_CACHE_HOME": str(tmp_path / "cache")}
    venue = _venue(tmp_path, cocodet_on=True, canary_on=False)
    done = subprocess.run([sys.executable, "-m", "peercheck.reviews", "--template", venue, "--out", str(out), "--",
                           str(REVIEWS)], env=environment, capture_output=True, text=True, timeout=600, check=False)
    assert done.returncode == 0, done.stderr
    assert ("CoCoDet did not run, since its model is not downloaded and PEERCHECK_OFFLINE keeps PeerCheck from "
            "downloads.") in out.with_suffix(".html").read_text(encoding="utf-8")
    assert list(empty.iterdir()) == []


def test_a_detector_that_runs_fills_its_columns(tmp_path, monkeypatch):
    monkeypatch.setattr(labeling, "load", lambda name: stand_in([]))
    out = tmp_path / "reviews.csv"
    assert cli.main([str(REVIEWS), "--template", _venue(tmp_path, editlens_on=True, canary_on=False),
                     "--out", str(out)]) == 0
    assert {(row["EditLens Label"], row["EditLens Score"]) for row in _rows(out)} == {("AI-EDITED", "0.5")}
    assert "Detectors: editlens." in out.with_suffix(".html").read_text(encoding="utf-8")


def test_a_second_run_labels_no_review_that_the_first_run_labeled(tmp_path, monkeypatch):
    labeled: list[str] = []
    monkeypatch.setattr(labeling, "load", lambda name: stand_in(labeled))
    out = tmp_path / "reviews.csv"
    venue = _venue(tmp_path, editlens_on=True, canary_on=False)
    assert cli.main([str(REVIEWS), "--template", venue, "--out", str(out)]) == 0
    first = _rows(out)
    labeled.clear()
    assert cli.main([str(REVIEWS), "--template", venue, "--out", str(out)]) == 0
    assert labeled == [] and _rows(out) == first
    assert out.with_suffix(".resume.jsonl").is_file()


def test_a_run_without_editlens_keeps_the_saved_editlens_verdicts(tmp_path, monkeypatch):
    labeled: list[str] = []
    monkeypatch.setattr(labeling, "load", lambda name: stand_in(labeled))
    out = tmp_path / "reviews.csv"
    with_lens = _venue(tmp_path / "with", editlens_on=True, canary_on=False)
    assert cli.main([str(REVIEWS), "--template", with_lens, "--out", str(out)]) == 0
    assert cli.main([str(REVIEWS), "--template", _venue(tmp_path, canary_on=False), "--out", str(out)]) == 0
    labeled.clear()
    assert cli.main([str(REVIEWS), "--template", with_lens, "--out", str(out)]) == 0
    assert labeled == []


def test_lasting_verdicts_stay_in_the_cache_for_later_runs_of_any_reviews(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv(cli.LASTING_VERDICTS, "1")
    labeled: list[str] = []
    monkeypatch.setattr(labeling, "load", lambda name: stand_in(labeled))
    other = tmp_path / "other.csv"
    other.write_text("paper,review,Comments for authors\n3,A,A made-up review of another paper.\n", encoding="utf-8")
    venue = _venue(tmp_path, editlens_on=True, canary_on=False)
    for number, reviews in enumerate((REVIEWS, other, REVIEWS)):
        labeled.clear()
        out = tmp_path / str(number) / "reviews.csv"
        assert cli.main([str(reviews), "--template", venue, "--out", str(out)]) == 0
        assert not out.with_suffix(cli.SAVED_SUFFIX).exists()
    assert labeled == []
    kept = cli.lasting_verdicts().read_text(encoding="utf-8")
    assert len(kept.splitlines()) == 3 and "made-up review" not in kept


def test_a_detector_whose_key_the_template_leaves_out_does_not_run(tmp_path, monkeypatch):
    loaded = []
    monkeypatch.setattr(labeling, "load", lambda name: loaded.append(name) or stand_in([]))
    assert cli.main([str(REVIEWS), "--template", _venue(tmp_path, editlens_on=True), "--out",
                     str(tmp_path / "reviews.csv")]) == 0
    assert loaded == ["editlens"]


def test_words_for_authors_are_counted_as_editlens_counts_them():
    text = "本文研究了不稳定的测试，实验覆盖十二个项目。然而，基线方法不足。"
    assert cli._row(Review("r1", 7, "", "r1.xml", author_text=text))["Words for Authors"] == 4


def test_canary_column_names_the_state_of_the_review():
    assert cli._canary_state([Finding("canary.untested", Severity.INFO, "left out")]) == "untested"
    assert cli._canary_state([]) == "no"


def test_canary_check_runs_without_any_model_and_fills_its_column(tmp_path):
    key, out = tmp_path / "key.csv", tmp_path / "reviews.csv"
    canary.write_key(key, {7: "Smith et al. (2019)"})
    assert cli.main([str(REVIEWS), "--template", _venue(tmp_path), "--canaries", str(key),
                     "--out", str(out)]) == 0
    assert {row["Canary"] for row in _rows(out)} == {"no"}


def test_canary_check_stays_off_while_the_template_leaves_out_its_key(tmp_path, capsys):
    key = tmp_path / "canaries.csv"
    canary.write_key(key, {7: "Smith et al. (2019)"})
    out = tmp_path / "reviews.csv"
    venue = _venue(tmp_path, canary_on=False)
    assert cli.main([str(REVIEWS), "--template", venue, "--canaries", str(key), "--out", str(out)]) == 0
    assert ("The template turns off cocodet, editlens, duplicates, citations, short_reviews, canary."
            in capsys.readouterr().err)
    assert "Canary" not in _rows(out)[0] and "Canary key" not in out.with_suffix(".html").read_text(encoding="utf-8")


def test_short_review_check_notes_a_review_of_one_sentence_without_marking_it(tmp_path):
    out = tmp_path / "reviews.csv"
    venue = Path(_venue(tmp_path, canary_on=False))
    venue.write_text(venue.read_text(encoding="utf-8") + "  short_reviews:\n", encoding="utf-8")
    assert cli.main([str(REVIEWS), "--template", str(venue), "--out", str(out)]) == 0
    assert [(row["Review ID"], _checks(row), row["Needs Review"]) for row in _rows(out)] == [
        ("7A", [], "no"), ("7B", ["short_reviews.few-sentences"], "no")]
    assert "Checks: short_reviews." in out.with_suffix(".html").read_text(encoding="utf-8")


def test_the_options_of_a_template_reach_its_review_check(tmp_path):
    out = tmp_path / "reviews.csv"
    venue = Path(_venue(tmp_path, canary_on=False))
    venue.write_text(venue.read_text(encoding="utf-8") + "  short_reviews:\n    min_sentences: 1\n", encoding="utf-8")
    assert cli.main([str(REVIEWS), "--template", str(venue), "--out", str(out)]) == 0
    assert [_checks(row) for row in _rows(out)] == [[], []]


def test_the_page_limit_of_the_template_reaches_the_citation_check(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    reviews, out = tmp_path / "reviews.csv", tmp_path / "report.csv"
    reviews.write_text("paper,review,Comments for authors\n"
                       "7,A,\"Please cite Smith et al. (2019), Lee and Park (2021), and Rao (2020).\"\n",
                       encoding="utf-8")
    venue = Path(_venue(tmp_path, canary_on=False))
    rules = venue.read_text(encoding="utf-8").replace("main_pages: 10", "main_pages: 2")
    venue.write_text(rules + "  citations:\n", encoding="utf-8")
    assert cli.main([str(reviews), "--template", str(venue), "--out", str(out)]) == 0
    row = _rows(out)[0]
    assert _checks(row) == ["citations.requests", "citations.many-requests"]
    assert "more than one per page of a 2-page paper" in row["Findings"]


def _citation_run(tmp_path, monkeypatch, database):
    """Run the citation check on the fixture reviews with the given way to the DBLP database and return the report."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(cli.reference_setup, "dblp_database", database)
    out = tmp_path / "report.csv"
    venue = Path(_venue(tmp_path, canary_on=False))
    venue.write_text(venue.read_text(encoding="utf-8") + "  citations:\n", encoding="utf-8")
    assert cli.main([str(FIXTURES / "reviews" / "reviews.csv"), "--template", str(venue), "--out", str(out)]) == 0
    return out


def test_works_of_the_reviewers_in_the_dblp_database_reach_the_citation_check(tmp_path, monkeypatch):
    def built(cache):
        dblp_database.build(FIXTURES / "dblp" / "dblp.xml", tmp_path / "dblp.sqlite")
        return tmp_path / "dblp.sqlite"

    out = _citation_run(tmp_path, monkeypatch, built)
    assert _checks(_rows(out)[0]) == ["citations.requests", "citations.self-citation-request"]
    page = out.with_suffix(".html").read_text(encoding="utf-8")
    assert "Self-citation requests were checked for the 4 of 5 reviewers that DBLP knows by name." in page


def test_self_citation_requests_without_the_dblp_database_are_noted_as_not_checked(tmp_path, monkeypatch, capsys):
    def refused(cache):
        raise tools.ToolError("the DBLP dump is not downloaded")

    out = _citation_run(tmp_path, monkeypatch, refused)
    note = ("Self-citation requests were not checked, since the DBLP database could not be set up (the DBLP dump is "
            "not downloaded).")
    assert note in out.with_suffix(".html").read_text(encoding="utf-8") and note in capsys.readouterr().err


def test_the_default_template_holds_the_key_of_every_review_check():
    venue = profiles.load(profiles.DEFAULT)
    assert [name for name in (*cli.DETECTORS, *cli.CHECKS, "canary") if not venue.runs(name)] == []


def test_interrupt_ends_the_review_process_without_a_message_of_its_own(tmp_path, monkeypatch, capsys):
    def interrupted(args):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "run", interrupted)
    assert cli.main([str(tmp_path / "reviews.csv")]) == 130
    assert capsys.readouterr().err == ""


def test_reviews_command_never_writes_its_report_over_the_reviews_file(tmp_path, capsys):
    reviews = tmp_path / "reviews.csv"
    reviews.write_bytes(REVIEWS.read_bytes())
    assert cli.main([str(reviews), "--template", _venue(tmp_path), "--out", str(reviews)]) == 2
    assert "would overwrite the input" in capsys.readouterr().err
    assert reviews.read_bytes() == REVIEWS.read_bytes()


def test_reviews_command_writes_reviews_report_csv_by_default(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.main([str(REVIEWS), "--template", _venue(tmp_path)]) == 0
    assert (tmp_path / "reviews-report.csv").is_file() and (tmp_path / "reviews-report.html").is_file()


def test_reviews_command_writes_the_html_page_beside_the_csv_file(tmp_path):
    out = tmp_path / "reviews.csv"
    assert cli.main([str(REVIEWS), "--template", _venue(tmp_path), "--out", str(out)]) == 0
    assert out.is_file() and out.with_suffix(".html").is_file()


def test_a_canary_key_without_any_reviewed_paper_is_reported(tmp_path, capsys):
    key, out = tmp_path / "key.csv", tmp_path / "reviews.csv"
    canary.write_key(key, {99: "Smith et al. (2019)"})
    assert cli.main([str(REVIEWS), "--template", _venue(tmp_path), "--canaries", str(key),
                     "--out", str(out)]) == 0
    assert "the canary key holds none of the reviewed papers" in capsys.readouterr().err
    assert "which holds 0 of 1 reviewed papers" in out.with_suffix(".html").read_text(encoding="utf-8")


def test_reviews_that_share_an_id_keep_their_own_rows_and_canary_results(tmp_path, capsys):
    reviews, key, out = tmp_path / "reviews.csv", tmp_path / "key.csv", tmp_path / "report.csv"
    reviews.write_text("paper,review,Comments for authors\n"
                       "7,A,\"Following Smith et al. (2019), this paper studies flaky tests.\"\n"
                       "7,A,A careful study of flaky tests.\n", encoding="utf-8")
    canary.write_key(key, {7: "Smith et al. (2019)"})
    assert cli.main([str(reviews), "--template", _venue(tmp_path), "--canaries", str(key), "--out", str(out)]) == 0
    rows = _rows(out)
    assert [(r["Review ID"], r["Submission"], r["Canary"]) for r in rows] == [("7A", "7", "hit"), ("7A#2", "7", "no")]
    assert [_checks(r) for r in rows] == [["input.repeated-id", "canary.hit"], ["input.repeated-id"]]
    assert "2 reviews share the ID 7A" in capsys.readouterr().err


def test_review_check_reads_a_hotcrp_export_and_shows_its_overall_merit(tmp_path):
    out = tmp_path / "report.csv"
    export = Path(__file__).parent / "fixtures" / "hotcrp" / "reviews.csv"
    assert cli.main([str(export), "--template", _venue(tmp_path), "--out", str(out)]) == 0
    rows = _rows(out)
    assert [row["Review ID"] for row in rows] == ["12A", "12B"]
    assert [row["Overall Evaluation"] for row in rows] == ["3", "2"]



def test_review_check_shows_the_rating_and_the_confidence_of_an_export_with_described_scores(tmp_path):
    reviews, out = tmp_path / "reviews.csv", tmp_path / "report.csv"
    reviews.write_text("paper,review,Rating,Confidence,Comments for authors\n"
                       "7,A,6: marginally above the acceptance threshold,4: You are confident,The paper is unclear.\n"
                       "8,A,3: reject,2: You are willing to defend your assessment,The study is sound.\n",
                       encoding="utf-8")
    assert cli.main([str(reviews), "--template", _venue(tmp_path), "--out", str(out)]) == 0
    assert [(row["Overall Evaluation"], row["Reviewer's Confidence"], row["Words for Authors"]) for row in _rows(out)] == [
        ("6: marginally above the acceptance threshold", "4: You are confident", "4"),
        ("3: reject", "2: You are willing to defend your assessment", "4")]
