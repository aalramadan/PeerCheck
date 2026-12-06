"""Near-duplicate paragraphs across the reviews of a venue, found with MinHash LSH.

The check follows the MinHash LSH search of Day (Scientometrics 2022, arXiv:2202.03310), which
found referee comments copied across referee accounts of 19 SAGE journals. Each paragraph of
Review.author_text becomes a set of character shingles of its lowercase words, in any script, kept
as sorted 64-bit hashes. A MinHash LSH index of bands of three rows proposes candidate pairs from
half the threshold, and the exact Jaccard similarity of the two shingle sets decides. The matching
paragraphs form groups, each a paragraph that several reviews share. Each review of a group gets one
finding for it: duplicates.shared-paragraph (INFO) in a group of at least a tenth of all reviews and
at least six, whose paragraph is most likely text of the review form or a template, and
duplicates.near-duplicate (WARNING) in a smaller group, however many copies it holds, with the other
reviews, the matching paragraphs, and the similarity as evidence. A flag asks a person to read the
reviews, since a reviewer may reuse a personal template or two reviewers may quote the same passage
of the paper.

A paragraph is a block of text between blank lines. A list item inside a block starts a paragraph
of its own, and the wrapped lines of a block join into one paragraph.

Options (profile key "duplicates"):

- threshold (0.5): the Jaccard similarity at or above which two paragraphs count as near
  duplicates. Day reports that pairs of referee comments with a Jaccard similarity above 0.5 are
  very rare (Search 2, on sets of sentences). The check applies the same value to shingle sets.
- shingle (5): characters per shingle, the size of Day's MinHash LSH example (Search 3).
- min_chars (150): paragraphs shorter than this many characters are skipped, the length below which
  Day removed comments.
- num_perm (128): MinHash permutations, the default of datasketch, whose rows estimate a similarity
  of 0.5 within about 0.04.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations, pairwise

import numpy as np

from peercheck.dblp import fold
from peercheck.findings import Finding, Severity
from peercheck.models import Person, Review

CHECK = "duplicates.near-duplicate"
SHARED_CHECK = "duplicates.shared-paragraph"
DEFAULTS = {"threshold": 0.5, "shingle": 5, "min_chars": 150, "num_perm": 128}
# Every reviewer sees the review form, so its text stands in a large share of the reviews, while copied text stays
# in a few of them. A paragraph counts as form text from this share of all reviews and this many reviews on.
SHARED_SHARE = 0.1
SHARED_BY = 6
# The other reviews that a finding names.
SHOWN = 10
# With three rows per band, a pair at half the threshold of 0.5 becomes a candidate about half the time.
BAND_ROWS = 3
# A bucket of more paragraphs proposes each member with the first and the next one instead of every pair.
BUCKET_PAIRS = 64
SEED = 1
# Candidate pairs whose signatures are compared at once, which bounds the memory of the comparison.
ESTIMATE_BATCH = 20_000
_BASE = np.uint64(0x100000001B3)
_BLOCK = re.compile(r"\n\s*\n")
_ITEM = re.compile(r"^\s*(?:[-*•●]|\d{1,2}[.)]|\([a-z0-9]{1,3}\))\s+")
_WORD = re.compile(r"[^\W_]+")


@dataclass(frozen=True)
class _Paragraph:
    review: int
    number: int
    text: str


def check_reviews(reviews: list[Review], options: dict) -> dict[str, list[Finding]]:
    """Return one finding on each review for each group of reviews with which it shares a paragraph."""
    settings = {**DEFAULTS, **(options or {})}
    threshold = float(settings["threshold"])
    if not 0 < threshold <= 1:
        raise ValueError(f"duplicates: threshold must lie in (0, 1], not {threshold}")
    items = [
        _Paragraph(r, n, text)
        for r, review in enumerate(reviews)
        for n, text in enumerate(paragraphs(review.author_text), start=1)
        if len(_words(text)) >= int(settings["min_chars"])
    ]
    similar = _similar_pairs(items, threshold, int(settings["shingle"]), int(settings["num_perm"]))
    neighbors: dict[int, list[tuple[int, float]]] = {}
    for (first, second), similarity in similar.items():
        neighbors.setdefault(first, []).append((second, similarity))
        neighbors.setdefault(second, []).append((first, similarity))
    shared: dict[tuple[int, tuple[int, ...]], list[int]] = {}
    for group in _groups(similar):
        owners = {items[i].review for i in group}
        for i in group:
            others = tuple(sorted(owners - {items[i].review}))
            shared.setdefault((items[i].review, others), []).append(i)
    findings: dict[str, list[Finding]] = {review.review_id: [] for review in reviews}
    for (r, others), mine in sorted(shared.items()):
        findings[reviews[r].review_id].append(_finding(reviews, items, r, others, mine, neighbors))
    return findings


def paragraphs(text: str) -> list[str]:
    """Split a review text into paragraphs at blank lines and list items, joining wrapped lines."""
    found = []
    for block in _BLOCK.split(text):
        lines: list[str] = []
        for line in block.splitlines():
            if _ITEM.match(line) and lines:
                found.append(" ".join(lines))
                lines = []
            if line.strip():
                lines.append(line.strip())
        if lines:
            found.append(" ".join(lines))
    return found


def _words(text: str) -> str:
    # Unlike dblp.fold, which keeps ASCII letters only, this keeps the words of every script.
    return " ".join(_WORD.findall(text.casefold()))


def _shingles(text: str, size: int) -> np.ndarray:
    """Return the sorted distinct 64-bit hashes of the character shingles of the lowercase words of a text."""
    codes = np.frombuffer(_words(text).encode("utf-32-le"), dtype=np.uint32).astype(np.uint64)
    width = min(size, len(codes))
    hashes = np.zeros(len(codes) - width + 1, dtype=np.uint64)
    for offset in range(width):
        hashes = hashes * _BASE + codes[offset:offset + len(hashes)]
    # Sorting gives the distinct values of a short array faster than np.unique, which hashes them.
    hashes = np.sort(_mix(hashes))
    return hashes[np.r_[True, hashes[1:] != hashes[:-1]]]


def _mix(values: np.ndarray) -> np.ndarray:
    # The finalizer of SplitMix64 spreads the bits of the polynomial hash evenly for the MinHash.
    values = (values ^ (values >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
    values = (values ^ (values >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
    return values ^ (values >> np.uint64(31))


def _signatures(items: list[_Paragraph], size: int, num_perm: int) -> tuple[np.ndarray, np.ndarray]:
    """Return the MinHash signature of each paragraph, with 32 bits per row, and the size of its shingle set."""
    generator = np.random.default_rng(SEED)
    multipliers = generator.integers(0, 1 << 63, num_perm, dtype=np.uint64) * np.uint64(2) + np.uint64(1)
    offsets = generator.integers(0, 1 << 63, num_perm, dtype=np.uint64)
    signatures = np.empty((len(items), num_perm), dtype=np.uint32)
    sizes = np.empty(len(items), dtype=np.int64)
    for row, item in enumerate(items):
        hashes = _shingles(item.text, size)
        sizes[row] = len(hashes)
        signatures[row] = (multipliers[:, None] * hashes[None, :] + offsets[:, None]).min(axis=1) >> np.uint64(32)
    return signatures, sizes


def _candidates(signatures: np.ndarray, owners: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Return the pairs of paragraphs of two reviews whose signatures agree on every row of at least one band."""
    count = len(signatures)
    found = [np.empty((0, 2), dtype=np.int64)]
    for band in range(max(signatures.shape[1] // BAND_ROWS, 1)):
        key = np.zeros(count, dtype=np.uint64)
        for column in signatures[:, band * BAND_ROWS:(band + 1) * BAND_ROWS].T:
            key = _mix(key * _BASE + column)
        order = np.argsort(key, kind="stable")
        ordered = key[order]
        starts = np.flatnonzero(np.r_[True, ordered[1:] != ordered[:-1]])
        lengths = np.diff(np.r_[starts, count])
        found.append(np.column_stack([order[starts[lengths == 2]], order[starts[lengths == 2] + 1]]))
        for start, length in zip(starts[lengths > 2], lengths[lengths > 2]):
            bucket = order[start:start + length].tolist()
            chosen = (list(combinations(bucket, 2)) if length <= BUCKET_PAIRS
                      else [(bucket[0], other) for other in bucket[1:]] + list(pairwise(bucket[1:])))
            found.append(np.array(chosen, dtype=np.int64))
    pairs = np.sort(np.concatenate(found), axis=1)
    codes = np.unique(pairs[:, 0] * count + pairs[:, 1])
    first, second = codes // count, codes % count
    apart = owners[first] != owners[second]
    return first[apart], second[apart]


def _similar_pairs(items: list[_Paragraph], threshold: float, size: int,
                   num_perm: int) -> dict[tuple[int, int], float]:
    """Return the Jaccard similarity of each pair of paragraphs of two reviews at or above the threshold."""
    if len(items) < 2:
        return {}
    signatures, sizes = _signatures(items, size, num_perm)
    first, second = _candidates(signatures, np.array([item.review for item in items]))
    # Two sets are never more alike than the ratio of their sizes.
    kept = np.minimum(sizes[first], sizes[second]) >= threshold * np.maximum(sizes[first], sizes[second])
    # The signatures estimate the similarity; a pair four standard errors below the threshold is passed over.
    floor = threshold - 4 * math.sqrt(threshold * (1 - threshold) / num_perm)
    for start in range(0, len(first), ESTIMATE_BATCH):
        part = slice(start, start + ESTIMATE_BATCH)
        kept[part] &= (signatures[first[part]] == signatures[second[part]]).mean(axis=1) >= floor

    @lru_cache(maxsize=4096)
    def shingles(index: int) -> np.ndarray:
        return _shingles(items[index].text, size)

    similar = {}
    for key, other in zip(first[kept].tolist(), second[kept].tolist()):
        a, b = shingles(key), shingles(other)
        # LSH only proposes candidates, so the exact Jaccard similarity decides.
        shared = len(np.intersect1d(a, b, assume_unique=True))
        similarity = shared / (len(a) + len(b) - shared)
        if similarity >= threshold:
            similar[(key, other)] = similarity
    return similar


def _groups(similar: dict[tuple[int, int], float]) -> list[list[int]]:
    """Return the paragraphs that the similar pairs connect, one sorted list per group."""
    parent: dict[int, int] = {}

    def root(index: int) -> int:
        parent.setdefault(index, index)
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for first, second in similar:
        parent[root(first)] = root(second)
    groups: dict[int, list[int]] = {}
    for index in sorted(parent):
        groups.setdefault(root(index), []).append(index)
    return list(groups.values())


def _finding(reviews: list[Review], items: list[_Paragraph], r: int, others: tuple[int, ...], mine: list[int],
             neighbors: dict[int, list[tuple[int, float]]]) -> Finding:
    review = reviews[r]
    numbers = sorted({items[i].number for i in mine})
    count = "1 paragraph" if len(numbers) == 1 else f"{len(numbers)} paragraphs"
    names = [reviews[o].review_id for o in others]
    same = sum(1 for o in others if review.reviewer and reviews[o].reviewer
               and _same(review.reviewer, reviews[o].reviewer))
    if len(others) + 1 >= max(SHARED_BY, SHARED_SHARE * len(reviews)):
        more = f" and {len(names) - SHOWN} more" if len(names) > SHOWN else ""
        source = ("all by the same reviewer, likely a template of that reviewer" if same == len(others)
                  else "likely text of the review form or a template")
        return Finding(
            check=SHARED_CHECK,
            severity=Severity.INFO,
            message=f"{count} {'is' if len(numbers) == 1 else 'are'} shared by {len(others) + 1} reviews, {source}",
            evidence=f"paragraph{'' if len(numbers) == 1 else 's'} {', '.join(map(str, numbers))} here, also in "
                     f"reviews {', '.join(names[:SHOWN])}{more}",
        )
    verb = "nearly duplicates" if len(numbers) == 1 else "nearly duplicate"
    if len(others) == 1:
        message = " ".join([f"{count} {verb} text of review {names[0]}", *_where(review, reviews[others[0]])])
    else:
        message = f"{count} {verb} text of reviews {_listed(names)}"
        if same:
            message += ", all by the same reviewer" if same == len(others) else f", {same} by the same reviewer"
    matches = sorted((items[i].number, items[j].review, items[j].number, similarity)
                     for i in mine for j, similarity in neighbors.get(i, []) if items[j].review in others)
    return Finding(
        check=CHECK,
        severity=Severity.WARNING,
        message=message,
        evidence="; ".join(
            f"paragraph {number} here and paragraph {theirs} of review {reviews[o].review_id}, Jaccard {value:.2f}"
            for number, o, theirs, value in matches
        ),
    )


def _listed(names: list[str]) -> str:
    """Return the names joined in a sentence, the first SHOWN of a longer list with a count of the rest."""
    if len(names) > SHOWN:
        return f"{', '.join(names[:SHOWN])}, and {len(names) - SHOWN} more"
    return f"{names[0]} and {names[1]}" if len(names) == 2 else f"{', '.join(names[:-1])}, and {names[-1]}"


def _where(review: Review, other: Review) -> list[str]:
    where = []
    if other.paper_id is not None:
        where.append("on the same paper" if other.paper_id == review.paper_id else f"on paper {other.paper_id}")
    if review.reviewer and other.reviewer:
        where.append("by the same reviewer" if _same(review.reviewer, other.reviewer) else "by another reviewer")
    return where


def _same(a: Person, b: Person) -> bool:
    if a.email and b.email:
        return a.email.strip().lower() == b.email.strip().lower()
    # A name in a non-Latin script folds to nothing, therefore it counts as written.
    return (fold(a.name) or a.name.casefold()) == (fold(b.name) or b.name.casefold())
