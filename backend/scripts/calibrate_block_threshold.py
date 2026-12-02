"""Set the block threshold on the scale it is actually compared against.

The problem
-----------
`fraud_engine` compares `block_threshold` to **ensemble_score** — a weighted blend of the
model probability, the isolation forest, the rule score, network and graph risk, where the
model carries only about half the primary budget. The model card's `threshold_policy` is
computed on the **calibrated model probability**. Those are different scales, so the card's
recommendation cannot be transferred to the served threshold, and 0.80 was never derived on
either of them.

This is the same class of error as feeding raw LightGBM margins to metrics that assume
probabilities: two score scales, one number, and nothing in the output looks wrong.

Why it needs its own script
---------------------------
You cannot calibrate this from what is already in the database. There are 6,606 recorded
ensemble scores and 30,000-odd labels, and **their overlap is one row** — the seeded labels
were written straight into fraud_outcomes without passing through the scoring engine, and the
engine has scored mostly unlabelled traffic. So the pairs have to be generated: take labelled
transactions, rebuild each one's feature vector exactly as serving does, and push it through
the real `score_and_explain`.

That is slow (a feature vector is several queries) which is why it samples by default.

Usage
    python scripts/calibrate_block_threshold.py --tenant <uuid> --n 800
    python scripts/calibrate_block_threshold.py --tenant <uuid> --n 800 --apply
    python scripts/calibrate_block_threshold.py --tenant <uuid> --loss 450 --false-decline 12

`--apply` writes the chosen threshold into the tenant's `tone_config.fraud_policy`, which is
where fraud_engine already reads it from. Without it, nothing is written.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

import numpy as np

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

from sqlalchemy import select, text  # noqa: E402

from app.database import AsyncAdminSessionLocal as Session  # noqa: E402
from app.ml.threshold_policy import CostModel, recommend_threshold, sensitivity  # noqa: E402
from app.models import Customer, FraudOutcome, TenantBank, Transaction  # noqa: E402
from app.services.feature_engine import build_feature_vector  # noqa: E402
from app.services.fraud_engine import score_and_explain  # noqa: E402
from app.services.model_routing import resolve_model_route  # noqa: E402

# Guardrails. A recommendation outside this band means the cost inputs or the prevalence are
# wrong, not that the bank should block half its traffic — refuse rather than apply it.
MIN_SANE, MAX_SANE = 0.10, 0.95

# Maximum share of REAL traffic that may be alerted on. 2% of a live book is already a heavy
# fraud desk; beyond that the recommendation is describing a queue nobody can work.
#
# Measured on real traffic, not on the sample. The first version of this check used
# `(scores >= t).mean()` — the share of the SCORED SAMPLE above the threshold — and refused a
# perfectly good 0.23 for "blocking 9% of traffic". But the sample is the labelled set, which
# runs 11.1% fraud against a 0.46% stream: 24x enriched. The same threshold alerts on 0.83% of
# real traffic. The guardrail was measuring the right quantity on the wrong population, which
# is the same mistake the deployment projection exists to prevent — and I made it here too.
MAX_ALERT_RATE = 0.02


async def collect_pairs(db, tenant_id: str, n: int) -> tuple[np.ndarray, np.ndarray, list[float]]:
    """(ensemble_score, label, amount) for labelled transactions, scored as serving would."""
    bank = (
        await db.execute(select(TenantBank).where(TenantBank.id == tenant_id))
    ).scalars().first()
    if bank is None:
        raise SystemExit(f"no such tenant: {tenant_id}")

    rows = (
        await db.execute(
            select(Transaction, FraudOutcome)
            .join(FraudOutcome, FraudOutcome.transaction_id == Transaction.id)
            .where(Transaction.tenant_id == tenant_id)
            .order_by(text("random()"))
            .limit(n)
        )
    ).all()
    if not rows:
        raise SystemExit("tenant has no labelled transactions")

    cust_ids = {r[0].customer_id for r in rows}
    customers = {
        c.id: c
        for c in (
            await db.execute(select(Customer).where(Customer.id.in_(cust_ids)))
        ).scalars().unique().all()
    }

    # Resolve the tenant's active model exactly as the scoring endpoint does.
    #
    # Omitting this was a real defect in the first version of this script: score_and_explain
    # falls back to the process-global booster when no artifact_uri is given, so every number
    # it produced described the shared fallback model rather than the tenant's own. The
    # calibration looked plausible and was measuring the wrong model entirely.
    route = await resolve_model_route(db, tenant_id=bank.id, model_type="fraud")
    print(f"  routed to: {route.artifact_uri or '(global fallback)'}")

    scores, labels, amounts = [], [], []
    step = max(50, len(rows) // 10)
    for i, (tx, outcome) in enumerate(rows):
        if (i + 1) % step == 0:
            print(f"  scored {i + 1}/{len(rows)}")
        cust = customers.get(tx.customer_id)
        if cust is None:
            continue
        fv = await build_feature_vector(
            db, str(tx.tenant_id), str(tx.customer_id), float(tx.amount),
            tx.currency or "USD", tx.merchant_category, tx.merchant_id, tx.device_id,
            tx.channel, tx.tx_timestamp, float(cust.risk_score),
            location_country=tx.location_country, ip_address=tx.ip_address_hash,
        )
        result = await score_and_explain(
            db, str(tenant_id), fv, bank.tone_config,
            model_artifact_uri=route.artifact_uri,
        )
        ensemble = float(result[4])
        if outcome.classification == "CONFIRMED_FRAUD":
            label = 1
        elif outcome.classification in ("FALSE_POSITIVE", "CONFIRMED_LEGIT"):
            label = 0
        else:
            continue
        scores.append(ensemble)
        labels.append(label)
        amounts.append(float(tx.amount))
    return np.array(scores), np.array(labels), amounts


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tenant", required=True)
    ap.add_argument("--n", type=int, default=800, help="labelled transactions to score")
    ap.add_argument("--loss", type=float, default=None, help="loss per missed fraud (default: mean fraud amount)")
    ap.add_argument("--false-decline", type=float, default=12.0)
    ap.add_argument("--review", type=float, default=4.0)
    ap.add_argument("--prevalence", type=float, default=None, help="override measured prevalence")
    ap.add_argument("--apply", action="store_true", help="write the threshold to tone_config")
    args = ap.parse_args()

    async with Session() as db:
        print(f"Scoring {args.n} labelled transactions through the real ensemble...")
        scores, labels, amounts = await collect_pairs(db, args.tenant, args.n)

        if args.prevalence is not None:
            pi = args.prevalence
            basis = "supplied on the command line"
        else:
            from app.services.random_audit import estimate_prevalence

            est = await estimate_prevalence(db, args.tenant)
            if est.get("status") == "ok":
                pi, basis = est["prevalence"], "unbiased random audit"
            else:
                n_tx = (await db.execute(
                    text("select count(*) from transactions where tenant_id=:t"), {"t": args.tenant}
                )).scalar() or 0
                n_fr = (await db.execute(text(
                    "select count(*) from fraud_outcomes where tenant_id=:t "
                    "and classification='CONFIRMED_FRAUD'"), {"t": args.tenant})).scalar() or 0
                pi = (n_fr / n_tx) if n_tx else 0.0
                basis = "confirmed fraud / all transactions (LOWER BOUND — no random audit yet)"

        fraud_amounts = [a for a, l in zip(amounts, labels) if l == 1]
        loss = args.loss if args.loss is not None else (
            float(np.mean(fraud_amounts)) if fraud_amounts else 450.0
        )
        costs = CostModel(loss, args.false_decline, args.review)

        from sklearn.metrics import roc_auc_score

        auc = roc_auc_score(labels, scores) if len(set(labels)) > 1 else float("nan")
        print(f"\nscored {len(scores)} ({int(labels.sum())} fraud)  ensemble AUC {auc:.3f}")
        print(f"ensemble score: min {scores.min():.3f}  mean {scores.mean():.3f}  max {scores.max():.3f}")
        print(f"prevalence {pi:.5f}  ({basis})")
        print(f"costs: missed fraud {loss:.2f}, false decline {args.false_decline}, review {args.review}")

        rec = recommend_threshold(labels, scores, prevalence=pi, costs=costs, current_threshold=0.80)
        if rec.get("status") != "ok":
            print("cannot recommend:", rec.get("note"))
            return 1

        r, c = rec["recommended"], rec["current"]
        print(f"\n{'':12} {'thresh':>7} {'tpr':>7} {'fpr':>8} {'alerts/10k':>11} {'block rate':>11}")
        for label, row in (("current", c), ("recommended", r)):
            block_rate = float((scores >= row["threshold"]).mean())
            print(f"{label:12} {row['threshold']:>7.2f} {row['tpr']:>7.3f} {row['fpr']:>8.4f} "
                  f"{row['alerts_per_10k']:>11.1f} {block_rate:>10.1%}")

        print("\nsensitivity to the cost ratio:")
        for s in sensitivity(labels, scores, prevalence=pi, costs=costs):
            print(f"   {s['fraud_loss_to_false_decline_ratio']:>4}x -> {s['recommended_threshold']:.2f}")

        chosen = r["threshold"]
        sample_rate = float((scores >= chosen).mean())
        alert_rate = r["alerts_per_10k"] / 10_000.0   # at deployment prevalence
        print(
            f"\nat {chosen:.2f}: {sample_rate:.1%} of the labelled sample, "
            f"{alert_rate:.2%} of real traffic ({r['alerts_per_10k']:.0f} per 10k)"
        )
        if not (MIN_SANE <= chosen <= MAX_SANE) or alert_rate > MAX_ALERT_RATE:
            print(
                f"\nREFUSING to apply {chosen:.2f}: {alert_rate:.2%} of real traffic would alert "
                f"(sane band {MIN_SANE}-{MAX_SANE}, max {MAX_ALERT_RATE:.0%}).\n"
                "That normally means the prevalence is an artefact of a fully-labelled demo "
                "book, or the cost inputs are wrong. Fix the input, not the guardrail."
            )
            return 2

        if not args.apply:
            print(f"\n(dry run — pass --apply to write {chosen:.2f} to tone_config.fraud_policy)")
            return 0

        bank = (await db.execute(select(TenantBank).where(TenantBank.id == args.tenant))).scalars().first()
        cfg = dict(bank.tone_config or {})
        policy = dict(cfg.get("fraud_policy") or {})
        previous = policy.get("fraud_block_threshold", 0.80)
        policy["fraud_block_threshold"] = round(chosen, 3)
        policy["fraud_block_threshold_basis"] = {
            "calibrated_on": "ensemble_score",
            "prevalence": pi,
            "prevalence_basis": basis,
            "costs": costs.as_dict(),
            "n_scored": int(len(scores)),
            "alerts_per_10k_at_deployment": round(r["alerts_per_10k"], 1),
            "tpr_at_threshold": round(r["tpr"], 4),
            "fpr_at_threshold": round(r["fpr"], 5),
            "previous": previous,
        }
        cfg["fraud_policy"] = policy
        bank.tone_config = cfg
        # tone_config is JSON; SQLAlchemy needs telling the dict was replaced.
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(bank, "tone_config")
        await db.commit()
        print(f"\napplied: fraud_block_threshold {previous} -> {chosen:.3f} for {bank.name}")
        return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
