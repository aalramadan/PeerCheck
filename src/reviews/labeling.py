"""Labels of the reviews by the AI detectors: each detector checks its access before any review is labeled, takes the
verdicts that an earlier run saved, and labels the other reviews under one progress line, saving each verdict at once.

A detector that cannot run, such as one without its Python packages, without access to its model, or with a download
that breaks off, leaves a note and no verdicts, and the other detectors and checks go on. Under PEERCHECK_OFFLINE the
detectors load only what the cache of the Hugging Face Hub holds.
"""

from __future__ import annotations

import dataclasses
import importlib
import os
import sys
from types import ModuleType

from peercheck import tools
from peercheck.papers.saved_results import NoResults, SavedResults, digest
from peercheck.progress import Progress

# The module of each detector, imported only when its key stands in the template, since it loads PyTorch.
MODULES = {"cocodet": "peercheck.reviews.cocodet", "editlens": "peercheck.reviews.editlens"}
NAMES = {"cocodet": "CoCoDet", "editlens": "EditLens"}
# The switch of the Hugging Face Hub, which it reads once, when a detector imports it.
HUB_OFFLINE = "HF_HUB_OFFLINE"
# Texts per call of a detector, after which their verdicts are saved.
CHUNK = 64
# The saved results keep the verdicts, with the review text in place of a paper.
NO_PAPER = 0


def load(name: str) -> ModuleType:
    """Import the module of a detector."""
    return importlib.import_module(MODULES[name])


def label_reviews(texts: list[str], names: tuple[str, ...], saved: SavedResults | NoResults,
                  stream=None) -> tuple[dict[str, list], list[str]]:
    """Return the verdicts of each detector that ran, one per text or None, and a note on each detector that failed."""
    notes: list[str] = []
    results: dict[str, list] = {}
    pending: dict[str, tuple[ModuleType, list[str], list[int], str]] = {}
    if tools.offline():
        os.environ[HUB_OFFLINE] = "1"
    for name in names:
        # PyTorch and the HTTP client of the Hugging Face Hub raise errors of their own, so any error leaves a note.
        try:
            module = load(name)
        except ImportError as exc:
            notes.append(f"{NAMES[name]} did not run, since the Python package {exc.name} is not installed. "
                         "pip install . installs it with PeerCheck.")
            continue
        except Exception as exc:  # noqa: BLE001
            notes.append(f"{NAMES[name]} did not run, since its Python packages could not be loaded ({_error(exc)}).")
            continue
        keys = [f"{name} {digest(text)}" for text in texts]
        verdict_key = module.verdict_key()
        verdicts = [_restore(module, saved.get(NO_PAPER, key, verdict_key)) if text.strip() else None
                    for key, text in zip(keys, texts)]
        new = [index for index, text in enumerate(texts) if text.strip() and verdicts[index] is None]
        if new:
            try:
                module.prepare()
            except Exception as exc:  # noqa: BLE001
                notes.append(_not_run(name, module, exc))
                continue
            pending[name] = (module, keys, new, verdict_key)
        results[name] = verdicts
    for note in notes:
        print(note, file=sys.stderr)
    if pending:
        progress = Progress(f"Labeling reviews with {' and '.join(NAMES[name] for name in pending)}",
                            sum(len(new) for _, _, new, _ in pending.values()), stream=stream)
        for name, (module, keys, new, verdict_key) in pending.items():
            note = _label(name, module, texts, new, keys, verdict_key, results[name], saved, progress)
            if note:
                print(note, file=sys.stderr)
                notes.append(note)
        progress.close()
    return results, notes


def _label(name: str, module: ModuleType, texts: list[str], new: list[int], keys: list[str], verdict_key: str,
           verdicts: list, saved: SavedResults | NoResults, progress: Progress) -> str:
    """Label the new texts with one detector, saving each chunk of verdicts; return a note if the detector stopped."""
    # The longest texts come first, so that a lack of memory shows at once and the time left is not underestimated.
    order = sorted(new, key=lambda index: -len(texts[index]))
    done = 0
    try:
        detector = module.Detector()
        for start in range(0, len(order), CHUNK):
            chunk = order[start:start + CHUNK]
            for index, verdict in zip(chunk, detector.label([texts[index] for index in chunk])):
                verdicts[index] = verdict
                if verdict is not None:
                    saved.put(NO_PAPER, keys[index], verdict_key, dataclasses.asdict(verdict))
            done += len(chunk)
            progress.advance(len(chunk))
    except Exception as exc:  # noqa: BLE001
        progress.advance(len(order) - done)
        return f"{NAMES[name]} stopped after {done:,} of {len(order):,} reviews, with this error: {exc}"
    return ""


def _not_run(name: str, module: ModuleType, exc: Exception) -> str:
    """Return the note on a detector whose model could not be downloaded or loaded."""
    if tools.offline() and _missing_file(exc):
        return (f"{NAMES[name]} did not run, since its model is not downloaded and {tools.OFFLINE} keeps PeerCheck "
                "from downloads.")
    if isinstance(exc, module.ModelError):
        return f"{NAMES[name]} did not run. {exc}"
    return f"{NAMES[name]} did not run, since its model could not be downloaded or loaded ({_error(exc)})."


def _missing_file(exc: BaseException | None) -> bool:
    """Tell whether an error comes from a file that the cache lacks, which transformers wraps in an OSError."""
    while exc is not None:
        if isinstance(exc, FileNotFoundError):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def _error(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


def _restore(module: ModuleType, record: object):
    """Return the verdict of a saved record, or None when the record does not fit the verdicts of the detector."""
    if not isinstance(record, dict):
        return None
    try:
        return module.Verdict(**{field: tuple(value) if isinstance(value, list) else value
                                 for field, value in record.items()})
    except TypeError:
        return None
