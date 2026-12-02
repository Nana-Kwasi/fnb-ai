"""Rewrite the `amount` column in the shipped sample CSVs so fraud is not separable by price.

The problem, measured
---------------------
    fraud_training_transactions.csv        amount-only AUC 0.9848
    fraud_training_transactions_20000.csv  amount-only AUC 0.9922

Fraud was generated in one price band and legit in another, with almost no overlap (fraud
538-4,984 against legit 6-800). A single `amount > 800` rule scores 0.98 on that data. Any
model trained on it reports a near-perfect AUC that says nothing about fraud detection, and
the tenant seeded from this CSV — Acme Test Bank — is exactly why its model card claims 0.992.

This matters beyond one demo tenant. These files are the sample data a prospective bank
uploads to exercise the training pipeline, so every evaluation of the product starts by
producing a number that a competent reviewer will immediately disbelieve.

What this changes, and what it deliberately does not
----------------------------------------------------
Only `amount` is rewritten. Everything else is preserved byte-for-byte, including the real
signal already in the file: merchant_category carries a genuine and realistic gradient
(CRYPTO 43.8% fraud, GAMBLING 38.4%, RETAIL 6.5%). Removing the amount giveaway leaves the
model something to actually learn, which is the point — the goal is a *harder* dataset, not
a signal-free one.

New amounts are drawn per merchant category so the price structure stays plausible (crypto and
gambling transactions are not the same size as a supermarket shop), with fraud given a modest
lift and a wide spread. The target is amount-only AUC around 0.60, which is what the honest
tenants in this deployment actually show (4f60fadd: 0.610, e417ac14: 0.526). A residual lift is
correct — fraud genuinely does skew larger — it just must not be the whole story.

Usage
    python scripts/fix_sample_amounts.py --check     # report separability, change nothing
    python scripts/fix_sample_amounts.py             # rewrite in place (backup written first)
"""
from __future__ import annotations

import argparse
import csv
import random
import shutil
import sys
from pathlib import Path

import numpy as np

DATA = Path(__file__).resolve().parent.parent / "app" / "ml" / "data"
TARGETS = [
    "fraud_training_transactions.csv",
    "fraud_training_transactions_20000.csv",
    "fraud_training_transactions_20k.csv",
]
FRAUD_LABEL = "CONFIRMED_FRAUD"

# Typical spend per category, as (mu, sigma) of a lognormal. Crypto and gambling top-ups run
# larger and more variable than retail; that is a property of the category, not of fraud, and
# keeping it is what stops the fix from flattening the data into noise.
CATEGORY_SHAPE = {
    "RETAIL": (3.5, 0.95),
    "GAMBLING": (4.1, 1.05),
    "CRYPTO": (4.5, 1.10),
}
DEFAULT_SHAPE = (3.8, 1.0)

# Fraud skews larger, but only somewhat, and with enough spread that the distributions sit on
# top of each other. This multiplier is the single knob controlling how separable amount is.
# Chosen by search, not by taste: these are the values that land amount-only AUC at ~0.63,
# inside the band the genuinely-collected tenants in this deployment show (e417ac14 0.526,
# 4f60fadd 0.610). At 0.45/0.55 the result was still 0.71 — better than 0.98 and still a
# giveaway. The knobs are documented because the next person to regenerate these files needs
# to re-check the AUC rather than trust the constants.
FRAUD_LIFT_MU = 0.10      # ~1.11x median: real, small
FRAUD_LIFT_SIGMA = 0.60   # wide, so the tails interleave heavily


def amount_auc(rows: list[dict]) -> float | None:
    from sklearn.metrics import roc_auc_score

    y, a = [], []
    for r in rows:
        try:
            a.append(float(r["amount"]))
        except (KeyError, TypeError, ValueError):
            continue
        y.append(1 if (r.get("classification") or "").strip() == FRAUD_LABEL else 0)
    if len(set(y)) < 2:
        return None
    return float(roc_auc_score(np.array(y), np.array(a)))


def describe(rows: list[dict]) -> str:
    a = np.array([float(r["amount"]) for r in rows])
    y = np.array([1 if (r.get("classification") or "").strip() == FRAUD_LABEL else 0 for r in rows])
    fr, lg = a[y == 1], a[y == 0]
    auc = amount_auc(rows)
    return (
        f"amount-only AUC {auc:.4f}  |  fraud {fr.min():.0f}-{fr.max():.0f} "
        f"(median {np.median(fr):.0f})  legit {lg.min():.0f}-{lg.max():.0f} "
        f"(median {np.median(lg):.0f})"
    )


def rewrite(rows: list[dict], seed: int) -> None:
    rng = random.Random(seed)
    for r in rows:
        cat = (r.get("merchant_category") or "").strip().upper()
        mu, sigma = CATEGORY_SHAPE.get(cat, DEFAULT_SHAPE)
        if (r.get("classification") or "").strip() == FRAUD_LABEL:
            mu += FRAUD_LIFT_MU
            sigma = (sigma ** 2 + FRAUD_LIFT_SIGMA ** 2) ** 0.5
        r["amount"] = f"{max(1.0, rng.lognormvariate(mu, sigma)):.2f}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="report only, change nothing")
    ap.add_argument("--seed", type=int, default=20260823)
    args = ap.parse_args()

    worst = 0.0
    for name in TARGETS:
        path = DATA / name
        if not path.exists():
            print(f"  {name}: not present, skipped")
            continue
        with path.open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            fields = reader.fieldnames or []
            rows = list(reader)
        if "amount" not in fields:
            print(f"  {name}: no amount column, skipped")
            continue

        print(f"\n{name}")
        print(f"  before: {describe(rows)}")
        if args.check:
            worst = max(worst, amount_auc(rows) or 0)
            continue

        backup = path.with_suffix(path.suffix + ".pre_amount_fix")
        if not backup.exists():
            shutil.copy2(path, backup)
        rewrite(rows, args.seed)
        with path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(rows)
        print(f"  after:  {describe(rows)}")
        print(f"  backup: {backup.name}")
        worst = max(worst, amount_auc(rows) or 0)

    print(f"\nworst amount-only AUC across files: {worst:.4f}")
    if not args.check and worst > 0.75:
        print("STILL SEPARABLE — lower FRAUD_LIFT_MU or widen FRAUD_LIFT_SIGMA and re-run.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
