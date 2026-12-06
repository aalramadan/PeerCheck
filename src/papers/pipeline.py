"""Runs the paper checks over a folder of submission PDFs and collects one result per paper."""

from __future__ import annotations

import concurrent.futures
import dataclasses
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from peercheck import inputs, tools
from peercheck.findings import Finding, Severity, failed_checks, is_failed_check
from peercheck.models import Paper
from peercheck.papers import (
    accessibility,
    active_content,
    anonymity,
    batch_format,
    density,
    embedded_identity,
    fonts,
    hidden_text,
    images,
    layout,
    line_numbers,
    margins,
    pdf_integrity,
    references,
    saved_results,
    title_match,
    unreadable_text,
    unresolved_references,
)
from peercheck.papers.paper_processes import Failed, PaperProcesses, processors
from peercheck.profile import Profile
from peercheck.progress import Progress

PAPER_CHECKS = ("layout", "anonymity", "hidden-text", "references")
# The template key of each check. A check runs only while its key stands in the template.
PROFILE_KEYS = {"layout": "layout", "anonymity": "anonymity", "hidden-text": "hidden_text",
                "references": "references"}
SINGLE_CHECKS = {"hidden-text": hidden_text.check, "anonymity": anonymity.check}
# Checks that run with one of the checks above and share its switch, under their own code prefix.
COMPANION_CHECKS = {
    "layout": (("pdf", pdf_integrity.check), ("fonts", fonts.check), ("margins", margins.check),
               ("unresolved", unresolved_references.check), ("text", unreadable_text.check),
               ("accessibility", accessibility.check), ("title", title_match.check),
               ("line-numbers", line_numbers.check), ("images", images.check)),
    "anonymity": (("identity", embedded_identity.check),),
    "hidden-text": (("active-content", active_content.check),),
}
# A PDF that cannot open makes every other check fail, and these failures repeat the cause.
UNOPENED = {"pdf.password", "pdf.unreadable"}
# Papers that the checks read at the same time, each in a process of its own.
WORKERS = min(8, processors())
# Seconds that the checks of one paper get before their process ends, since a damaged PDF may never return.
PAPER_SECONDS = 900
# The code prefixes of the checks that compare a paper with the format rules of the template.
FORMAT_CODES = ("layout.", "fonts.", "margins.")
# The fewest papers of a batch for a note on a rule that most papers break or on the papers that are longer than most.
MIN_BATCH = 20
# The findings that show an author on the pages of a paper. A batch in which two thirds of the papers hold one comes
# from a venue whose reviews are not anonymous: of 120 public papers that print their authors, 97 hold one without
# an authors file and all 120 with one.
NAMED_AUTHOR_CODES = {"anonymity.author-revealing-email", "anonymity.possibly-identity-revealing-data",
                      "identity.email"}
NAMED_SHARE = 2 / 3
# The anonymity findings that say nothing about the authors and keep their severity in such a batch.
APART_FROM_AUTHORS = {"anonymity.wrong-template", "anonymity.error", "identity.error"}
# The part of the papers that share the most common length before that length reads as the page limit of the venue,
# and the largest part of the papers that may be longer.
COMMON_LENGTH, LONGER = 0.3, 0.1


@dataclass
class PaperResult:
    """The layout and the findings of one paper."""

    paper: Paper
    layout: layout.Layout | None = None
    findings: list[Finding] = field(default_factory=list)


@dataclass
class PapersRun:
    """The results of all papers of a folder, with the files that matched no paper and the papers with no file."""

    results: list[PaperResult]
    titles: dict[int, str]
    numbered: dict[int, str]
    duplicates: list[str]
    checks: tuple[str, ...]
    missing_pdfs: list[int] = field(default_factory=list)
    # What the run found out about the batch as a whole, such as the format that most papers use.
    notes: list[str] = field(default_factory=list)
    # The checks that could not run on any paper, such as references before the reference data is there.
    failed: list[str] = field(default_factory=list)


class Checked(NamedTuple):
    """What the checks of one paper alone give: its layout, the findings of the format check, the findings of the
    other checks, and its density measures."""

    layout: layout.Layout | None
    format_findings: list[Finding]
    findings: list[Finding]
    density: density.Density | None = None


def selected_checks(requested: list[str] | None, profile: Profile) -> tuple[str, ...]:
    """Return the checks to run: the requested ones, or every check whose key stands in the template."""
    names = requested or list(PAPER_CHECKS)
    unknown = sorted(set(names) - set(PAPER_CHECKS))
    if unknown:
        raise ValueError(f"unknown checks {', '.join(unknown)}; choose from {', '.join(PAPER_CHECKS)}")
    if requested:
        return tuple(names)
    return tuple(name for name in names if profile.runs(PROFILE_KEYS[name]))


def run_papers(pdf_folder: Path, profile: Profile, submissions: Path | None = None, authors: Path | None = None,
               checks: list[str] | None = None, workdir: Path | None = None, saved: Path | None = None) -> PapersRun:
    """Run the selected checks on every PDF of a folder and return the results.

    saved names a file that keeps the results of each paper as the run goes on. A later run with this file checks
    only the PDFs that are new or changed, also after a run that stopped."""
    found = inputs.find_pdfs(pdf_folder, profile)
    titles = inputs.read_submissions(submissions, profile) if submissions else {}
    people = inputs.read_people(authors, with_paper=True) if authors else {}
    if found.numbered and (submissions or authors):
        raise inputs.InputError(_unnumbered(found.numbered))
    papers = [Paper(paper_id, path, titles.get(paper_id, ""), tuple(people.get(paper_id, ())))
              for paper_id, path in sorted(found.papers.items())]
    names = selected_checks(checks, profile)
    kept = saved_results.SavedResults(saved) if saved else saved_results.NoResults()
    # The pool ends before the saved results close, since a paper that finishes meanwhile still saves its result.
    with tempfile.TemporaryDirectory(prefix="peercheck-") as scratch, kept, _pool(len(papers)) as pool:
        folder = workdir or Path(scratch)
        profile, notes = _with_batch_format(profile, papers, names, pool)
        keys = _keys(papers, profile, names) if saved else {}
        results = {paper.paper_id: PaperResult(paper) for paper in papers}
        if submissions:
            for paper_id in set(results) - set(titles):
                results[paper_id].findings.append(
                    Finding("input.not-in-sheet", Severity.WARNING, "PDF has no row in the submissions file"))
        for paper_id in found.numbered:
            results[paper_id].findings.append(Finding(
                "input.numbered", Severity.INFO, "the file name holds no paper number; PeerCheck numbered the PDF"))
        for paper_id in found.repeats:
            results[paper_id].findings.append(Finding(
                "input.repeated-pdf", Severity.WARNING, "another PDF has this paper number and was not checked"))
        progress = Progress("Checking papers", len(papers))
        checked, jobs = {}, {}
        for paper in papers:
            record = kept.get(paper.paper_id, "paper", keys.get("paper", {}).get(paper.paper_id, ""))
            if record is not None:
                checked[paper.paper_id] = _from_record(record)
                progress.advance()
                continue
            jobs[paper.paper_id] = pool.submit(_paper_checks, paper, profile, names, folder)
            jobs[paper.paper_id].add_done_callback(
                lambda job, paper=paper: _keep(job, paper, kept, keys.get("paper", {}), progress))
        for paper_id, job in jobs.items():
            checked[paper_id] = _outcome(job)
        progress.close()
        looked_up = _batch_check("references", references.check_batch, papers, profile, folder, kept,
                                 keys.get("references", {})) if "references" in names else {}
        for paper in papers:
            result, outcome = results[paper.paper_id], checked[paper.paper_id]
            result.layout = outcome.layout
            result.findings = _without_repeats(outcome.format_findings + result.findings + outcome.findings
                                               + looked_up.get(paper.paper_id, []))
        if "layout" in names:
            for paper_id, found_issues in _density({paper_id: outcome.density for paper_id, outcome in checked.items()},
                                                   profile).items():
                results[paper_id].findings.extend(found_issues)
            if profile.format.main_pages is None:
                notes += _longer_than_most(results)
    failed = _failed_on_every_paper(results)
    notes += _named_authors(results, profile) + _misfit_notes(results) + [note for _name, note in failed]
    if "references" in names and "references" not in dict(failed):
        notes += filter(None, [references.offline_note(profile.options("references")),
                               references.waiting_note(looked_up)])
    return PapersRun(list(results.values()), titles, found.numbered, found.duplicates, names,
                     sorted(set(titles) - set(found.papers)), notes, [name for name, _note in failed])


def _unnumbered(numbered: dict[int, str]) -> str:
    """Return the message for PDFs without a paper number beside a file that names the papers by number."""
    names = sorted(numbered.values())
    shown = ", ".join(names[:3]) + (", and others" if len(names) > 3 else "")
    return (f"{len(names)} PDF(s) hold no paper number in their names, such as {shown}. The authors file and the "
            "submissions file name each paper by its number: give each PDF a name with its number, such as "
            "paper12.pdf, or set file_pattern in the template.")


def _with_batch_format(profile: Profile, papers: list[Paper], names: tuple[str, ...],
                       pool: concurrent.futures.Executor) -> tuple[Profile, list[str]]:
    """Return the profile with the format rules that it leaves out read from the batch, and a note on them."""
    wanted = profile.undetected()
    if not wanted or not papers or not {"layout", "anonymity"} & set(names):
        return profile, []
    formats = []
    for job in [pool.submit(batch_format.read, paper.pdf) for paper in batch_format.sample(papers)]:
        try:
            formats.append(job.result())
        except Failed:
            continue
    rules = batch_format.majority(formats, wanted)
    return (profile.with_format(**rules, from_batch=tuple(sorted(rules))),
            [batch_format.describe(rules, wanted, len(formats))])


def _keys(papers: list[Paper], profile: Profile, names: tuple[str, ...]) -> dict[str, dict[int, str]]:
    """Return the key of each paper for each kind of saved result, which changes with the PDF, with the settings
    that the result depends on, and with the version of the checks."""
    code, rules = saved_results.code_digest(), dataclasses.asdict(profile)
    lookups = (profile.options("references"), references.result_basis(profile.options("references")))
    keys: dict[str, dict[int, str]] = {"paper": {}, "references": {}}
    for paper in papers:
        pdf = saved_results.file_digest(paper.pdf)
        keys["paper"][paper.paper_id] = saved_results.digest(code, pdf, paper.title, paper.authors, rules, names)
        keys["references"][paper.paper_id] = saved_results.digest(code, pdf, lookups)
    return keys


def _keep(job: concurrent.futures.Future, paper: Paper, kept, keys: dict[int, str], progress: Progress) -> None:
    """Save the outcome of the checks of one paper as soon as it is there, unless a check could not run."""
    progress.advance()
    if job.cancelled() or job.exception() is not None:
        return
    outcome = Checked(*job.result())
    if not failed_checks(outcome.format_findings + outcome.findings):
        kept.put(paper.paper_id, "paper", keys.get(paper.paper_id, ""), _record(outcome))


def _record(outcome: Checked) -> dict:
    """Return the outcome of the checks of one paper as plain values."""
    return {"layout": None if outcome.layout is None else dataclasses.asdict(outcome.layout),
            "format": [finding.as_record() for finding in outcome.format_findings],
            "findings": [finding.as_record() for finding in outcome.findings],
            "density": None if outcome.density is None else dataclasses.asdict(outcome.density)}


def _from_record(record: dict) -> Checked:
    """Return the outcome that _record wrote."""
    measures = record["layout"]
    if measures is not None:
        measures = {**measures, **{name: None if measures[name] is None else tuple(measures[name])
                                   for name in ("margins", "paper_size")}}
    return Checked(None if measures is None else layout.Layout(**measures),
                   [Finding.from_record(finding) for finding in record["format"]],
                   [Finding.from_record(finding) for finding in record["findings"]],
                   None if record["density"] is None else density.Density(**record["density"]))


def _batch_check(name: str, check, papers: list[Paper], profile: Profile, folder: Path, kept,
                 keys: dict[int, str]) -> dict[int, list[Finding]]:
    """Run a check that takes all papers in one run on the papers without a saved result.

    A failure inside the check never stops the batch: each paper then carries the reason as a check that did not
    run. Such a result is not saved, and neither is one with a lookup that a source left unanswered, therefore the
    next run tries again."""
    results, pending = {}, []
    for paper in papers:
        record = kept.get(paper.paper_id, name, keys.get(paper.paper_id, ""))
        if record is None:
            pending.append(paper)
        else:
            results[paper.paper_id] = [Finding.from_record(finding) for finding in record]
    if not pending:
        return results
    if name == "references":
        print(f"Looking up the references of {len(pending)} papers.", file=sys.stderr)
    try:
        found = check(pending, profile, folder)
    except Exception as exc:  # noqa: BLE001
        reason = str(exc) if isinstance(exc, tools.ToolError) else f"{type(exc).__name__}: {exc}"
        found = {paper.paper_id: [Finding(f"{name}.error", Severity.WARNING, reason)] for paper in pending}
    for paper in pending:
        results[paper.paper_id] = found.get(paper.paper_id, [])
        if not failed_checks(results[paper.paper_id]) and not references.repeats_lookups(results[paper.paper_id]):
            kept.put(paper.paper_id, name, keys.get(paper.paper_id, ""),
                     [finding.as_record() for finding in results[paper.paper_id]])
    return results


class _SameProcess(concurrent.futures.Executor):
    """Runs each job in this process as soon as it comes in."""

    def submit(self, fn, /, *args, **kwargs):
        future: concurrent.futures.Future = concurrent.futures.Future()
        future.set_result(fn(*args, **kwargs))
        return future


def _pool(papers: int) -> concurrent.futures.Executor:
    """Return processes for the checks of several papers, or this process for a single paper."""
    workers = min(WORKERS, papers)
    return PaperProcesses(workers, PAPER_SECONDS) if workers > 1 else _SameProcess()


def _paper_checks(paper: Paper, profile: Profile, names: tuple[str, ...], folder: Path) -> Checked:
    """Run the checks that look at one paper alone."""
    try:
        inspected = layout.inspect(paper, profile) if "layout" in names else layout.LayoutResult(None, [])
    except Exception as exc:  # noqa: BLE001
        failure = Finding("layout.error", Severity.WARNING, f"{type(exc).__name__}: {exc}")
        inspected = layout.LayoutResult(None, [failure])
    findings = []
    for name in (check for check in PAPER_CHECKS if check in names):
        for prefix, companion in COMPANION_CHECKS.get(name, ()):
            findings.extend(_guarded(prefix, companion, paper, profile, folder))
        if name in SINGLE_CHECKS:
            findings.extend(_guarded(name, SINGLE_CHECKS[name], paper, profile, folder))
    try:
        measured = density.measure(paper, inspected.layout) if "layout" in names else None
    except Exception:  # noqa: BLE001
        measured = None
    return Checked(inspected.layout, inspected.findings, findings, measured)


def _outcome(job: concurrent.futures.Future) -> Checked:
    """Return the outcome of the checks of one paper. A paper whose checks end their process or run out of time, as
    on a damaged PDF, goes without them."""
    try:
        return Checked(*job.result())
    except Failed as failure:
        return Checked(None, [Finding("pdf.error", Severity.WARNING, str(failure))], [])


def _without_repeats(findings: list[Finding]) -> list[Finding]:
    """Drop the failures that a PDF which cannot open causes, a second note of a repair, and a second note of a
    script."""
    codes = {f.check for f in findings}
    unopened = codes & UNOPENED
    return [f for f in findings
            if not (unopened and f.check.endswith(".error"))
            and not (f.check == "hidden-text.damaged-pdf" and "pdf.damaged" in codes)
            and not (f.check == "hidden-text.javascript" and "active-content.javascript" in codes)]


def _density(measures: dict[int, density.Density | None], profile: Profile) -> dict[int, list[Finding]]:
    # The density check compares each paper with the whole batch, therefore it runs once every paper is measured.
    try:
        return density.check_batch(measures, profile)
    except Exception as exc:  # noqa: BLE001
        return {paper_id: [Finding("density.error", Severity.WARNING, f"{type(exc).__name__}: {exc}")]
                for paper_id in measures}


def _longer_than_most(results: dict[int, PaperResult]) -> list[str]:
    """Warn on the papers that are longer than most, for a template without a page limit, and return a note.

    Where a venue sets a limit, most papers fill it and few exceed it. A batch without such a common length, such
    as papers of several venues, gets no warning."""
    lengths = {paper_id: result.layout.main_pages for paper_id, result in results.items() if result.layout}
    if len(lengths) < MIN_BATCH:
        return []
    common, count = Counter(lengths.values()).most_common(1)[0]
    longer = [paper_id for paper_id, pages in lengths.items() if pages > common]
    if count < COMMON_LENGTH * len(lengths) or len(longer) > LONGER * len(lengths) or not longer:
        return []
    for paper_id in longer:
        results[paper_id].findings.append(Finding(
            "layout.longer-than-most", Severity.WARNING,
            f"{lengths[paper_id]} pages of main text, while {count} of the {len(lengths)} papers have {common} and "
            f"{len(longer)} have more"))
    note = (f"The template sets no page limit. {count} of the {len(lengths)} papers have {common} pages of main "
            f"text, and the {len(longer)} longer ones carry a warning. Set main_pages in a template to check the "
            "limit of the venue.")
    return [note]


def _named_authors(results: dict[int, PaperResult], profile: Profile) -> list[str]:
    """Give one note per paper in place of the anonymity findings of a batch in which most papers name their
    authors, with a note of the run.

    The setting required of the anonymity check decides in place of the batch: true keeps every finding and false
    gives the notes."""
    required = profile.options("anonymity").get("required")
    named = sum(1 for result in results.values() if any(f.check in NAMED_AUTHOR_CODES for f in result.findings))
    from_batch = required is None and len(results) >= MIN_BATCH and named >= NAMED_SHARE * len(results)
    if required or not (from_batch or required is False):
        return []
    for result in results.values():
        places = [f for f in result.findings
                  if f.check.startswith(("anonymity.", "identity.")) and f.check not in APART_FROM_AUTHORS]
        if places:
            count = f"{len(places)} place{'s' if len(places) > 1 else ''}"
            result.findings = [f for f in result.findings if f not in places] + [Finding(
                "anonymity.not-anonymous", Severity.INFO,
                f"The anonymity check found {count} that may name the authors, which this report leaves out")]
    if not from_batch:
        return []
    note = (f"{named} of the {len(results)} papers name their authors. PeerCheck therefore reads the reviews of "
            "this venue as not anonymous and gives one note per paper in place of the findings of the anonymity "
            "check. The line required: true under anonymity in a template keeps them as errors and warnings.")
    return [note]


def _misfit_notes(results: dict[int, PaperResult]) -> list[str]:
    """Return a note for each format rule that more than half of the papers break, which suggests that the
    template states a rule of another venue."""
    if len(results) < MIN_BATCH:
        return []
    papers = Counter(code for result in results.values()
                     for code in {f.check for f in result.findings
                                  if f.severity is Severity.ERROR and f.check.startswith(FORMAT_CODES)})
    advice = "A rule that most papers break suggests that the template does not fit this batch."
    return [f"{code} is an error for {count} of the {len(results)} papers. {advice}"
            for code, count in sorted(papers.items()) if count > len(results) / 2]


def _failed_on_every_paper(results: dict[int, PaperResult]) -> list[tuple[str, str]]:
    """Return each check that could not run on any paper, with a note that gives the reason of the first paper."""
    failed = []
    names = Counter(name for result in results.values() for name in failed_checks(result.findings))
    for name, count in names.items():
        if count == len(results):
            reason = next(f.message for result in results.values() for f in result.findings
                          if is_failed_check(f) and f.check.startswith(name))
            failed.append((name, f"The check {name} did not run on any paper: {reason}"))
    return failed


def _guarded(name: str, check, paper: Paper, profile: Profile, workdir: Path) -> list[Finding]:
    # A failure inside one check of one paper must never stop the batch.
    try:
        return check(paper, profile, workdir)
    except Exception as exc:  # noqa: BLE001
        return [Finding(f"{name}.error", Severity.WARNING, f"{type(exc).__name__}: {exc}")]
