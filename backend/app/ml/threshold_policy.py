"""Choose the block threshold from money, not from a round number.

0.80 is in the code because 0.80 looks like a confident probability. Nothing about it was
derived from what a mistake costs, and the two mistakes here are not remotely symmetric:

  a missed fraud   costs roughly the transaction value, and the bank usually refunds it
  a false decline  costs a review, a support contact, and a customer standing at a till with
                   a card that just failed — a real but much smaller number

The ratio between those decides the threshold, and it differs per bank and per product. A
tenant whose average fraud is 2,700 and whose review costs 15 should sit at a very different
point from one whose average fraud is 90. Both currently get 0.80.

This module does not invent the costs — nobody can, from the data — but it makes them explicit
inputs and reports the threshold they imply, so the choice becomes a conversation with the bank
instead of a constant nobody remembers choosing.

The expected cost per scored transaction at threshold t, given prevalence pi:

    E[cost](t) = pi * (1 - TPR(t)) * loss_per_missed_fraud      # fraud we let through
               + (1 - pi) * FPR(t) * cost_per_false_decline     # legit customers we block
               + pi * TPR(t)       * cost_per_review            # true alerts still need working

Prevalence belongs in the formula because it decides how many legit customers sit behind each
fraud. At the enriched holdout rate the second term is negligible and the maths recommends a
very low threshold; at the real rate it dominates. Getting this wrong in that direction is how
a model ships with a threshold that buries the fraud desk on its first day.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List

import numpy as np


@dataclass(frozen=True)
class CostModel:
    """What each outcome costs, in whatever single currency the caller is using."""

    loss_per_missed_fraud: float
    cost_per_false_decline: float
    cost_per_review: float = 0.0

    def as_dict(self) -> Dict[str, float]:
        return {
            "loss_per_missed_fraud": self.loss_per_missed_fraud,
            "cost_per_false_decline": self.cost_per_false_decline,
            "cost_per_review": self.cost_per_review,
        }


def recommend_threshold(
    y_true: np.ndarray,
    y_proba: np.ndarray,
    *,
    prevalence: float,
    costs: CostModel,
    current_threshold: float = 0.80,
    grid: List[float] | None = None,
) -> Dict[str, Any]:
    """Threshold that minimises expected cost per transaction at the given prevalence.

    TPR and FPR are read off the holdout (where they are valid and prevalence-independent);
    prevalence is supplied separately (because the holdout's own rate is not the stream's).
    That separation is the entire reason this can be computed at all from a biased sample.
    """
    y_true = np.asarray(y_true)
    y_proba = np.asarray(y_proba, dtype=float)
    pos = y_true == 1
    neg = ~pos
    n_pos, n_neg = int(pos.sum()), int(neg.sum())
    if n_pos == 0 or n_neg == 0:
        return {"status": "insufficient", "note": "holdout has only one class"}

    if grid is None:
        grid = [round(x, 3) for x in np.arange(0.05, 1.00, 0.01)]

    pi = float(prevalence)
    rows = []
    for t in grid:
        flagged = y_proba >= t
        tpr = float(flagged[pos].sum()) / n_pos
        fpr = float(flagged[neg].sum()) / n_neg
        cost = (
            pi * (1 - tpr) * costs.loss_per_missed_fraud
            + (1 - pi) * fpr * costs.cost_per_false_decline
            + pi * tpr * costs.cost_per_review
        )
        rows.append(
            {
                "threshold": float(t),
                "tpr": tpr,
                "fpr": fpr,
                "expected_cost_per_txn": cost,
                "alerts_per_10k": (pi * tpr + (1 - pi) * fpr) * 10_000,
                "frauds_caught_per_10k": pi * tpr * 10_000,
            }
        )

    # Tie-break toward the HIGHER threshold. A tree ensemble on a modest holdout produces a
    # step-shaped ROC with long flat runs: measured on e417ac14, thresholds 0.05 and 0.80 gave
    # identical TPR (1.000) and FPR (0.0847), so expected cost was identical too and a plain
    # min() returned 0.05 — the same detection for six times the alert volume, because every
    # score in between falls in the flat region. Where cost cannot distinguish two thresholds,
    # the operationally cheaper one is the right answer.
    cheapest = min(r["expected_cost_per_txn"] for r in rows)
    tol = 1e-12 + abs(cheapest) * 1e-9
    best = max(
        (r for r in rows if r["expected_cost_per_txn"] <= cheapest + tol),
        key=lambda r: r["threshold"],
    )
    current = min(rows, key=lambda r: abs(r["threshold"] - current_threshold))
    saving = current["expected_cost_per_txn"] - best["expected_cost_per_txn"]

    return {
        "status": "ok",
        "costs": costs.as_dict(),
        "prevalence": pi,
        "recommended": best,
        "current": current,
        "saving_per_10k_txns": saving * 10_000,
        "note": (
            "Expected cost minimised over the holdout ROC at the supplied prevalence. The cost "
            "inputs are assumptions, not measurements — vary them before trusting the "
            "recommendation, and treat a flat minimum as 'the threshold does not matter much', "
            "which is itself a useful answer."
        ),
        "curve": [r for r in rows if round(r["threshold"] * 100) % 5 == 0],
    }


def sensitivity(
    y_true: np.ndarray,
    y_proba: np.ndarray,
    *,
    prevalence: float,
    costs: CostModel,
    ratios: List[float] | None = None,
) -> List[Dict[str, Any]]:
    """How the recommendation moves as the cost ratio changes.

    Reported because a single recommended number invites false confidence in inputs that were
    guessed. If the threshold is stable from 10x to 500x, the guess did not matter; if it
    swings, the bank needs to supply a real number before anyone ships it.
    """
    if ratios is None:
        ratios = [10, 25, 50, 100, 200, 500]
    out = []
    for r in ratios:
        c = CostModel(
            loss_per_missed_fraud=costs.cost_per_false_decline * r,
            cost_per_false_decline=costs.cost_per_false_decline,
            cost_per_review=costs.cost_per_review,
        )
        rec = recommend_threshold(y_true, y_proba, prevalence=prevalence, costs=c)
        if rec.get("status") == "ok":
            out.append(
                {
                    "fraud_loss_to_false_decline_ratio": r,
                    "recommended_threshold": rec["recommended"]["threshold"],
                    "alerts_per_10k": rec["recommended"]["alerts_per_10k"],
                    "tpr": rec["recommended"]["tpr"],
                }
            )
    return out
