from __future__ import annotations

import math
from typing import Any


def _sigmoid(v: float) -> float:
    if v >= 0:
        z = math.exp(-v)
        return 1.0 / (1.0 + z)
    z = math.exp(v)
    return z / (1.0 + z)


def _clip01(v: float) -> float:
    return max(0.0, min(1.0, float(v)))


def prior_shift(probability: float, *, train_prior: float, deploy_prior: float) -> float:
    """Re-express a probability calibrated at one class balance for a different one.

    Fraud models are trained on enriched data — this one at roughly 15% fraud — because a
    realistic 0.1-0.3% base rate leaves too few positives to learn from. The consequence is
    that a calibrated 0.90 from such a model does not mean "90% likely fraud" in production;
    it means 90% given a population that is 15% fraudulent. Deployed against real traffic the
    same score overstates risk by roughly two orders of magnitude, and every downstream number
    that depends on it — expected loss, review queue sizing, cost-based thresholds — inherits
    the error.

    The correction is exact for a model that is calibrated at the training prior: shift the
    odds by the ratio of the two priors' odds and convert back.

        odds_deploy = odds_train x [pd/(1-pd)] / [pt/(1-pt)]

    It does not make a badly calibrated model good; it makes a well-calibrated one portable.
    """
    p = _clip01(probability)
    pt = _clip01(train_prior)
    pd = _clip01(deploy_prior)
    # Degenerate priors carry no information to shift by; leave the score untouched.
    if not (0.0 < pt < 1.0) or not (0.0 < pd < 1.0):
        return p
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0
    odds = (p / (1.0 - p)) * ((pd / (1.0 - pd)) / (pt / (1.0 - pt)))
    return _clip01(odds / (1.0 + odds))


def metrics_at_prior(*, tpr: float, fpr: float, deploy_prior: float) -> dict[str, float]:
    """Precision and alert volume a threshold produces at a given base rate.

    TPR and FPR are properties of the model and threshold alone — they do not move when
    prevalence does. Precision and alert rate move a great deal, which is why a fraud team
    asks for them at *their* base rate rather than at whatever the training set happened to
    contain. alert_rate is the share of all traffic that fires, the number that decides
    whether a review queue is staffable.
    """
    t = max(0.0, min(1.0, float(tpr)))
    f = max(0.0, min(1.0, float(fpr)))
    pd = max(0.0, min(1.0, float(deploy_prior)))
    alert_rate = t * pd + f * (1.0 - pd)
    precision = (t * pd / alert_rate) if alert_rate > 0 else 0.0
    return {
        "deploy_prior": pd,
        "precision": precision,
        "alert_rate": alert_rate,
        "false_alarms_per_catch": ((1.0 - precision) / precision) if precision > 0 else float("inf"),
    }


def apply_calibration(score: float, *, method: str, params: dict[str, Any] | None) -> float:
    m = (method or "none").lower()
    p = dict(params or {})
    x = _clip01(score)

    if m in {"none", ""}:
        return x
    if m == "platt":
        a = float(p.get("a", 1.0))
        b = float(p.get("b", 0.0))
        return _clip01(_sigmoid(a * x + b))
    if m == "isotonic":
        points = p.get("points") or []
        if not isinstance(points, list) or len(points) < 2:
            return x
        normalized = []
        for pt in points:
            if not isinstance(pt, dict):
                continue
            if "x" not in pt or "y" not in pt:
                continue
            normalized.append((float(pt["x"]), _clip01(float(pt["y"]))))
        if len(normalized) < 2:
            return x
        normalized.sort(key=lambda t: t[0])
        if x <= normalized[0][0]:
            return normalized[0][1]
        if x >= normalized[-1][0]:
            return normalized[-1][1]
        for i in range(1, len(normalized)):
            x0, y0 = normalized[i - 1]
            x1, y1 = normalized[i]
            if x0 <= x <= x1:
                if x1 == x0:
                    return y1
                w = (x - x0) / (x1 - x0)
                return _clip01(y0 + w * (y1 - y0))
        return x
    return x
