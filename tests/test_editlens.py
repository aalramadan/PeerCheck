"""Tests of the EditLens detector with a small random model, offline."""

import math
from types import SimpleNamespace

import pytest

hub_errors = pytest.importorskip("huggingface_hub.errors")
torch = pytest.importorskip("torch")
transformers = pytest.importorskip("transformers")
tokenizers = pytest.importorskip("tokenizers")
editlens = pytest.importorskip("peercheck.reviews.editlens")

WORDS = ["[PAD]", "[UNK]", "the", "paper", "is", "clear", "results", "are", "strong"]
MIXED_LENGTHS = ["results are strong " * 30, "the paper", "", "the paper is clear " * 9, "strong", "  ",
                 "clear results " * 40, "is", "the results are clear", "paper " * 70, "are strong", "the"]


def _logits_with_score(score: float, low: int) -> torch.Tensor:
    """Return logits that split all weight between buckets low and low + 1 to give the score."""
    share = 3 * score - low
    logits = torch.full((4,), -100.0)
    logits[low], logits[low + 1] = 0.0, math.log(share / (1 - share))
    return logits


@pytest.fixture
def small_model(tmp_path, monkeypatch):
    """Serve a RoBERTa classifier with four buckets and a word tokenizer as the EditLens files."""
    torch.manual_seed(0)
    words = tokenizers.Tokenizer(tokenizers.models.WordLevel({w: i for i, w in enumerate(WORDS)}, unk_token="[UNK]"))
    words.pre_tokenizer = tokenizers.pre_tokenizers.Whitespace()
    transformers.PreTrainedTokenizerFast(tokenizer_object=words, pad_token="[PAD]",
                                         unk_token="[UNK]").save_pretrained(tmp_path)
    config = transformers.RobertaConfig(vocab_size=len(WORDS), hidden_size=8, num_hidden_layers=1,
                                        num_attention_heads=2, intermediate_size=16, max_position_embeddings=600,
                                        num_labels=4, pad_token_id=0)
    transformers.RobertaForSequenceClassification(config).save_pretrained(tmp_path)
    monkeypatch.setattr(editlens, "files", lambda: tmp_path)


def test_score_is_the_expected_bucket_divided_by_three():
    assert editlens._verdict(torch.tensor([0.0, 0.0, 0.0, 30.0]), False, 100) == editlens.Verdict("ai", 1.0)
    assert editlens._verdict(torch.tensor([30.0, 0.0, 0.0, 0.0]), False, 100) == editlens.Verdict("human", 0.0)
    assert editlens._verdict(torch.zeros(4), False, 100) == editlens.Verdict("ai-edited", 0.5)


@pytest.mark.skipif(not torch.cuda.is_available(), reason="needs a GPU")
def test_score_of_logits_on_the_gpu_matches_the_score_on_the_cpu():
    logits = torch.tensor([0.0, 0.0, 0.0, 30.0], device="cuda")
    assert editlens._verdict(logits, False, 100) == editlens.Verdict("ai", 1.0)


def test_notes_name_a_cut_text_or_else_a_text_shorter_than_the_training_texts():
    assert editlens._verdict(torch.zeros(4), True, 20).notes == (
        "text longer than 512 tokens; only the start was read",)
    assert editlens._verdict(torch.zeros(4), False, 20).notes == (
        "20 words, fewer than the 75 of the shortest training texts",)


def test_label_follows_the_score_that_the_report_shows():
    assert editlens._verdict(_logits_with_score(0.99696, 2), False, 100) == editlens.Verdict("ai", 0.997)
    assert editlens._verdict(_logits_with_score(0.09707, 0), False, 100) == editlens.Verdict("ai-edited", 0.0971)


def test_the_key_of_a_saved_verdict_changes_with_the_thresholds_and_the_label_rule(monkeypatch):
    key = editlens.verdict_key()
    monkeypatch.setattr(editlens, "HUMAN_BELOW", 0.2)
    raised = editlens.verdict_key()
    monkeypatch.setattr(editlens, "_verdict", lambda logits, truncated, words: editlens.Verdict("ai", 1.0))
    assert len({key, raised, editlens.verdict_key()}) == 3


def test_text_is_lowercased_with_its_white_space_collapsed():
    assert editlens.normalize("  The PAPER\n\nis   Clear ") == "the paper is clear"


def test_weights_come_from_the_pinned_revision(monkeypatch, tmp_path):
    calls = []

    def download(repo, revision, local_files_only=False):
        calls.append((repo, revision))
        if local_files_only:
            raise hub_errors.LocalEntryNotFoundError("not in the cache")
        return tmp_path

    monkeypatch.setattr(editlens, "snapshot_download", download)
    assert editlens.files() == tmp_path and calls == [(editlens.MODEL_REPO, editlens.MODEL_REVISION)] * 2


def test_gated_weights_give_the_steps_to_get_access(monkeypatch):
    def gated(*args, local_files_only=False, **kwargs):
        if local_files_only:
            raise hub_errors.LocalEntryNotFoundError("not in the cache")
        raise editlens.GatedRepoError.__new__(editlens.GatedRepoError)

    monkeypatch.setattr(editlens, "snapshot_download", gated)
    with pytest.raises(editlens.ModelError, match="hf auth login"):
        editlens.files()


@pytest.mark.usefixtures("small_model")
def test_words_of_a_text_without_spaces_are_counted_as_editlens_counts_them():
    (verdict,) = editlens.Detector(device="cpu").label(["，".join(["本文研究了不稳定的测试"] * 80)])
    assert verdict.notes == ()


@pytest.mark.usefixtures("small_model")
def test_detector_labels_each_text_and_skips_empty_ones():
    verdicts = editlens.Detector(device="cpu").label(["The paper is clear.", " ", "results are strong " * 100])
    assert verdicts[1] is None and all(0.0 <= v.score <= 1.0 for v in (verdicts[0], verdicts[2]))
    assert verdicts[0].label in ("human", "ai-edited", "ai") and verdicts[2].notes == ()


def _label_with_rows(texts):
    """Label the texts and return the verdicts with the token count of each row that the model read."""
    detector = editlens.Detector(device="cpu")
    rows = []
    detector.model.register_forward_pre_hook(
        lambda module, args, kwargs: rows.extend(kwargs["attention_mask"].sum(dim=1).tolist()), with_kwargs=True)
    return detector.label(texts), rows


@pytest.mark.usefixtures("small_model")
def test_a_review_is_read_in_its_first_512_tokens_only():
    (whole, cut), rows = _label_with_rows(["results are strong " * 100, "results are strong " * 700])
    assert whole.notes == () and cut.notes == ("text longer than 512 tokens; only the start was read",)
    assert len(rows) == 2 and max(rows) == editlens.MAX_TOKENS


def test_access_check_without_a_token_says_how_to_get_access(monkeypatch):
    monkeypatch.setattr(editlens, "has_token", lambda: False)
    monkeypatch.setattr(editlens, "cached_files", lambda: None)
    with pytest.raises(editlens.ModelError, match="No Hugging Face token is set"):
        editlens.prepare()


def test_model_in_the_cache_loads_without_a_token_and_without_a_download(monkeypatch, tmp_path):
    asked = []
    monkeypatch.setattr(editlens, "has_token", lambda: False)
    monkeypatch.setattr(editlens, "snapshot_download",
                        lambda repo, **options: asked.append(options) or str(tmp_path))
    editlens.prepare()
    assert editlens.files() == tmp_path
    assert asked and all(options.get("local_files_only") for options in asked)


def test_model_outside_the_cache_is_downloaded(monkeypatch, tmp_path):
    def download(repo, **options):
        if options.get("local_files_only"):
            raise hub_errors.LocalEntryNotFoundError("not in the cache")
        return str(tmp_path)

    monkeypatch.setattr(editlens, "snapshot_download", download)
    assert editlens.cached_files() is None and editlens.files() == tmp_path


def test_access_check_with_a_token_downloads_the_model(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(editlens, "has_token", lambda: True)
    monkeypatch.setattr(editlens, "files", lambda: calls.append("files") or tmp_path)
    editlens.prepare()
    assert calls == ["files"]


class CountingTokenizer:
    """Pass each call to a tokenizer and keep the texts that it tokenized."""

    def __init__(self, tokenizer):
        self.tokenizer, self.texts = tokenizer, []

    def __call__(self, text, *args, **kwargs):
        self.texts += text if isinstance(text, list) else [text]
        return self.tokenizer(text, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self.tokenizer, name)


class TokenSumModel(torch.nn.Module):
    """Give each text the logits 0, 0, 0, and the log of the sum of its token ids, so its score depends on all of it."""

    def forward(self, input_ids, attention_mask, **kwargs):
        total = (input_ids * attention_mask).sum(dim=1).float()
        zeros = torch.zeros_like(total)
        return SimpleNamespace(logits=torch.stack([zeros, zeros, zeros, total.log()], dim=1))


@pytest.fixture
def small_detector(small_model):
    """Return a Detector on the small model that records the attention mask of each call and the inference mode."""
    detector = editlens.Detector(device="cpu")
    detector.calls = []
    detector.model.register_forward_pre_hook(lambda module, args, kwargs: detector.calls.append(
        (kwargs["attention_mask"].tolist(), torch.is_inference_mode_enabled())), with_kwargs=True)
    return detector


def test_verdicts_follow_the_order_of_the_input_whatever_the_lengths(small_detector):
    small_detector.model = TokenSumModel()
    verdicts = small_detector.label(MIXED_LENGTHS)
    alone = [small_detector.label([text])[0] for text in MIXED_LENGTHS]
    assert len({v.score for v in alone if v}) > 5 and verdicts == alone


def test_each_text_is_tokenized_once(small_detector):
    small_detector.tokenizer = CountingTokenizer(small_detector.tokenizer)
    small_detector.label(MIXED_LENGTHS)
    assert sorted(small_detector.tokenizer.texts) == sorted(editlens.normalize(t) for t in MIXED_LENGTHS if t.strip())


def test_texts_of_similar_length_share_a_batch(small_detector):
    small_detector.label(["the paper is clear " * 10, "the paper"] * editlens.BATCH_SIZE)
    assert all(all(all(row) for row in mask) for mask, _ in small_detector.calls)


def test_model_runs_in_inference_mode(small_detector):
    small_detector.label(["the paper is clear"])
    assert [inference for _, inference in small_detector.calls] == [True]
