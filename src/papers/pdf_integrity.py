"""Encryption, permissions, and damaged structure of a submission PDF, found with PyMuPDF."""

from __future__ import annotations

from pathlib import Path

import pymupdf

from peercheck.findings import Finding, Severity
from peercheck.models import Paper
from peercheck.profile import Profile

# Permission bits with the same meaning in every revision of the standard security handler.
PERMISSIONS = (
    (pymupdf.PDF_PERM_PRINT, "printing"),
    (pymupdf.PDF_PERM_MODIFY, "editing"),
    (pymupdf.PDF_PERM_COPY, "copying text"),
    (pymupdf.PDF_PERM_ANNOTATE, "adding comments"),
)
# Reviewers print, quote, and annotate a paper; a ban on editing alone never reaches them.
REVIEWER_PERMISSIONS = pymupdf.PDF_PERM_PRINT | pymupdf.PDF_PERM_COPY | pymupdf.PDF_PERM_ANNOTATE


def check(paper: Paper, profile: Profile, workdir: Path) -> list[Finding]:
    """Return an error for a PDF that needs a password or does not open, and notes on its permissions and structure."""
    try:
        data = Path(paper.pdf).read_bytes()
    except OSError as exc:
        return [_unreadable(f"The PDF cannot be read ({exc.strerror or type(exc).__name__}).")]
    if not data:
        return [_unreadable("The PDF file is empty.")]
    # MuPDF reads the bytes, which keeps the path of the file out of its messages.
    try:
        document = pymupdf.open(stream=data, filetype="pdf")
    except (RuntimeError, pymupdf.mupdf.FzErrorBase):
        return [_unreadable("The file does not open as a PDF, even after repair.")]
    with document:
        if document.needs_pass:
            return [Finding("pdf.password", Severity.ERROR,
                            "The PDF needs a password to open, so no other check can read it.")]
        if not document.page_count:
            return [_unreadable("The PDF opens without a readable page.")]
        findings = _encryption(document)
        # Only a repair counts, since the syntax notes of qpdf also flag benign PDFs, such as unsorted name trees.
        if document.is_repaired:
            findings.append(Finding("pdf.damaged", Severity.INFO,
                                    "The PDF structure is damaged: MuPDF had to repair it on opening."))
    return findings


def _encryption(document: pymupdf.Document) -> list[Finding]:
    """Return a warning for restrictions that reviewers notice, or info for a PDF that is encrypted without them."""
    if not (document.metadata or {}).get("encryption"):
        return []
    granted = document.permissions
    denied = [name for bit, name in PERMISSIONS if not granted & bit]
    if REVIEWER_PERMISSIONS & ~granted:
        return [Finding("pdf.permissions", Severity.WARNING, f"An owner password of the PDF forbids {_join(denied)}.")]
    forbids = f" and forbids {_join(denied)}" if denied else ""
    return [Finding("pdf.encrypted", Severity.INFO, f"The PDF is encrypted but opens without a password{forbids}.")]


def _unreadable(message: str) -> Finding:
    return Finding("pdf.unreadable", Severity.ERROR, message)


def _join(items: list[str]) -> str:
    if len(items) < 3:
        return " and ".join(items)
    return f"{', '.join(items[:-1])}, and {items[-1]}"
