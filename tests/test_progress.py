"""Tests of the progress lines of a long step."""

from __future__ import annotations

import io

from peercheck.progress import Progress, duration


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_log_gets_the_first_item_a_line_every_ten_seconds_and_the_last_item():
    stream, clock = io.StringIO(), Clock()
    progress = Progress("Checking papers", 1000, stream, clock)
    for second in range(1, 31):
        clock.now = float(second)
        progress.advance(10)
    lines = stream.getvalue().splitlines()
    assert lines[0] == "Checking papers: 10 of 1,000"
    assert [line.split(",")[0] for line in lines[1:]] == [
        "Checking papers: 110 of 1", "Checking papers: 210 of 1"]
    progress.advance(700)
    assert stream.getvalue().splitlines()[-1] == "Checking papers: 1,000 of 1,000"


def test_time_left_follows_the_pace_so_far_once_five_seconds_have_passed():
    stream, clock = io.StringIO(), Clock()
    progress = Progress("Checking papers", 100, stream, clock)
    clock.now = 2.0
    progress.advance(10)
    clock.now = 20.0
    progress.advance(10)
    first, second = stream.getvalue().splitlines()
    assert "left" not in first
    assert second == "Checking papers: 20 of 100, about 1 min left"


def test_terminal_renews_one_line_and_ends_it_at_the_close():
    stream, clock = Terminal(), Clock()
    progress = Progress("Reading", 3, stream, clock)
    for second in (1.0, 2.0, 3.0):
        clock.now = second
        progress.advance()
    progress.close()
    assert stream.getvalue() == "\rReading: 1 of 3\rReading: 2 of 3\rReading: 3 of 3\n"


def test_shorter_line_of_a_terminal_covers_the_longer_one_before_it():
    stream, clock = Terminal(), Clock()
    progress = Progress("Reading", 20, stream, clock)
    clock.now = 10.0
    progress.advance(10)
    clock.now = 11.0
    progress.advance(10)
    first, second = stream.getvalue().split("\r")[1:]
    assert first == "Reading: 10 of 20, about 10 s left"
    assert second == "Reading: 20 of 20".ljust(len(first))


def test_close_without_a_line_writes_nothing():
    stream = Terminal()
    Progress("Reading", 3, stream, Clock()).close()
    assert stream.getvalue() == ""


def test_duration_takes_the_largest_fitting_unit():
    assert [duration(seconds) for seconds in (0.2, 40, 90, 3600, 12_000)] == ["1 s", "40 s", "2 min", "1 h", "3 h 20 min"]
