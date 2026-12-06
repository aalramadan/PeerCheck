"""CSV files and HTML pages of the paper checks, the review checks, and the conflict check."""

from __future__ import annotations

import csv
import datetime
import html
import re
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING

from peercheck import __version__
from peercheck.findings import Finding, Severity, count, failed_checks, is_failed_check, needs_review
from peercheck.inputs import EXCEL_SUFFIXES
from peercheck.papers.layout import REPORT_COLUMNS

# The pipeline loads every paper check, which the process of the reviews never runs.
if TYPE_CHECKING:
    from peercheck.papers.pipeline import PapersRun

HTML_STYLE = """
:root{--bg:#ffffff;--fg:#1f2328;--muted:#59636e;--line:#d1d9e0;--head:#f6f8fa;--error:#cf222e;--warning:#9a6700;
--info:#59636e;--not-run:#8250df;--clear:#1a7f37;color-scheme:light}
:root[data-theme=dark]{--bg:#0d1117;--fg:#e6edf3;--muted:#9198a1;--line:#3d444d;--head:#151b23;--error:#f85149;
--warning:#d29922;--info:#9198a1;--not-run:#ab7df8;--clear:#3fb950;color-scheme:dark}
body{font-family:system-ui,sans-serif;margin:2rem;color:var(--fg);background:var(--bg)}
h1{font-size:1.4rem;margin:0 0 .3rem}
.meta{color:var(--muted);margin:0 0 1rem}
.run-note{margin:0 0 .6rem;padding-left:.6rem;border-left:3px solid var(--line)}
.triage{display:flex;flex-wrap:wrap;gap:.4rem;margin-bottom:1rem}
.triage button{font:inherit;font-size:.85rem;color:var(--fg);background:var(--head);border:1px solid var(--line);
border-radius:.4rem;padding:.15rem .5rem;cursor:pointer}
.triage button[aria-pressed=true]{outline:2px solid var(--fg)}
.controls{display:flex;flex-wrap:wrap;gap:1rem;align-items:center;margin-bottom:1rem}
input[type=search]{padding:.3rem .5rem;min-width:16rem}
table{border-collapse:collapse;width:100%;font-size:.9rem}
th,td{border:1px solid var(--line);padding:.35rem .5rem;text-align:left;vertical-align:top}
td:not(:last-child){white-space:nowrap}
th{background:var(--head);position:sticky;top:0}
th button{font:inherit;font-weight:600;color:inherit;background:none;border:0;padding:0;cursor:pointer}
th[aria-sort=ascending] button::after{content:" \\25B2"}th[aria-sort=descending] button::after{content:" \\25BC"}
tr.flagged td:first-child{border-left:4px solid var(--error)}
tr.not-run td:first-child{border-left:4px solid var(--not-run)}
tr.clear td:first-child{border-left:4px solid var(--clear)}
ul{margin:.4rem 0;padding-left:1.1rem}
li{margin:.25rem 0}
.badge{display:inline-block;min-width:4.2rem;padding:0 .3rem;border-radius:.6rem;color:#fff;font-size:.75rem;text-align:center}
.error>.badge{background:var(--error)}.warning>.badge{background:var(--warning)}.info>.badge{background:var(--info)}
.not-run>.badge{background:var(--not-run)}
.evidence{color:var(--muted);font-family:ui-monospace,monospace;font-size:.8rem;white-space:pre-wrap;word-break:break-word}
.notes{margin-top:1rem;color:var(--muted)}
"""
HTML_SCRIPT = """
const root = document.documentElement;
root.dataset.theme = localStorage.getItem('peercheck-theme')
  || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
document.getElementById('theme').addEventListener('click', () => {
  root.dataset.theme = root.dataset.theme === 'dark' ? 'light' : 'dark';
  localStorage.setItem('peercheck-theme', root.dataset.theme);
});

const search = document.getElementById('q');
const needsReview = document.getElementById('only');
const notRun = document.getElementById('not-run');
const severity = document.getElementById('sev');
const shown = document.getElementById('shown');
const codeButtons = Array.from(document.querySelectorAll('#triage button'));
const sortButtons = Array.from(document.querySelectorAll('thead button'));
const tbody = document.querySelector('tbody');
// The text of each row is read once, since reading thousands of rows at each keystroke stalls the page.
const rows = Array.from(tbody.rows, element => ({
  element,
  text: element.textContent.toLowerCase(),
  flagged: element.classList.contains('flagged'),
  notRun: element.dataset.notRun !== undefined,
  severities: element.dataset.sev.split(' '),
  codes: element.dataset.codes.split(' '),
}));
const collator = new Intl.Collator('en', {numeric: true, sensitivity: 'base'});
let code = '';
let typing;
let sortColumn = -1;
let ascending = true;

function matches(row, text) {
  if (needsReview.checked && !row.flagged) return false;
  if (notRun.checked && !row.notRun) return false;
  if (severity.value && !row.severities.includes(severity.value)) return false;
  if (code && !row.codes.includes(code)) return false;
  return row.text.includes(text);
}

function applyFilters() {
  const text = search.value.trim().toLowerCase();
  let count = 0;
  for (const row of rows) {
    row.element.hidden = !matches(row, text);
    if (!row.element.hidden) count += 1;
  }
  shown.textContent = `${count.toLocaleString('en-US')} of ${rows.length.toLocaleString('en-US')} rows shown`;
}

function sortKey(cell) {
  const text = (cell.dataset.sort ?? cell.textContent).trim();
  return text !== '' && Number.isFinite(Number(text)) ? Number(text) : text;
}

function compareKeys(a, b) {
  if (typeof a === 'number' && typeof b === 'number') return a - b;
  if (typeof a === 'number') return -1;
  if (typeof b === 'number') return 1;
  return collator.compare(a, b);
}

function sortBy(column) {
  ascending = column === sortColumn ? !ascending : true;
  sortColumn = column;
  const direction = ascending ? 1 : -1;
  const keys = new Map(rows.map(row => [row, sortKey(row.element.cells[column])]));
  // Empty cells stay at the end in both directions, and equal cells keep the order on screen.
  rows.sort((a, b) => (keys.get(a) === '') - (keys.get(b) === '') || direction * compareKeys(keys.get(a), keys.get(b)));
  tbody.append(...rows.map(row => row.element));
  sortButtons.forEach((button, index) => {
    const order = index !== column ? 'none' : ascending ? 'ascending' : 'descending';
    button.parentElement.setAttribute('aria-sort', order);
  });
}

search.addEventListener('input', () => {
  clearTimeout(typing);
  typing = setTimeout(applyFilters, 150);
});
for (const control of [needsReview, notRun, severity]) control.addEventListener('change', applyFilters);
for (const button of codeButtons) {
  button.addEventListener('click', () => {
    code = code === button.dataset.code ? '' : button.dataset.code;
    for (const other of codeButtons) other.setAttribute('aria-pressed', String(other.dataset.code === code));
    applyFilters();
  });
}
sortButtons.forEach((button, index) => button.addEventListener('click', () => sortBy(index)));
"""
# The page leaves out file names and paper titles, which can identify a submission.
HIDDEN_COLUMNS = ("Findings", "Needs Review", "Source File", "Title")
# A text cell that starts with one of these would run as a formula in a spreadsheet program.
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
NUMBER = re.compile(r"[-+]?\d+(?:\.\d+)?")
# Control characters other than the tab and the line breaks, such as U+000E from the text of a PDF.
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
CONFLICT_COLUMNS = ("Rank", "Paper", "PC member", "With", "Kinds", "DBLP")
# The kinds of conflict whose reasons the page marks as errors, while the page asks to confirm the other kinds.
CONFLICT_ERRORS = ("author", "co-author")
# Excel cuts a cell at 32,767 characters; the rest leaves room for the line on the findings left out.
CELL_LIMIT = 32_000
# The class and the badge of a finding on the page, in the order of the list of codes above the table.
FINDING_KINDS = (("error", "error"), ("warning", "warning"), ("info", "info"), ("not-run", "not run"))
SEVERITY_RANK = {Severity.ERROR: 0, Severity.WARNING: 1, Severity.INFO: 2}


def paper_rows(run: PapersRun) -> list[dict]:
    """Return one row per paper of a run with its measurements and findings, and one per listed paper without a PDF."""
    rows = []
    for result in run.results:
        metrics = result.layout.row() if result.layout else {}
        rows.append({"Paper": result.paper.paper_id, **({"Title": result.paper.title} if run.titles else {}),
                     **{name: metrics.get(name) for name in REPORT_COLUMNS},
                     "Errors": count(result.findings, Severity.ERROR),
                     "Warnings": _warnings(result.findings),
                     "Checks Not Run": ", ".join(failed_checks(result.findings)),
                     "Needs Review": "yes" if needs_review(result.findings) else "no",
                     "Findings": findings_text(result.findings)})
    for paper_id in run.missing_pdfs:
        missing = Finding("input.missing-pdf", Severity.WARNING, "the submissions file lists the paper, which has no PDF")
        rows.append({"Paper": paper_id, "Title": run.titles.get(paper_id, ""), "Errors": 0, "Warnings": 1,
                     "Checks Not Run": "", "Needs Review": "yes", "Findings": missing.as_text()})
    return rows


def findings_text(findings: list[Finding]) -> str:
    """Return the findings as the text of one cell, one finding per line with its evidence in brackets.

    A cell beyond the limit of Excel keeps the errors first, then the warnings and the notes, as long as whole
    findings fit, and ends with a line on the number of findings that it leaves out.
    """
    lines = [f.as_text() + (f" [{' '.join(f.evidence.split())}]" if f.evidence else "") for f in findings]
    if sum(len(line) + 1 for line in lines) <= CELL_LIMIT:
        return "\n".join(lines)
    ranked = sorted(zip(lines, findings, strict=True), key=lambda pair: SEVERITY_RANK[pair[1].severity])
    kept, size = [], 0
    for line, _ in ranked:
        size += len(line) + 1
        if size > CELL_LIMIT:
            break
        kept.append(line)
    left_out = len(lines) - len(kept)
    kept.append(f"This cell leaves out {left_out:,} finding{'' if left_out == 1 else 's'}, and the HTML page shows "
                "all of them.")
    return "\n".join(kept)


def csv_path(out: Path | None, default: str, *sources: Path | None) -> Path:
    """Return the path of a CSV report, refusing an Excel name, the name of the page, a folder, and an input file."""
    path = out or Path(default)
    # The page takes the name of the CSV file with .html, therefore a CSV file of that name would replace the page.
    if path.suffix.lower() in (*EXCEL_SUFFIXES, ".html") or path.is_dir():
        raise ValueError(f"--out names the CSV file of the report, such as {default}")
    for source in sources:
        if source is not None and path.resolve() == Path(source).resolve():
            raise ValueError(f"--out {path} would overwrite the input {source}; choose another file")
    return path


def write_csv(out: Path, rows: list[dict]) -> None:
    """Write rows to a CSV file whose header holds every column of the rows, in the order of first use."""
    columns = list(dict.fromkeys(name for row in rows for name in row))
    out.parent.mkdir(parents=True, exist_ok=True)
    # The byte order mark lets Excel open the file as UTF-8.
    with out.open("w", encoding="utf-8-sig", errors="replace", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns or ["No rows"])
        for row in rows:
            writer.writerow([_cell(row.get(name)) for name in columns])


def write_papers_html(out: Path, run: PapersRun) -> None:
    """Write a self-contained HTML page of a paper run for viewing in a browser."""
    columns = ("Paper", "Main Pages", "Reference-only Pages", "Paper Size (pt)", "Errors", "Warnings")
    records = []
    for result in run.results:
        metrics = result.layout.row() if result.layout else {}
        records.append(([result.paper.paper_id, metrics.get("Main Pages"),
                         metrics.get("Reference-only Pages"), metrics.get("Paper Size (height x width, pt)"),
                         count(result.findings, Severity.ERROR), _warnings(result.findings)],
                        result.findings))
    notes = [f"Paper {paper_id} has no PDF." for paper_id in run.missing_pdfs]
    if run.numbered:
        notes.append(f"Numbered {len(run.numbered)} PDF(s) whose names hold no paper number; the messages of the run "
                     "name them.")
    if run.duplicates:
        notes.append(f"Skipped {len(run.duplicates)} PDF(s) that repeat a paper number; the messages of the run name "
                     "them.")
    _write_html(out, "PeerCheck, Papers", columns, records, notes + [f"Checks run: {', '.join(run.checks)}."],
                run.notes)


def write_rows_html(out: Path, title: str, rows: list[dict], findings: dict[str, list[Finding]], key: str,
                    leave_out: tuple[str, ...] = (), notes: list[str] | None = None) -> None:
    """Write a self-contained HTML page of rows with their findings, such as one row per review.

    The columns in leave_out stay in the CSV file but not on the page. The notes follow the table.
    """
    skip = HIDDEN_COLUMNS + leave_out
    columns = tuple(dict.fromkeys(name for row in rows for name in row
                                  if name not in skip and any(r.get(name) not in (None, "") for r in rows)))
    records = [([row.get(name) for name in columns], findings.get(str(row.get(key)), [])) for row in rows]
    _write_html(out, title, columns, records, list(notes or []))


def write_conflicts_html(out: Path, rows: list[dict], reasons: list[tuple[tuple[str, str], ...]],
                         notes: list[str]) -> None:
    """Write a self-contained HTML page of the conflicts, one row per conflict with its reasons as findings.

    reasons holds the kind and the text of each reason of each row, in the order of the rows. The kind, such as
    co-author, gives the code and the severity of its finding. The notes stand above the table."""
    records = []
    for row, found in zip(rows, reasons, strict=True):
        findings = [Finding(f"conflict.{kind.replace(' ', '-')}",
                            Severity.ERROR if kind in CONFLICT_ERRORS else Severity.WARNING, reason)
                    for kind, reason in found]
        records.append(([row.get(name) for name in CONFLICT_COLUMNS], findings))
    _write_html(out, "PeerCheck, Conflicts of interest", CONFLICT_COLUMNS, records, [], notes)


def _write_html(out: Path, title: str, columns, records, notes: list[str], run_notes: tuple | list = ()) -> None:
    rows = "".join(_html_row(cells, findings) for cells, findings in records)
    flagged = sum(1 for _, findings in records if needs_review(findings))
    not_run = sum(1 for _, findings in records if any(map(is_failed_check, findings)))
    header = "".join(f'<th aria-sort="none"><button type="button">{_e(c)}</button></th>' for c in (*columns, "Findings"))
    page = (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{_e(title)}</title>'
            f"<style>{HTML_STYLE}</style></head><body><h1>{_e(title)}</h1>"
            f'<p class="meta">{len(records):,} rows, {flagged:,} need review, {not_run:,} with a check that could not '
            f"run. PeerCheck {__version__}, {datetime.date.today().isoformat()}.</p>"
            + "".join(f'<p class="run-note">{_e(note)}</p>' for note in run_notes)
            + _triage(records)
            + '<div class="controls"><input id="q" type="search" placeholder="Filter rows" aria-label="Filter rows">'
            '<label><input id="only" type="checkbox"> Needs review only</label>'
            '<label><input id="not-run" type="checkbox"> Check not run only</label><select id="sev">'
            '<option value="">All severities</option><option>error</option><option>warning</option>'
            '<option>info</option></select><button id="theme" type="button">Light or dark</button>'
            f'<span id="shown" class="meta" aria-live="polite">{len(records):,} of {len(records):,} rows shown</span>'
            f"</div><table><thead><tr>{header}</tr></thead><tbody>{rows}</tbody></table>"
            + "".join(f'<p class="notes">{_e(note)}</p>' for note in notes)
            + f"<script>{HTML_SCRIPT}</script></body></html>")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8", errors="replace")


def _html_row(cells: list, findings: list[Finding]) -> str:
    items = "".join(_html_finding(f) for f in findings)
    detail = f"<details><summary>{len(findings)} finding(s)</summary><ul>{items}</ul></details>" if findings else ""
    on_row = [f for f in findings if not is_failed_check(f)]
    severities = " ".join(sorted({f.severity.value for f in on_row}))
    codes = " ".join(dict.fromkeys(f.check for f in findings))
    failed = len(on_row) < len(findings)
    state = "flagged" if needs_review(findings) else "not-run" if failed else "clear"
    return (f'<tr class="{state}" data-sev="{severities}" data-codes="{_e(codes)}"{" data-not-run" if failed else ""}>'
            + "".join(f"<td>{_e(c)}</td>" for c in cells) + f'<td data-sort="{len(findings)}">{detail}</td></tr>')


def _html_finding(finding: Finding) -> str:
    kind, badge = FINDING_KINDS[_kind(finding)]
    return (f'<li class="{kind}"><span class="badge">{badge}</span> <code>{_e(finding.check)}</code> '
            f"{_e(finding.message)}{f' (page {finding.page})' if finding.page else ''}"
            f"{f'<div class=evidence>{_e(finding.evidence)}</div>' if finding.evidence else ''}</li>")


def _triage(records) -> str:
    """Return the buttons that show the rows of one finding code, each with its kind and its number of rows."""
    rows_with = Counter(code for _, findings in records for code in {f.check for f in findings})
    kinds = {}
    for _, findings in records:
        for finding in findings:
            kinds[finding.check] = min(kinds.get(finding.check, len(FINDING_KINDS)), _kind(finding))
    if not kinds:
        return ""
    buttons = "".join(
        f'<button type="button" class="{FINDING_KINDS[kinds[code]][0]}" data-code="{_e(code)}" aria-pressed="false">'
        f'<span class="badge">{FINDING_KINDS[kinds[code]][1]}</span> <code>{_e(code)}</code> '
        f"{rows_with[code]:,} row{'' if rows_with[code] == 1 else 's'}</button>"
        for code in sorted(kinds, key=lambda code: (kinds[code], -rows_with[code], code)))
    return f'<div id="triage" class="triage" role="group" aria-label="Show the rows of one finding">{buttons}</div>'


def _kind(finding: Finding) -> int:
    return len(FINDING_KINDS) - 1 if is_failed_check(finding) else SEVERITY_RANK[finding.severity]


def _warnings(findings: list[Finding]) -> int:
    return sum(1 for f in findings if f.severity is Severity.WARNING and not is_failed_check(f))


def _e(value) -> str:
    return "" if value is None else html.escape(str(value))


def _cell(value):
    if value is None:
        return ""
    if not isinstance(value, str):
        return value
    value = CONTROL.sub("", value)
    # An apostrophe before such a text keeps a spreadsheet program from running it as a formula.
    return "'" + value if value.startswith(FORMULA_START) and not NUMBER.fullmatch(value) else value
