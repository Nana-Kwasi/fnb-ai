"""Fit a calibrator that turns the blended ensemble score into a probability of fraud.

Why the ensemble and not the model
----------------------------------
The LightGBM component is already isotonic-calibrated, but the weighted blend applied after
it — model, isolation forest, rules, network, graph, adaptive — destroys that property.
Measured on held-out data before this existed, a blended score of 0.475 carried a 92.9%
fraud rate and 0.118 carried 6.3%: the ranking was sound, the number was fiction. Every
threshold, exposure limit and customer-facing explanation derived from that number was
therefore wrong, so the calibration has to be fitted on what the decision actually sees.

Method
------
Score a *true holdout* — transactions after the training split boundary, which the model was
never fitted on — through the real production path with calibration switched off, then fit
isotonic regression from raw blend to observed fraud rate. Isotonic is used because it is
monotone (it can never reorder transactions, so discrimination is preserved exactly) and
makes no assumption about the shape of the distortion, which here is severe and non-linear.

Fitted per tenant and saved into the tenant's own model directory, so it travels with the
model that produced it and per-tenant routing picks up the matching calibrator.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

import numpy as np

# A holdout smaller than this cannot support a trustworthy calibration curve; the tenant
# keeps its uncalibrated score rather than getting a confidently wrong mapping.
MIN_HOLDOUT_ROWS = 300
MIN_HOLDOUT_FRAUD = 20


def _reliability(y: np.ndarray, p: np.ndarray, bins: int = 8) -> Dict[str, Any]:
    """Expected calibration error and the curve behind it."""
    edges = np.linspace(0.0, 1.0, bins + 1)
    curve, ece = [], 0.0
    for i in range(bins):
        lo, hi = edges[i], edges[i + 1]
        m = (p >= lo) & (p < hi) if i < bins - 1 else (p >= lo) & (p <= hi)
        if not m.sum():
            continue
        pred, act = float(p[m].mean()), float(y[m].mean())
        curve.append({"band": f"{lo:.2f}-{hi:.2f}", "n": int(m.sum()),
                      "predicted": pred, "actual": act})
        ece += (m.sum() / len(p)) * abs(pred - act)
    return {"ece": float(ece), "curve": curve}


async def calibrate_tenant_ensemble(
    db, tenant_id: str | list[str], model_dir: Path, holdout_from: datetime | None = None
) -> Dict[str, Any]:
    """Fit the calibrator that maps a blended ensemble score to a probability of fraud.

    ``tenant_id`` accepts a list so the shared base model can be calibrated on the same
    population it was trained on. That model is trained across several books, and calibrating
    it against one of them would fit that book's mix of fraud rather than the mix it actually
    scores. A per-tenant model still passes a single id.
    """
    from sklearn.isotonic import IsotonicRegression
    from sqlalchemy import text

    from app.services.feature_engine import build_feature_vector
    from app.services.fraud_engine import ensure_fraud_models_loaded, score_and_explain

    ensure_fraud_models_loaded()

    tenant_ids = [tenant_id] if isinstance(tenant_id, str) else list(tenant_id)
    if not tenant_ids:
        return {"ok": False, "reason": "no tenants given"}
    # asyncpg has no IN-list binding, so the ids are expanded into named parameters. They
    # come from the tenant table rather than from a request, but they are still bound rather
    # than interpolated.
    id_params = {f"tid{i}": t for i, t in enumerate(tenant_ids)}
    id_sql = ", ".join(f":{k}" for k in id_params)

    if holdout_from is None:
        # Default to the last third of the labelled history. The model was trained on a
        # chronological split, so a later window is genuinely unseen — calibrating on
        # training data would fit the noise the model already memorised.
        bounds = (await db.execute(
            text(f"""select min(t.tx_timestamp), max(t.tx_timestamp)
                    from transactions t join fraud_outcomes f on f.transaction_id = t.id
                    where t.tenant_id in ({id_sql})"""), id_params)).first()
        if not bounds or bounds[0] is None:
            return {"ok": False, "reason": "no labelled history"}
        lo, hi = bounds
        holdout_from = lo + (hi - lo) * 2 / 3

    rows = (await db.execute(
        text(f"""
            select t.tenant_id, t.customer_id, t.amount, t.currency, t.merchant_category,
                   t.merchant_id, t.device_id, t.channel, t.tx_timestamp, t.location_country,
                   t.ip_address_hash, c.risk_score,
                   case when f.classification = 'CONFIRMED_FRAUD' then 1 else 0 end as y
            from transactions t
            join fraud_outcomes f on f.transaction_id = t.id
            join customers c on c.id = t.customer_id
            where t.tenant_id in ({id_sql})
              and t.tx_timestamp >= :since
              and f.classification in ('CONFIRMED_FRAUD', 'CONFIRMED_LEGIT', 'FALSE_POSITIVE')
            order by t.tx_timestamp
        """), {**id_params, "since": holdout_from})).all()

    if len(rows) < MIN_HOLDOUT_ROWS:
        return {"ok": False, "reason": f"holdout too small ({len(rows)} < {MIN_HOLDOUT_ROWS})"}

    raw, y = [], []
    for r in rows:
        # Features and scoring are both scoped to the row's own tenant, so a multi-tenant
        # calibration set never lets one bank's history leak into another's feature values.
        row_tid = str(r[0])
        fv = await build_feature_vector(
            db, row_tid, str(r[1]), float(r[2]), r[3], r[4], r[5], r[6], r[7], r[8],
            float(r[11]), location_country=r[9], ip_address=r[10],
        )
        # apply_calibration=False: fitting must observe the raw blend, not a partially
        # calibrated one, or each run would calibrate the previous run's output.
        sc = await score_and_explain(db, row_tid, fv, apply_calibration=False)
        raw.append(float(sc[4]))
        y.append(int(r[12]))

    raw_a, y_a = np.asarray(raw, dtype=float), np.asarray(y, dtype=int)
    if int(y_a.sum()) < MIN_HOLDOUT_FRAUD:
        return {"ok": False, "reason": f"too few fraud cases ({int(y_a.sum())} < {MIN_HOLDOUT_FRAUD})"}

    # Honest evaluation: isotonic reproduces its own training data almost exactly, so an
    # in-sample ECE is always ~0 and says nothing. Fit on the earlier part of the holdout,
    # measure on the later part, then refit on everything for the artifact that ships —
    # the reported number comes from data the calibrator never saw.
    cut = int(len(raw_a) * 0.6)
    fit_iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)
    fit_iso.fit(raw_a[:cut], y_a[:cut])
    eval_raw, eval_y = raw_a[cut:], y_a[cut:]
    eval_cal = np.clip(fit_iso.predict(eval_raw), 0.0, 1.0)
    before, after = _reliability(eval_y, eval_raw), _reliability(eval_y, eval_cal)

    iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)
    iso.fit(raw_a, y_a)
    calibrated = np.clip(iso.predict(raw_a), 0.0, 1.0)

    # Discrimination must be untouched — isotonic is monotone, so any AUC change would mean
    # something is wrong with the fit rather than with the calibration idea.
    from sklearn.metrics import roc_auc_score
    auc_before = float(roc_auc_score(eval_y, eval_raw)) if len(set(eval_y)) > 1 else None
    auc_after = float(roc_auc_score(eval_y, eval_cal)) if len(set(eval_y)) > 1 else None

    model_dir.mkdir(parents=True, exist_ok=True)
    import joblib

    joblib.dump(iso, model_dir / "ensemble_calibrator.joblib")
    meta = {
        "fitted_at": datetime.now(timezone.utc).isoformat(),
        "holdout_from": holdout_from.isoformat(),
        # Recorded so a stale calibrator is identifiable later: one fitted against tenants
        # that no longer exist, or against a book that has since been reseeded, is worse than
        # none — it silently reshapes every threshold.
        "tenant_ids": tenant_ids,
        "n": len(y_a), "n_fraud": int(y_a.sum()),
        "n_eval": int(len(eval_y)), "n_eval_fraud": int(eval_y.sum()),
        "evaluation": "out-of-sample: fitted on the first 60% of the holdout, measured on the rest",
        "ece_before": before["ece"], "ece_after": after["ece"],
        "auc_before": auc_before, "auc_after": auc_after,
        "reliability_before": before["curve"], "reliability_after": after["curve"],
    }
    (model_dir / "ensemble_calibration.json").write_text(json.dumps(meta, indent=1))
    return {"ok": True, **meta}


async def calibrate_all_tenants() -> Dict[str, Any]:
    """Refit every ensemble calibrator in use: the shared base model, then each per-tenant one.

    The base model was previously skipped entirely. This loop only visited tenants, and the
    base model is not a tenant — it has no row in tenant_banks and no directory under
    models/tenants — so the calibrator that most banks actually score against was never
    refreshed by the task whose whole job is keeping calibration fresh. It had in fact never
    been fitted at all: the file did not exist, the engine loaded None, and the blended score
    went to every threshold uncalibrated.
    """
    from sqlalchemy import text

    from app.database import AsyncAdminSessionLocal
    from app.model_paths import packaged_fraud_models_dir
    from app.tasks.train_tenant_fraud_models import _tenant_model_dir

    out = []
    async with AsyncAdminSessionLocal() as db:
        tenants = (await db.execute(
            text("select id, name from tenant_banks order by name")
        )).all()

        # ── the shared base model ────────────────────────────────────────────────
        # Calibrated against every tenant that falls back to it, because that mixture is
        # what it actually scores. Fitting it to one book would bake in that book's fraud
        # rate; tenants with their own model are excluded because they never use this one.
        base_dir = packaged_fraud_models_dir()
        base_tenants = [
            str(tid) for tid, _ in tenants
            if not (_tenant_model_dir(str(tid)) / "lgb_fraud.txt").exists()
        ]
        if base_tenants and (base_dir / "lgb_fraud.txt").exists():
            try:
                r = await calibrate_tenant_ensemble(db, base_tenants, base_dir)
            except Exception as exc:  # noqa: BLE001
                r = {"ok": False, "reason": str(exc)[:200]}
            out.append({"tenant": "(shared base model)", **r})
        else:
            out.append({
                "tenant": "(shared base model)", "ok": False,
                "reason": "no base model on disk" if base_tenants
                          else "every tenant has its own model",
            })

        # ── per-tenant models ────────────────────────────────────────────────────
        for tid, name in tenants:
            d = _tenant_model_dir(str(tid))
            if not (d / "lgb_fraud.txt").exists():
                out.append({"tenant": name, "ok": False, "reason": "uses the shared base model"})
                continue
            try:
                r = await calibrate_tenant_ensemble(db, str(tid), d)
            except Exception as exc:  # noqa: BLE001
                r = {"ok": False, "reason": str(exc)[:200]}
            out.append({"tenant": name, **r})
    return {"tenants": out}
