#!/usr/bin/env python3
"""
Build care_intent_model.joblib from the care intent rules plus an OUT_OF_SCOPE negative set.

Two things this script deliberately does, both of which the previous version did not:

1. It trains on the *same* rule set the engine serves. It used to read care_intent_rules.json
   directly and hard-code twelve labels, while the runtime merges that JSON with
   bank_chatbot_v2.xlsx and serves thirty-one intents. The classifier could therefore never
   name two thirds of the intents it was asked about, and every message belonging to one of
   them was guaranteed to be scored as something else. Loading through load_intent_rules()
   keeps the label space identical to what care_engine imports at startup.

2. It trains an explicit OUT_OF_SCOPE class from app/ml/data/out_of_scope_examples.txt.
   Without a negative class the classifier has no way to say "none of these", so an off-topic
   message is forced onto whichever banking intent it least dislikes — before this change
   every off-topic probe came back SECURITY_GUIDANCE with a confidence indistinguishable from
   a real hit.

Features are a word + character n-gram union. Characters alone (the previous setting) match
on shared letter patterns rather than meaning, which is how "what is 2 plus 2" scored as a
security question: it shares "what is" with "what is phishing".

Run from backend/:
  PYTHONPATH=. python scripts/bootstrap_care_intent_model.py
  PYTHONPATH=. python scripts/bootstrap_care_intent_model.py --eval-only
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

DATA_DIR = BACKEND_ROOT / "app" / "ml" / "data"
NEGATIVES_PATH = DATA_DIR / "out_of_scope_examples.txt"
OUT_OF_SCOPE = "OUT_OF_SCOPE"

# Every place the runtime may load the base care model from. The tenant-specific copies
# under models/tenants/ are produced by tenant training and are deliberately not touched.
OUTPUT_PATHS = [
    BACKEND_ROOT / "app" / "ml" / "models" / "care_intent_model.joblib",
    BACKEND_ROOT / "models" / "care" / "care_intent_model.joblib",
    REPO_ROOT / "models" / "care" / "care_intent_model.joblib",
]


def load_negatives() -> list[str]:
    if not NEGATIVES_PATH.exists():
        raise SystemExit(f"Missing negatives file: {NEGATIVES_PATH}")
    out: list[str] = []
    for line in NEGATIVES_PATH.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s and not s.startswith("#"):
            out.append(s)
    return out


def load_examples() -> tuple[list[str], list[str]]:
    """(texts, labels) from the merged rule set plus the negative corpus."""
    from app.ml.care_rules_loader import load_intent_rules

    intents, _ = load_intent_rules(DATA_DIR)
    by_text: dict[str, tuple[str, str]] = {}   # lower text -> (original text, label)
    contradictions: list[tuple[str, str, str]] = []

    def add(text: str, label: str) -> None:
        t = (text or "").strip()
        if not t:
            return
        key = t.lower()
        prev = by_text.get(key)
        if prev is None:
            by_text[key] = (t, label)
            return
        if prev[1] == label:
            return
        # The same sentence carrying two labels is a mistake in the source sheet, and one of
        # the two is training the model to contradict itself. The banking intent wins over
        # OUT_OF_SCOPE: a phrase someone wrote into a banking intent is a banking question,
        # and letting it into the negative class teaches the model to reject real traffic.
        # bank_chatbot_v2.xlsx files "Can I get travel insurance through the bank?" under
        # both TRAVEL_INSURANCE and OUT_OF_SCOPE.
        contradictions.append((t, prev[1], label))
        if prev[1] == OUT_OF_SCOPE:
            by_text[key] = (t, label)

    for rule in intents:
        intent_id = (rule.get("id") or "").strip()
        if not intent_id:
            continue
        for key in ("phrases", "short_phrases"):
            for p in rule.get(key) or []:
                add(p, intent_id)

    for t in load_negatives():
        add(t, OUT_OF_SCOPE)

    if contradictions:
        print(f"{len(contradictions)} phrase(s) labelled two ways; kept the banking intent:")
        for t, a, b in contradictions:
            print(f"   {a} / {b}: {t!r}")

    texts = [v[0] for v in by_text.values()]
    labels = [v[1] for v in by_text.values()]
    return texts, labels


def build_pipeline():
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import Pipeline, FeatureUnion

    return Pipeline(
        [
            (
                "tfidf",
                FeatureUnion(
                    [
                        # Word features carry the topic; sublinear_tf stops a repeated word
                        # from dominating a short phrase.
                        ("word", TfidfVectorizer(
                            analyzer="word", ngram_range=(1, 2), min_df=1,
                            sublinear_tf=True, max_features=20000,
                        )),
                        # Characters retained at lower weight so misspellings ("phishng",
                        # "passwor") still land near the right intent.
                        ("char", TfidfVectorizer(
                            analyzer="char_wb", ngram_range=(3, 5), min_df=2,
                            sublinear_tf=True, max_features=20000,
                        )),
                    ],
                    transformer_weights={"word": 1.0, "char": 0.5},
                ),
            ),
            # balanced weights because the corpus is lopsided by construction: ten intents
            # carry twenty phrases, twenty carry one, and OUT_OF_SCOPE carries the negatives.
            ("clf", LogisticRegression(max_iter=2000, C=4.0, class_weight="balanced")),
        ]
    )


def evaluate(texts: list[str], labels: list[str]) -> None:
    """Held-out scores. Stratification needs 2+ per class, so single-phrase intents
    (which cannot be split) are reported separately rather than silently dropped."""
    from collections import Counter
    from sklearn.model_selection import train_test_split
    from sklearn.metrics import accuracy_score, precision_recall_fscore_support

    counts = Counter(labels)
    splittable = [(t, l) for t, l in zip(texts, labels) if counts[l] >= 2]
    singleton_labels = sorted({l for l in labels if counts[l] < 2})
    st, sl = zip(*splittable)

    x_tr, x_te, y_tr, y_te = train_test_split(
        list(st), list(sl), test_size=0.25, random_state=42, stratify=list(sl)
    )
    pipe = build_pipeline()
    pipe.fit(x_tr, y_tr)
    pred = pipe.predict(x_te)

    print(f"\nheld-out evaluation  (train={len(x_tr)}  test={len(x_te)})")
    print(f"  overall accuracy         {accuracy_score(y_te, pred):.1%}")
    p, r, f, _ = precision_recall_fscore_support(
        y_te, pred, labels=[OUT_OF_SCOPE], zero_division=0
    )
    print(f"  {OUT_OF_SCOPE} precision   {p[0]:.1%}   recall {r[0]:.1%}   f1 {f[0]:.1%}")
    pm, rm, fm, _ = precision_recall_fscore_support(
        y_te, pred, average="macro", zero_division=0
    )
    print(f"  macro precision/recall/f1 {pm:.1%} / {rm:.1%} / {fm:.1%}")
    if singleton_labels:
        print(f"  note: {len(singleton_labels)} intents have a single phrase and are excluded")
        print(f"        from the split (trained on, never tested): {', '.join(singleton_labels)}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval-only", action="store_true", help="report scores, write nothing")
    args = ap.parse_args()

    try:
        import joblib  # noqa: F401
        import sklearn  # noqa: F401
    except ImportError:
        print("Install: pip install scikit-learn joblib", file=sys.stderr)
        raise SystemExit(1)

    import joblib
    from collections import Counter
    from sklearn.preprocessing import LabelEncoder

    texts, labels = load_examples()
    counts = Counter(labels)
    if len(texts) < 10:
        raise SystemExit(f"Need >= 10 examples; got {len(texts)}.")
    if OUT_OF_SCOPE not in counts:
        raise SystemExit(f"No {OUT_OF_SCOPE} examples loaded from {NEGATIVES_PATH}.")

    print(f"{len(texts)} examples across {len(counts)} intents "
          f"({counts[OUT_OF_SCOPE]} {OUT_OF_SCOPE})")

    evaluate(texts, labels)

    if args.eval_only:
        print("\n--eval-only: no artifact written")
        return

    le = LabelEncoder()
    y = le.fit_transform(labels)
    pipeline = build_pipeline()
    pipeline.fit(texts, y)

    payload = {
        "pipeline": pipeline,
        "label_encoder": le,
        "labels": sorted(counts),
    }
    print()
    for path in OUTPUT_PATHS:
        path.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump(payload, path)
        print(f"wrote {path}")


if __name__ == "__main__":
    main()
