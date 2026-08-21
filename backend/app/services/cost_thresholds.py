"""Decision thresholds derived from expected cost rather than percentiles.

Why this replaces a fixed cutoff
--------------------------------
A fixed threshold ("block at 0.80") implicitly assumes every transaction costs the same to
get wrong. It does not. Letting a fraudulent 20,000 through costs the bank 20,000; declining
a genuine 12 costs an irritated customer. Once the score is a real probability — which it is
only after ensemble calibration — the right cutoff falls out of arithmetic instead of
being tuned by hand:

    approve  →  expected cost = p · L
    step-up  →  expected cost = C_stepup + p · (1 - d) · L
    block    →  expected cost = (1 - p) · C_block

where p is the calibrated fraud probability, L the loss if fraud completes (amount net of
recovery), C_stepup the friction cost of an OTP challenge, C_block the cost of wrongly
declining a genuine transaction, and d the share of fraud a step-up actually stops.

Taking the cheapest option gives two crossover probabilities:

    step-up over approve:  p > C_stepup / (L · d)
    block over step-up:    p > (C_block - C_stepup) / (C_block + (1 - d) · L)

Both fall as the amount rises, which is the behaviour a fraud manager expects and a fixed
threshold cannot express: be strict on large amounts, permissive on small ones.

Guard rails
-----------
Pure cost minimisation will happily block a large share of traffic if the model is uncertain
and amounts are high. No bank will accept that, so the thresholds are clamped into a band
the business has agreed. The clamp is a policy decision, not a modelling one, and is
reported alongside the decision so it is visible when it binds.
"""
from __future__ import annotations

from typing import Any, Dict

# Defaults are deliberately conservative and expressed in the tenant's own currency units.
# A bank replaces these with its actual figures; they are the only inputs that matter and
# they belong to the business, not to the model.
DEFAULTS: Dict[str, float] = {
    # Share of a fraudulent amount that is genuinely lost, after recovery and insurance.
    "loss_given_fraud": 0.90,
    # Cost of wrongly declining a genuine transaction: support contact, lost margin, and
    # the attrition risk that follows. Partly fixed, partly proportional to the amount.
    "false_decline_fixed_cost": 25.0,
    "false_decline_amount_rate": 0.02,
    # Cost of a step-up challenge: some customers abandon, some call in.
    "step_up_cost": 3.0,
    # Share of fraud a step-up actually stops. Not 1.0 — OTPs get socially engineered.
    "step_up_effectiveness": 0.70,
    # Business guard rails on the resulting probability cutoffs.
    "min_block_threshold": 0.50,
    "max_block_threshold": 0.98,
    "min_step_up_threshold": 0.05,
}


def policy_costs(fraud_policy_cfg: dict | None) -> Dict[str, float]:
    cfg = fraud_policy_cfg or {}
    out = dict(DEFAULTS)
    for k in out:
        if cfg.get(k) is not None:
            try:
                out[k] = float(cfg[k])
            except (TypeError, ValueError):
                pass
    return out


def cost_based_thresholds(amount: float, fraud_policy_cfg: dict | None = None) -> Dict[str, Any]:
    """Probability cutoffs for (approve | step-up | block) at this amount.

    Returns the two thresholds plus the inputs behind them, so a decision can be explained
    in money — which is the form a fraud manager and an auditor both want.
    """
    c = policy_costs(fraud_policy_cfg)
    amount = max(0.0, float(amount or 0.0))

    loss = amount * c["loss_given_fraud"]
    c_block = c["false_decline_fixed_cost"] + amount * c["false_decline_amount_rate"]
    c_step = c["step_up_cost"]
    d = min(max(c["step_up_effectiveness"], 0.01), 1.0)

    if loss <= 0:
        # Nothing at stake: never worth blocking. Guard against a zero-amount authorisation.
        step_th, block_th = 1.0, 1.0
    else:
        step_th = c_step / (loss * d)
        denom = c_block + (1.0 - d) * loss
        block_th = (c_block - c_step) / denom if denom > 0 else 1.0

    # A step-up must never be demanded at a higher probability than a block, which can
    # otherwise happen at very small amounts where the arithmetic inverts.
    step_th = min(step_th, block_th)

    raw_block, raw_step = block_th, step_th
    block_th = min(max(block_th, c["min_block_threshold"]), c["max_block_threshold"])
    step_th = min(max(step_th, c["min_step_up_threshold"]), block_th)

    return {
        "block_threshold": round(float(block_th), 5),
        "otp_threshold": round(float(step_th), 5),
        "clamped": bool(abs(raw_block - block_th) > 1e-9 or abs(raw_step - step_th) > 1e-9),
        "inputs": {
            "amount": amount,
            "loss_if_fraud": round(loss, 2),
            "cost_of_false_decline": round(c_block, 2),
            "cost_of_step_up": round(c_step, 2),
            "step_up_effectiveness": d,
        },
        "unclamped": {"block": round(float(raw_block), 5), "otp": round(float(raw_step), 5)},
    }


def fit_false_decline_cost(
    probabilities,
    amounts,
    *,
    target_block_rate: float,
    fraud_policy_cfg: dict | None = None,
    iterations: int = 40,
) -> Dict[str, Any]:
    """Solve for the false-decline cost that hits an agreed block-rate budget.

    Raw cost minimisation is not deployable on its own. With plausible default costs it
    concludes that a 1,000 transaction should be blocked above a 13% fraud probability —
    correct arithmetic, and an intervention rate no fraud operation would staff or tolerate.
    The guard-rail clamps then bind for almost every amount, which quietly turns the
    "cost-based" thresholds back into fixed ones.

    Banks express the constraint the other way round: a block-rate or alert budget the
    operation can absorb. That budget is really a statement about the cost of a false
    decline — a bank willing to block only 0.5% of traffic is saying false declines are
    expensive. So rather than guessing that cost, it is solved for: binary-search the
    false-decline cost until the resulting amount-aware thresholds produce the agreed block
    rate on recent history.

    The result stays genuinely amount-aware — large amounts still clear at lower
    probabilities than small ones — while landing on an operating point the business chose.
    """
    import numpy as np

    p = np.asarray(list(probabilities), dtype=float)
    a = np.asarray(list(amounts), dtype=float)
    if p.size == 0 or p.size != a.size:
        return {"ok": False, "reason": "probabilities and amounts must be non-empty and aligned"}

    base = dict(fraud_policy_cfg or {})

    def block_rate_for(fixed_cost: float) -> float:
        cfg = {**base, "false_decline_fixed_cost": fixed_cost,
               # The search must see the true optimum, so the clamps are relaxed here and
               # re-applied afterwards for safety only.
               "min_block_threshold": 0.0, "max_block_threshold": 1.0,
               "min_step_up_threshold": 0.0}
        blocked = 0
        for pi, ai in zip(p, a):
            if pi >= cost_based_thresholds(float(ai), cfg)["block_threshold"]:
                blocked += 1
        return blocked / len(p)

    lo, hi = 1.0, 1_000_000.0
    if block_rate_for(hi) > target_block_rate:
        # Even an extreme false-decline cost cannot get the block rate low enough, which
        # means the model puts more mass above any threshold than the budget allows.
        return {"ok": False, "reason": "target block rate unreachable at any cost setting",
                "block_rate_at_max_cost": block_rate_for(hi)}
    for _ in range(iterations):
        mid = (lo + hi) / 2
        if block_rate_for(mid) > target_block_rate:
            lo = mid
        else:
            hi = mid
    fitted = hi
    return {
        "ok": True,
        "false_decline_fixed_cost": round(float(fitted), 2),
        "achieved_block_rate": round(float(block_rate_for(fitted)), 5),
        "target_block_rate": target_block_rate,
        "n": int(p.size),
    }


def expected_cost(p: float, amount: float, decision: str, fraud_policy_cfg: dict | None = None) -> float:
    """Expected cost of taking `decision` on a transaction with fraud probability `p`.

    Used to compare threshold policies against each other in money rather than in AUC.
    """
    c = policy_costs(fraud_policy_cfg)
    p = min(max(float(p), 0.0), 1.0)
    loss = max(0.0, float(amount or 0.0)) * c["loss_given_fraud"]
    c_block = c["false_decline_fixed_cost"] + max(0.0, float(amount or 0.0)) * c["false_decline_amount_rate"]
    d = min(max(c["step_up_effectiveness"], 0.01), 1.0)

    if decision == "BLOCK":
        return (1.0 - p) * c_block
    if decision in ("REQUEST_OTP", "SOFT_DECLINE", "MANUAL_REVIEW", "LIMITED_APPROVAL"):
        return c["step_up_cost"] + p * (1.0 - d) * loss
    return p * loss
