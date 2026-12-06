"""Tests of the command line of PeerCheck, whose commands are options such as --papers."""
import argparse
import importlib.util
import shutil
from pathlib import Path

import pytest

from peercheck import cli, tools
from peercheck.papers import pipeline


def _papers_run(*args, **options):
    """Stand in for the paper checks with a run that found no PDF."""
    return pipeline.PapersRun([], {}, {}, [], ("layout",))


def _used_venue(monkeypatch):
    used = []
    monkeypatch.setattr(cli.pipeline, "run_papers", lambda *args, **options: used.append(args) or _papers_run())
    return used


def test_papers_command_without_a_profile_applies_the_default_rules(monkeypatch, tmp_path, capsys):
    used = _used_venue(monkeypatch)
    assert cli.main(["--papers", str(tmp_path), "--out", str(tmp_path / "r.csv")]) == 0
    assert used[0][1].name == "Default template" and used[0][1].format.main_pages is None
    assert "No template is given. PeerCheck reads the style" in capsys.readouterr().err


def test_profile_may_come_before_or_after_the_command(monkeypatch, tmp_path):
    used = _used_venue(monkeypatch)
    assert cli.main(["--papers", str(tmp_path), "--template", "icse-2027", "--out", str(tmp_path / "r.csv")]) == 0
    assert cli.main(["--template", "fse-2027", "--papers", str(tmp_path), "--out", str(tmp_path / "r.csv")]) == 0
    assert [args[1].name for args in used] == ["ICSE 2027 Research Track", "FSE 2027 Research Track"]


def test_papers_command_leaves_the_choice_of_checks_to_the_venue_rules(monkeypatch, tmp_path):
    used = _used_venue(monkeypatch)
    assert cli.main(["--template", "icse-2027", "--papers", str(tmp_path), "--out", str(tmp_path / "r.csv")]) == 0
    assert len(used[0]) == 4


def test_papers_command_names_the_checks_that_the_template_turns_off(monkeypatch, tmp_path, capsys):
    _used_venue(monkeypatch)
    template = tmp_path / "template.yaml"
    template.write_text((cli.profiles.PROFILES / "icse-2027.yaml").read_text(encoding="utf-8")
                        .replace("  references:\n", "  # references:\n"), encoding="utf-8")
    assert cli.main(["--template", str(template), "--papers", str(tmp_path), "--out", str(tmp_path / "r.csv")]) == 0
    assert "The template turns off references." in capsys.readouterr().err


def test_conflicts_command_stops_while_the_template_leaves_out_the_key_conflicts(tmp_path, capsys):
    template = tmp_path / "template.yaml"
    template.write_text((cli.profiles.PROFILES / "icse-2027.yaml").read_text(encoding="utf-8")
                        .replace("  conflicts:\n", ""), encoding="utf-8")
    assert cli.main(["--template", str(template), "--conflicts", "--authors", "a.csv", "--pc", "pc.csv"]) == 2
    assert "remove the # before the key conflicts" in capsys.readouterr().err


def test_only_one_command_runs_at_a_time():
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["--papers", "submissions", "--reviews", "reviews"])


def test_an_option_of_another_command_is_refused(tmp_path, capsys):
    assert cli.main(["--papers", str(tmp_path), "--pc", "pc.csv"]) == 2
    assert "--pc does not work with --papers" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["--papers", "pdfs", "--checks", "layout"], ["--papers", "pdfs", "--html", "r.html"],
                                  ["--conflicts", "--authors", "a.csv", "--pc", "pc.csv", "--years", "2"]])
def test_settings_are_no_options_of_the_command_line(argv):
    with pytest.raises(SystemExit):
        cli.parser().parse_args(argv)


def test_command_line_refuses_an_abbreviated_option():
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["--prof", "fse-2027", "--papers", "submissions"])


def test_papers_command_writes_the_html_page_beside_the_csv_file(monkeypatch, tmp_path):
    monkeypatch.setattr(cli.pipeline, "run_papers", _papers_run)
    assert cli.main(["--template", "icse-2027", "--papers", str(tmp_path), "--out", str(tmp_path / "venue.csv")]) == 0
    assert (tmp_path / "venue.csv").is_file() and (tmp_path / "venue.html").is_file()


def test_papers_command_writes_the_html_report_when_the_csv_file_fails(monkeypatch, tmp_path, capsys):
    def locked(*args):
        raise PermissionError("report.csv is open in another program")

    monkeypatch.setattr(cli.pipeline, "run_papers", _papers_run)
    monkeypatch.setattr(cli.report, "write_csv", locked)
    argv = ["--template", "icse-2027", "--papers", str(tmp_path), "--out", str(tmp_path / "report.csv")]
    assert cli.main(argv) == 2
    assert (tmp_path / "report.html").is_file() and "report.csv is open" in capsys.readouterr().err


def test_papers_command_names_the_pdfs_that_it_numbered_or_skipped(monkeypatch, tmp_path, capsys):
    run = pipeline.PapersRun([], {}, {13: "notes.pdf"}, ["CONF_2026_paper_7 (1).pdf"], ("layout",))
    monkeypatch.setattr(cli.pipeline, "run_papers", lambda *args, **options: run)
    assert cli.main(["--papers", str(tmp_path), "--out", str(tmp_path / "r.csv")]) == 0
    err = capsys.readouterr().err
    assert "notes.pdf holds no paper number; checked as paper 13" in err
    assert "skipped CONF_2026_paper_7 (1).pdf, which repeats a paper number" in err


def test_papers_command_writes_its_report_under_a_name_that_no_input_takes(monkeypatch, tmp_path):
    monkeypatch.setattr(cli.pipeline, "run_papers", _papers_run)
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--papers", str(tmp_path)]) == 0
    assert (tmp_path / "papers-report.csv").is_file() and (tmp_path / "papers-report.html").is_file()


@pytest.mark.parametrize("out", ["report.xlsx", "authors.csv"])
def test_report_that_is_an_excel_file_or_an_input_is_refused(monkeypatch, tmp_path, out, capsys):
    monkeypatch.setattr(cli.pipeline, "run_papers", _papers_run)
    (tmp_path / "authors.csv").write_text("paper,first,last\n1,Ana,Ruiz\n")
    argv = ["--papers", str(tmp_path), "--authors", str(tmp_path / "authors.csv"), "--out", str(tmp_path / out)]
    assert cli.main(argv) == 2
    assert "--out" in capsys.readouterr().err and (tmp_path / "authors.csv").read_text().startswith("paper,first")


def test_json_output_is_no_option_of_the_command_line():
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["--papers", "pdfs", "--json", "report.json"])


def _review_command(monkeypatch, argv):
    """Run the reviews command and return the command line that it hands to the review checks."""
    calls = []
    monkeypatch.setattr(cli.subprocess, "call", lambda command, env=None: calls.append(command) or 0)
    assert cli.main(argv) == 0
    return calls[0][3:]


def test_reviews_command_hands_its_options_and_its_file_to_the_review_checks(monkeypatch):
    argv = ["--template", "fse-2027", "--reviews", "reviews.csv", "--canaries", "key.csv"]
    assert _review_command(monkeypatch, argv) == ["--template", "fse-2027", "--canaries", "key.csv", "--", "reviews.csv"]


def test_reviews_file_whose_name_starts_with_a_dash_stays_a_file(monkeypatch):
    argv = ["--reviews=-reviews.csv", "--out", "report.csv"]
    assert _review_command(monkeypatch, argv) == ["--out", "report.csv", "--", "-reviews.csv"]


def test_canary_command_writes_to_marked_and_canaries_csv_unless_its_options_name_other_places(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(cli.canary, "mark_folder", lambda *args: calls.append(args[:3]) or (0, []))
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--canary", "submissions"]) == 0
    assert cli.main(["--canary", "submissions", "--out", "copies", "--canaries", "key.csv"]) == 0
    assert calls == [(Path("submissions"), Path("marked"), Path("canaries.csv")),
                     (Path("submissions"), Path("copies"), Path("key.csv"))]


def test_canary_command_reads_the_template_of_the_working_folder(tmp_path, monkeypatch):
    venues = []
    monkeypatch.setattr(cli.canary, "mark_folder", lambda *args: venues.append(args[3]) or (0, []))
    (tmp_path / "template.yaml").write_text("name: A venue\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--canary", "submissions"]) == 0
    assert venues[0].name == "A venue"


def test_review_checks_get_the_offline_switch_of_the_hugging_face_hub(monkeypatch):
    environments = []
    monkeypatch.setattr(cli.subprocess, "call", lambda command, env=None: environments.append(env) or 0)
    assert cli.main(["--reviews", "reviews.csv"]) == 0
    monkeypatch.delenv(cli.tools.OFFLINE)
    assert cli.main(["--reviews", "reviews.csv"]) == 0
    assert environments[0]["HF_HUB_OFFLINE"] == "1" and environments[1] is None


def _served(monkeypatch):
    served = []
    monkeypatch.setattr(cli.gui, "serve", lambda *args: served.append(args) or 0)
    return served


def test_gui_with_an_unknown_profile_stops_before_the_page_starts(monkeypatch, capsys):
    served = _served(monkeypatch)
    assert cli.main(["--template", "no-such-venue", "--gui"]) == 2
    assert not served and "unknown template 'no-such-venue'" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["abc", "70000"])
def test_wrong_gui_port_in_the_environment_stops_only_the_gui_command(monkeypatch, value):
    monkeypatch.setenv("PEERCHECK_GUI_PORT", value)
    served = _served(monkeypatch)
    assert cli.parser().parse_args(["--setup"]).setup
    assert cli.main(["--gui"]) == 2
    assert not served


def test_empty_gui_port_in_the_environment_picks_a_free_port(monkeypatch):
    monkeypatch.setenv("PEERCHECK_GUI_PORT", "")
    served = _served(monkeypatch)
    assert cli.main(["--gui"]) == 0
    assert served[0][1] == 0


@pytest.mark.parametrize("option", [["--host", "0.0.0.0"], ["--port", "8765"], ["--no-browser"]])
def test_gui_takes_no_address_port_or_browser_option(option):
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["--gui", *option])


def test_gui_opens_the_browser_at_a_local_address_and_a_free_port(monkeypatch):
    monkeypatch.delenv("PEERCHECK_GUI_HOST", raising=False)
    monkeypatch.delenv("PEERCHECK_GUI_PORT", raising=False)
    served = _served(monkeypatch)
    assert cli.main(["--gui"]) == 0
    assert served == [(None, 0, True, "127.0.0.1")]


def test_gui_refuses_an_address_in_the_environment_whose_page_a_browser_cannot_open(monkeypatch, capsys):
    monkeypatch.setenv("PEERCHECK_GUI_HOST", "192.168.1.5")
    served = _served(monkeypatch)
    assert cli.main(["--gui"]) == 2
    assert not served and "PEERCHECK_GUI_HOST" in capsys.readouterr().err


def test_installed_package_finds_the_external_files_that_its_wheel_holds(tmp_path):
    package = tmp_path / "site-packages" / "peercheck"
    surnames = package / "external" / "census-surnames" / "census_surnames.txt"
    surnames.parent.mkdir(parents=True)
    surnames.touch()
    shutil.copy(tools.__file__, package / "tools.py")
    spec = importlib.util.spec_from_file_location("installed_tools", package / "tools.py")
    installed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installed)
    assert installed.census_surnames() == surnames.resolve() and installed.census_surnames().is_file()


def test_interrupt_ends_a_command_with_one_line_and_the_exit_status_of_the_signal(monkeypatch, capsys):
    def interrupted(args):
        raise KeyboardInterrupt

    monkeypatch.setitem(cli.RUNNERS, "setup", interrupted)
    assert cli.main(["--setup"]) == 130
    assert capsys.readouterr().err == "peercheck: stopped\n"


def test_no_command_in_a_folder_without_inputs_prints_the_help_and_what_a_bare_run_looks_for(tmp_path, monkeypatch,
                                                                                            capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main([]) == 0
    printed = capsys.readouterr().out
    assert printed.startswith("usage: peercheck")
    assert printed.endswith("This folder holds no PDFs, no reviews.csv, and no authors.csv with pc.csv or "
                            "committee.csv, which a run without a command checks.\n")


def _venue_folder(tmp_path, monkeypatch, statuses=(0, 0, 0)):
    """Make a folder with the inputs of every check and return the arguments that each command receives."""
    (tmp_path / "submissions").mkdir()
    (tmp_path / "submissions" / "paper1.pdf").touch()
    for name in ("reviews.csv", "authors.csv", "pc.csv"):
        (tmp_path / name).touch()
    monkeypatch.chdir(tmp_path)
    runs = []
    for name, status in zip(("papers", "reviews", "conflicts"), statuses, strict=True):
        monkeypatch.setitem(cli.RUNNERS, name,
                            lambda args, name=name, status=status: runs.append((name, vars(args))) or status)
    return runs


def test_run_without_a_command_checks_what_the_working_folder_holds(tmp_path, monkeypatch, capsys):
    runs = _venue_folder(tmp_path, monkeypatch)
    assert cli.main([]) == 0
    assert [name for name, _options in runs] == ["papers", "reviews", "conflicts"]
    papers, reviews, found = (options for _name, options in runs)
    assert (papers["papers"], reviews["reviews"]) == (Path("submissions"), Path("reviews.csv"))
    assert (found["authors"], found["pc"]) == (Path("authors.csv"), Path("pc.csv"))
    assert capsys.readouterr().err.startswith(
        "Found 1 PDF in submissions, reviews.csv, and authors.csv with pc.csv. PeerCheck checks the papers, the "
        "reviews, and the conflicts of interest.\n")


def test_run_without_a_command_passes_the_template_to_each_check(tmp_path, monkeypatch):
    runs = _venue_folder(tmp_path, monkeypatch)
    assert cli.main(["--template", "icse-2027"]) == 0
    assert [options["template"] for _name, options in runs] == ["icse-2027"] * 3


def test_run_without_a_command_goes_on_after_a_check_that_fails_and_ends_with_the_highest_status(tmp_path,
                                                                                                 monkeypatch):
    runs = _venue_folder(tmp_path, monkeypatch, statuses=(1, 0, 0))
    assert cli.main([]) == 1
    assert len(runs) == 3


def test_option_without_a_command_is_refused_unless_it_names_the_template(tmp_path, monkeypatch, capsys):
    runs = _venue_folder(tmp_path, monkeypatch)
    assert cli.main(["--out", "report.csv"]) == 2
    assert not runs and capsys.readouterr().err == "peercheck: --out needs a command, such as --papers\n"


def test_run_without_a_command_names_the_folders_among_which_it_cannot_pick_the_pdfs(tmp_path, monkeypatch, capsys):
    for name in ("round1", "round2"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "paper1.pdf").touch()
    monkeypatch.chdir(tmp_path)
    assert cli.main([]) == 2
    assert capsys.readouterr().err == ("peercheck: the folders round1 and round2 hold PDFs; name the one to check, "
                                       "such as peercheck --papers round1\n")


def test_help_lists_the_commands_before_one_group_of_options():
    text = cli.parser().format_help()
    assert text.count("options:") == 1 and text.index("commands, one per run:") < text.index("options:")
    assert all(option in text.split("options:")[1] for option in ("--template", "--help", "--version"))


def test_setup_downloads_the_reference_database(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(cli.reference_setup, "install_tools",
                        lambda *args: calls.append(args) or [tmp_path / "dblp.db"])
    assert cli.main(["--setup", "--refresh"]) == 0
    assert calls == [(cli.tools.cache_dir(), None, True)]


def test_papers_command_keeps_the_results_of_each_paper_beside_the_report(monkeypatch, tmp_path):
    options = []
    monkeypatch.setattr(cli.pipeline, "run_papers", lambda *args, **named: options.append(named) or _papers_run())
    assert cli.main(["--papers", str(tmp_path), "--out", str(tmp_path / "venue.csv")]) == 0
    assert options[0]["saved"] == tmp_path / "venue.resume.jsonl"


def test_papers_command_finds_the_files_of_the_usual_names_beside_the_pdf_folder(monkeypatch, tmp_path, capsys):
    used = _used_venue(monkeypatch)
    (tmp_path / "pdfs").mkdir()
    (tmp_path / "authors.csv").write_text("paper,first,last\n1,Ada,Example\n", encoding="utf-8")
    (tmp_path / "template.yaml").write_text("name: A venue\nformat:\n  main_pages: 10\n", encoding="utf-8")
    assert cli.main(["--papers", str(tmp_path / "pdfs"), "--out", str(tmp_path / "r.csv")]) == 0
    venue, submissions, authors = used[0][1:4]
    assert (venue.name, submissions, authors) == ("A venue", None, tmp_path / "authors.csv")
    err = capsys.readouterr().err
    assert f"Found {tmp_path / 'authors.csv'}, which the run reads as --authors." in err
    assert "which the run reads as --template." in err and "No template is given" not in err


def test_file_named_on_the_command_line_wins_over_the_file_of_the_usual_name(monkeypatch, tmp_path, capsys):
    used = _used_venue(monkeypatch)
    for name in ("authors.csv", "people.csv"):
        (tmp_path / name).write_text("paper,first,last\n1,Ada,Example\n", encoding="utf-8")
    (tmp_path / "pdfs").mkdir()
    argv = ["--papers", str(tmp_path / "pdfs"), "--authors", str(tmp_path / "people.csv"), "--out", str(tmp_path / "r.csv")]
    assert cli.main(argv) == 0
    assert used[0][3] == tmp_path / "people.csv" and "Found" not in capsys.readouterr().err


def test_file_found_in_the_working_folder_keeps_the_name_that_the_user_would_give_it(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for name in ("reviews.csv", "canaries.csv", "template.yaml"):
        (tmp_path / name).write_text("paper\n", encoding="utf-8")
    args = argparse.Namespace(reviews=Path("reviews.csv"), template=None, canaries=None)
    cli._find_inputs(args, "reviews")
    assert (args.canaries, args.template) == (Path("canaries.csv"), "template.yaml")


def test_conflicts_command_finds_the_authors_and_the_committee_in_the_working_folder(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_coauthor_index", lambda people: None)
    (tmp_path / "authors.csv").write_text("paper,first,last,email\n1,Ada,Example,ada@uni-a.example\n", encoding="utf-8")
    (tmp_path / "committee.csv").write_text("first,last,email\nBo,Sample,bo@uni-a.example\n", encoding="utf-8")
    assert cli.main(["--conflicts"]) == 0
    printed = capsys.readouterr()
    assert "1 possible conflict: 1 email domain." in printed.out and (tmp_path / "conflicts-report.csv").is_file()
    assert "Found committee.csv, which the run reads as --pc." in printed.err


def test_report_that_cannot_be_written_stops_the_command_before_the_checks(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli.pipeline, "run_papers", lambda *args, **options: pytest.fail("the checks ran"))
    blocked = tmp_path / "blocked"
    blocked.write_text("a file where the folder of the report would be", encoding="utf-8")
    assert cli.main(["--papers", str(tmp_path), "--out", str(blocked / "report.csv")]) == 2
    assert "cannot be written" in capsys.readouterr().err


def test_check_that_ran_on_no_paper_gives_its_note_and_the_exit_status_1(monkeypatch, tmp_path, capsys):
    run = pipeline.PapersRun([], {}, {}, [], ("layout",), notes=["The check sigsoft did not run on any paper: java"],
                             failed=["sigsoft"])
    monkeypatch.setattr(cli.pipeline, "run_papers", lambda *args, **options: run)
    assert cli.main(["--papers", str(tmp_path), "--out", str(tmp_path / "r.csv")]) == 1
    assert "The check sigsoft did not run on any paper: java" in capsys.readouterr().err
    assert (tmp_path / "r.html").is_file()


def test_first_run_of_the_reference_check_downloads_its_data(monkeypatch, tmp_path, capsys):
    calls = []
    monkeypatch.delenv(cli.tools.OFFLINE)
    monkeypatch.setattr(cli.reference_setup, "missing", lambda cache: [tmp_path / "dblp.db"])
    monkeypatch.setattr(cli.reference_setup, "install_tools", lambda cache: calls.append(cache) or [])
    used = []
    monkeypatch.setattr(cli.pipeline, "run_papers", lambda *args, **named: used.append(named) or _papers_run())
    assert cli.main(["--papers", str(tmp_path), "--out", str(tmp_path / "r.csv")]) == 0
    assert calls == [cli.tools.cache_dir()] and "references" in used[0]["checks"]
    assert "The reference check runs for the first time" in capsys.readouterr().err


def test_reference_check_stays_out_of_a_run_whose_data_cannot_be_downloaded(monkeypatch, tmp_path, capsys):
    def offline(cache):
        raise OSError("no connection")

    monkeypatch.delenv(cli.tools.OFFLINE)
    monkeypatch.setattr(cli.reference_setup, "missing", lambda cache: [tmp_path / "dblp.db"])
    monkeypatch.setattr(cli.reference_setup, "install_tools", offline)
    used = []
    monkeypatch.setattr(cli.pipeline, "run_papers", lambda *args, **named: used.append(named) or _papers_run())
    assert cli.main(["--papers", str(tmp_path), "--out", str(tmp_path / "r.csv")]) == 1
    assert "references" not in used[0]["checks"] and "layout" in used[0]["checks"]
    assert "since its data could not be set up: no connection" in capsys.readouterr().err


def test_offline_switch_keeps_the_reference_check_from_its_download(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli.reference_setup, "missing", lambda cache: [tmp_path / "dblp.db"])
    monkeypatch.setattr(cli.reference_setup, "install_tools", lambda cache: pytest.fail("a download started"))
    used = []
    monkeypatch.setattr(cli.pipeline, "run_papers", lambda *args, **named: used.append(named) or _papers_run())
    assert cli.main(["--papers", str(tmp_path), "--out", str(tmp_path / "r.csv")]) == 1
    assert "references" not in used[0]["checks"]
    assert "PEERCHECK_OFFLINE keeps PeerCheck from downloads" in capsys.readouterr().err


def test_run_without_a_command_ends_at_the_check_that_ctrl_c_stops(tmp_path, monkeypatch, capsys):
    runs = _venue_folder(tmp_path, monkeypatch)

    def stopped(args):
        runs.append(("papers", vars(args)))
        raise KeyboardInterrupt

    monkeypatch.setitem(cli.RUNNERS, "papers", stopped)
    assert cli.main([]) == 130
    assert [name for name, _options in runs] == ["papers"]
    assert capsys.readouterr().err.count("peercheck: stopped") == 1


def test_files_beside_the_pdf_folder_win_over_those_of_the_working_folder(monkeypatch, tmp_path, capsys):
    used = _used_venue(monkeypatch)
    for venue in ("venue-a", "venue-b"):
        (tmp_path / venue / "submissions").mkdir(parents=True)
        (tmp_path / venue / "authors.csv").write_text("paper,first,last\n1,Ada,Example\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path / "venue-b")
    assert cli.main(["--papers", str(tmp_path / "venue-a" / "submissions"), "--out", str(tmp_path / "r.csv")]) == 0
    assert used[0][3] == tmp_path / "venue-a" / "authors.csv"


def test_pdf_folder_that_is_the_working_folder_takes_no_file_of_the_folder_above(monkeypatch, tmp_path, capsys):
    used = _used_venue(monkeypatch)
    (tmp_path / "venue").mkdir()
    (tmp_path / "authors.csv").write_text("paper,first,last\n1,Ada,Example\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path / "venue")
    assert cli.main(["--papers", ".", "--out", str(tmp_path / "r.csv")]) == 0
    assert used[0][3] is None and "Found" not in capsys.readouterr().err


def test_files_of_the_pdf_folder_itself_are_found_from_another_working_folder(monkeypatch, tmp_path, capsys):
    used = _used_venue(monkeypatch)
    (tmp_path / "venue").mkdir()
    (tmp_path / "venue" / "Authors.csv").write_text("paper,first,last\n1,Ada,Example\n", encoding="utf-8")
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path / "elsewhere")
    assert cli.main(["--papers", str(tmp_path / "venue"), "--out", str(tmp_path / "r.csv")]) == 0
    assert used[0][3] == tmp_path / "venue" / "Authors.csv"
