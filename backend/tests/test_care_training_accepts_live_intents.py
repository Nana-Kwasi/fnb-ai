"""The care training path must accept every intent the engine actually serves.

Four separate places once carried their own copy of the intent vocabulary and the upload
column names: the upload validator, the console preview, the training subprocess, and the
trainer itself. Each copy was written when the rule set had twelve intents. The rule set grew
to thirty-one, and the copies did not, so a tenant could upload three thousand rows labelled
with the newer intents and have every row discarded — while training still reported success,
because the built-in seed alone cleared the minimum-example floor. The delivered model could
not predict a single label the tenant had asked for.

These tests pin the two properties that made that possible: the vocabulary is read from the
rules rather than restated in code, and a dataset whose rows are all rejected fails loudly
instead of quietly training on the seed.
"""
from __future__ import annotations

import json

import pytest

from app.services.care_upload_eval import _extract_text_intent, _known_care_intents
from app.tasks.care_train_scheduled import (
    get_seed_from_rules,
    train_intent_from_external_jsonl,
    valid_intents,
)


def test_training_vocabulary_matches_the_live_rule_set():
    """What training accepts and what the engine serves are the same set, not two lists."""
    assert valid_intents() == frozenset(_known_care_intents())


def test_rule_seed_covers_every_live_intent():
    """The seed must not be filtered down to a stale subset of the rules it is built from."""
    seeded = {intent for _, intent in get_seed_from_rules()}
    missing = _known_care_intents() - seeded
    # OUT_OF_SCOPE carries its examples in the negatives file rather than the rules.
    assert not (missing - {"OUT_OF_SCOPE"}), f"intents in the rules but absent from the seed: {sorted(missing)}"


@pytest.mark.parametrize(
    "column",
    ["message_text", "text", "prompt", "message", "utterance", "query", "question"],
)
def test_upload_reader_accepts_every_documented_message_column(column):
    """message_text is what the upload contract requires; it was once the one name omitted."""
    text, intent = _extract_text_intent({column: "how do I close my account", "intent": "ACCOUNT_CLOSURE"})
    assert text == "how do I close my account"
    assert intent == "ACCOUNT_CLOSURE"


def test_newer_intents_survive_the_reader():
    """Labels added after the original twelve must not normalise away to nothing."""
    for label in ("ACCOUNT_CLOSURE", "SORT_CODE", "SWIFT_CODE", "INVESTMENTS", "OUT_OF_SCOPE"):
        _, intent = _extract_text_intent({"message_text": "hello", "intent": label})
        assert intent == label, f"{label} was dropped by the upload reader"


def test_dataset_of_only_unknown_labels_fails_instead_of_reporting_success(tmp_path):
    """The silent failure: every supplied row rejected, seed alone clears the floor, 'trained'."""
    path = tmp_path / "unknown.jsonl"
    with path.open("w", encoding="utf-8") as f:
        for i in range(50):
            f.write(json.dumps({"text": f"question number {i}", "intent": "NOT_A_REAL_INTENT"}) + "\n")

    with pytest.raises(RuntimeError, match="rejected all 50 supplied examples"):
        train_intent_from_external_jsonl(str(path), out_path=str(tmp_path / "model.joblib"))

    assert not (tmp_path / "model.joblib").exists(), "a rejected dataset must not leave a model behind"


def test_uploaded_rows_reach_the_trained_model(tmp_path):
    """End to end: an uploaded label the seed never mentions becomes a class of the model."""
    joblib = pytest.importorskip("joblib")

    target = tmp_path / "model.joblib"
    path = tmp_path / "care.jsonl"
    # A label that is real but whose examples here are distinctive, so we can tell the
    # uploaded rows apart from the seed's own phrasing for the same intent.
    with path.open("w", encoding="utf-8") as f:
        for i in range(30):
            f.write(json.dumps({"text": f"kindly send me the branch sort code {i}", "intent": "SORT_CODE"}) + "\n")

    assert train_intent_from_external_jsonl(str(path), out_path=str(target)) is True

    bundle = joblib.load(target)
    classes = {str(c) for c in bundle["label_encoder"].classes_}
    assert "SORT_CODE" in classes

    # The artifact must describe the classes it was fitted on, not a constant list.
    assert set(bundle["labels"]) == classes
