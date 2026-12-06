"""Findings that every check reports, each with a severity to sort by."""

from __future__ import annotations

import enum
from dataclasses import dataclass

# The most characters of the text that a finding shows as its evidence.
EVIDENCE_LIMIT = 120
# The end of the code of a finding that reports a check that could not run, such as layout.error.
FAILED_CHECK = ".error"


class Severity(enum.Enum):
    """How much a finding matters for the decision on a paper or a review."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


@dataclass(frozen=True)
class Finding:
    """One result of one check for one paper or one review."""

    check: str
    severity: Severity
    message: str
    page: int | None = None
    evidence: str = ""

    def __post_init__(self) -> None:
        # The text of a PDF may hold a half of a character, which no report file could take.
        object.__setattr__(self, "message", whole_characters(self.message))
        object.__setattr__(self, "evidence", whole_characters(self.evidence))

    def as_text(self) -> str:
        """Return the finding as one line for a report cell, such as ERROR layout.pages: 12 main pages (page 12)."""
        where = f" (page {self.page})" if self.page else ""
        return f"{self.severity.value.upper()} {self.check}: {self.message}{where}"

    def as_record(self) -> dict:
        """Return the finding as plain values, for a file of saved results."""
        return {"check": self.check, "severity": self.severity.value, "message": self.message, "page": self.page,
                "evidence": self.evidence}

    @classmethod
    def from_record(cls, record: dict) -> Finding:
        """Return the finding that as_record wrote."""
        return cls(record["check"], Severity(record["severity"]), record["message"], record.get("page"),
                   record.get("evidence", ""))


def whole_characters(text: str) -> str:
    """Return a text that UTF-8 can hold: the two halves of a character joined and a lone half replaced."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return text


def excerpt(text: str, limit: int = EVIDENCE_LIMIT) -> str:
    """Return a text on one line for the evidence of a finding, cut with an ellipsis at the limit."""
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def is_failed_check(finding: Finding) -> bool:
    """Return True if the finding says that a check could not run, which says nothing about the paper itself."""
    return finding.check.endswith(FAILED_CHECK)


def failed_checks(findings: list[Finding]) -> list[str]:
    """Return the names of the checks that could not run, such as references, each once and in order."""
    names = [f.check.removesuffix(FAILED_CHECK) for f in findings if is_failed_check(f)]
    return list(dict.fromkeys(names))


def needs_review(findings: list[Finding]) -> bool:
    """Return True if any finding about the paper or the review itself is an error or a warning."""
    return any(f.severity is not Severity.INFO and not is_failed_check(f) for f in findings)


def count(findings: list[Finding], severity: Severity) -> int:
    """Return the number of findings of one severity."""
    return sum(1 for f in findings if f.severity is severity)
