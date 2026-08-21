"""Produce a fraud-model validation report — the exhibit a bank's fraud team asks for.

Two input modes:

  1) A predictions CSV (portable — this is what a shadow pilot yields):
       cd backend && python scripts/validate_fraud_model.py \
           --predictions preds.csv --out report.html
     CSV columns: y_true (0/1), score (0..1); optional: amount, challenger_score.

  2) Straight from a TRAINED upload already in the DB (scores real rows through the model):
       cd backend && python scripts/validate_fraud_model.py --from-upload <upload_uuid>

Writes <out>.html (open in a browser / hand to the bank) and <out>.json.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sys
import uuid
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.services.fraud_validation import compute_validation, render_html_report  # noqa: E402


def _load_predictions_csv(path: str):
    y_true, score, amount, challenger = [], [], [], []
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        cols = {c.lower(): c for c in (reader.fieldnames or [])}
        yt_c = cols.get("y_true") or cols.get("label") or cols.get("true")
        sc_c = cols.get("score") or cols.get("y_score") or cols.get("proba")
        am_c = cols.get("amount")
        ch_c = cols.get("challenger_score") or cols.get("challenger")
        if not yt_c or not sc_c:
            raise SystemExit("CSV needs at least 'y_true' and 'score' columns.")
        for row in reader:
            try:
                y_true.append(int(float(row[yt_c])))
                score.append(float(row[sc_c]))
            except (ValueError, TypeError, KeyError):
                continue
            if am_c:
                try:
                    amount.append(float(row[am_c]))
                except (ValueError, TypeError):
                    amount.append(0.0)
            if ch_c:
                try:
                    challenger.append(float(row[ch_c]))
                except (ValueError, TypeError):
                    challenger.append(0.0)
    return y_true, score, (amount or None), (challenger or None)


async def _predictions_from_upload(upload_id: uuid.UUID):
    """Score every labeled row of a TRAINED fraud upload through the real model."""
    import numpy as np
    from sqlalchemy import select
    from app.database import AsyncAdminSessionLocal
    from app.models.training_data import TrainingUpload, TrainingUploadRow
    from app.models import Transaction, FraudOutcome, Customer
    from app.services.feature_engine import build_feature_vector, FEATURE_NAMES
    from app.services.fraud_upload_eval import _load_fraud_predictor, _label_from_classification

    predict_fn = _load_fraud_predictor()
    y_true, score, amount = [], [], []
    async with AsyncAdminSessionLocal() as db:
        up = (await db.execute(select(TrainingUpload).where(TrainingUpload.id == upload_id))).scalar_one_or_none()
        if not up:
            raise SystemExit(f"Upload not found: {upload_id}")
        # tenant_id comes from the upload, not the row (the CSV need not carry it).
        upload_tid = up.tenant_id or ((up.meta or {}).get("tenant_id"))
        rows = (await db.execute(
            select(TrainingUploadRow).where(TrainingUploadRow.upload_id == upload_id)
            .order_by(TrainingUploadRow.row_index.asc())
        )).scalars().all()
        for r in rows:
            p = r.payload or {}
            ext = (p.get("external_tx_id") or p.get("transaction_id") or "").strip()
            tid_s = (p.get("tenant_id") or "").strip() or str(upload_tid or "")
            y = _label_from_classification(p.get("classification") or "")
            if not ext or not tid_s or y is None:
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
            X = np.asarray([[float(fv.get(n, 0.0)) for n in FEATURE_NAMES]])
            s = float(predict_fn(X)[0])
            y_true.append(int(y))
            score.append(s)
            amount.append(float(tx.amount or 0.0))
    return y_true, score, (amount or None), None


def main() -> int:
    ap = argparse.ArgumentParser(description="Fraud model validation report")
    ap.add_argument("--predictions", help="CSV with y_true, score [, amount, challenger_score]")
    ap.add_argument("--from-upload", help="TRAINED fraud upload UUID to score through the model")
    ap.add_argument("--block-threshold", type=float, default=0.80)
    ap.add_argument("--otp-threshold", type=float, default=0.55)
    ap.add_argument("--title", default="Fraud Model — Validation Report")
    ap.add_argument("--subtitle", default="")
    ap.add_argument("--out", default="fraud_validation_report")
    args = ap.parse_args()

    if args.from_upload:
        y_true, score, amount, challenger = asyncio.run(_predictions_from_upload(uuid.UUID(args.from_upload)))
    elif args.predictions:
        y_true, score, amount, challenger = _load_predictions_csv(args.predictions)
    else:
        raise SystemExit("Provide --predictions <csv> or --from-upload <uuid>.")

    if not y_true:
        raise SystemExit("No usable labeled rows found.")

    result = compute_validation(
        y_true, score, amounts=amount, block_threshold=args.block_threshold,
        otp_threshold=args.otp_threshold, challenger_score=challenger,
    )
    out_json = Path(f"{args.out}.json")
    out_html = Path(f"{args.out}.html")
    out_json.write_text(json.dumps(result, indent=2), encoding="utf-8")
    out_html.write_text(render_html_report(result, title=args.title, subtitle=args.subtitle), encoding="utf-8")

    b = result["at_block"]
    print(f"Rows evaluated: {result['n']:,}  ({result['n_fraud']:,} fraud, {result['prevalence']*100:.1f}%)")
    print(f"AUC: {result['auc']}")
    print(f"At block {result['block_threshold']:.2f} → detection {b['detection_rate']*100:.1f}% · "
          f"false-positive {b['false_positive_rate']*100:.1f}% · precision {b['precision']*100:.1f}%")
    print(f"Report: {out_html}  ·  JSON: {out_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
