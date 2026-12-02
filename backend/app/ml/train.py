"""
Train LightGBM + Isolation Forest for fraud detection.

Outputs: models/fraud/lgb_fraud.txt (or sklearn_fraud.joblib if LightGBM unavailable),
         models/fraud/isolation_forest.joblib

Run from repo root:
    python -m app.ml.train              # synthetic fallback (default)
    FRAUD_TRAIN_MODE=real python -m app.ml.train  # train from historical data + FraudOutcome labels

Optional:
    FRAUD_TRAIN_SAMPLES=200  (synthetic sample size)
    FRAUD_TRAIN_LIMIT=5000   (max real labelled rows to use)
"""
import asyncio
import json
import math
import os
import time
from pathlib import Path
from typing import Tuple, List

import joblib
import numpy as np
from sklearn.ensemble import GradientBoostingClassifier, IsolationForest
from sklearn.metrics import roc_auc_score, brier_score_loss, precision_recall_curve, roc_curve
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression

from sqlalchemy import select
# Training reads labelled history across every tenant, which no single RLS tenant
# context can satisfy; use the owner connection rather than the API role.
from app.database import AsyncAdminSessionLocal as AsyncSessionLocal
from app.models import Transaction, Customer, FraudOutcome
from app.services.feature_engine import FEATURE_NAMES, build_feature_vector
from app.ml.model_card import generate_model_card
from app.ml.bias_audit import run_bias_audit
from app.model_paths import packaged_fraud_models_dir

from datetime import datetime, timezone

try:
    import lightgbm as lgb
    _HAS_LGB = True
except Exception:
    _HAS_LGB = False


def make_synthetic(n_legit: int = 160, n_fraud: int = 40) -> Tuple[np.ndarray, np.ndarray]:
    """
    Generate synthetic training data covering all features in FEATURE_NAMES.
    New features are populated with realistic distributions that preserve
    the fraud/legit signal direction.
    """
    import math as _math
    np.random.seed(42)
    n = n_legit + n_fraud

    amount = np.concatenate([
        np.random.lognormal(5, 1.5, n_legit),
        np.random.lognormal(7, 2, n_fraud),
    ])
    txn_1h = np.concatenate([
        np.random.poisson(0.3, n_legit),
        np.random.poisson(2.5, n_fraud),
    ])
    txn_24h = np.concatenate([
        np.random.poisson(3, n_legit),
        np.random.poisson(12, n_fraud),
    ])
    txn_7d = txn_24h * 3 + np.random.poisson(5, n)
    total_1h = amount * 0.1 + np.random.exponential(50, n)
    total_24h = amount * 2 + np.random.exponential(200, n)
    total_7d = total_24h * 3 + np.random.exponential(500, n)
    avg_24h = np.maximum(total_24h / (txn_24h + 1), 1)
    amount_vs_avg = np.minimum(amount / avg_24h, 10)
    is_new_device = np.concatenate([
        np.random.binomial(1, 0.1, n_legit),
        np.random.binomial(1, 0.6, n_fraud),
    ])
    hour = np.random.randint(0, 24, n)
    is_weekend = np.random.binomial(1, 0.3, n)
    days_since = np.concatenate([
        np.random.exponential(5, n_legit),
        np.random.exponential(30, n_fraud),
    ])
    customer_risk = np.concatenate([
        np.random.beta(1, 10, n_legit),
        np.random.beta(3, 5, n_fraud),
    ])
    merchant_cat_risk = np.random.binomial(1, 0.1, n).astype(float)

    # New features
    impossible_travel = np.concatenate([
        np.random.binomial(1, 0.005, n_legit),
        np.random.binomial(1, 0.12, n_fraud),
    ]).astype(float)
    travel_speed_kmh = np.where(impossible_travel == 1,
                                np.random.uniform(1000, 8000, n),
                                np.random.uniform(0, 400, n))
    velocity_ewma_1h = np.concatenate([
        np.random.exponential(0.3, n_legit),
        np.random.exponential(2.0, n_fraud),
    ])
    velocity_ewma_24h = np.concatenate([
        np.random.exponential(2.0, n_legit),
        np.random.exponential(8.0, n_fraud),
    ])
    amount_log_scaled = np.clip(
        np.log1p(amount) / _math.log1p(100_000.0), 0.0, 1.0
    )
    biometric_confidence = np.concatenate([
        np.random.beta(8, 2, n_legit),   # legit: usually high confidence
        np.random.beta(2, 5, n_fraud),   # fraud: usually low confidence
    ])
    typing_speed_dev = np.concatenate([
        np.random.exponential(0.1, n_legit),
        np.random.exponential(0.6, n_fraud),
    ])
    touch_pressure_dev = np.concatenate([
        np.random.exponential(0.08, n_legit),
        np.random.exponential(0.5, n_fraud),
    ])
    session_age = np.concatenate([
        np.random.exponential(300, n_legit),
        np.random.exponential(30, n_fraud),   # fraud: very short sessions
    ])
    biometric_signals_present = np.random.binomial(1, 0.7, n).astype(float)
    graph_account_risk = np.concatenate([
        np.random.beta(1, 8, n_legit),
        np.random.beta(4, 3, n_fraud),
    ])

    # Build base feature matrix matching FEATURE_NAMES order
    base_features = np.column_stack([
        amount, txn_1h, total_1h, txn_24h, total_24h, txn_7d, total_7d,
        amount_vs_avg, is_new_device, hour, is_weekend, days_since,
        customer_risk, merchant_cat_risk,
    ])
    n_base = base_features.shape[1]  # 14 base features

    # Pad network/ring/fingerprint features with zeros for synthetic data
    n_network = len(FEATURE_NAMES) - n_base - 10  # 10 new features at end
    if n_network < 0:
        n_network = 0
    network_zeros = np.zeros((n, max(0, n_network)))

    new_features = np.column_stack([
        impossible_travel, travel_speed_kmh,
        velocity_ewma_1h, velocity_ewma_24h,
        amount_log_scaled,
        biometric_confidence, typing_speed_dev, touch_pressure_dev,
        session_age, biometric_signals_present,
        graph_account_risk,
    ])

    X = np.column_stack([base_features, network_zeros, new_features])

    # Truncate or pad to exactly len(FEATURE_NAMES) columns
    target_cols = len(FEATURE_NAMES)
    if X.shape[1] > target_cols:
        X = X[:, :target_cols]
    elif X.shape[1] < target_cols:
        pad = np.zeros((n, target_cols - X.shape[1]))
        X = np.column_stack([X, pad])

    y = np.array([0] * n_legit + [1] * n_fraud)
    return X, y


async def _load_real_samples(
    limit: int | None = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """
    Load labelled transactions from the database and build feature matrix + labels.

    Uses FraudOutcome.classification as the supervised label and build_feature_vector
    to generate the input features so train-time features match serving.

    Returns (X, y, timestamps, countries); timestamps drive the chronological validation
    split, and countries are carried for the fairness audit only — never as a feature.
    The query is ordered by tx_timestamp so that a LIMIT takes a contiguous, ordered
    and reproducible block of history. Without the ORDER BY the database was free to
    return any rows it liked, so a limit smaller than the labelled set silently
    discarded an unknown share of the (already rare) fraud cases and made successive
    training runs non-reproducible.
    """
    # FRAUD_TRAIN_TENANT_ID scopes training to a single tenant. Without it every tenant's
    # model would be trained on every other tenant's transactions, which is both a data
    # governance problem a bank will raise immediately and a modelling one: tenants have
    # different books and different data-generating processes, so a shared model learns an
    # average of patterns that belong to nobody.
    # Accepts one id or a comma-separated list. A shared base model trained across every
    # tenant inherits the most extreme book in the set: one test tenant here carried 20.7%
    # fraud against 12% elsewhere and average amounts 7.5x higher, and at 21% of the rows it
    # dragged the training prior from 8.6% to 15% and re-created the amount/fraud correlation
    # the seeding work had just removed. Naming the tenants to train on is how you keep a
    # base model representative of the books it will actually score.
    tenant_ids = [t.strip() for t in (os.getenv("FRAUD_TRAIN_TENANT_ID") or "").split(",") if t.strip()]

    async with AsyncSessionLocal() as db:
        stmt = (
            select(Transaction, FraudOutcome)
            .join(FraudOutcome, FraudOutcome.transaction_id == Transaction.id)
            .order_by(Transaction.tx_timestamp)
        )
        if tenant_ids:
            stmt = stmt.where(Transaction.tenant_id.in_(tenant_ids))
            print(f"Training scoped to {len(tenant_ids)} tenant(s): {', '.join(tenant_ids)}")
        # No limit means all labelled history. This previously fell back to 10,000 rows even
        # when the caller asked for everything, and combined with the ORDER BY that silently
        # truncated training to the oldest slice of the book — the period before the data
        # carries its risk signal — while reporting the run as if it had used the whole set.
        if limit:
            stmt = stmt.limit(limit)
        result = await db.execute(stmt)
        rows = result.all()
        if not rows:
            raise RuntimeError("No labelled FraudOutcome rows found; cannot train in real-data mode.")

        total = len(rows)
        customer_ids = {row[0].customer_id for row in rows}
        cust_result = await db.execute(select(Customer).where(Customer.id.in_(customer_ids)))
        customer_map = {c.id: c for c in cust_result.scalars().unique().all()}
        print(f"Building features for {total} labelled transactions (this can take a while)...")

        X_list: list[list[float]] = []
        y_list: list[int] = []
        ts_list: list[float] = []
        country_list: list[str] = []
        step = max(500, total // 20)

        for i, row in enumerate(rows):
            if (i + 1) % step == 0 or i == 0:
                print(f"  ... {i + 1}/{total}")
            tx: Transaction = row[0]
            outcome: FraudOutcome = row[1]

            cust = customer_map.get(tx.customer_id)
            if not cust:
                continue

            fv = await build_feature_vector(
                db,
                str(tx.tenant_id),
                str(tx.customer_id),
                float(tx.amount),
                tx.currency or "USD",
                tx.merchant_category,
                tx.merchant_id,
                tx.device_id,
                tx.channel,
                tx.tx_timestamp,
                float(cust.risk_score),
                location_country=tx.location_country,
                ip_address=tx.ip_address_hash,
            )
            X_list.append([fv.get(name, 0.0) for name in FEATURE_NAMES])

            if outcome.classification == "CONFIRMED_FRAUD":
                y_list.append(1)
            elif outcome.classification in ("FALSE_POSITIVE", "CONFIRMED_LEGIT"):
                y_list.append(0)
            else:
                # Unknown label – skip
                X_list.pop()
                continue
            ts_list.append(tx.tx_timestamp.timestamp())
            country_list.append((tx.location_country or "UNKNOWN").upper())

        if not X_list:
            raise RuntimeError("No usable labelled samples after feature generation.")

        X = np.asarray(X_list, dtype=np.float32)
        y = np.asarray(y_list, dtype=np.int32)
        ts = np.asarray(ts_list, dtype=np.float64)
        countries = np.asarray(country_list, dtype=object)
        return X, y, ts, countries


def _focal_loss_objective(y_pred: np.ndarray, dtrain, gamma: float = 2.0, alpha: float = 0.25):
    """
    Focal loss custom objective for LightGBM.

    Focal loss down-weights easy negatives so the model focuses on hard cases.
    Reference: Lin et al. (2017) "Focal Loss for Dense Object Detection".
    """
    y_true = dtrain.get_label()
    p = 1.0 / (1.0 + np.exp(-y_pred))
    p = np.clip(p, 1e-7, 1 - 1e-7)

    # Gradient
    grad = np.where(
        y_true == 1,
        -alpha * (1 - p) ** gamma * (gamma * p * np.log(p) + p - 1),
        (1 - alpha) * p ** gamma * (gamma * (1 - p) * np.log(1 - p) + p),
    )
    # Hessian (approximation for stability)
    hess = np.where(
        y_true == 1,
        alpha * (1 - p) ** gamma * (1 + gamma * p) * p * (1 - p),
        (1 - alpha) * p ** gamma * (1 + gamma * (1 - p)) * p * (1 - p),
    )
    hess = np.maximum(hess, 1e-6)
    return grad, hess


def _train_supervised(
    X_train: np.ndarray,
    y_train: np.ndarray,
    X_val: np.ndarray,
    y_val: np.ndarray,
    out_dir: Path,
    sample_weights: np.ndarray | None = None,
) -> List[dict]:
    """
    Train primary fraud model.

    Uses dynamic class weights instead of SMOTE — more statistically sound for
    extreme imbalance. Optionally applies focal loss (set FRAUD_USE_FOCAL_LOSS=1).

    Returns feature importances list.
    """
    # Dynamic scale_pos_weight: ratio of negatives to positives
    n_pos = max(int(y_train.sum()), 1)
    n_neg = max(len(y_train) - n_pos, 1)
    scale_pos_weight = n_neg / n_pos
    print(f"Class imbalance — negatives: {n_neg}, positives: {n_pos}, scale_pos_weight: {scale_pos_weight:.1f}")

    use_focal = os.getenv("FRAUD_USE_FOCAL_LOSS", "0").strip().lower() in ("1", "true", "yes")

    if _HAS_LGB:
        lgb_data = lgb.Dataset(X_train, label=y_train, weight=sample_weights)
        lgb_val = lgb.Dataset(X_val, label=y_val, reference=lgb_data)

        if use_focal:
            print("Using focal loss objective")
            params = {
                "objective": "binary",  # ignored when custom fobj provided, but needed for eval
                "metric": "auc",
                "num_leaves": 63,
                "learning_rate": 0.05,
                "feature_fraction": 0.8,
                "min_child_samples": 10,
                "verbosity": -1,
            }
            fobj = lambda y_pred, dtrain: _focal_loss_objective(y_pred, dtrain, gamma=2.0, alpha=0.25)
            n_rounds = 200 if len(X_train) < 500 else 400
            model = lgb.train(
                params,
                lgb_data,
                num_boost_round=n_rounds,
                fobj=fobj,
                valid_sets=[lgb_val],
                callbacks=[lgb.early_stopping(30, verbose=False), lgb.log_evaluation(50)],
            )
        else:
            params = {
                "objective": "binary",
                "metric": "auc",
                "scale_pos_weight": scale_pos_weight,
                "num_leaves": 63,
                "learning_rate": 0.05,
                "feature_fraction": 0.8,
                "bagging_fraction": 0.8,
                "bagging_freq": 5,
                "min_child_samples": 10,
                "lambda_l1": 0.1,
                "lambda_l2": 0.1,
                "verbosity": -1,
            }
            n_rounds = 150 if len(X_train) < 500 else 400
            model = lgb.train(
                params,
                lgb_data,
                num_boost_round=n_rounds,
                valid_sets=[lgb_val],
                callbacks=[lgb.early_stopping(30, verbose=False), lgb.log_evaluation(50)],
            )

        model.save_model(str(out_dir / "lgb_fraud.txt"))

        feature_importances = []
        try:
            importances = model.feature_importance(importance_type="gain")
            # Pad importances if model was trained on fewer features than current FEATURE_NAMES
            if len(importances) < len(FEATURE_NAMES):
                importances = list(importances) + [0.0] * (len(FEATURE_NAMES) - len(importances))
            fi = [
                {"feature": name, "importance_gain": float(imp)}
                for name, imp in zip(FEATURE_NAMES, importances)
            ]
            with open(out_dir / "feature_importances.json", "w", encoding="utf-8") as f:
                json.dump(fi, f, indent=2)
            top = sorted(fi, key=lambda x: x["importance_gain"], reverse=True)[:10]
            print("Top 10 features by gain:")
            for item in top:
                print(f"  {item['feature']}: {item['importance_gain']:.4f}")
            feature_importances = fi
        except Exception as exc:
            print("Warning: could not compute feature importances:", exc)

        return feature_importances
    else:
        print("LightGBM not available, using sklearn GradientBoostingClassifier")
        sw = sample_weights if sample_weights is not None else None
        model = GradientBoostingClassifier(n_estimators=100, max_depth=5, random_state=42)
        model.fit(X_train, y_train, sample_weight=sw)
        joblib.dump(model, out_dir / "sklearn_fraud.joblib")
        return []


def _train_iso(X: np.ndarray, y: np.ndarray, out_dir: Path) -> None:
    X_legit = X[y == 0]
    iso = IsolationForest(n_estimators=100, contamination=0.02, random_state=42)
    iso.fit(X_legit)
    joblib.dump(iso, out_dir / "isolation_forest.joblib")


def _debug_scenarios(out_dir: Path, X_val: np.ndarray | None = None) -> None:
    """
    Simple sanity-check scenarios using the trained model.

    Builds synthetic feature vectors to simulate:
      - baseline transaction
      - card-testing (high fingerprint_repeat_count / velocity)
      - device ring (many accounts on one device)
      - high-risk merchant
    and prints model scores for each.
    """
    if not _HAS_LGB:
        return
    try:
        import lightgbm as lgb
        model = lgb.Booster(model_file=str(out_dir / "lgb_fraud.txt"))
    except Exception:
        return

    # Zero is not neutral for every feature. shortest_path_to_known_fraud uses 999 as
    # its "no path to any known fraud" sentinel, so a zero-filled vector describes an
    # account sitting directly on a fraud ring — the most suspicious value there is.
    # Filling the baseline with zeros pinned all four scenarios at maximum graph risk
    # and made their scores identical, which hid exactly the behaviour this check
    # exists to reveal.
    neutral = {
        "shortest_path_to_known_fraud": 999.0,
        "fraud_cluster_size": 1.0,
        "amount_vs_avg_ratio": 1.0,
        "days_since_last_txn": 3.0,
        "amount": 100.0,
        "hour_of_day": 14.0,
        "txn_count_24h": 3.0,
        "total_amount_24h": 300.0,
    }

    def make_vector(overrides: dict[str, float]) -> list[float]:
        base = {name: 0.0 for name in FEATURE_NAMES}
        base.update(neutral)
        base.update(overrides)
        return [base[name] for name in FEATURE_NAMES]

    # Each scenario moves the features that typology actually expresses, including the
    # velocity and recency signals the model leans on. Overriding only niche features
    # (as an earlier version did) produced identical scores across every scenario and
    # gave a false all-clear.
    scenarios = {
        "baseline": {},
        "card_testing": {
            "amount": 5.0,
            "txn_count_1h": 14.0,
            "total_amount_1h": 60.0,
            "days_since_last_txn": 0.002,
            "is_new_device": 1.0,
            "fingerprint_repeat_count": 10.0,
            "fingerprint_velocity_1h": 5.0,
        },
        "account_takeover": {
            "amount": 4200.0,
            "amount_vs_avg_ratio": 9.0,
            "is_new_device": 1.0,
            "impossible_travel": 1.0,
            "travel_speed_kmh": 4200.0,
            "days_since_last_txn": 0.01,
        },
        "device_ring": {
            "accounts_seen_for_device_7d": 10.0,
            "accounts_seen_for_device_30d": 18.0,
            "customers_seen_last_7d_for_device": 12.0,
            "device_risk_score": 0.9,
            "graph_risk_score": 0.8,
        },
        "high_risk_merchant": {
            "merchant_risk_score": 0.9,
            "merchant_fraud_rate_30d": 0.8,
            "merchant_cat_risk": 1.0,
        },
        "low_and_slow": {
            "amount": 260.0,
            "amount_vs_avg_ratio": 2.1,
            "is_new_device": 1.0,
            "days_since_last_txn": 1.6,
        },
    }

    X_debug = np.asarray([make_vector(v) for v in scenarios.values()], dtype=np.float32)
    preds = model.predict(X_debug)
    print("Sanity-check scenario scores (LightGBM):")
    for name, score in zip(scenarios.keys(), preds):
        print(f"  {name}: {float(score):.4f}")


def _split_indices(
    n: int,
    timestamps: np.ndarray | None = None,
    train_frac: float = 0.8,
) -> Tuple[np.ndarray, np.ndarray]:
    """
    Return (train_idx, val_idx).

    When ``timestamps`` is supplied the split is chronological: the model trains on
    the earlier period and is validated on the later one. A random split is not
    defensible for fraud data — a single fraud episode is many transactions from one
    customer seconds apart, so shuffling scatters near-duplicate rows across both
    sides and reports an AUC that deployment will never reproduce. Production always
    scores transactions that are newer than everything the model was fitted on, and
    validation has to mirror that.

    Indices are returned rather than sliced arrays so that labels and sample weights
    stay aligned with X (the previous version permuted X/y internally while weights
    were sliced from the unpermuted array, silently mismatching the two).
    """
    if timestamps is not None and len(timestamps) == n:
        order = np.argsort(timestamps, kind="stable")
        cut = int(train_frac * n)
        return order[:cut], order[cut:]
    rng = np.random.default_rng(42)
    idx = rng.permutation(n)
    cut = int(train_frac * n)
    return idx[:cut], idx[cut:]


def _evaluate(y_true: np.ndarray, y_proba: np.ndarray) -> None:
    try:
        auc = roc_auc_score(y_true, y_proba)
        print(f"AUC: {auc:.4f}")
    except Exception:
        pass


def _fit_calibrators(
    out_dir: Path,
    raw_val_proba: np.ndarray,
    y_val: np.ndarray,
) -> None:
    try:
        iso = IsotonicRegression(out_of_bounds="clip")
        iso.fit(raw_val_proba, y_val)
        joblib.dump(iso, out_dir / "isotonic_calibrator.joblib")
    except Exception as exc:
        print("Warning: isotonic calibrator failed:", exc)
    try:
        platt = LogisticRegression(solver="lbfgs")
        platt.fit(raw_val_proba.reshape(-1, 1), y_val)
        joblib.dump(platt, out_dir / "platt_calibrator.joblib")
    except Exception as exc:
        print("Warning: platt calibrator failed:", exc)
    try:
        report = {
            "raw_brier": float(brier_score_loss(y_val, raw_val_proba)),
        }
        if (out_dir / "isotonic_calibrator.joblib").exists():
            iso = joblib.load(out_dir / "isotonic_calibrator.joblib")
            report["isotonic_brier"] = float(brier_score_loss(y_val, iso.predict(raw_val_proba)))
        if (out_dir / "platt_calibrator.joblib").exists():
            platt = joblib.load(out_dir / "platt_calibrator.joblib")
            report["platt_brier"] = float(brier_score_loss(y_val, platt.predict_proba(raw_val_proba.reshape(-1, 1))[:, 1]))
        with open(out_dir / "calibration_report.json", "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
    except Exception as exc:
        print("Warning: calibration report failed:", exc)


def _compute_extended_metrics(
    y_true: np.ndarray,
    y_proba: np.ndarray,
    block_threshold: float = 0.80,
    deployment_prevalence: float | None = None,
) -> dict:
    """Compute AUC, Brier, precision@recall80, recall@fpr1pct.

    The two operating-point metrics are read off the curve by *scanning to the last point that
    still satisfies the constraint*, not by bisecting for the first point that violates it.
    That distinction is the whole ballgame on a small holdout: a tree ensemble produces heavily
    tied scores, so the ROC steps rather than sloping, and `searchsorted(fpr, 0.01)` returns the
    first vertex at or past the budget — which is usually well past it. Measured on a 1,000-row
    holdout with realistic ties, that reported recall 0.598 "at 1% FPR" when the operating point
    was actually at 3.31% FPR and true recall within budget was 0.355. Both errors are
    optimistic, and both flatter the published number, which is the worst direction for a metric
    a bank is going to rely on.
    """
    metrics: dict = {}
    try:
        metrics["auc"] = float(roc_auc_score(y_true, y_proba))
    except Exception:
        metrics["auc"] = None
    try:
        metrics["brier_score"] = float(brier_score_loss(y_true, y_proba))
    except Exception:
        metrics["brier_score"] = None

    # Precision at 80% recall — the last point that still ACHIEVES 80% recall.
    try:
        prec, rec, _ = precision_recall_curve(y_true, y_proba)
        feasible = np.flatnonzero(rec >= 0.80)
        if len(feasible):
            metrics["precision_at_recall80"] = float(prec[feasible[-1]])
            metrics["precision_at_recall80_actual_recall"] = float(rec[feasible[-1]])
        else:
            # The model never reaches 80% recall at any threshold. Reporting the closest point
            # would be answering a different question; say so instead.
            metrics["precision_at_recall80"] = None
            metrics["precision_at_recall80_actual_recall"] = float(rec.max())
    except Exception:
        metrics["precision_at_recall80"] = None

    # Recall at 1% FPR — the last point that stays WITHIN the 1% budget.
    try:
        fpr_arr, tpr_arr, _ = roc_curve(y_true, y_proba)
        within = np.flatnonzero(fpr_arr <= 0.01)
        idx = int(within[-1]) if len(within) else 0
        metrics["recall_at_fpr1pct"] = float(tpr_arr[idx])
        metrics["recall_at_fpr1pct_actual_fpr"] = float(fpr_arr[idx])
    except Exception:
        metrics["recall_at_fpr1pct"] = None

    metrics.update(
        _operating_point_reality_check(
            y_true, y_proba, block_threshold, deployment_prevalence
        )
    )
    return metrics


def _wilson_upper(k: int, n: int, z: float = 1.96) -> float | None:
    """Upper bound of the Wilson interval for k successes in n trials.

    Needed because an observed rate of exactly zero is not evidence that the true rate is zero —
    it is evidence that the true rate is below what this many samples can resolve. The model card
    used to publish `"fpr": 0.0` off 786 negatives, which reads as "never wrong" and is really
    "could be as high as 1 in 200, we cannot tell from here".
    """
    if n <= 0:
        return None
    p = k / n
    d = 1 + z * z / n
    centre = p + z * z / (2 * n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return float(min(1.0, (centre + half) / d))


def _operating_point_reality_check(
    y_true: np.ndarray,
    y_proba: np.ndarray,
    block_threshold: float,
    deployment_prevalence: float | None,
) -> dict:
    """What this model does at its actual block threshold, on the actual transaction stream.

    Every other number here is computed on the *labelled* rows, and the labelled set is enriched
    with fraud by construction — an analyst labels what looked suspicious, so the holdout runs
    around 10-21% fraud while the live stream runs nearer 0.1%. AUC survives that shift because
    it is prevalence-independent. Precision does not, and precision is what decides whether the
    fraud desk can survive the alert volume.

    So: measure TPR and FPR on the holdout (where they are valid), then re-derive precision at
    the prevalence the model will actually meet. Without this the card promises a hit rate the
    bank will never see, and the first week of production is the discovery.
    """
    out: dict = {"block_threshold": float(block_threshold)}
    blocked = (y_proba >= block_threshold).astype(int)
    pos = y_true == 1
    neg = ~pos
    n_pos, n_neg = int(pos.sum()), int(neg.sum())
    tp = int((blocked[pos] == 1).sum()) if n_pos else 0
    fp = int((blocked[neg] == 1).sum()) if n_neg else 0

    tpr = tp / n_pos if n_pos else None
    fpr = fp / n_neg if n_neg else None
    out["holdout_tpr_at_threshold"] = tpr
    out["holdout_fpr_at_threshold"] = fpr
    out["holdout_prevalence"] = float(pos.mean()) if len(y_true) else None
    out["n_holdout_negatives"] = n_neg

    # An observed zero needs a bound, not a victory lap.
    if fpr is not None:
        out["holdout_fpr_upper95"] = _wilson_upper(fp, n_neg)
        if fp == 0:
            out["holdout_fpr_note"] = (
                f"Zero false positives in {n_neg} negatives. This is a resolution limit, not a "
                f"perfect model: the true FPR is only bounded below "
                f"{(out['holdout_fpr_upper95'] or 0) * 100:.2f}% at 95% confidence."
            )

    if deployment_prevalence and tpr is not None and fpr is not None:
        pi = float(deployment_prevalence)
        out["deployment_prevalence"] = pi
        # Use the upper bound on FPR, not the point estimate. With fp == 0 the point estimate
        # implies infinite precision, which is exactly the fantasy this block exists to kill.
        fpr_planning = out.get("holdout_fpr_upper95") or fpr
        alerts = pi * tpr + (1 - pi) * fpr_planning
        out["projected_precision_at_deployment"] = (
            float(pi * tpr / alerts) if alerts > 0 else None
        )
        out["projected_alerts_per_10k_txns"] = float(alerts * 10_000)
        out["projected_frauds_caught_per_10k_txns"] = float(pi * tpr * 10_000)
        out["projection_basis"] = (
            "Precision re-derived at deployment prevalence from holdout TPR and the 95% upper "
            "bound on holdout FPR. Holdout precision is not transferable: the labelled set is "
            "fraud-enriched by analyst selection."
        )
    return out


def _tenant_ids_for_prevalence() -> List[str]:
    """The same tenant scoping `_load_real_samples` uses, so prevalence is measured over the
    books the model was actually fitted to rather than the whole platform."""
    return [t.strip() for t in (os.getenv("FRAUD_TRAIN_TENANT_ID") or "").split(",") if t.strip()]


async def _measure_deployment_prevalence(tenant_ids: List[str] | None = None) -> dict:
    """How much fraud is actually in the stream, as opposed to in the labelled sample.

    Analysts label what looked suspicious, so the labelled set is fraud-enriched by
    construction — the training rows run 10-21% fraud while a real card book runs nearer 0.1%.
    Every precision figure computed on the holdout inherits that enrichment and is therefore
    unquotable to a bank. What survives the shift is TPR and FPR; precision has to be
    re-derived at the prevalence the model will actually meet, and for that we need to measure
    it rather than assume it.

    Returns the confirmed-fraud share of ALL transactions in the window, plus the labelled
    share, so the card can state the gap instead of hiding it. Where too little of the book is
    labelled to estimate honestly, returns None for the rate and says why — a guessed
    prevalence would propagate into a projected precision that looks authoritative and is not.
    """
    from sqlalchemy import func

    from app.database import admin_engine

    out: dict = {}
    try:
        # Drop any pooled connections before using them. `main()` calls asyncio.run() more than
        # once, and each call builds a fresh event loop — but an asyncpg connection is pinned to
        # the loop that opened it, so a connection left in the pool by an earlier asyncio.run
        # raises "attached to a different loop" the moment this one touches it. Disposing costs
        # a reconnect and is invisible next to the training run it follows.
        await admin_engine.dispose()
        async with AsyncSessionLocal() as db:
            tx_q = select(func.count()).select_from(Transaction)
            lbl_q = (
                select(func.count())
                .select_from(Transaction)
                .join(FraudOutcome, FraudOutcome.transaction_id == Transaction.id)
            )
            fraud_q = lbl_q.where(FraudOutcome.classification == "CONFIRMED_FRAUD")
            if tenant_ids:
                tx_q = tx_q.where(Transaction.tenant_id.in_(tenant_ids))
                lbl_q = lbl_q.where(Transaction.tenant_id.in_(tenant_ids))
                fraud_q = fraud_q.where(Transaction.tenant_id.in_(tenant_ids))

            n_txns = int((await db.execute(tx_q)).scalar() or 0)
            n_labelled = int((await db.execute(lbl_q)).scalar() or 0)
            n_fraud = int((await db.execute(fraud_q)).scalar() or 0)

        out["n_transactions"] = n_txns
        out["n_labelled"] = n_labelled
        out["n_confirmed_fraud"] = n_fraud
        out["labelled_coverage"] = round(n_labelled / n_txns, 6) if n_txns else None
        out["labelled_set_fraud_rate"] = round(n_fraud / n_labelled, 6) if n_labelled else None

        if n_txns > 0 and n_labelled / n_txns >= 0.98:
            # Effectively the whole book is labelled, so the observed rate IS the prevalence.
            out["rate"] = round(n_fraud / n_txns, 6)
            out["basis"] = "confirmed fraud / all transactions (book is fully labelled)"
        elif n_txns > 0:
            # Only a reviewed slice is labelled. Confirmed fraud over ALL transactions is a
            # lower bound: fraud in the unreviewed remainder is uncounted, never overcounted.
            out["rate"] = round(n_fraud / n_txns, 6)
            out["basis"] = (
                f"confirmed fraud / all transactions — a LOWER BOUND, since only "
                f"{n_labelled / n_txns:.1%} of the book has been reviewed and fraud in the "
                f"remainder is uncounted"
            )
        else:
            out["rate"] = None
            out["basis"] = "no transactions available to measure prevalence"
    except Exception as exc:
        out = {"rate": None, "basis": f"prevalence measurement failed: {exc}"}
    return out


async def _load_reject_inference_samples_if_enabled(limit: int = 5000) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Load pseudo-labeled rejected transactions when reject inference is enabled."""
    reject_enabled = os.getenv("REJECT_INFERENCE_ENABLED", "true").lower() in ("1", "true", "yes")
    if not reject_enabled:
        empty = np.zeros((0, len(FEATURE_NAMES)), dtype=np.float32)
        return empty, np.zeros(0, dtype=np.int32), np.zeros(0, dtype=np.float32)

    fraud_threshold = float(os.getenv("REJECT_INFERENCE_FRAUD_THRESHOLD", "0.80"))
    legit_threshold = float(os.getenv("REJECT_INFERENCE_LEGIT_THRESHOLD", "0.40"))

    try:
        from app.services.reject_inference import load_reject_inference_samples
        async with AsyncSessionLocal() as db:
            X_ri, y_ri, w_ri = await load_reject_inference_samples(
                db=db,
                tenant_id=None,  # pool across all tenants for global model
                feature_names=FEATURE_NAMES,
                fraud_threshold=fraud_threshold,
                legit_threshold=legit_threshold,
                limit=limit,
            )
        if len(X_ri) > 0:
            print(f"Reject inference: loaded {len(X_ri)} pseudo-labeled samples "
                  f"({int(y_ri.sum())} pseudo-fraud, {int((y_ri == 0).sum())} pseudo-legit)")
        return X_ri, y_ri, w_ri
    except Exception as exc:
        print(f"Warning: reject inference skipped: {exc}")
        empty = np.zeros((0, len(FEATURE_NAMES)), dtype=np.float32)
        return empty, np.zeros(0, dtype=np.int32), np.zeros(0, dtype=np.float32)


def main():
    training_start = time.time()

    out_dir = packaged_fraud_models_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    status_path = out_dir / "train_status.json"

    mode = os.getenv("FRAUD_TRAIN_MODE", "synthetic").lower()
    started_at = datetime.now(timezone.utc).isoformat()
    try:
        with status_path.open("w", encoding="utf-8") as f:
            json.dump({"state": "running", "mode": mode, "started_at": started_at}, f)
    except Exception:
        pass

    # ── Load labelled training data ───────────────────────────────────────────
    timestamps: np.ndarray | None = None
    countries: np.ndarray | None = None
    if mode == "real":
        # Default to every labelled row. The old default of 5,000 took the oldest 5,000 of
        # 16,454 labels, so training saw the first week of a six-month book and validated on
        # the second — a window in which the seeded risk signal has not yet appeared. Set
        # FRAUD_TRAIN_LIMIT to a positive number to cap it deliberately.
        limit = int(os.getenv("FRAUD_TRAIN_LIMIT", "0")) or None
        print(f"Training fraud model from real data (limit={limit or 'all labelled rows'})")
        X, y, timestamps, countries = asyncio.run(_load_real_samples(limit=limit))
    else:
        n_total = int(os.getenv("FRAUD_TRAIN_SAMPLES", "200"))
        n_fraud = max(10, n_total // 5)
        n_legit = n_total - n_fraud
        print(f"Training fraud model from synthetic data (n_legit={n_legit}, n_fraud={n_fraud})")
        X, y = make_synthetic(n_legit=n_legit, n_fraud=n_fraud)

    # ── Reject inference: merge pseudo-labeled blocked transactions ───────────
    X_ri, y_ri, w_ri = asyncio.run(_load_reject_inference_samples_if_enabled())
    n_reject_inference_samples = len(X_ri)

    # Split the confirmed-label rows first, then append pseudo-labelled reject-inference
    # rows to the training side only. Those rows carry inferred labels, so scoring them
    # in validation would measure agreement with a guess and would also skew the
    # calibrators fitted on the validation predictions.
    n_confirmed = len(X)
    train_idx, val_idx = _split_indices(n_confirmed, timestamps=timestamps)

    X_train, y_train = X[train_idx], y[train_idx]
    X_val, y_val = X[val_idx], y[val_idx]
    countries_val = countries[val_idx] if countries is not None else None
    w_train = None

    if n_reject_inference_samples > 0:
        w_train = np.concatenate([
            np.ones(len(train_idx), dtype=np.float32),
            w_ri.astype(np.float32),
        ])
        X_train = np.vstack([X_train, X_ri])
        y_train = np.concatenate([y_train, y_ri])
        # Keep the full arrays consistent for the unsupervised model below.
        X = np.vstack([X, X_ri])
        y = np.concatenate([y, y_ri])

    validation_split = "Random holdout (no transaction timestamps available for ordering)"
    validation_boundary: str | None = None
    if timestamps is not None:
        from datetime import datetime as _dt
        boundary = _dt.utcfromtimestamp(float(timestamps[train_idx].max()))
        validation_boundary = boundary.replace(tzinfo=timezone.utc).isoformat()
        validation_split = (
            "Chronological out-of-time holdout: the model trains on transactions before the "
            "boundary and is scored only on transactions after it, so validation never sees "
            "a period the model was fitted on."
        )
        print(f"Chronological split at {boundary:%Y-%m-%d %H:%M} UTC — "
              f"train={len(train_idx)} (fraud={int(y_train[:len(train_idx)].sum())}), "
              f"val={len(val_idx)} (fraud={int(y_val.sum())})")

    # ── Train models ──────────────────────────────────────────────────────────
    feature_importances = _train_supervised(X_train, y_train, X_val, y_val, out_dir, sample_weights=w_train)
    _train_iso(X, y, out_dir)

    # ── Calibration ───────────────────────────────────────────────────────────
    raw_val = None
    try:
        if _HAS_LGB and (out_dir / "lgb_fraud.txt").exists():
            m = lgb.Booster(model_file=str(out_dir / "lgb_fraud.txt"))
            raw_val = m.predict(X_val).astype(float)
        elif (out_dir / "sklearn_fraud.joblib").exists():
            m = joblib.load(out_dir / "sklearn_fraud.joblib")
            raw_val = m.predict_proba(X_val)[:, 1].astype(float)
        if raw_val is not None and len(raw_val) == len(y_val):
            _fit_calibrators(out_dir, raw_val, y_val)
    except Exception as exc:
        print("Warning: calibration fit skipped:", exc)

    # The scores production actually thresholds.
    #
    # This distinction is not cosmetic. The raw LightGBM margin and the isotonic-calibrated
    # probability are different scales, and the 0.80 block threshold is applied to the
    # calibrated one at serving time. Measuring the operating point on raw scores reported
    # `holdout_tpr_at_threshold: 0.0` for a model whose real TPR at that threshold is 0.70 —
    # i.e. "this model blocks nothing", about a model that blocks 8.7% of traffic. The bias
    # audit below already calibrated for exactly this reason; the metrics did not.
    #
    # Brier moves here too: it scores probability quality, and a raw margin is not a
    # probability, so a Brier computed on one answers no question anybody asked.
    cal_val = raw_val
    if raw_val is not None:
        try:
            _cal_path = out_dir / "isotonic_calibrator.joblib"
            if _cal_path.exists():
                cal_val = joblib.load(_cal_path).predict(raw_val.astype(np.float32))
        except Exception as exc:  # noqa: BLE001 - fall back to raw and say so
            print(f"Warning: could not load calibrator for metrics ({exc}); metrics are on RAW scores")

    # ── Extended metrics ──────────────────────────────────────────────────────
    metrics = {}
    prevalence = asyncio.run(_measure_deployment_prevalence(_tenant_ids_for_prevalence()))
    if cal_val is not None and len(cal_val) == len(y_val):
        metrics = _compute_extended_metrics(
            y_val, cal_val, deployment_prevalence=prevalence.get("rate")
        )
        metrics["deployment_prevalence_measurement"] = prevalence
        print(f"Validation — AUC: {metrics.get('auc')}, Brier: {metrics.get('brier_score')}, "
              f"Precision@Recall80: {metrics.get('precision_at_recall80')}, "
              f"Recall@FPR1pct: {metrics.get('recall_at_fpr1pct')}")
        # Say the uncomfortable number out loud at train time. The holdout precision is the one
        # that gets screenshotted into a deck; the projected one is the one the fraud desk lives
        # with, and they can differ by an order of magnitude.
        if metrics.get("projected_precision_at_deployment") is not None:
            print(
                f"Deployment projection — prevalence {prevalence.get('rate')} "
                f"({prevalence.get('basis')}): precision "
                f"{metrics['projected_precision_at_deployment']:.4f}, "
                f"{metrics['projected_alerts_per_10k_txns']:.1f} alerts per 10k txns "
                f"catching {metrics['projected_frauds_caught_per_10k_txns']:.1f} frauds"
            )
        if metrics.get("holdout_fpr_note"):
            print("  ! " + metrics["holdout_fpr_note"])

        # What the block threshold should be, given what a mistake costs. The 0.80 default was
        # never derived from anything; this at least makes the assumption visible and shows how
        # sensitive the answer is to it. Costs come from env so a bank can supply its own.
        try:
            from app.ml.threshold_policy import CostModel, recommend_threshold, sensitivity

            pi = prevalence.get("rate")
            if pi:
                avg_fraud_value = float(
                    np.mean(X_val[y_val == 1, FEATURE_NAMES.index("amount")])
                ) if "amount" in FEATURE_NAMES and (y_val == 1).any() else 0.0
                costs = CostModel(
                    loss_per_missed_fraud=float(
                        os.getenv("FRAUD_LOSS_PER_MISSED", "") or (avg_fraud_value or 450.0)
                    ),
                    cost_per_false_decline=float(os.getenv("FRAUD_COST_PER_FALSE_DECLINE", "12")),
                    cost_per_review=float(os.getenv("FRAUD_COST_PER_REVIEW", "4")),
                )
                rec = recommend_threshold(y_val, cal_val, prevalence=pi, costs=costs)
                if rec.get("status") == "ok":
                    rec["sensitivity"] = sensitivity(y_val, cal_val, prevalence=pi, costs=costs)
                    metrics["threshold_policy"] = rec
                    r, c = rec["recommended"], rec["current"]
                    print(
                        f"Threshold policy — cost-minimising t={r['threshold']:.2f} "
                        f"(tpr {r['tpr']:.3f}, {r['alerts_per_10k']:.0f} alerts/10k) vs current "
                        f"t={c['threshold']:.2f} (tpr {c['tpr']:.3f}, "
                        f"{c['alerts_per_10k']:.0f} alerts/10k)"
                    )
        except Exception as exc:  # noqa: BLE001 - advisory only, never blocks a training run
            print(f"Warning: threshold policy skipped: {exc}")
    else:
        try:
            base_proba = np.full_like(y_val, float(y_train.mean()), dtype=float)
            _evaluate(y_val, base_proba)
        except Exception:
            pass

    # ── Bias audit ────────────────────────────────────────────────────────────
    bias_metrics = None
    if raw_val is not None and len(raw_val) == len(y_val) and len(y_val) >= 30:
        try:
            # Same calibrated vector the metrics used, so the two sections of the card can
            # never disagree about what the model scored.
            bias_report = run_bias_audit(
                X=X_val,
                y_true=y_val,
                y_pred_proba=cal_val,
                feature_names=FEATURE_NAMES,
                out_dir=out_dir,
                countries=countries_val,
            )
            bias_metrics = bias_report
        except Exception as exc:
            print(f"Warning: bias audit failed: {exc}")

    training_duration = time.time() - training_start

    # ── Model card ────────────────────────────────────────────────────────────
    fraud_rate_train = float(y_train.mean()) if len(y_train) > 0 else 0.0
    model_version = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    try:
        generate_model_card(
            out_dir=out_dir,
            model_version=model_version,
            train_mode=mode,
            n_train=len(X_train),
            n_val=len(X_val),
            fraud_rate_train=fraud_rate_train,
            feature_names=FEATURE_NAMES,
            auc=metrics.get("auc"),
            brier_score=metrics.get("brier_score"),
            precision_at_recall80=metrics.get("precision_at_recall80"),
            recall_at_fpr1pct=metrics.get("recall_at_fpr1pct"),
            feature_importances=feature_importances,
            bias_metrics=bias_metrics,
            reject_inference_samples=n_reject_inference_samples,
            training_duration_seconds=training_duration,
            validation_split=validation_split,
            validation_boundary=validation_boundary,
            deployment_projection=metrics,
        )
    except Exception as exc:
        print(f"Warning: model card generation failed: {exc}")

    # ── Status + feature names ────────────────────────────────────────────────
    finished_at = datetime.now(timezone.utc).isoformat()
    try:
        with status_path.open("w", encoding="utf-8") as f:
            json.dump(
                {
                    "state": "done",
                    "mode": mode,
                    "started_at": started_at,
                    "finished_at": finished_at,
                    "model_version": model_version,
                    "auc": metrics.get("auc"),
                    "n_train": len(X_train),
                    "n_val": len(X_val),
                    "reject_inference_samples": n_reject_inference_samples,
                    "training_duration_seconds": round(training_duration, 1),
                },
                f,
                indent=2,
            )
    except Exception:
        pass

    with open(out_dir / "feature_names.json", "w") as f:
        json.dump(FEATURE_NAMES, f)

    _debug_scenarios(out_dir, X_val)
    print(f"Models saved to {out_dir} (training took {training_duration:.1f}s)")

    # ── Emit observability metrics ────────────────────────────────────────────
    try:
        from app.observability import record_training_run
        record_training_run(
            model_type="fraud",
            success=True,
            duration_s=training_duration,
            auc=metrics.get("auc"),
        )
    except Exception:
        pass


if __name__ == "__main__":
    main()
