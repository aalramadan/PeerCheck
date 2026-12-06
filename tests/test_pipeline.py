"""Tests of the paper pipeline: which checks run under the keys of the template and the command line."""

import dataclasses
import os
import shutil
import time
from pathlib import Path

import pytest
import yaml

from peercheck import inputs, profile, tools
from peercheck.findings import Finding, Severity
from peercheck.papers import layout, pipeline

FIXTURES = Path(__file__).parent / "fixtures"
HIDDEN = FIXTURES / "hidden"
# The checks of one paper as the module defines them, also where a test replaces the name in the module.
PAPER_CHECKS = pipeline._paper_checks


def _icse_without_hidden_text(tmp_path):
    data = yaml.safe_load((profile.PROFILES / "icse-2027.yaml").read_text())
    del data["checks"]["hidden_text"]
    path = tmp_path / "venue.yaml"
    path.write_text(yaml.safe_dump(data))
    return profile.load(str(path))


def test_every_paper_check_runs_under_the_default_template():
    assert pipeline.selected_checks(None, profile.load(profile.DEFAULT)) == pipeline.PAPER_CHECKS


def test_check_whose_key_the_template_leaves_out_runs_only_when_requested(tmp_path):
    venue = _icse_without_hidden_text(tmp_path)
    assert "hidden-text" not in pipeline.selected_checks(None, venue)
    assert pipeline.selected_checks(["hidden-text"], venue) == ("hidden-text",)


def test_numbered_and_skipped_pdfs_become_findings_of_their_papers(tmp_path):
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    for name in ("icse2027-paper1.pdf", "icse2027-paper1-copy.pdf", "notes.pdf"):
        shutil.copyfile(HIDDEN / "h01-white.pdf", pdfs / name)
    run = pipeline.run_papers(pdfs, profile.load("icse-2027"), checks=["hidden-text"])
    codes = {result.paper.paper_id: {f.check for f in result.findings} for result in run.results}
    assert "input.repeated-pdf" in codes[1] and "input.numbered" in codes[2]
    assert "input.numbered" not in codes[1] and "input.repeated-pdf" not in codes[2]


def test_requested_check_runs_although_the_template_leaves_out_its_key(tmp_path):
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    # h01-white hides an instruction to a model in white text.
    shutil.copyfile(HIDDEN / "h01-white.pdf", pdfs / "icse2027-paper1.pdf")
    run = pipeline.run_papers(pdfs, _icse_without_hidden_text(tmp_path), checks=["hidden-text"])
    assert run.checks == ("hidden-text",)
    assert ("hidden-text.white-text", Severity.ERROR) in {(f.check, f.severity) for f in run.results[0].findings}


def _run(tmp_path, monkeypatch, fixture, checks, layout_findings=()):
    """Run the pipeline on one fixture PDF with the measure of its layout replaced by fixed findings."""
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir(parents=True)
    shutil.copyfile(FIXTURES / fixture, pdfs / "icse2027-paper1.pdf")
    monkeypatch.setattr(layout, "inspect", lambda paper, venue: layout.LayoutResult(None, list(layout_findings)))
    run = pipeline.run_papers(pdfs, profile.load("icse-2027"), checks=checks)
    return {f.check for f in run.results[0].findings}


def test_format_check_runs_the_font_margin_integrity_and_unresolved_checks_of_peercheck(tmp_path, monkeypatch):
    assert "pdf.permissions" in _run(tmp_path, monkeypatch, "integrity/owner-password.pdf", ["layout"])
    assert "fonts.not-embedded" in _run(tmp_path / "b", monkeypatch, "fonts/ieee-unembedded.pdf", ["layout"])
    assert "margins.overflow" in _run(tmp_path / "c", monkeypatch, "margins/ieee-wide-table.pdf", ["layout"])


def test_anonymity_check_runs_the_identity_check_of_peercheck(tmp_path, monkeypatch):
    assert "identity.home-folder" in _run(tmp_path, monkeypatch, "identity/figure-author-home.pdf", ["anonymity"])
    assert "identity.home-folder" not in _run(tmp_path / "b", monkeypatch, "identity/figure-author-home.pdf",
                                              ["layout"])


def test_pdf_that_needs_a_password_keeps_only_that_finding_of_its_errors(tmp_path, monkeypatch):
    unread = [Finding("layout.error", Severity.WARNING, "The format check could not read the PDF")]
    failed = {1: [Finding("references.error", Severity.WARNING, "The reference check did not run")]}
    monkeypatch.setattr(pipeline.references, "check_batch", lambda papers, venue, folder: failed)
    codes = _run(tmp_path, monkeypatch, "integrity/user-password.pdf", ["layout", "hidden-text", "references"], unread)
    assert "pdf.password" in codes
    assert not {code for code in codes if code.endswith(".error")}


def test_format_check_that_raises_is_reported_for_its_paper_and_leaves_the_other_checks_running(tmp_path, monkeypatch):
    def raising(paper, venue):
        raise AttributeError("made-up failure")

    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    shutil.copyfile(HIDDEN / "h01-white.pdf", pdfs / "icse2027-paper1.pdf")
    monkeypatch.setattr(layout, "inspect", raising)
    run = pipeline.run_papers(pdfs, profile.load("icse-2027"), checks=["layout", "hidden-text"])
    found = {f.check: f.message for f in run.results[0].findings}
    assert found["layout.error"] == "AttributeError: made-up failure"
    assert "hidden-text.white-text" in found


def test_findings_of_a_paper_stand_in_the_order_format_input_anonymity_other_checks_and_references(tmp_path,
                                                                                                 monkeypatch):
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    shutil.copyfile(HIDDEN / "h01-white.pdf", pdfs / "notes.pdf")
    note = lambda code: [Finding(code, Severity.INFO, "made-up")]
    monkeypatch.setattr(layout, "inspect", lambda paper, venue: layout.LayoutResult(None, note("layout.made-up")))
    monkeypatch.setitem(pipeline.SINGLE_CHECKS, "anonymity", lambda paper, venue, folder: note("anonymity.made-up"))
    monkeypatch.setattr(pipeline.references, "check_batch", lambda papers, venue, folder: {1: note("references.x")})
    monkeypatch.setattr(pipeline, "COMPANION_CHECKS", {})
    checks = ["references", "hidden-text", "anonymity", "layout"]
    run = pipeline.run_papers(pdfs, profile.load("icse-2027"), checks=checks)
    codes = [f.check for f in run.results[0].findings]
    assert codes[:3] == ["layout.made-up", "input.numbered", "anonymity.made-up"]
    assert codes[3].startswith("hidden-text.") and codes[-1] == "references.x"


def test_progress_counts_the_papers_before_the_note_on_the_references(tmp_path, monkeypatch, capsys):
    found = [Finding("references.retracted", Severity.ERROR, "made-up"),
             Finding("references.not-found", Severity.WARNING, "made-up"),
             Finding("references.not-found", Severity.WARNING, "made-up"),
             Finding("references.summary", Severity.INFO, "made-up")]
    monkeypatch.setattr(pipeline.references, "check_batch", lambda papers, venue, folder: {1: found, 2: found[1:2]})
    pipeline.run_papers(_hidden_text_papers(tmp_path, "h01-white.pdf", "h01-white.pdf"), profile.load("icse-2027"),
                        checks=["references"])
    assert capsys.readouterr().err.splitlines() == [
        "Checking papers: 1 of 2", "Checking papers: 2 of 2", "Looking up the references of 2 papers."]


def test_format_check_runs_the_image_check_of_peercheck(tmp_path, monkeypatch):
    assert "images.low-resolution" in _run(tmp_path, monkeypatch, "images/low-resolution.pdf", ["layout"])


def test_hidden_text_check_runs_the_active_content_check_and_reports_each_script_once(tmp_path, monkeypatch):
    codes = _run(tmp_path, monkeypatch, "active/javascript-animation.pdf", ["hidden-text"])
    assert "active-content.javascript" in codes and "hidden-text.javascript" not in codes


def test_format_check_compares_the_density_of_each_paper_with_the_whole_batch(tmp_path, monkeypatch):
    batches = []

    def check_batch(measures, venue):
        batches.append(sorted(measures))
        return {paper_id: [Finding("density.characters", Severity.WARNING, "dense")] for paper_id in measures}

    monkeypatch.setattr(pipeline.density, "measure", lambda paper, measured: paper.paper_id)
    monkeypatch.setattr(pipeline.density, "check_batch", check_batch)
    assert "density.characters" in _run(tmp_path, monkeypatch, "images/clean.pdf", ["layout"])
    assert batches == [[1]]
    assert "density.characters" not in _run(tmp_path / "b", monkeypatch, "images/clean.pdf", ["hidden-text"])


def _hidden_text_papers(tmp_path, *fixtures):
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir(parents=True)
    for number, fixture in enumerate(fixtures, start=1):
        shutil.copyfile(HIDDEN / fixture, pdfs / f"icse2027-paper{number}.pdf")
    return pdfs


def _ending_its_process_on_paper_2(paper, venue, names, folder):
    if paper.paper_id == 2:
        os._exit(1)
    return PAPER_CHECKS(paper, venue, names, folder)


def _never_returning(paper, venue, names, folder):
    time.sleep(600)


def _codes(result):
    return sorted((f.check, f.message) for f in result.findings)


def test_each_paper_gets_the_findings_of_its_own_pdf_when_several_are_checked_at_the_same_time(tmp_path, monkeypatch):
    fixtures = ("h01-white.pdf", "h04-tiny-05pt.pdf", "h10-off-page.pdf")
    venue = profile.load("icse-2027")
    alone = [_codes(pipeline.run_papers(_hidden_text_papers(tmp_path / fixture, fixture), venue,
                                        checks=["hidden-text"]).results[0]) for fixture in fixtures]
    monkeypatch.setattr(pipeline, "WORKERS", 2)
    together = pipeline.run_papers(_hidden_text_papers(tmp_path / "all", *fixtures), venue, checks=["hidden-text"])
    assert [_codes(result) for result in together.results] == alone
    assert len({tuple(codes) for codes in alone}) == 3


def test_paper_that_ends_its_process_goes_without_its_checks_while_the_other_papers_are_checked(tmp_path, monkeypatch):
    pdfs = _hidden_text_papers(tmp_path, "h01-white.pdf", "h01-white.pdf", "h01-white.pdf")
    monkeypatch.setattr(pipeline, "WORKERS", 2)
    monkeypatch.setattr(pipeline, "_paper_checks", _ending_its_process_on_paper_2)
    run = pipeline.run_papers(pdfs, profile.load("icse-2027"), checks=["hidden-text"])
    codes = [{f.check for f in result.findings} for result in run.results]
    assert [(f.check, f.message) for f in run.results[1].findings] == [
        ("pdf.error", "the checks stopped while they read the PDF")]
    assert "hidden-text.white-text" in codes[0] and "hidden-text.white-text" in codes[2]


@pytest.mark.parametrize(("options", "notes"), [({"online": False}, [pipeline.references.LOOKUPS_OFF]),
                                                ({"online_titles": False}, [pipeline.references.TITLE_LOOKUPS_OFF]),
                                                ({}, [])])
def test_run_with_online_lookups_off_says_in_a_note_what_the_reference_check_leaves_unchecked(tmp_path, monkeypatch,
                                                                                              options, notes):
    monkeypatch.delenv("PEERCHECK_OFFLINE", raising=False)
    monkeypatch.setattr(pipeline.references, "check_batch", lambda papers, venue, folder: {})
    venue = profile.load("icse-2027")
    venue = dataclasses.replace(venue, checks={**venue.checks, "references": options})
    run = pipeline.run_papers(_hidden_text_papers(tmp_path, "h01-white.pdf"), venue, checks=["references"])
    assert run.notes == notes


def test_run_names_the_papers_whose_references_wait_for_a_source_in_a_note(tmp_path, monkeypatch):
    monkeypatch.delenv("PEERCHECK_OFFLINE", raising=False)
    monkeypatch.setenv("OPENALEX_KEY", "made-up")
    waiting = Finding("references.unchecked", Severity.INFO,
                      "Reference [2] was " + pipeline.references.FAILED_LOOKUP.format(sources="OpenAlex"))
    monkeypatch.setattr(pipeline.references, "check_batch", lambda papers, venue, folder: {1: [waiting]})
    run = pipeline.run_papers(_hidden_text_papers(tmp_path, "h01-white.pdf", "h01-white.pdf"),
                              profile.load("icse-2027"), checks=["references"])
    assert run.notes == [("1 of the 2 papers cites works that got no answer from OpenAlex and have no verdict yet. A "
                          "later run repeats only these lookups.")]


def test_offline_switch_gives_the_note_on_the_reference_check_as_well(tmp_path, monkeypatch):
    monkeypatch.setenv("PEERCHECK_OFFLINE", "1")
    monkeypatch.setattr(pipeline.references, "check_batch", lambda papers, venue, folder: {})
    run = pipeline.run_papers(_hidden_text_papers(tmp_path, "h01-white.pdf"), profile.load("icse-2027"),
                              checks=["references"])
    assert run.notes == [pipeline.references.LOOKUPS_OFF]


def test_check_of_all_papers_that_fails_is_reported_for_each_paper_and_in_a_note_of_the_run(tmp_path, monkeypatch):
    def failing(papers, venue, folder):
        raise tools.ToolError("the database of DBLP is missing")

    pdfs = _hidden_text_papers(tmp_path, "h01-white.pdf", "h01-white.pdf")
    monkeypatch.setattr(pipeline.references, "check_batch", failing)
    run = pipeline.run_papers(pdfs, profile.load("icse-2027"), checks=["references", "hidden-text"])
    assert all(("references.error", "the database of DBLP is missing") in _codes(result) for result in run.results)
    assert all("hidden-text.white-text" in {f.check for f in result.findings} for result in run.results)
    assert run.failed == ["references"]
    assert run.notes == ["The check references did not run on any paper: the database of DBLP is missing"]


def test_papers_go_to_their_checks_before_the_checks_that_take_all_papers_in_one_run(tmp_path, monkeypatch):
    events = []

    class Recorded(pipeline._SameProcess):
        def submit(self, fn, /, *args, **kwargs):
            events.append("paper")
            return super().submit(fn, *args, **kwargs)

    monkeypatch.setattr(pipeline, "_pool", lambda papers: Recorded())
    monkeypatch.setattr(pipeline.references, "check_batch",
                        lambda papers, venue, folder: events.append("lookups") or {})
    pipeline.run_papers(_hidden_text_papers(tmp_path, "h01-white.pdf", "h01-white.pdf"), profile.load("icse-2027"),
                        checks=["references", "anonymity"])
    assert events == ["paper", "paper", "lookups"]


def test_several_papers_run_in_at_most_eight_processes_and_a_single_paper_in_this_process(monkeypatch):
    assert 1 <= pipeline.WORKERS <= 8
    monkeypatch.setattr(pipeline, "PaperProcesses", lambda workers, seconds: (workers, seconds))
    monkeypatch.setattr(pipeline, "WORKERS", 4)
    assert pipeline._pool(9) == (4, pipeline.PAPER_SECONDS) and pipeline._pool(3) == (3, pipeline.PAPER_SECONDS)
    assert isinstance(pipeline._pool(1), pipeline._SameProcess)
    monkeypatch.setattr(pipeline, "WORKERS", 1)
    assert isinstance(pipeline._pool(9), pipeline._SameProcess)


def test_references_of_all_papers_are_looked_up_in_one_run_after_the_other_findings(tmp_path, monkeypatch):
    pdfs = _hidden_text_papers(tmp_path, "h01-white.pdf", "h01-white.pdf")
    batches = []

    def check_batch(papers, venue, folder):
        batches.append([paper.paper_id for paper in papers])
        return {paper.paper_id: [Finding("references.summary", Severity.INFO, "looked up")] for paper in papers}

    monkeypatch.setattr(pipeline.references, "check_batch", check_batch)
    run = pipeline.run_papers(pdfs, profile.load("icse-2027"), checks=["references", "hidden-text"])
    assert batches == [[1, 2]]
    assert [result.findings[-1].check for result in run.results] == ["references.summary"] * 2
    assert all("hidden-text.white-text" in {f.check for f in result.findings} for result in run.results)


def test_reference_check_that_fails_is_reported_for_each_paper(tmp_path, monkeypatch):
    def check_batch(papers, venue, folder):
        raise RuntimeError("made-up failure")

    monkeypatch.setattr(pipeline.references, "check_batch", check_batch)
    run = pipeline.run_papers(_hidden_text_papers(tmp_path, "h01-white.pdf", "h01-white.pdf"),
                              profile.load("icse-2027"), checks=["references"])
    assert [[(f.check, f.message) for f in result.findings] for result in run.results] == [
        [("references.error", "RuntimeError: made-up failure")]] * 2


def _counted(monkeypatch):
    """Count the papers that go to their checks, in this process."""
    calls = []

    def checks(paper, venue, names, folder):
        calls.append(paper.paper_id)
        return PAPER_CHECKS(paper, venue, names, folder)

    monkeypatch.setattr(pipeline, "_pool", lambda papers: pipeline._SameProcess())
    monkeypatch.setattr(pipeline, "_paper_checks", checks)
    return calls


def test_later_run_checks_only_the_pdfs_that_are_new_or_changed(tmp_path, monkeypatch):
    pdfs, saved = _hidden_text_papers(tmp_path, "h01-white.pdf", "h04-tiny-05pt.pdf"), tmp_path / "saved.jsonl"
    calls = _counted(monkeypatch)
    venue = profile.load("icse-2027")
    first = pipeline.run_papers(pdfs, venue, checks=["hidden-text"], saved=saved)
    shutil.copyfile(HIDDEN / "h10-off-page.pdf", pdfs / "icse2027-paper2.pdf")
    shutil.copyfile(HIDDEN / "h01-white.pdf", pdfs / "icse2027-paper3.pdf")
    second = pipeline.run_papers(pdfs, venue, checks=["hidden-text"], saved=saved)
    assert calls == [1, 2, 2, 3]
    assert _codes(second.results[0]) == _codes(first.results[0])
    assert _codes(second.results[1]) != _codes(first.results[1])
    assert _codes(second.results[2]) == _codes(first.results[0])


def test_saved_results_count_only_under_the_settings_that_they_were_checked_with(tmp_path, monkeypatch):
    pdfs, saved = _hidden_text_papers(tmp_path, "h01-white.pdf"), tmp_path / "saved.jsonl"
    calls = _counted(monkeypatch)
    pipeline.run_papers(pdfs, profile.load("icse-2027"), checks=["hidden-text"], saved=saved)
    pipeline.run_papers(pdfs, profile.load("fse-2027"), checks=["hidden-text"], saved=saved)
    assert calls == [1, 1]


def test_saved_layout_and_density_come_back_as_they_were_measured(tmp_path, monkeypatch):
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    shutil.copyfile(FIXTURES / "papers" / "ieee-over-page-limit.pdf", pdfs / "icse2027-paper1.pdf")
    calls = _counted(monkeypatch)
    runs = [pipeline.run_papers(pdfs, profile.load("icse-2027"), checks=["layout"], saved=tmp_path / "saved.jsonl")
            for _ in range(2)]
    assert calls == [1]
    assert runs[0].results[0].layout == runs[1].results[0].layout and runs[0].results[0].layout.total_pages
    assert _codes(runs[0].results[0]) == _codes(runs[1].results[0])


def test_check_that_could_not_run_is_tried_again_by_the_next_run(tmp_path, monkeypatch):
    def failing(paper, venue, folder):
        raise RuntimeError("made-up failure")

    pdfs, saved = _hidden_text_papers(tmp_path, "h01-white.pdf"), tmp_path / "saved.jsonl"
    calls = _counted(monkeypatch)
    monkeypatch.setitem(pipeline.SINGLE_CHECKS, "hidden-text", failing)
    for _ in range(2):
        run = pipeline.run_papers(pdfs, profile.load("icse-2027"), checks=["hidden-text"], saved=saved)
    assert calls == [1, 1] and run.failed == ["hidden-text"]


def test_references_of_a_checked_pdf_are_not_looked_up_again(tmp_path, monkeypatch):
    batches = []

    def check_batch(papers, venue, folder):
        batches.append([paper.paper_id for paper in papers])
        return {paper.paper_id: [Finding("references.summary", Severity.INFO, "looked up")] for paper in papers}

    pdfs, saved = _hidden_text_papers(tmp_path, "h01-white.pdf", "h04-tiny-05pt.pdf"), tmp_path / "saved.jsonl"
    monkeypatch.setattr(pipeline.references, "check_batch", check_batch)
    pipeline.run_papers(pdfs, profile.load("icse-2027"), checks=["references"], saved=saved)
    shutil.copyfile(HIDDEN / "h10-off-page.pdf", pdfs / "icse2027-paper3.pdf")
    run = pipeline.run_papers(pdfs, profile.load("icse-2027"), checks=["references"], saved=saved)
    assert batches == [[1, 2], [3]]
    assert [result.findings[-1].check for result in run.results] == ["references.summary"] * 3


def _reference_batches(monkeypatch, findings=()):
    """Stand in for the reference check and return the papers of each of its runs."""
    batches = []

    def check_batch(papers, venue, folder):
        batches.append([paper.paper_id for paper in papers])
        return {paper.paper_id: [*findings, Finding("references.summary", Severity.INFO, "looked up")]
                for paper in papers}

    monkeypatch.setattr(pipeline.references, "check_batch", check_batch)
    return batches


def test_references_are_looked_up_again_once_the_lookups_go_online(tmp_path, monkeypatch):
    batches = _reference_batches(monkeypatch)
    pdfs, saved = _hidden_text_papers(tmp_path, "h01-white.pdf"), tmp_path / "saved.jsonl"
    pipeline.run_papers(pdfs, profile.load("icse-2027"), checks=["references"], saved=saved)
    monkeypatch.delenv(tools.OFFLINE)
    for _ in range(2):
        pipeline.run_papers(pdfs, profile.load("icse-2027"), checks=["references"], saved=saved)
    assert batches == [[1], [1]]


def test_references_are_looked_up_again_after_new_data_of_the_reference_check(tmp_path, monkeypatch):
    batches = _reference_batches(monkeypatch)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    pdfs, saved = _hidden_text_papers(tmp_path, "h01-white.pdf"), tmp_path / "saved.jsonl"
    pipeline.run_papers(pdfs, profile.load("icse-2027"), checks=["references"], saved=saved)
    database = pipeline.references.settings_from({}).database
    database.parent.mkdir(parents=True)
    database.write_bytes(b"a newer copy of DBLP")
    for _ in range(2):
        pipeline.run_papers(pdfs, profile.load("icse-2027"), checks=["references"], saved=saved)
    assert batches == [[1], [1]]


def test_references_whose_lookup_failed_are_looked_up_again_by_the_next_run(tmp_path, monkeypatch):
    failed = Finding("references.unchecked", Severity.INFO, "Reference [3] was " + pipeline.references.FAILED_LOOKUP)
    batches = _reference_batches(monkeypatch, [failed])
    pdfs, saved = _hidden_text_papers(tmp_path, "h01-white.pdf"), tmp_path / "saved.jsonl"
    for _ in range(2):
        pipeline.run_papers(pdfs, profile.load("icse-2027"), checks=["references"], saved=saved)
    assert batches == [[1], [1]]


def _template(tmp_path, rules):
    path = tmp_path / "venue.yaml"
    path.write_text(yaml.safe_dump({"format": rules, "checks": {"layout": None}}))
    return profile.load(str(path))


def test_format_rules_that_the_template_leaves_out_come_from_most_papers_of_the_batch(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(pipeline, "_pool", lambda papers: pipeline._SameProcess())
    monkeypatch.setattr(layout, "inspect",
                        lambda paper, venue: seen.append(venue.format) or layout.LayoutResult(None, []))
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    fixtures = ("ieee-over-page-limit.pdf", "ieee-refs-start-p10.pdf", "acm-small-review.pdf")
    for number, fixture in enumerate(fixtures, start=1):
        shutil.copyfile(FIXTURES / "papers" / fixture, pdfs / f"paper{number}.pdf")
    run = pipeline.run_papers(pdfs, _template(tmp_path, {"main_pages": 10}))
    assert {(rules.style, rules.paper_size, rules.columns, rules.main_pages) for rules in seen} == {
        ("IEEE", (792.0, 612.0), 2, 10)}
    assert run.notes[0].startswith("Most of the 3 papers read for the format use the IEEE style, US Letter pages, and "
                                   "2 columns")


def test_rules_that_the_template_states_are_not_read_from_the_batch(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.batch_format, "read", lambda pdf: pytest.fail("the batch was read"))
    run = pipeline.run_papers(_hidden_text_papers(tmp_path, "h01-white.pdf"), profile.load("icse-2027"),
                              checks=["hidden-text"])
    assert run.notes == []


def _layout_run(tmp_path, monkeypatch, pages, rules, findings=()):
    """Run the format check on made-up layouts, one paper per number of main pages."""
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    for number in range(1, len(pages) + 1):
        shutil.copyfile(HIDDEN / "h01-white.pdf", pdfs / f"paper{number}.pdf")
    monkeypatch.setattr(pipeline, "_pool", lambda papers: pipeline._SameProcess())
    monkeypatch.setattr(pipeline, "COMPANION_CHECKS", {})
    monkeypatch.setattr(pipeline.density, "measure", lambda paper, measured: None)
    monkeypatch.setattr(layout, "inspect", lambda paper, venue: layout.LayoutResult(
        layout.Layout(main_pages=pages[paper.paper_id - 1]), list(findings)))
    return pipeline.run_papers(pdfs, _template(tmp_path, rules))


def test_template_without_a_page_limit_warns_on_the_papers_that_are_longer_than_most(tmp_path, monkeypatch):
    run = _layout_run(tmp_path, monkeypatch, [10] * 14 + [8] * 4 + [9] * 4 + [12, 13], {"style": "IEEE", "columns": 2,
                                                                                         "paper_size": "letter"})
    longer = {result.paper.paper_id: [f.message for f in result.findings if f.check == "layout.longer-than-most"]
              for result in run.results}
    assert [paper_id for paper_id, messages in longer.items() if messages] == [23, 24]
    assert longer[24] == ["13 pages of main text, while 14 of the 24 papers have 10 and 2 have more"]
    note = ("The template sets no page limit. 14 of the 24 papers have 10 pages of main text, and the 2 longer ones "
            "carry a warning. Set main_pages in a template to check the limit of the venue.")
    assert run.notes == [note]


@pytest.mark.parametrize("pages", [[10] * 5 + [12], list(range(4, 28)), [10] * 14 + [12] * 10],
                         ids=["small batch", "no common length", "many longer papers"])
def test_batch_without_a_length_that_reads_as_a_limit_gets_no_such_warning(tmp_path, monkeypatch, pages):
    run = _layout_run(tmp_path, monkeypatch, pages, {"style": "IEEE", "columns": 2, "paper_size": "letter"})
    assert run.notes == [] and not any(f.check == "layout.longer-than-most" for r in run.results for f in r.findings)


def test_format_rule_that_most_papers_break_is_named_in_a_note_of_the_run(tmp_path, monkeypatch):
    broken = [Finding("layout.columns", Severity.ERROR, "1 column(s), expected 2")]
    run = _layout_run(tmp_path, monkeypatch, [10] * 20, {"style": "IEEE", "columns": 2, "paper_size": "letter",
                                                         "main_pages": 10}, broken)
    note = ("layout.columns is an error for 20 of the 20 papers. A rule that most papers break suggests that the "
            "template does not fit this batch.")
    assert run.notes == [note]


def test_pdfs_without_a_paper_number_stop_a_run_that_names_the_papers_by_number(tmp_path):
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    for name in ("icse2027-paper1.pdf", "notes.pdf"):
        shutil.copyfile(HIDDEN / "h01-white.pdf", pdfs / name)
    authors = tmp_path / "authors.csv"
    authors.write_text("paper,first,last\n1,Ada,Example\n", encoding="utf-8")
    with pytest.raises(inputs.InputError, match=r"1 PDF\(s\) hold no paper number in their names, such as notes.pdf"):
        pipeline.run_papers(pdfs, profile.load("icse-2027"), authors=authors, checks=["hidden-text"])


def _run_with_named_authors(tmp_path, monkeypatch, named, papers=21, **anonymity_options):
    """Run the anonymity check on a batch whose first papers show an author email and an identifying link."""
    def fixed(paper, venue, folder):
        if paper.paper_id > named:
            return [Finding("anonymity.wrong-template", Severity.ERROR, "made-up")]
        return [Finding("anonymity.author-revealing-email", Severity.ERROR, "made-up"),
                Finding("anonymity.identity-link", Severity.WARNING, "made-up")]

    monkeypatch.setitem(pipeline.SINGLE_CHECKS, "anonymity", fixed)
    monkeypatch.setattr(pipeline, "COMPANION_CHECKS", {})
    monkeypatch.setattr(pipeline, "_pool", lambda papers: pipeline._SameProcess())
    venue = profile.load("icse-2027")
    venue = dataclasses.replace(venue, checks={**venue.checks, "anonymity": anonymity_options})
    pdfs = _hidden_text_papers(tmp_path, *["h01-white.pdf"] * papers)
    run = pipeline.run_papers(pdfs, venue, checks=["anonymity"])
    return run, {(f.check, f.severity) for result in run.results for f in result.findings}


def test_batch_in_which_most_papers_name_their_authors_gets_one_anonymity_note_per_paper(tmp_path, monkeypatch):
    run, found = _run_with_named_authors(tmp_path, monkeypatch, named=14)
    assert found == {("anonymity.not-anonymous", Severity.INFO), ("anonymity.wrong-template", Severity.ERROR)}
    first = [finding for finding in run.results[0].findings if finding.check == "anonymity.not-anonymous"]
    assert [finding.message for finding in first] == [
        "The anonymity check found 2 places that may name the authors, which this report leaves out"]
    note = ("14 of the 21 papers name their authors. PeerCheck therefore reads the reviews of this venue as not "
            "anonymous and gives one note per paper in place of the findings of the anonymity check. The line "
            "required: true under anonymity in a template keeps them as errors and warnings.")
    assert run.notes == [note]


def test_batch_in_which_fewer_than_two_thirds_of_the_papers_name_their_authors_keeps_its_errors(tmp_path,
                                                                                                monkeypatch):
    run, found = _run_with_named_authors(tmp_path, monkeypatch, named=13)
    assert ("anonymity.author-revealing-email", Severity.ERROR) in found and run.notes == []


def test_batch_of_fewer_than_twenty_papers_keeps_its_anonymity_errors(tmp_path, monkeypatch):
    run, found = _run_with_named_authors(tmp_path, monkeypatch, named=19, papers=19)
    assert ("anonymity.author-revealing-email", Severity.ERROR) in found and run.notes == []


def test_template_that_requires_anonymity_keeps_the_errors_of_a_batch_that_names_its_authors(tmp_path, monkeypatch):
    run, found = _run_with_named_authors(tmp_path, monkeypatch, named=21, required=True)
    assert ("anonymity.author-revealing-email", Severity.ERROR) in found and run.notes == []


def test_template_that_does_not_require_anonymity_gives_notes_for_every_batch(tmp_path, monkeypatch):
    run, found = _run_with_named_authors(tmp_path, monkeypatch, named=1, papers=2, required=False)
    assert found == {("anonymity.not-anonymous", Severity.INFO), ("anonymity.wrong-template", Severity.ERROR)}
    assert run.notes == []
