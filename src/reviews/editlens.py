"""EditLens, the detector of AI writing that Pangram Labs released as Open Pangram, for PeerCheck.

EditLens (Thai et al., ICLR 2026, arXiv 2510.03154) scores how much of a text an AI wrote or edited, from 0 for
human writing to 1 for AI writing. PeerCheck runs the RoBERTa-large model of the release, a full model that reads up
to 512 tokens and sorts a text into four buckets. The other model of the release adapts the gated Llama 3.2 base
model and stays out. As in scripts/inference.py of github.com/pangramlabs/EditLens, the text is lowercased with its
white space collapsed, and the score is the expected bucket divided by three. A review is read in its first 512 tokens
only, as the thresholds were calibrated. A score below 0.0971 reads as Human, a score of 0.997 or more as AI, and a
score between them as AI-Edited. Each threshold maximizes the F1 score on the released validation split (data/val.csv
at commit 05a588f), the calibration of the release post. With these thresholds, none of the 6,309 human texts of the
five released test sets reads as AI.

On peer reviews, EditLens gives most reviews that AI wrote or polished a score between the two thresholds, which
reads as AI-Edited. PeerCheck therefore reports the EditLens label beside the label of CoCoDet as a second opinion.
The Benchmark section of README.md gives the labels of the two detectors on a test set of reviews.

The weights come from a pinned revision on Hugging Face into its cache. They are gated under CC BY-NC-SA 4.0, for
non-commercial use only, and each user accepts the terms on Hugging Face and logs in once with hf auth login. The
release post states that the models "should NOT be used to enforce any sort of AI usage policy in an educational
or professional setting", therefore an EditLens label is only a note in the report.
"""

from __future__ import annotations

import inspect
import re
from dataclasses import dataclass
from pathlib import Path

import torch
from huggingface_hub import get_token, snapshot_download
from huggingface_hub.errors import GatedRepoError, LocalEntryNotFoundError
from transformers import AutoModelForSequenceClassification, AutoTokenizer

from peercheck.papers.saved_results import digest
from peercheck.reviews.cocodet import batches
from peercheck.reviews.short_reviews import count_words

MODEL_REPO = "pangram/editlens_roberta-large"
MODEL_REVISION = "f93e1ace74528cfb48f337ab2fe946fb71a728cb"
# A review is read in its first MAX_TOKENS only. Four windows of 512 tokens flagged 5 more of 1,014 human reviews than
# one window did on the benchmark.
MAX_TOKENS = 512
BATCH_SIZE = 8
HUMAN_BELOW = 0.0971
AI_FROM = 0.997
# The training data of EditLens keeps texts of 75 words or more (configs/roberta.yaml, min_words).
MIN_WORDS = 75
GATED = (f"EditLens is gated. Accept its terms at https://huggingface.co/{MODEL_REPO} while logged in, then run "
         "hf auth login on this machine, or comment out the key editlens in the template.")
NO_TOKEN = ("No Hugging Face token is set, which the gated EditLens model needs. The README describes EditLens "
            "access.")


class ModelError(RuntimeError):
    """The EditLens weights are gated or could not load."""


@dataclass(frozen=True)
class Verdict:
    """The EditLens label of one review (human, ai-edited, or ai) with its score from 0 to 1."""

    label: str
    score: float
    notes: tuple[str, ...] = ()


def verdict_key() -> str:
    """Return the key of a saved verdict, which names the model, the reading settings, the thresholds, and a digest of
    the label rule, so that a verdict of other settings is labeled again."""
    return (f"{MODEL_REPO}@{MODEL_REVISION}, {MAX_TOKENS} tokens, human below {HUMAN_BELOW}, AI from {AI_FROM}, "
            f"rule {digest(inspect.getsource(_verdict), MIN_WORDS)}")


def has_token() -> bool:
    """Return whether a Hugging Face token is set, through HF_TOKEN or a saved login, which the gated model needs."""
    return bool(get_token())


def prepare() -> None:
    """Download the model, so that a missing token or access shows before any review is labeled."""
    if cached_files() is None and not has_token():
        raise ModelError(NO_TOKEN)
    files()


def cached_files() -> Path | None:
    """Return the folder of the model at the pinned revision in the cache, which needs no token, or None."""
    try:
        return Path(snapshot_download(MODEL_REPO, revision=MODEL_REVISION, local_files_only=True))
    except LocalEntryNotFoundError:
        return None


def files() -> Path:
    """Return the folder of the model at the pinned revision, from the cache or else from a download."""
    folder = cached_files()
    if folder is not None:
        return folder
    try:
        return Path(snapshot_download(MODEL_REPO, revision=MODEL_REVISION))
    except GatedRepoError as exc:
        raise ModelError(GATED) from exc


class Detector:
    """A loaded EditLens model that labels review texts."""

    def __init__(self, device: str | None = None) -> None:
        self.device = torch.device(device or ("cuda" if torch.cuda.is_available() else "cpu"))
        folder = files()
        self.tokenizer = AutoTokenizer.from_pretrained(folder)
        self.model = AutoModelForSequenceClassification.from_pretrained(folder)
        self.model.to(self.device).eval()

    def label(self, texts: list[str]) -> list[Verdict | None]:
        """Label each text; an empty text gets None."""
        normalized = [normalize(t) for t in texts]
        verdicts: list[Verdict | None] = [None] * len(texts)
        for indexes, encoded, cut in batches(self.tokenizer, normalized, MAX_TOKENS, BATCH_SIZE):
            with torch.inference_mode():
                logits = self.model(**encoded.to(self.device)).logits
            for row, index in enumerate(indexes):
                verdicts[index] = _verdict(logits[row], truncated=cut[row], words=count_words(normalized[index]))
        return verdicts


def normalize(text: str) -> str:
    """Lowercase a review and collapse its white space, as EditLens does before inference."""
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def _verdict(logits: torch.Tensor, truncated: bool, words: int) -> Verdict:
    """Return the verdict of the logits of the four buckets of one text."""
    # The score is computed on the CPU, since the logits stay on the device of the model, such as a GPU.
    probabilities = torch.softmax(logits.float().cpu(), dim=0)
    expected = float(probabilities @ torch.arange(len(probabilities), dtype=torch.float32)) / (len(probabilities) - 1)
    # The label follows the score as the report shows it, rounded to four places.
    score = round(expected, 4)
    label = "human" if score < HUMAN_BELOW else "ai" if score >= AI_FROM else "ai-edited"
    # A cut text is long whatever its word count, such as a review in Chinese.
    if truncated:
        notes = (f"text longer than {MAX_TOKENS} tokens; only the start was read",)
    elif words < MIN_WORDS:
        notes = (f"{words} words, fewer than the {MIN_WORDS} of the shortest training texts",)
    else:
        notes = ()
    return Verdict(label=label, score=score, notes=notes)
