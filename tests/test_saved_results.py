"""Tests of the saved results of a paper run."""

from __future__ import annotations

import pytest

from peercheck.papers import saved_results
from peercheck.papers.saved_results import SavedResults


def test_result_comes_back_only_under_the_key_it_was_saved_with(tmp_path):
    saved = SavedResults(tmp_path / "report.jsonl")
    saved.put(7, "paper", "key-a", {"findings": [1, 2]})
    assert saved.get(7, "paper", "key-a") == {"findings": [1, 2]}
    assert saved.get(7, "paper", "key-b") is None
    assert saved.get(7, "references", "key-a") is None
    assert saved.get(8, "paper", "key-a") is None


def test_later_run_reads_what_an_earlier_run_saved_before_it_stopped(tmp_path):
    path = tmp_path / "out" / "report.jsonl"
    SavedResults(path).put(1, "paper", "k", ["kept"])
    assert SavedResults(path).get(1, "paper", "k") == ["kept"]


def test_line_that_a_stopped_run_cut_short_is_passed_over(tmp_path):
    path = tmp_path / "report.jsonl"
    saved = SavedResults(path)
    saved.put(1, "paper", "k", "whole")
    saved.close()
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"paper": 2, "stage": "paper", "key": "k", "resu')
    again = SavedResults(path)
    assert again.get(1, "paper", "k") == "whole"
    assert again.get(2, "paper", "k") is None


def test_newest_result_of_a_paper_and_stage_replaces_the_older_one(tmp_path):
    path = tmp_path / "report.jsonl"
    saved = SavedResults(path)
    saved.put(1, "paper", "old", "first")
    saved.put(1, "paper", "new", "second")
    del saved
    again = SavedResults(path)
    assert again.get(1, "paper", "old") is None
    assert again.get(1, "paper", "new") == "second"


def test_close_keeps_only_the_results_that_the_run_read_or_saved(tmp_path):
    path = tmp_path / "report.jsonl"
    first = SavedResults(path)
    first.put(1, "paper", "k", "stays")
    first.put(2, "paper", "k", "goes, since the next run holds no paper 2")
    first.close()
    second = SavedResults(path)
    assert second.get(1, "paper", "k") == "stays"
    second.put(3, "paper", "k", "new")
    second.close()
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and '"paper": 2' not in "".join(lines)


def test_a_file_that_keeps_all_results_drops_none_that_a_run_left_unread(tmp_path):
    path = tmp_path / "verdicts.jsonl"
    with SavedResults(path, keep_all=True) as first:
        first.put(0, "cocodet a", "k", "of the first reviews")
    with SavedResults(path, keep_all=True) as second:
        second.put(0, "cocodet b", "k", "of other reviews")
    with SavedResults(path) as third:
        assert (third.get(0, "cocodet a", "k"), third.get(0, "cocodet b", "k")) == (
            "of the first reviews", "of other reviews")


def test_run_that_stops_keeps_the_results_that_it_has_not_read_yet(tmp_path):
    path = tmp_path / "report.jsonl"
    with SavedResults(path) as first:
        first.put(1, "paper", "k", "one")
        first.put(2, "paper", "k", "two")
    try:
        with SavedResults(path) as second:
            assert second.get(1, "paper", "k") == "one"
            raise KeyboardInterrupt
    except KeyboardInterrupt:
        pass
    with SavedResults(path) as third:
        assert third.get(2, "paper", "k") == "two"
        assert third.get(1, "paper", "k") == "one"


def test_run_without_saved_results_reads_and_keeps_nothing():
    with saved_results.NoResults() as kept:
        kept.put(1, "paper", "k", "one")
        assert kept.get(1, "paper", "k") is None


def test_digest_differs_with_any_part_and_ignores_the_order_of_keys():
    assert saved_results.digest("a", {"x": 1, "y": 2}) == saved_results.digest("a", {"y": 2, "x": 1})
    assert saved_results.digest("a", {"x": 1}) != saved_results.digest("a", {"x": 2})


def test_file_digest_follows_the_bytes_of_the_file(tmp_path):
    one, two = tmp_path / "one.pdf", tmp_path / "two.pdf"
    one.write_bytes(b"%PDF-1.7 same")
    two.write_bytes(b"%PDF-1.7 same")
    assert saved_results.file_digest(one) == saved_results.file_digest(two)
    two.write_bytes(b"%PDF-1.7 other")
    assert saved_results.file_digest(one) != saved_results.file_digest(two)


def test_code_digest_is_stable_between_two_calls():
    assert saved_results.code_digest() == saved_results.code_digest()


def test_close_keeps_the_results_of_a_kind_that_the_run_left_out(tmp_path):
    path = tmp_path / "report.jsonl"
    with SavedResults(path) as first:
        first.put(1, "paper", "k", "format")
        first.put(1, "references", "k", "lookups of an hour")
        first.put(0, "editlens 1f", "model", "verdict")
        first.put(0, "cocodet 1f", "model", "verdict")
        first.put(0, "cocodet 2a", "model", "verdict of a review that goes")
    with SavedResults(path) as second:
        assert second.get(1, "paper", "k") == "format"
        assert second.get(0, "cocodet 1f", "model") == "verdict"
    with SavedResults(path) as third:
        assert third.get(1, "references", "k") == "lookups of an hour"
        assert third.get(0, "editlens 1f", "model") == "verdict"
        assert third.get(0, "cocodet 2a", "model") is None


@pytest.mark.skipif(saved_results.fcntl is None, reason="needs the file locks of POSIX")
def test_second_run_on_the_same_report_stops_while_the_first_one_goes_on(tmp_path):
    path = tmp_path / "papers-report.resume.jsonl"
    with SavedResults(path) as first:
        with pytest.raises(OSError, match="another run of PeerCheck holds papers-report.resume.jsonl"):
            SavedResults(path)
        first.put(1, "paper", "k", "kept")
    with SavedResults(path) as later:
        assert later.get(1, "paper", "k") == "kept"


def test_text_that_utf8_cannot_hold_is_saved_and_comes_back(tmp_path):
    path = tmp_path / "report.resume.jsonl"
    with SavedResults(path) as kept:
        kept.put(1, "paper", "key", {"title": "half \ud835 alone"})
    with SavedResults(path) as kept:
        assert kept.get(1, "paper", "key") == {"title": "half \ud835 alone"}
