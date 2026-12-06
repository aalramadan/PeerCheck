"""Tests of the file that keeps the answers of the open indexes between runs."""

from __future__ import annotations

import concurrent.futures
import contextlib
import multiprocessing
import sqlite3
from pathlib import Path

import pytest

from peercheck.papers import lookup_cache
from peercheck.papers.lookup_cache import LookupCache
from peercheck.papers.open_indexes import Work, title_key

TITLE = "A made-up title on the porting of patches"
WORKS = [Work(TITLE, ("Ada Quill", "Ben Reed")), Work("Proceedings of a made-up meeting", (), container=True)]


class Index:
    """Stands in for an open index and counts the titles that it is asked for."""

    def __init__(self, works=()):
        self.works = list(works)
        self.asked: list[str] = []

    def __call__(self, title):
        self.asked.append(title)
        return self.works


def _keep_many(path: str, source: str, together) -> None:
    together.wait(30)
    kept = LookupCache(Path(path))
    for number in range(40):
        kept.keep(source, f"A made-up title number {number}", WORKS)


def test_second_lookup_of_a_title_takes_the_records_of_the_first(tmp_path):
    kept, index = LookupCache(tmp_path / "kept.json"), Index(WORKS)
    assert kept.works("OpenAlex", TITLE, index) == WORKS
    assert kept.works("OpenAlex", TITLE, index) == WORKS
    assert index.asked == [TITLE]


def test_each_source_keeps_its_own_records_of_a_title(tmp_path):
    kept, index = LookupCache(tmp_path / "kept.json"), Index()
    kept.works("OpenAlex", TITLE, Index(WORKS))
    assert kept.works("DataCite", TITLE, index) == []
    assert index.asked == [TITLE]


def test_answer_for_a_first_author_and_a_year_is_kept_apart_from_other_authors(tmp_path):
    kept = LookupCache(tmp_path / "kept.json")
    kept.keep("CrossRef", TITLE, WORKS, "quill", "2019")
    assert kept.known("CrossRef", TITLE, "quill", "2019") == WORKS
    assert kept.known("CrossRef", TITLE, "zeller", "2022") is None
    assert kept.known("CrossRef", TITLE) is None


def test_file_of_an_older_version_keeps_its_answers_except_those_asked_with_an_author(tmp_path):
    with contextlib.closing(sqlite3.connect(tmp_path / "kept.sqlite")) as records, records:
        records.execute("create table answers (source text not null, title text not null, asked real not null, "
                        "works text not null, primary key (source, title))")
        records.executemany("insert into answers values (?, ?, ?, ?)", [
            (source, title_key(TITLE), lookup_cache.time.time(), '[["A title", [], false]]')
            for source in ("OpenAlex", "CrossRef")])
    kept = LookupCache(tmp_path / "kept.json")
    assert kept.known("OpenAlex", TITLE) == [Work("A title", ())]
    assert kept.known("CrossRef", TITLE) is None


def test_answer_reaches_a_later_run_without_a_save(tmp_path):
    first = LookupCache(tmp_path / "kept.json")
    first.works("OpenAlex", TITLE, Index(WORKS))
    first.works("OpenAlex", "A title that no index holds", Index())
    later, index = LookupCache(tmp_path / "kept.json"), Index()
    assert later.works("OpenAlex", TITLE, index) == WORKS
    assert later.works("OpenAlex", "A title that no index holds", index) == []
    assert index.asked == []


@pytest.mark.parametrize("asked", [
    "A Made-Up Title on the Porting of Patches", "“A made-up title on the porting of patches.”",
    "A made up title on the pôrting of patches"])
def test_title_in_another_case_with_other_marks_or_accents_takes_the_kept_records(tmp_path, asked):
    kept, index = LookupCache(tmp_path / "kept.json"), Index()
    kept.works("OpenAlex", TITLE, Index(WORKS))
    assert kept.works("OpenAlex", asked, index) == WORKS
    assert index.asked == []


def test_word_that_a_line_end_split_is_asked_apart_from_the_whole_word(tmp_path):
    kept, index = LookupCache(tmp_path / "kept.json"), Index(WORKS)
    kept.works("OpenAlex", "A made-up title on the port- ing of patches", Index())
    assert kept.works("OpenAlex", TITLE, index) == WORKS
    assert index.asked == [TITLE]


@pytest.mark.parametrize(("works", "days", "asked_again"), [
    (WORKS, 29.9, False), (WORKS, 30.1, True), ([], 29.9, False), ([], 30.1, True)])
def test_title_with_or_without_records_is_kept_for_thirty_days(tmp_path, monkeypatch, works, days, asked_again):
    LookupCache(tmp_path / "kept.json").works("OpenAlex", TITLE, Index(works))
    now = lookup_cache.time.time()
    monkeypatch.setattr(lookup_cache.time, "time", lambda: now + days * lookup_cache.DAY)
    index = Index(works)
    LookupCache(tmp_path / "kept.json").works("OpenAlex", TITLE, index)
    assert index.asked == [TITLE] * asked_again


def test_answer_older_than_thirty_days_leaves_the_file_when_a_run_opens_it(tmp_path, monkeypatch):
    LookupCache(tmp_path / "kept.json").works("OpenAlex", TITLE, Index(WORKS))
    now = lookup_cache.time.time()
    monkeypatch.setattr(lookup_cache.time, "time", lambda: now + 31 * lookup_cache.DAY)
    LookupCache(tmp_path / "kept.json")
    with sqlite3.connect(tmp_path / "kept.sqlite") as records:
        assert records.execute("select count(*) from answers").fetchone() == (0,)


def test_lookup_that_fails_passes_its_error_on_and_keeps_no_answer(tmp_path):
    kept, index = LookupCache(tmp_path / "kept.json"), Index(WORKS)

    def down(title):
        raise OSError("made-up outage")

    with pytest.raises(OSError, match="made-up outage"):
        kept.works("OpenAlex", TITLE, down)
    assert kept.known("OpenAlex", TITLE) is None
    assert kept.works("OpenAlex", TITLE, index) == WORKS
    assert index.asked == [TITLE]


def test_known_returns_none_for_a_title_that_no_source_answered(tmp_path):
    kept = LookupCache(tmp_path / "kept.json")
    kept.keep("OpenAlex", TITLE, [])
    assert kept.known("OpenAlex", TITLE) == []
    assert kept.known("CrossRef", TITLE) is None


@pytest.mark.parametrize("content", ["no JSON", '{"OpenAlex\\nA title": [1000.0, [["A title", [], false]]]}'])
def test_json_file_of_an_older_version_is_passed_over_and_left_untouched(tmp_path, content):
    (tmp_path / "kept.json").write_text(content, encoding="utf-8")
    kept, index = LookupCache(tmp_path / "kept.json"), Index(WORKS)
    assert kept.works("OpenAlex", "A title", index) == WORKS
    kept.save()
    assert index.asked == ["A title"]
    assert (tmp_path / "kept.json").read_text(encoding="utf-8") == content


def test_file_that_is_no_database_leaves_the_answers_of_the_run_in_memory(tmp_path):
    (tmp_path / "kept.sqlite").write_text("A made-up file that is no database", encoding="utf-8")
    kept, index = LookupCache(tmp_path / "kept.json"), Index(WORKS)
    assert kept.works("OpenAlex", TITLE, index) == WORKS
    assert kept.works("OpenAlex", TITLE, index) == WORKS
    assert index.asked == [TITLE]


def test_file_that_cannot_be_written_leaves_the_run_going(tmp_path):
    kept, index = LookupCache(tmp_path / "no-folder" / "kept.json"), Index(WORKS)
    assert kept.works("OpenAlex", TITLE, index) == WORKS
    kept.save()
    assert not (tmp_path / "no-folder").exists()


def test_four_threads_keep_every_answer(tmp_path):
    kept = LookupCache(tmp_path / "kept.json")
    titles = [f"A made-up title number {number}" for number in range(200)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda title: kept.works("OpenAlex", title, lambda asked: WORKS), titles))
    assert all(kept.known("OpenAlex", title) == WORKS for title in titles)


def test_runs_that_open_a_new_file_at_the_same_moment_keep_the_answers_of_all(tmp_path):
    path, context = str(tmp_path / "kept.json"), multiprocessing.get_context("spawn")
    sources = ("CrossRef", "DataCite", "OpenAlex", "OpenReview")
    together = context.Barrier(len(sources))
    runs = [context.Process(target=_keep_many, args=(path, source, together)) for source in sources]
    for run in runs:
        run.start()
    for run in runs:
        run.join(60)
    assert [run.exitcode for run in runs] == [0] * len(sources)
    with sqlite3.connect(tmp_path / "kept.sqlite") as records:
        assert records.execute("select source, count(*) from answers group by source order by source").fetchall() \
            == [(source, 40) for source in sources]


def test_file_that_another_run_sets_up_is_opened_once_its_lock_ends(tmp_path, monkeypatch):
    opened, names = LookupCache._opened, []

    def locked_at_first(self, name):
        names.append(name)
        if len(names) == 1:
            raise sqlite3.OperationalError("database is locked")
        return opened(self, name)

    monkeypatch.setattr(LookupCache, "_opened", locked_at_first)
    LookupCache(tmp_path / "kept.json").keep("OpenAlex", TITLE, WORKS)
    monkeypatch.undo()
    assert LookupCache(tmp_path / "kept.json").known("OpenAlex", TITLE) == WORKS
