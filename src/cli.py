"""Command line of PeerCheck, whose commands are options, such as --papers and --reviews."""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
from pathlib import Path

from peercheck import (
    __version__,
    canary,
    conflicts,
    dblp,
    dblp_database,
    gui,
    inputs,
    report,
    tools,
    venue_folder,
)
from peercheck import profile as profiles
from peercheck.findings import failed_checks, needs_review
from peercheck.models import Person
from peercheck.papers import pipeline, reference_setup

COMMANDS = ("papers", "reviews", "conflicts", "canary", "setup", "gui")
# The end of the name of the file beside a report that keeps the results of each paper for the next run.
SAVED_SUFFIX = ".resume.jsonl"
# The options that each command reads. Any other option beside a command is a mistake that stops the run.
OPTIONS = {
    "papers": {"template", "out", "submissions", "authors"},
    "reviews": {"template", "out", "canaries"},
    "conflicts": {"template", "out", "authors", "pc"},
    "canary": {"template", "out", "canaries"},
    "setup": {"retraction_csv", "refresh"},
    "gui": {"template"},
}
EXPECTED_ERRORS = (inputs.InputError, profiles.ProfileError, tools.ToolError, ValueError, OSError)
# The files that a command reads without their option, where a file of this name lies in the working folder or beside
# the PDFs or the reviews.
USUAL_NAMES = {"template": ("template.yaml",), "authors": ("authors.csv",), "submissions": ("submissions.csv",),
               "pc": ("pc.csv", "committee.csv"), "canaries": ("canaries.csv",)}
# The commands that look for these files. The other commands write the files or read no input.
FINDING_COMMANDS = {"papers": ("template", "submissions", "authors"), "reviews": ("template", "canaries"),
                    "conflicts": ("template", "authors", "pc"), "canary": ("template",)}
# Where --canary writes the marked copies and their key, unless --out and --canaries name other places.
MARKED_FOLDER, CANARY_KEY = Path("marked"), Path("canaries.csv")
# The exit status that a shell gives a command that Ctrl+C ends.
STOPPED = 128 + signal.SIGINT
# The exit status of a run that wrote its report although a check could not run on any paper.
CHECK_FAILED = 1


def main(argv: list[str] | None = None) -> int:
    """Run the command given on the command line, or each check whose inputs the working folder holds."""
    top = parser()
    args = top.parse_args(sys.argv[1:] if argv is None else list(argv))
    command = next((name for name in COMMANDS if getattr(args, name) not in (None, False)), None)
    try:
        if command is None:
            return _run_what_the_folder_holds(top, args)
        _check_options(args, command)
        _find_inputs(args, command)
        return RUNNERS[command](args)
    except EXPECTED_ERRORS as exc:
        print(f"peercheck: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("peercheck: stopped", file=sys.stderr)
        return STOPPED


def _run_what_the_folder_holds(top: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    """Run each check whose inputs lie in the working folder under their usual names and return the highest exit
    status, or print the help for a folder without such inputs."""
    extra = [name for name, value in vars(args).items()
             if name not in COMMANDS and name != "template" and value not in (None, False)]
    if extra:
        flags = ", ".join("--" + name.replace("_", "-") for name in extra)
        raise inputs.InputError(f"{flags} needs a command, such as --papers")
    found = venue_folder.read(Path.cwd())
    runs = found.commands()
    if found.unclear:
        names = " and ".join(str(folder) for folder in found.unclear)
        raise inputs.InputError(f"the folders {names} hold PDFs; name the one to check, such as peercheck --papers "
                                f"{found.unclear[0]}")
    if not runs:
        top.print_help()
        print("\nThis folder holds no PDFs, no reviews.csv, and no authors.csv with pc.csv or committee.csv, which "
              "a run without a command checks.")
        return 0
    print(found.describe(), file=sys.stderr)
    status = 0
    for run in runs:
        status = max(status, main(run + _option("--template", args.template)))
        if status == STOPPED:
            break
    return status


def parser() -> argparse.ArgumentParser:
    """Build the parser of the command line, with one command per run."""
    top = argparse.ArgumentParser(prog="peercheck", allow_abbrev=False, add_help=False,
                                  description="Check the submissions, the reviews, and the conflicts of interest of "
                                              "IEEE and ACM venues. Without a command, PeerCheck checks what the "
                                              "working folder holds: a folder of PDFs, reviews.csv, and authors.csv "
                                              "with pc.csv.")
    commands = top.add_argument_group("commands, one per run").add_mutually_exclusive_group()
    commands.add_argument("--papers", type=Path, metavar="FOLDER", help="check the submission PDFs of a folder")
    commands.add_argument("--reviews", type=Path, metavar="FILE", help="check the reviews of a CSV file")
    commands.add_argument("--conflicts", action="store_true",
                          help="find conflicts of interest between the authors and the committee")
    commands.add_argument("--canary", type=Path, metavar="FOLDER",
                          help="insert a fictitious citation into a copy of each PDF of a folder")
    commands.add_argument("--setup", action="store_true",
                          help="download the data of the reference check ahead of its first run")
    commands.add_argument("--gui", action="store_true", help="open the browser interface")

    options = top.add_argument_group("options")
    options.add_argument("--template", metavar="FILE", help="the template of the venue, a copy of "
                         "templates/default.yaml or an example such as icse-2027 (default template.yaml of the "
                         "folder, or else templates/default.yaml)")
    options.add_argument("--out", type=Path, metavar="PATH", help="the CSV report, with the HTML report beside it "
                         "(default papers-report.csv, reviews-report.csv, or conflicts-report.csv), or the folder of "
                         "the marked PDFs of --canary (default marked)")
    options.add_argument("--submissions", type=Path, metavar="FILE",
                         help="submissions file (CSV) with the columns paper and title, for --papers "
                         "(default submissions.csv)")
    options.add_argument("--authors", type=Path, metavar="FILE", help="authors file (CSV) with the columns paper, "
                         "first, last, email, and affiliation, for --papers and --conflicts (default authors.csv)")
    options.add_argument("--pc", type=Path, metavar="FILE", help="committee file (CSV) with the columns first, last, "
                         "email, affiliation, and dblp, for --conflicts (default pc.csv or committee.csv)")
    options.add_argument("--canaries", type=Path, metavar="FILE",
                         help="canary key file, which --canary writes and --reviews reads (default canaries.csv)")
    options.add_argument("--retraction-csv", type=Path, metavar="FILE",
                         help="local Retraction Watch file (CSV) for --setup, in place of its download")
    options.add_argument("--refresh", action="store_true", help="download every file of --setup again")
    # Beside the other options, since argparse lists its own --help under a second heading "options".
    options.add_argument("-h", "--help", action="help", help="show this help and exit")
    options.add_argument("--version", action="version", version=f"PeerCheck {__version__}",
                         help="show the version and exit")
    return top


def _check_options(args: argparse.Namespace, command: str) -> None:
    """Refuse an option that the command does not read, such as --pc beside --papers."""
    wrong = [name for name, value in vars(args).items()
             if name not in COMMANDS and value not in (None, False) and name not in OPTIONS[command]]
    if wrong:
        flags = ", ".join("--" + name.replace("_", "-") for name in wrong)
        raise inputs.InputError(f"{flags} does not work with --{command}")


def _find_inputs(args: argparse.Namespace, command: str) -> None:
    """Fill each option that the command line leaves out with the file of its usual name, such as authors.csv.

    The files beside the input come first: those of the PDF folder, of the folder that holds it, or of the folder of
    the reviews file. The working folder follows. A line names each file."""
    given = getattr(args, command)
    place = given.resolve() if isinstance(given, Path) else Path.cwd()
    # A PDF folder that is the working folder is the folder of the venue, whose files lie in it and not above it.
    beside = [place.parent] if not place.is_dir() else [place] + [place.parent] * (place != Path.cwd())
    folders = [folder for folder in dict.fromkeys([*beside, Path.cwd()]) if folder.is_dir()]
    for option in FINDING_COMMANDS.get(command, ()):
        if getattr(args, option) is not None:
            continue
        found = next((folder / name for folder in folders
                      if (name := venue_folder.named(folder, USUAL_NAMES[option])) is not None), None)
        if found is not None:
            # The path from the working folder is the one that the user would give, and the report names it.
            found = found.relative_to(Path.cwd()) if found.is_relative_to(Path.cwd()) else found
            setattr(args, option, str(found) if option == "template" else found)
            print(f"Found {found}, which the run reads as --{option}.", file=sys.stderr)


def _gui_address() -> tuple[str, int]:
    """Return the address and the port of the page: 127.0.0.1 and a free port, unless the environment sets them.

    The Docker image sets PEERCHECK_GUI_HOST and PEERCHECK_GUI_PORT, since a container must listen on every address of
    a known port."""
    host = os.environ.get("PEERCHECK_GUI_HOST") or "127.0.0.1"
    if host not in gui.LISTEN_ADDRESSES:
        raise inputs.InputError(f"PEERCHECK_GUI_HOST holds {host!r}; choose {', '.join(gui.LISTEN_ADDRESSES)}")
    port = os.environ.get("PEERCHECK_GUI_PORT") or "0"
    if not port.isdecimal() or int(port) > 65535:
        raise inputs.InputError(f"PEERCHECK_GUI_PORT holds {port!r}; choose 0 to 65535, where 0 picks a free port")
    return host, int(port)


def _option(flag: str, value: Path | str | None) -> list[str]:
    return [flag, str(value)] if value else []


def run_papers(args: argparse.Namespace) -> int:
    """Check a folder of submission PDFs and write the report."""
    venue = profiles.load(args.template or profiles.DEFAULT)
    if not args.template:
        print("No template is given. PeerCheck reads the style, the paper size, and the columns from the PDFs and "
              "checks no page limit. A copy of templates/default.yaml, passed with --template, sets the rules of "
              "the venue.", file=sys.stderr)
    off = [key for key in pipeline.PROFILE_KEYS.values() if not venue.runs(key)]
    if off:
        print(f"The template turns off {', '.join(off)}.", file=sys.stderr)
    out = report.csv_path(args.out, "papers-report.csv", args.submissions, args.authors)
    page = out.with_suffix(".html")
    _stop_unless_writable(out, page)
    names = list(pipeline.selected_checks(None, venue))
    left_out = _reference_data(names)
    run = pipeline.run_papers(args.papers, venue, args.submissions, args.authors, checks=names or None,
                              saved=out.with_suffix(SAVED_SUFFIX))
    run.notes += left_out
    # The page comes first, since the CSV file can fail, such as when it is open in Excel.
    report.write_papers_html(page, run)
    report.write_csv(out, report.paper_rows(run))
    flagged = sum(1 for result in run.results if needs_review(result.findings))
    unchecked = sum(1 for result in run.results if failed_checks(result.findings))
    not_run = f", {unchecked:,} with a check that could not run" if unchecked else ""
    papers = f"{len(run.results):,} paper{'s' * (len(run.results) != 1)}"
    print(f"{papers} checked, {flagged:,} need{'s' * (flagged == 1)} review{not_run}. Report: {page} and {out}")
    for note in run.notes:
        print(note, file=sys.stderr)
    for paper_id, name in sorted(run.numbered.items()):
        print(f"{name} holds no paper number; checked as paper {paper_id}", file=sys.stderr)
    for name in run.duplicates:
        print(f"skipped {name}, which repeats a paper number", file=sys.stderr)
    return CHECK_FAILED if run.failed or left_out else 0


def _stop_unless_writable(*files: Path) -> None:
    """Stop before a long run whose report cannot be written, such as into a CSV file that is open in Excel."""
    for path in files:
        present = path.exists()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8"):
                pass
        except OSError as exc:
            raise inputs.InputError(f"the report {path} cannot be written ({exc.strerror or exc}); close the file "
                                    "where a program holds it open, or name another one with --out") from exc
        if not present:
            path.unlink()


def _reference_data(names: list[str]) -> list[str]:
    """Download the data of the reference check before its first run. Where the download fails, take the check out
    of the run and return a note with the reason."""
    if "references" not in names or not reference_setup.missing(tools.cache_dir()):
        return []
    if tools.offline():
        names.remove("references")
        reason = f"its data is not downloaded and {tools.OFFLINE} keeps PeerCheck from downloads"
        return [f"The reference check stayed out of this run, since {reason}."]
    print("The reference check runs for the first time. It downloads a copy of DBLP and the Retraction Watch data, "
          "about 1.2 GB, and builds its database, which takes several minutes.", file=sys.stderr)
    try:
        reference_setup.install_tools(tools.cache_dir())
    except (OSError, ValueError, RuntimeError) as exc:
        names.remove("references")
        reason = f"The reference check stayed out of this run, since its data could not be set up: {exc}."
        return [f"{reason} peercheck --setup tries again."]
    return []


def run_reviews(args: argparse.Namespace) -> int:
    """Run the review checks in their own process, since they load PyTorch and the detector models."""
    options = [*_option("--template", args.template), *_option("--canaries", args.canaries),
               *_option("--out", args.out)]
    # The Hugging Face Hub reads its own switch, with which the detectors load only what the cache holds.
    environment = {**os.environ, "HF_HUB_OFFLINE": "1"} if tools.offline() else None
    # The double dash keeps a file whose name starts with a dash from reading as an option.
    return subprocess.call([sys.executable, "-m", "peercheck.reviews", *options, "--", str(args.reviews)],
                           env=environment)


def run_conflicts(args: argparse.Namespace) -> int:
    """Find conflicts of interest from the authors and committee files and write the report."""
    if not args.authors or not args.pc:
        raise inputs.InputError("--conflicts needs the authors file of --authors and the committee file of --pc")
    venue = profiles.load(args.template or profiles.DEFAULT)
    if not venue.runs("conflicts"):
        raise inputs.InputError("the template turns the conflict check off; remove the # before the key conflicts")
    out = report.csv_path(args.out, "conflicts-report.csv", args.authors, args.pc)
    authors = inputs.read_people(args.authors, with_paper=True)
    committee = inputs.read_people(args.pc, with_paper=False)
    people = list(dict.fromkeys([person for group in authors.values() for person in group] + committee))
    index = _coauthor_index(people)
    print(conflicts.workload(authors, committee), file=sys.stderr)
    options = venue.options("conflicts")
    found = conflicts.find_conflicts(authors, committee, index, options, progress=True)
    rows = conflicts.rows(found)
    page = out.with_suffix(".html")
    total = conflicts.summary(found)
    notes = (conflicts.dblp_notes(authors, committee, index, options) if index is not None
             else ["DBLP was not used, so co-authorship stayed out of the check."])
    report.write_conflicts_html(page, rows, [conflict.reasons for conflict in found], [total, *notes])
    report.write_csv(out, rows)
    print(f"{total} Report: {page} and {out}")
    for note in notes:
        print(note, file=sys.stderr)
    return 0


def _coauthor_index(people: list[Person]) -> dblp.DblpIndex | None:
    """Return the co-author index of the people from the DBLP database, which the first run downloads and builds, or
    None where it cannot."""
    try:
        with dblp_database.Database(reference_setup.dblp_database(tools.cache_dir())) as database:
            return database.index(people)
    except (OSError, tools.ToolError, dblp_database.DatabaseError) as exc:
        print(f"Co-authorship stays out of the check, since the DBLP database could not be set up ({exc}). The next "
              "run of --conflicts tries again.", file=sys.stderr)
        return None


def run_canary(args: argparse.Namespace) -> int:
    """Write a copy of each submission PDF with its hidden citation and update the key file."""
    out, key = args.out or MARKED_FOLDER, args.canaries or CANARY_KEY
    venue = profiles.load(args.template or profiles.DEFAULT)
    count, skipped = canary.mark_folder(args.canary, out, key, venue)
    print(f"{count} PDFs marked in {out}. Key: {key}")
    for name in skipped:
        print(f"skipped {name}", file=sys.stderr)
    return 0


def run_setup(args: argparse.Namespace) -> int:
    """Download the DBLP dump and the Retraction Watch list and build the DBLP database ahead of the first run."""
    for path in reference_setup.install_tools(tools.cache_dir(), args.retraction_csv, args.refresh):
        print(f"installed {path}")
    return 0


def run_gui(args: argparse.Namespace) -> int:
    """Serve the checks as a page in the browser until Ctrl+C."""
    host, port = _gui_address()
    # The page offers the template of the session first, therefore a template that does not load stops here.
    if args.template:
        profiles.load(args.template)
    # A container listens on every address and holds no browser, therefore only a local address opens one.
    return gui.serve(args.template, port, host in gui.LOCAL_NAMES, host)


RUNNERS = {"papers": run_papers, "reviews": run_reviews, "conflicts": run_conflicts, "canary": run_canary,
           "setup": run_setup, "gui": run_gui}
