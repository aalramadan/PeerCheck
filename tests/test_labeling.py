"""Tests of the labeling of reviews by the detectors, with stand-in detectors that need no model, offline."""

from __future__ import annotations

import io
import os
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from peercheck import tools
from peercheck.papers.saved_results import SavedResults
from peercheck.reviews import labeling


class StandInError(RuntimeError):
    """The error of a stand-in detector, as ModelError of a real one."""


class LostConnection(Exception):
    """A network error that derives from Exception alone, as those of the HTTP client of the Hugging Face Hub."""


@dataclass(frozen=True)
class StandInVerdict:
    """A verdict with a label, a score, and notes, as those of the real detectors."""

    label: str
    score: float
    notes: tuple[str, ...] = ()


def stand_in(calls: list, fail_access: bool = False, fail_after: int | None = None, model: str = "stand-in@1",
             stop: type[BaseException] = StandInError, access_error: BaseException | None = None):
    """Return a stand-in detector module that labels a text by its length and records each step in calls, raising
    stop once it labeled fail_after texts and access_error when it checks its access."""

    def prepare():
        calls.append("prepare")
        if fail_access:
            raise StandInError("The stand-in model is gated.")
        if access_error is not None:
            raise access_error

    class Detector:
        def __init__(self):
            calls.append("load")

        def label(self, texts):
            if fail_after is not None and len(labeled(calls)) >= fail_after:
                raise stop("out of memory")
            calls.append(list(texts))
            return [StandInVerdict("ai" if len(text) > 20 else "human", len(text) / 100, ("short",)) for text in texts]

    return SimpleNamespace(verdict_key=lambda: model, prepare=prepare, Detector=Detector, Verdict=StandInVerdict,
                           ModelError=StandInError)


def labeled(calls: list) -> list[str]:
    """Return the texts that the stand-in detectors labeled, in order."""
    return [text for call in calls if isinstance(call, list) for text in call]


@pytest.fixture
def detectors(monkeypatch):
    """Serve stand-in detectors under the names of the real ones."""
    modules: dict[str, SimpleNamespace] = {}
    monkeypatch.setattr(labeling, "load", lambda name: modules[name])
    return modules


def test_each_detector_labels_each_text_and_an_empty_text_gets_no_verdict(detectors):
    calls: list = []
    detectors["cocodet"] = stand_in(calls)
    verdicts, notes = labeling.label_reviews(["A short review.", " ", "A much longer review of the paper."],
                                             ("cocodet",), _none())
    assert [v.label if v else None for v in verdicts["cocodet"]] == ["human", None, "ai"]
    assert notes == [] and " " not in labeled(calls)


def test_a_second_run_labels_only_new_or_changed_reviews(detectors, tmp_path):
    calls: list = []
    detectors["cocodet"] = stand_in(calls)
    saved = tmp_path / "reviews.resume.jsonl"
    with SavedResults(saved) as kept:
        labeling.label_reviews(["First review.", "Second review."], ("cocodet",), kept)
    calls.clear()
    with SavedResults(saved) as kept:
        verdicts, _ = labeling.label_reviews(["First review.", "Second review, changed.", "Third review."],
                                             ("cocodet",), kept)
    assert sorted(labeled(calls)) == ["Second review, changed.", "Third review."]
    assert verdicts["cocodet"][0] == StandInVerdict("human", 0.13, ("short",))


def test_a_run_without_new_reviews_loads_no_model(detectors, tmp_path):
    calls: list = []
    detectors["cocodet"] = stand_in(calls)
    saved = tmp_path / "reviews.resume.jsonl"
    with SavedResults(saved) as kept:
        labeling.label_reviews(["First review."], ("cocodet",), kept)
    calls.clear()
    with SavedResults(saved) as kept:
        labeling.label_reviews(["First review."], ("cocodet",), kept)
    assert calls == []


def test_a_verdict_saved_under_another_model_is_labeled_again(detectors, tmp_path):
    calls: list = []
    saved = tmp_path / "reviews.resume.jsonl"
    detectors["cocodet"] = stand_in(calls, model="stand-in@1")
    with SavedResults(saved) as kept:
        labeling.label_reviews(["First review."], ("cocodet",), kept)
    detectors["cocodet"] = stand_in(calls, model="stand-in@2")
    calls.clear()
    with SavedResults(saved) as kept:
        labeling.label_reviews(["First review."], ("cocodet",), kept)
    assert labeled(calls) == ["First review."]


def test_a_run_that_stops_keeps_the_verdicts_made_before_the_stop(detectors, tmp_path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(labeling, "CHUNK", 1)
    detectors["cocodet"] = stand_in(calls, fail_after=2, stop=KeyboardInterrupt)
    texts = ["First review.", "Second review.", "Third review."]
    saved = tmp_path / "reviews.resume.jsonl"
    with pytest.raises(KeyboardInterrupt), SavedResults(saved) as kept:
        labeling.label_reviews(texts, ("cocodet",), kept)
    calls.clear()
    detectors["cocodet"] = stand_in(calls)
    with SavedResults(saved) as kept:
        labeling.label_reviews(texts, ("cocodet",), kept)
    assert len(labeled(calls)) == 1


def test_access_of_every_detector_is_checked_before_any_review_is_labeled(detectors):
    calls: list = []
    detectors["cocodet"], detectors["editlens"] = stand_in(calls), stand_in(calls)
    labeling.label_reviews(["First review."], ("cocodet", "editlens"), _none())
    assert calls[:2] == ["prepare", "prepare"] and calls[2] == "load"


def test_a_detector_without_access_gives_one_note_and_the_other_detector_runs(detectors, capsys):
    calls: list = []
    detectors["cocodet"], detectors["editlens"] = stand_in(calls), stand_in([], fail_access=True)
    verdicts, notes = labeling.label_reviews(["First review."], ("cocodet", "editlens"), _none())
    assert list(verdicts) == ["cocodet"] and labeled(calls) == ["First review."]
    assert notes == ["EditLens did not run. The stand-in model is gated."]
    assert "EditLens did not run" in capsys.readouterr().err


def test_a_detector_without_its_python_package_gives_a_note(monkeypatch):
    def missing(name):
        raise ModuleNotFoundError("No module named 'torch'", name="torch")

    monkeypatch.setattr(labeling, "load", missing)
    verdicts, notes = labeling.label_reviews(["First review."], ("cocodet",), _none())
    assert verdicts == {}
    assert notes == [("CoCoDet did not run, since the Python package torch is not installed. pip install . "
                      "installs it with PeerCheck.")]


def test_a_download_that_breaks_off_gives_a_note_and_the_other_detector_runs(detectors):
    calls: list = []
    detectors["cocodet"] = stand_in([], access_error=LostConnection("connection reset by peer"))
    detectors["editlens"] = stand_in(calls)
    verdicts, notes = labeling.label_reviews(["First review."], ("cocodet", "editlens"), _none())
    assert list(verdicts) == ["editlens"] and labeled(calls) == ["First review."]
    assert notes == [("CoCoDet did not run, since its model could not be downloaded or loaded "
                      "(LostConnection: connection reset by peer).")]


def test_offline_detectors_check_their_access_with_the_hub_kept_to_its_cache(detectors, monkeypatch):
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    switch = []
    detectors["cocodet"] = stand_in([])
    detectors["cocodet"].prepare = lambda: switch.append(os.environ.get("HF_HUB_OFFLINE"))
    labeling.label_reviews(["First review."], ("cocodet",), _none())
    assert switch == ["1"]


def test_detectors_may_download_when_peercheck_is_online(detectors, monkeypatch):
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    monkeypatch.delenv(tools.OFFLINE)
    detectors["cocodet"] = stand_in([])
    labeling.label_reviews(["First review."], ("cocodet",), _none())
    assert "HF_HUB_OFFLINE" not in os.environ


def test_an_offline_detector_without_its_model_in_the_cache_says_it_is_not_downloaded(detectors):
    missing = OSError("We couldn't connect to the Hub and couldn't find the files in the cached files.")
    missing.__cause__ = FileNotFoundError("Cannot find the requested files in the local cache.")
    detectors["cocodet"] = stand_in([], access_error=missing)
    _, notes = labeling.label_reviews(["First review."], ("cocodet",), _none())
    assert notes == [("CoCoDet did not run, since its model is not downloaded and PEERCHECK_OFFLINE keeps PeerCheck "
                      "from downloads.")]


def test_a_detector_whose_module_fails_to_load_gives_a_note(monkeypatch):
    def broken(name):
        raise OSError("libtorch_cpu.so: cannot open shared object file")

    monkeypatch.setattr(labeling, "load", broken)
    verdicts, notes = labeling.label_reviews(["First review."], ("editlens",), _none())
    assert verdicts == {}
    assert notes == [("EditLens did not run, since its Python packages could not be loaded "
                      "(OSError: libtorch_cpu.so: cannot open shared object file).")]


def test_a_detector_that_fails_midway_with_any_error_keeps_its_verdicts(detectors, monkeypatch):
    monkeypatch.setattr(labeling, "CHUNK", 1)
    detectors["cocodet"] = stand_in([], fail_after=1, stop=LostConnection)
    verdicts, notes = labeling.label_reviews(["First review.", "Second review."], ("cocodet",), _none())
    assert sum(1 for verdict in verdicts["cocodet"] if verdict) == 1
    assert notes == ["CoCoDet stopped after 1 of 2 reviews, with this error: out of memory"]


def test_a_detector_that_fails_midway_keeps_its_verdicts_and_notes_the_stop(detectors, monkeypatch):
    monkeypatch.setattr(labeling, "CHUNK", 1)
    calls: list = []
    detectors["cocodet"] = stand_in(calls, fail_after=2)
    verdicts, notes = labeling.label_reviews(["Third review here.", "First review.", "Second review."], ("cocodet",),
                                             _none())
    assert sum(1 for verdict in verdicts["cocodet"] if verdict) == 2
    assert notes == ["CoCoDet stopped after 2 of 3 reviews, with this error: out of memory"]


def test_labeling_shows_one_progress_line_for_all_detectors(detectors):
    detectors["cocodet"], detectors["editlens"] = stand_in([]), stand_in([])
    stream = io.StringIO()
    labeling.label_reviews(["First review.", "Second review."], ("cocodet", "editlens"), _none(), stream=stream)
    assert stream.getvalue().splitlines()[-1] == "Labeling reviews with CoCoDet and EditLens: 4 of 4"


def _none():
    return labeling.NoResults()
