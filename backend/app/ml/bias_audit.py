"""
Bias and Fairness Audit for the fraud detection model.

Computes model performance metrics stratified by:
  - location_country (geographic/regional bias)
  - merchant_cat_risk tier (merchant type bias)
  - hour_of_day quartile (time-of-day bias)
  - amount_tier (micro/small/medium/large transaction bias)

For each stratum, reports: AUC, fraud rate, block rate, false positive rate.
Flags disparate impact if any stratum's FPR exceeds 2× the minimum stratum FPR
(4/5ths rule adapted for fraud: using FPR rather than selection rate).

Output is written to bias_audit.json alongside the model.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import numpy as np


def _safe_auc(y_true: np.ndarray, y_score: np.ndarray) -> float | None:
    try:
        from sklearn.metrics import roc_auc_score
        if len(np.unique(y_true)) < 2:
            return None
        return float(roc_auc_score(y_true, y_score))
    except Exception:
        return None


def _stratum_metrics(y_true: np.ndarray, y_pred_proba: np.ndarray, threshold: float = 0.80) -> Dict[str, Any]:
    n = len(y_true)
    if n == 0:
        return {"n": 0, "fraud_rate": None, "auc": None, "block_rate": None, "fpr": None, "tpr": None}

    fraud_rate = float(y_true.mean()) if n > 0 else 0.0
    blocked = (y_pred_proba >= threshold).astype(int)
    block_rate = float(blocked.mean())

    tp = int(((blocked == 1) & (y_true == 1)).sum())
    fp = int(((blocked == 1) & (y_true == 0)).sum())
    fn = int(((blocked == 0) & (y_true == 1)).sum())
    tn = int(((blocked == 0) & (y_true == 0)).sum())

    fpr = fp / (fp + tn) if (fp + tn) > 0 else 0.0
    tpr = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    auc = _safe_auc(y_true, y_pred_proba)

    return {
        "n": n,
        "fraud_rate": round(fraud_rate, 4),
        "auc": round(auc, 4) if auc is not None else None,
        "block_rate": round(block_rate, 4),
        "fpr": round(fpr, 4),
        "tpr": round(tpr, 4),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
    }


def _amount_tier(amount: float) -> str:
    if amount < 10:
        return "micro"
    if amount < 100:
        return "small"
    if amount < 1000:
        return "medium"
    if amount < 10000:
        return "large"
    return "very_large"


def _hour_quartile(hour: float) -> str:
    h = int(hour) % 24
    if h < 6:
        return "night_00_06"
    if h < 12:
        return "morning_06_12"
    if h < 18:
        return "afternoon_12_18"
    return "evening_18_24"


def run_bias_audit(
    X: np.ndarray,
    y_true: np.ndarray,
    y_pred_proba: np.ndarray,
    feature_names: List[str],
    out_dir: Path,
    block_threshold: float = 0.80,
    countries: np.ndarray | None = None,
) -> Dict[str, Any]:
    """
    Compute stratified bias metrics and write bias_audit.json.

    Args:
        X               – feature matrix (n_samples, n_features)
        y_true          – true labels (0=legit, 1=fraud)
        y_pred_proba    – model probability scores
        feature_names   – list of feature names matching X columns
        out_dir         – directory to write bias_audit.json
        block_threshold – threshold for classifying BLOCK decision
        countries       – per-row ISO country, aligned with y_true. Passed separately because
                          location_country is deliberately NOT a model feature (a model that
                          can read country is a model that can decline one), so it cannot be
                          recovered from X. Without it `by_country` ships empty, which reads
                          as "audited, no disparity found" when the truth is "never audited" —
                          and geography is the first slice a regulator asks about.

    Returns the bias report dict.
    """
    fn_idx = {name: i for i, name in enumerate(feature_names)}
    report: Dict[str, Any] = {
        "overall": _stratum_metrics(y_true, y_pred_proba, block_threshold),
        "by_country": {},
        "by_merchant_risk": {},
        "by_hour_quartile": {},
        "by_amount_tier": {},
        "disparate_impact_flags": [],
    }

    # ── By country ────────────────────────────────────────────────────────────
    # Small strata are dropped rather than reported: an FPR computed on nine rows is noise, and
    # publishing it as a fairness finding invites either false alarm or false comfort. What is
    # dropped is recorded, so "not shown" never silently means "not present".
    if countries is not None and len(countries) == len(y_true):
        codes, counts = np.unique(np.asarray(countries, dtype=object), return_counts=True)
        too_small = {}
        for code, count in zip(codes, counts):
            mask = np.asarray(countries, dtype=object) == code
            if count >= 30:
                report["by_country"][str(code)] = _stratum_metrics(
                    y_true[mask], y_pred_proba[mask], block_threshold
                )
            else:
                too_small[str(code)] = int(count)
        if too_small:
            report["by_country_excluded_small_strata"] = too_small
    else:
        report["by_country_status"] = (
            "not evaluated — no per-row country labels were supplied to the audit"
        )

    # ── By merchant_cat_risk ──────────────────────────────────────────────────
    if "merchant_cat_risk" in fn_idx:
        mcat_col = fn_idx["merchant_cat_risk"]
        for tier_val, tier_name in [(0.0, "standard"), (0.2, "high_risk")]:
            mask = np.isclose(X[:, mcat_col], tier_val, atol=0.1)
            if mask.sum() > 10:
                report["by_merchant_risk"][tier_name] = _stratum_metrics(
                    y_true[mask], y_pred_proba[mask], block_threshold
                )

    # ── By hour of day ────────────────────────────────────────────────────────
    if "hour_of_day" in fn_idx:
        hour_col = fn_idx["hour_of_day"]
        for qname in ["night_00_06", "morning_06_12", "afternoon_12_18", "evening_18_24"]:
            if qname == "night_00_06":
                mask = X[:, hour_col] < 6
            elif qname == "morning_06_12":
                mask = (X[:, hour_col] >= 6) & (X[:, hour_col] < 12)
            elif qname == "afternoon_12_18":
                mask = (X[:, hour_col] >= 12) & (X[:, hour_col] < 18)
            else:
                mask = X[:, hour_col] >= 18
            if mask.sum() > 10:
                report["by_hour_quartile"][qname] = _stratum_metrics(
                    y_true[mask], y_pred_proba[mask], block_threshold
                )

    # ── By amount tier ────────────────────────────────────────────────────────
    if "amount" in fn_idx:
        amt_col = fn_idx["amount"]
        amounts = X[:, amt_col]
        for tier in ["micro", "small", "medium", "large", "very_large"]:
            if tier == "micro":
                mask = amounts < 10
            elif tier == "small":
                mask = (amounts >= 10) & (amounts < 100)
            elif tier == "medium":
                mask = (amounts >= 100) & (amounts < 1000)
            elif tier == "large":
                mask = (amounts >= 1000) & (amounts < 10000)
            else:
                mask = amounts >= 10000
            if mask.sum() > 10:
                report["by_amount_tier"][tier] = _stratum_metrics(
                    y_true[mask], y_pred_proba[mask], block_threshold
                )

    # ── Disparate impact detection ────────────────────────────────────────────
    report["disparate_impact_flags"] = _check_disparate_impact(report)

    # Write to disk
    out_path = out_dir / "bias_audit.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    print(f"Bias audit written to {out_path}")
    _print_summary(report)
    return report


# A rate ratio needs events, not just rows. The first run of this audit reported
# "high_risk merchants have 9.8x the FPR, severity HIGH" off **two false positives in 55
# legitimate transactions**. One more would have made it 14.7x, one fewer 4.9x, and the 95%
# interval on the ratio spanned 1.5x to 58x. That is not a fairness finding, it is noise with
# a decimal point — and a fairness report that cries wolf gets ignored precisely when it is
# right. So a stratum must clear both bars before a ratio is computed from it.
MIN_NEGATIVES_FOR_RATIO = 100
MIN_FALSE_POSITIVES_FOR_RATIO = 5


def _wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval. Used rather than the normal approximation because these rates sit
    near zero on small strata, where the normal approximation returns a negative lower bound."""
    if n <= 0:
        return (0.0, 1.0)
    import math

    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = (z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / d
    return (max(0.0, centre - half), min(1.0, centre + half))


def _check_disparate_impact(report: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    Flag strata whose false positive rate is credibly higher than the best-performing group.

    "Credibly" is doing the work. Severity is set from the LOWER bound of the ratio's
    confidence interval, not from the point estimate: the honest claim is "at least this bad",
    and the point estimate on a small stratum is unstable enough to be misleading. Strata too
    small to support a ratio are recorded as insufficient rather than flagged or silently
    dropped — "not enough data to tell" and "no disparity" are very different answers, and the
    empty by_country section this audit used to emit was read as the latter for months.
    """
    flags = []
    for section_name in ["by_country", "by_merchant_risk", "by_hour_quartile", "by_amount_tier"]:
        section = report.get(section_name, {})
        usable, insufficient = {}, {}
        for name, v in section.items():
            fp, tn = v.get("fp"), v.get("tn")
            if fp is None or tn is None:
                continue
            negatives = fp + tn
            if negatives < MIN_NEGATIVES_FOR_RATIO:
                insufficient[name] = f"{negatives} legitimate transactions (<{MIN_NEGATIVES_FOR_RATIO})"
            else:
                usable[name] = (fp, negatives)
        if insufficient:
            report.setdefault("disparate_impact_insufficient", {})[section_name] = insufficient
        if len(usable) < 2:
            continue

        # Baseline is the lowest observed rate among strata large enough to trust.
        base_name = min(usable, key=lambda k: usable[k][0] / usable[k][1])
        base_fp, base_n = usable[base_name]
        base_rate = base_fp / base_n
        base_lo, base_hi = _wilson(base_fp, base_n)

        for name, (fp, neg) in usable.items():
            if name == base_name:
                continue
            if fp < MIN_FALSE_POSITIVES_FOR_RATIO:
                report.setdefault("disparate_impact_insufficient", {}).setdefault(
                    section_name, {}
                )[name] = f"only {fp} false positive(s) (<{MIN_FALSE_POSITIVES_FOR_RATIO})"
                continue
            rate = fp / neg
            lo, hi = _wilson(fp, neg)
            # Conservative and optimistic bounds on the ratio itself.
            ratio_lo = (lo / base_hi) if base_hi > 0 else float("inf")
            ratio_hi = (hi / base_lo) if base_lo > 0 else float("inf")
            point = (rate / base_rate) if base_rate > 0 else float("inf")
            if ratio_lo < 2.0:
                continue  # cannot even claim 2x with confidence
            flags.append({
                "section": section_name,
                "stratum": name,
                "fpr": round(rate, 4),
                "fpr_ci95": [round(lo, 4), round(hi, 4)],
                "false_positives": fp,
                "negatives": neg,
                "baseline_stratum": base_name,
                "baseline_fpr": round(base_rate, 4),
                "ratio": round(point, 2),
                "ratio_ci95": [round(ratio_lo, 2), round(ratio_hi, 2)],
                # Graded on what can be defended, not on the headline number.
                "severity": "HIGH" if ratio_lo >= 4.0 else "MEDIUM",
                "recommendation": (
                    f"Legitimate customers in '{name}' are blocked at {rate:.2%} versus "
                    f"{base_rate:.2%} for '{base_name}' — at least {ratio_lo:.1f}x, point "
                    f"estimate {point:.1f}x, from {fp} false positives in {neg}. Review the "
                    f"threshold for this segment or collect more labelled data."
                ),
            })
    return flags


def _print_summary(report: Dict[str, Any]) -> None:
    overall = report.get("overall", {})
    print(f"\nBias Audit Summary")
    print(f"  Overall — AUC: {overall.get('auc')}, FPR: {overall.get('fpr')}, TPR: {overall.get('tpr')}")
    flags = report.get("disparate_impact_flags", [])
    if flags:
        print(f"  ⚠  {len(flags)} disparate impact flag(s) detected:")
        for f in flags:
            print(f"     [{f['severity']}] {f['section']}/{f['stratum']} FPR ratio = {f['ratio']}×")
    else:
        print("  No disparate impact flags.")
