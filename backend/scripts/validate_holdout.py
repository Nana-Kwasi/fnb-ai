"""Honest holdout validation: train on 80%, measure on the 20% the model never saw.

Unlike scoring the training data (which flatters the model), this fits a fresh classifier
on a train split and evaluates on a held-out split — the real test of whether the model
generalizes. Produces the same shareable HTML/JSON validation report.

  cd backend && python scripts/validate_holdout.py --from-upload <fraud_upload_uuid>
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path

import numpy as np

BACKEND = Path(__file__).resolve().parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.services.fraud_validation import compute_validation, render_html_report  # noqa: E402


async def _feature_matrix_from_upload(upload_id: uuid.UUID):
    """Build the (X, y, amount) matrix for every labeled row of a fraud upload."""
    from sqlalchemy import select
    from app.database import AsyncAdminSessionLocal
    from app.models.training_data import TrainingUpload, TrainingUploadRow
    from app.models import Transaction, Customer
    from app.services.feature_engine import build_feature_vector, FEATURE_NAMES
    from app.services.fraud_upload_eval import _label_from_classification

    X, y, amounts = [], [], []
    async with AsyncAdminSessionLocal() as db:
        up = (await db.execute(select(TrainingUpload).where(TrainingUpload.id == upload_id))).scalar_one_or_none()
        if not up:
            raise SystemExit(f"Upload not found: {upload_id}")
        upload_tid = up.tenant_id or ((up.meta or {}).get("tenant_id"))
        rows = (await db.execute(
            select(TrainingUploadRow).where(TrainingUploadRow.upload_id == upload_id)
            .order_by(TrainingUploadRow.row_index.asc())
        )).scalars().all()
        for r in rows:
            p = r.payload or {}
            ext = (p.get("external_tx_id") or p.get("transaction_id") or "").strip()
            tid_s = (p.get("tenant_id") or "").strip() or str(upload_tid or "")
            label = _label_from_classification(p.get("classification") or "")
            if not ext or not tid_s or label is None:
                continue
            try:
                tid = uuid.UUID(tid_s)
            except ValueError:
                continue
            got = (await db.execute(
                select(Transaction, Customer)
                .join(Customer, Customer.id == Transaction.customer_id)
                .where(Transaction.tenant_id == tid, Transaction.external_tx_id == ext).limit(1)
            )).one_or_none()
            if not got:
                continue
            tx, cust = got
            fv = await build_feature_vector(
                db, str(tx.tenant_id), str(tx.customer_id), float(tx.amount), tx.currency or "USD",
                tx.merchant_category, tx.merchant_id, tx.device_id, tx.channel, tx.tx_timestamp,
                float(cust.risk_score), location_country=tx.location_country, ip_address=tx.ip_address_hash,
            )
            X.append([float(fv.get(n, 0.0)) for n in FEATURE_NAMES])
            y.append(int(label))
            amounts.append(float(tx.amount or 0.0))
    return np.asarray(X, dtype=float), np.asarray(y, dtype=int), np.asarray(amounts, dtype=float)


def _stratified_split(y: np.ndarray, holdout_ratio: float, seed: int):
    rng = np.random.default_rng(seed)
    train_idx, hold_idx = [], []
    for cls in np.unique(y):
        idx = np.where(y == cls)[0]
        rng.shuffle(idx)
        cut = int(round(len(idx) * (1 - holdout_ratio)))
        train_idx.extend(idx[:cut].tolist())
        hold_idx.extend(idx[cut:].tolist())
    rng.shuffle(train_idx)
    rng.shuffle(hold_idx)
    return np.asarray(train_idx), np.asarray(hold_idx)


def _fit_classifier(X_tr, y_tr):
    try:
        import lightgbm as lgb

        clf = lgb.LGBMClassifier(n_estimators=300, learning_rate=0.05, num_leaves=31,
                                 subsample=0.9, colsample_bytree=0.9, random_state=42, verbose=-1)
        clf.fit(X_tr, y_tr)
        return lambda X: clf.predict_proba(X)[:, 1], "LightGBM"
    except Exception:
        from sklearn.ensemble import GradientBoostingClassifier

        clf = GradientBoostingClassifier(random_state=42)
        clf.fit(X_tr, y_tr)
        return lambda X: clf.predict_proba(X)[:, 1], "GradientBoosting"


def main() -> int:
    ap = argparse.ArgumentParser(description="Honest holdout fraud validation")
    ap.add_argument("--from-upload", required=True)
    ap.add_argument("--holdout", type=float, default=0.20)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--block-threshold", type=float, default=0.80)
    ap.add_argument("--otp-threshold", type=float, default=0.55)
    ap.add_argument("--title", default="Fraud Model — Holdout Validation")
    ap.add_argument("--out", default="fraud_holdout_report")
    args = ap.parse_args()

    X, y, amounts = asyncio.run(_feature_matrix_from_upload(uuid.UUID(args.from_upload)))
    if len(y) < 40 or len(np.unique(y)) < 2:
        raise SystemExit(f"Need >=40 rows with both classes; got {len(y)} ({int(np.sum(y))} fraud).")

    tr, ho = _stratified_split(y, args.holdout, args.seed)
    predict_fn, algo = _fit_classifier(X[tr], y[tr])
    scores_ho = np.clip(predict_fn(X[ho]), 0.0, 1.0)

    subtitle = (f"Trained on {len(tr):,} payments, measured on {len(ho):,} the model never saw "
                f"({algo}, {int(args.holdout*100)}% stratified holdout)")
    result = compute_validation(
        y[ho].tolist(), scores_ho.tolist(), amounts=amounts[ho].tolist(),
        block_threshold=args.block_threshold, otp_threshold=args.otp_threshold,
    )
    Path(f"{args.out}.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    Path(f"{args.out}.html").write_text(render_html_report(result, title=args.title, subtitle=subtitle), encoding="utf-8")

    b = result["at_block"]
    print(f"Train {len(tr):,} · Holdout {len(ho):,} ({int(np.sum(y[ho]))} fraud) · {algo}")
    print(f"HOLDOUT AUC: {result['auc']}")
    print(f"At block {args.block_threshold:.2f} → detection {b['detection_rate']*100:.1f}% · "
          f"false-positive {b['false_positive_rate']*100:.1f}% · precision {b['precision']*100:.1f}%")
    print(f"Report: {args.out}.html")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
