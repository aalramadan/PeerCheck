"""Command line of the review checks, run as python -m peercheck.reviews or through peercheck --reviews.

The review checks load PyTorch and the detector models, therefore they run in their own process. CoCoDet and
EditLens label each review, and the report gives the result of each detector on its own. A CoCoDet label AI marks
the review for a closer look. An EditLens label is a second opinion beside it and marks no review. The verdicts stay
in a file beside the report, so that a later run labels only new or changed reviews. A run of the page whose report
lasts only as long as the page keeps them in a file of the cache instead, which holds digests and verdicts only and
keeps the verdicts of every run. The canary, near-duplicate, citation, and short-review checks need no model.
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path

from peercheck import canary, dblp, dblp_database, inputs, report, tools
from peercheck import profile as profiles
from peercheck.findings import Finding, Severity, needs_review
from peercheck.models import Review
from peercheck.papers import reference_setup
from peercheck.papers.saved_results import SavedResults
from peercheck.reviews import citations, duplicates, labeling, short_reviews

DETECTORS = tuple(labeling.MODULES)
# The file of the saved verdicts takes the name of the report with this ending, as that of the papers command does.
SAVED_SUFFIX = ".resume.jsonl"
# The variable with which the page asks for the lasting file of saved verdicts in the cache.
LASTING_VERDICTS = "PEERCHECK_LASTING_VERDICTS"
CHECKS = {"duplicates": duplicates, "citations": citations, "short_reviews": short_reviews}
CAUTION = ("CoCoDet and EditLens give leads, not verdicts. The CoCoDet model card states that it \"should not be "
           "used as the sole arbiter of academic misconduct\". The Open Pangram release states that EditLens "
           "\"should NOT be used to enforce any sort of AI usage policy in an educational or professional setting\".")
CANARY_STATES = (("canary.hit", "hit"), ("canary.untested", "untested"), ("canary.no-key", "no key"))
# The page of the reviews keeps the labels and scores of the detectors; their details stay in the CSV file.
DETAIL_COLUMNS = ("CoCoDet Detail", "Content Sources", "Style Sources", "CoCoDet Notes", "EditLens Notes")
# Review forms name the two common scores differently.
OVERALL_NAMES = ("overall evaluation", "overall merit", "overall recommendation", "recommendation", "rating", "overall")
CONFIDENCE_NAMES = ("reviewer's confidence", "reviewer expertise", "confidence")
# The columns of each detector, which stay empty for the reviews that it did not label.
DETECTOR_COLUMNS = {
    "cocodet": ("CoCoDet Verdict", "CoCoDet Detail", "CoCoDet P(AI)", "Content Sources", "Style Sources",
                "CoCoDet Notes"),
    "editlens": ("EditLens Label", "EditLens Score", "EditLens Notes"),
}


def main(argv: list[str] | None = None) -> int:
    """Run the review checks."""
    args = parser().parse_args(argv)
    try:
        return run(args)
    except (inputs.InputError, profiles.ProfileError, tools.ToolError, OSError, ValueError) as exc:
        print(f"peercheck: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        # The command that started this process prints the message of the stop.
        return 128 + signal.SIGINT


def parser() -> argparse.ArgumentParser:
    """Build the parser of the review command line."""
    top = argparse.ArgumentParser(prog="peercheck --reviews",
                                  description="Check the reviews of a CSV file.")
    top.add_argument("file", help="CSV file of the reviews")
    top.add_argument("--template", help="the template of the venue, with the settings of the review checks")
    top.add_argument("--canaries", type=Path, help="key file of peercheck --canary, to find reviews that contain the "
                                                   "citation hidden in their paper")
    top.add_argument("--out", type=Path, help="CSV report, with the HTML report beside it (default reviews-report.csv)")
    return top


def run(args: argparse.Namespace) -> int:
    """Check every review of a CSV file and write the report."""
    out = report.csv_path(args.out, "reviews-report.csv", Path(args.file), args.canaries)
    venue = profiles.load(args.template or profiles.DEFAULT)
    detectors = tuple(name for name in DETECTORS if _runs(venue, name))
    checks = tuple(name for name in CHECKS if _runs(venue, name))
    off = [name for name in (*DETECTORS, *CHECKS) if not _runs(venue, name)]
    if args.canaries and not _runs(venue, "canary"):
        off.append("canary")
    if off:
        print(f"The template turns off {', '.join(off)}.", file=sys.stderr)
    key = canary.read_key(args.canaries) if args.canaries and _runs(venue, "canary") else None
    reviews, found = _unique_ids(inputs.read_reviews(Path(args.file)))
    print(f"Read {len(reviews):,} reviews from {Path(args.file).name}.", file=sys.stderr)
    rows = {r.review_id: _row(r, detectors) for r in reviews}
    lasting = bool(os.environ.get(LASTING_VERDICTS))
    # The saved verdicts are rewritten without those of removed reviews only after the report is written.
    with SavedResults(lasting_verdicts() if lasting else out.with_suffix(SAVED_SUFFIX), keep_all=lasting) as saved:
        verdicts, skipped = labeling.label_reviews([r.author_text for r in reviews], detectors, saved)
        _write_report(args, out, venue, reviews, rows, found, verdicts, skipped, key, checks)
    return 0


def lasting_verdicts() -> Path:
    """Return the file of the cache that keeps the verdicts of the page runs whose report does not last."""
    return tools.cache_dir() / "review-verdicts.jsonl"


def _write_report(args: argparse.Namespace, out: Path, venue, reviews: list[Review], rows: dict[str, dict],
                  found: dict[str, list[Finding]], verdicts: dict[str, list], skipped: list[str], key, checks) -> None:
    """Add the verdicts of the detectors and the findings of the other checks to the rows and write the report."""
    for index, review in enumerate(reviews):
        verdict = verdicts["cocodet"][index] if "cocodet" in verdicts else None
        lens = verdicts["editlens"][index] if "editlens" in verdicts else None
        rows[review.review_id].update(_detector_columns(verdict, lens))
        found[review.review_id].extend(_detector_findings(verdict, lens))
    canaries = []
    if key is not None:
        for review_id, items in canary.check_reviews(reviews, key, _options(venue, "canary")).items():
            found[review_id].extend(items)
            rows[review_id]["Canary"] = _canary_state(items)
        canaries.append(f"Canary key: {args.canaries}, which holds {_key_coverage(reviews, key)} reviewed papers.")
    pages = {"pages": venue.format.main_pages} if venue and venue.format.main_pages else {}
    panel: list[str] = []
    for name in checks:
        options = _options(venue, name)
        if name == "citations":
            index, panel = _panel_index(reviews)
            options = {**pages, **options, **({"dblp_index": index} if index else {})}
        for review_id, items in CHECKS[name].check_reviews(reviews, options).items():
            found[review_id].extend(items)
    for review in reviews:
        rows[review.review_id]["Needs Review"] = "yes" if needs_review(found[review.review_id]) else "no"
        rows[review.review_id]["Findings"] = report.findings_text(found[review.review_id])
    notes = [*skipped, f"Detectors: {', '.join(verdicts) or 'none'}.", f"Checks: {', '.join(checks) or 'none'}.",
             *panel, *canaries, CAUTION]
    # The page comes first, since the CSV file can fail, such as when it is open in Excel.
    page = out.with_suffix(".html")
    report.write_rows_html(page, "PeerCheck, Reviews", list(rows.values()), found, "Review ID", DETAIL_COLUMNS, notes)
    report.write_csv(out, list(rows.values()))
    flagged = sum(1 for items in found.values() if needs_review(items))
    checked = f"{len(reviews)} review{'s' * (len(reviews) != 1)}"
    print(f"{checked} checked, {flagged} need{'s' * (flagged == 1)} review. Report: {page} and {out}")


def _unique_ids(reviews: list[Review]) -> tuple[list[Review], dict[str, list[Finding]]]:
    """Number each repeat of a review ID from #2; return the reviews and a note on each review that shares an ID."""
    counts = Counter(review.review_id for review in reviews)
    notes = {review_id: f"{count} reviews share the ID {review_id}; the report numbers the repeats from #2"
             for review_id, count in counts.items() if count > 1}
    for note in notes.values():
        print(f"peercheck: {note}", file=sys.stderr)
    taken = set(counts)
    numbers: Counter[str] = Counter()
    unique: list[Review] = []
    found: dict[str, list[Finding]] = {}
    for review in reviews:
        original = review_id = review.review_id
        numbers[original] += 1
        if numbers[original] > 1:
            while f"{original}#{numbers[original]}" in taken:
                numbers[original] += 1
            review_id = f"{original}#{numbers[original]}"
            taken.add(review_id)
        unique.append(replace(review, review_id=review_id))
        found[review_id] = [Finding("input.repeated-id", Severity.INFO, notes[original])] if original in notes else []
    return unique, found


def _key_coverage(reviews: list[Review], key: dict[int, str]) -> str:
    papers = {review.paper_id for review in reviews if review.paper_id is not None}
    covered = papers & set(key)
    if not covered:
        print("peercheck: the canary key holds none of the reviewed papers; check that the key belongs to "
              "these reviews", file=sys.stderr)
    return f"{len(covered)} of {len(papers)}"


def _panel_index(reviews: list[Review]) -> tuple[dblp.DblpIndex | None, list[str]]:
    """Return the works of the reviewers from the DBLP database, which the first run downloads and builds, and a
    note on how many reviewers DBLP knows. The index lets the citation check match requests with these works."""
    people = citations.reviewers(reviews)
    if not people:
        return None, []
    try:
        with dblp_database.Database(reference_setup.dblp_database(tools.cache_dir())) as database:
            index = database.index(people)
    except (OSError, tools.ToolError, dblp_database.DatabaseError) as exc:
        note = f"Self-citation requests were not checked, since the DBLP database could not be set up ({exc})."
        print(note, file=sys.stderr)
        return None, [note]
    known, total = citations.known_reviewers(reviews, index)
    note = f"Self-citation requests were checked for the {known} of {total} reviewers that DBLP knows by name."
    if known < total:
        print(note, file=sys.stderr)
    return index, [note]


def _row(review: Review, detectors: tuple[str, ...] = ()) -> dict[str, object]:
    row = {"Source File": review.source, "Submission": review.paper_id, "Review ID": review.review_id,
           "Title": review.title, "Overall Evaluation": _score(review, OVERALL_NAMES),
           "Reviewer's Confidence": _score(review, CONFIDENCE_NAMES),
           "Words for Authors": short_reviews.count_words(review.author_text)}
    return row | {column: None for name in detectors for column in DETECTOR_COLUMNS[name]}


def _score(review: Review, names: tuple[str, ...]) -> str | None:
    """Return the first score of the review under one of the names, in any case."""
    scores = {name.strip().lower(): value for name, value in review.scores.items()}
    return next((scores[name] for name in names if scores.get(name)), None)


def _detector_columns(verdict, lens) -> dict[str, object]:
    columns: dict[str, object] = {}
    if verdict is not None:
        columns.update({"CoCoDet Verdict": verdict.label.upper(), "CoCoDet Detail": verdict.fine_name,
                        "CoCoDet P(AI)": verdict.probabilities.get("ai"),
                        "Content Sources": ", ".join(verdict.content_sources),
                        "Style Sources": ", ".join(verdict.style_sources), "CoCoDet Notes": "; ".join(verdict.notes)})
    if lens is not None:
        columns.update({"EditLens Label": lens.label.upper(), "EditLens Score": lens.score,
                        "EditLens Notes": "; ".join(lens.notes)})
    return columns


# The words of each EditLens label other than Human in a finding.
EDITLENS_LABELS = {"ai": "AI-generated", "ai-edited": "AI-edited"}


def _detector_findings(verdict, lens) -> list[Finding]:
    """Report the result of each detector on its own: a CoCoDet label AI marks the review for a closer look, and an
    EditLens label other than Human becomes a note beside it."""
    found = []
    if verdict is not None and verdict.label == "ai":
        found.append(Finding("cocodet.ai", Severity.WARNING, "CoCoDet labels the review as AI-generated",
                             evidence=f"CoCoDet P(AI) {verdict.probabilities.get('ai')}"))
    # EditLens labels most reviews that AI polished as AI-edited, therefore its label marks no review.
    if lens is not None and lens.label in EDITLENS_LABELS:
        found.append(Finding(f"editlens.{lens.label}", Severity.INFO,
                             f"EditLens labels the review as {EDITLENS_LABELS[lens.label]}",
                             evidence=f"EditLens score {lens.score:.4f}"))
    return found


def _canary_state(items: list[Finding]) -> str:
    codes = {f.check for f in items}
    return next((state for code, state in CANARY_STATES if code in codes), "no")


def _options(venue, check: str) -> dict:
    return venue.options(check) if venue else {}


def _runs(venue, check: str) -> bool:
    return venue.runs(check) if venue else True
