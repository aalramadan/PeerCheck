"""Reviews of one or two sentences, which the reviewer rules of EMNLP 2025 flag when they give no constructive
feedback, as those of CVPR 2026 flag unreasonably short reviews. A review with fewer sentences of three or more words
for the authors than min_sentences (template key "short_reviews", default 3) gets short_reviews.few-sentences (INFO)."""

from __future__ import annotations

import re

from peercheck.findings import Finding, Severity
from peercheck.models import Review

CHECK = "short_reviews.few-sentences"
DEFAULTS = {"min_sentences": 3}
# The fewest words of a sentence, so that form answers such as "None." or "N/A" count as none.
MIN_WORDS = 3
# The fewest characters of a sentence in a script that writes no spaces between its words.
MIN_UNSPACED = 4
# An abbreviation such as e.g. may count as an end, which only makes a review look longer.
_END = re.compile(r"[.!?]+[\"”’')\]]*(?=\s|$)|[。！？।॥]+|\n+")
_WORD = re.compile(r"\w+")
_UNSPACED = re.compile(rf"[぀-ヿ㐀-鿿豈-﫿฀-๿]{{{MIN_UNSPACED},}}")


def check_reviews(reviews: list[Review], options: dict) -> dict[str, list[Finding]]:
    """Return a note on each review whose text for the authors holds fewer sentences than min_sentences."""
    least = int({**DEFAULTS, **(options or {})}["min_sentences"])
    findings: dict[str, list[Finding]] = {review.review_id: [] for review in reviews}
    for review in reviews:
        count = sentences(review.author_text)
        if count < least:
            if count:
                size = f"{count} sentence{'' if count == 1 else 's'}"
            else:
                size = "no full sentence" if _WORD.search(review.author_text) else "no text"
            findings[review.review_id].append(Finding(CHECK, Severity.INFO, f"The review has {size} for the authors"))
    return findings


def count_words(text: str) -> int:
    """Count the words of a text as count_words of scripts/preprocess.py in EditLens does."""
    return len(re.findall(r"\b\w+\b", text))


def sentences(text: str) -> int:
    """Count the sentences and the list items of three or more words, each a run of words up to a full stop or a
    line break."""
    return sum(1 for part in _END.split(text) if len(_WORD.findall(part)) >= MIN_WORDS or _UNSPACED.search(part))
