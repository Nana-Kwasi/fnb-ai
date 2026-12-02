import os
import time
from pathlib import Path
from typing import Dict, Any

import numpy as np

import logging

from datetime import datetime, timedelta
from sqlalchemy import select

from app.config import settings
from app.services.artifact_store import fetch_artifact_uri_to_local_path
from app.model_paths import packaged_fraud_models_dir
from app.services.feature_engine import FEATURE_NAMES
from app.services.fraud_ring import compute_network_risk_score
from app.services.adaptive_risk_engine import get_adaptive_state_and_modifier
from app.services.rule_engine import (
    rule_score as rule_engine_score,
    DEFAULT_SUSPICIOUS_COUNTRIES,
    DEFAULT_AMOUNT_THRESHOLD,
    DEFAULT_VELOCITY_1H_THRESHOLD,
)
from app.models.fraud import FraudScore

MODEL_VERSION = "1.0.0"
logger = logging.getLogger(__name__)
REASON_MAP = {
    "amount": {"high": "Unusual transaction amount", "low": "Transaction amount in normal range"},
    "amount_vs_avg_ratio": {
        "high": "Transaction amount significantly above your normal spending",
        "low": "Transaction amount consistent with your typical spending",
    },
    "is_new_device": {
        "high": "Transaction from an unrecognized device",
        "low": "Transaction from a known device",
    },
    "txn_count_1h": {"high": "Higher-than-usual transaction frequency in the last hour", "low": "Normal transaction frequency"},
    "txn_count_24h": {"high": "Elevated transaction count in last 24 hours", "low": "Typical daily activity"},
    "customer_risk_score": {"high": "Account has elevated risk history", "low": "Account risk within normal range"},
    "merchant_cat_risk": {"high": "Higher-risk merchant category", "low": "Standard merchant category"},
    "days_since_last_txn": {"high": "First transaction after a long period", "low": "Consistent with recent activity"},
    "impossible_travel": {"high": "Transaction location is physically inconsistent with recent activity", "low": "Location consistent with travel history"},
    "travel_speed_kmh": {"high": "Implausibly fast movement between transaction locations", "low": "Normal travel speed"},
    "velocity_ewma_1h": {"high": "Unusual burst of transactions in the last hour", "low": "Normal recent transaction rate"},
    # biometric_confidence is no longer a model input (the mobile SDK does not send the
    # signals, so it was constant). The mapping stays because SHAP reason lookup is by name
    # and this becomes live again the moment the feature is re-added — but it cannot fire
    # today, so it will never produce a reason the model did not actually use.
    "biometric_confidence": {"high": "Behavior matches account holder profile", "low": "Behavior does not match account holder profile"},
    "graph_account_risk_score": {"high": "Account connected to high-risk transaction network", "low": "Account not connected to high-risk nodes"},
    # Re-pointed from device_reuse_ratio when that feature was dropped: SHAP only produces
    # values for FEATURE_NAMES, so leaving the key here would have silently retired a
    # customer-facing explanation. accounts_seen_for_device_30d carries the same meaning
    # with more range (it is the unclipped count the ratio was derived from).
    "accounts_seen_for_device_30d": {"high": "Device shared across multiple accounts", "low": "Device used by single account"},
    "fraud_cluster_size": {"high": "Account linked to a known fraud cluster", "low": "No cluster association detected"},
}

_lgb_model = None
_sklearn_model = None
_iso_model = None
_platt_calibrator = None
_isotonic_calibrator = None
# Maps the blended ensemble score to a probability of fraud. See the calibration block
# in score_and_explain for why this is fitted on the blend rather than on a component.
_ensemble_calibrator = None
_shap_explainer = None
# Per-segment AUC from the last bias audit, used to refuse auto-blocking where the model
# does not actually discriminate. See _segment_is_reliable.
_segment_auc: dict[str, dict[str, float]] = {}
# Fraud share of the data the live model was fitted on, read from its model card. The score
# is a probability *conditional on that base rate*, which is why cost cutoffs expressed in
# real-world probability have to be translated before they can be compared against it.
_training_prior: float | None = None
_models_loaded = False
_model_load_mode: str = "unknown"
_model_load_errors: list[str] = []
_ARTIFACT_CACHE: dict[str, dict[str, Any]] = {}
_DYN_THRESH_CACHE: dict[tuple, tuple[float, float, float]] = {}  # key -> (block_th, otp_th, expires_at)
_DYN_THRESH_CACHE_TTL_SECONDS = 60


# Below this AUC the model is not separating fraud from legitimate traffic in a segment.
# 0.60 is deliberately lenient — 0.50 is a coin toss and anything approaching it cannot
# justify an automated decline.
_SEGMENT_AUC_FLOOR = 0.60

# Discrimination alone is not enough to license an automatic decline, which the audit made
# plain: after retraining, the large-amount tier's AUC rose from 0.50 to 0.617 and cleared
# the floor above while it went on blocking 100% of the segment at a 100% false-positive
# rate. Ranking ability says the score orders transactions; it says nothing about whether the
# threshold sits in a sane place for that segment.
#
# The numbers below are anchored to published industry figures rather than picked by feel:
#
#   * Legacy rules-based fraud systems run false-positive rates of 10-20%; modern model-based
#     systems with review are reported under 2%, and the global average false-decline rate is
#     about 1.5% of sales. A ceiling of 5% therefore sits well clear of a good system's normal
#     operating point while still being far below "legacy and bad".
#   * False declines are not the cheap error. Industry cost studies put false-positive losses
#     at roughly 19% of the total cost of fraud against about 7% for fraud losses themselves —
#     wrongly declining good customers costs materially more than the fraud being prevented.
#
# A segment may exceed the ceiling only by showing the false positives are buying something:
# precision at that segment's own prevalence must still clear _SEGMENT_PRECISION_FLOOR. This
# is what makes a high-prevalence segment workable — high-risk merchants run at a 14.3% FPR
# here, which sounds alarming until you see the segment is 89% fraud and precision is 98.1%.
# In a 0.1%-fraud segment the same FPR would be indefensible, and this test says so.
#
# The hard cap is the line no justification crosses. The large-amount tier's precision is
# 91.7% and would pass the floor, yet its FPR is 1.0: it declines every legitimate customer
# in the segment. No precision figure makes that a defensible automated decision.
_SEGMENT_FPR_CEILING = 0.05
_SEGMENT_PRECISION_FLOOR = 0.90
_SEGMENT_FPR_HARD_CAP = 0.50
# Audit strata thinner than this decide nothing either way. The large tier carried 48 rows of
# which roughly 92% were fraud, so its "100% false-positive rate" rests on about four
# legitimate transactions — too few to license blocking, and equally too few to clear it.
_SEGMENT_MIN_AUDIT_ROWS = 100


def _amount_tier_for_audit(amount: float) -> str:
    """Mirror app/ml/bias_audit.py::_amount_tier exactly.

    These boundaries have to match the auditor's, or the guard looks up a segment whose
    measured AUC belongs to a different band of transactions and lets through precisely the
    ones it exists to catch. Kept as a literal copy rather than an import because the auditor
    is a training-time module and this runs on the scoring path.
    """
    if amount < 10:
        return "micro"
    if amount < 100:
        return "small"
    if amount < 1000:
        return "medium"
    if amount < 10000:
        return "large"
    return "very_large"


def _segment_reliability(amount: float, merchant_cat_risk: float) -> tuple[bool, dict[str, Any]]:
    """Whether the last audit found the model able to discriminate for this transaction.

    The audit is the only evidence available at scoring time about where the model works.
    It found the large-amount tier at AUC 0.50 on 48 rows while the policy was simultaneously
    lowering the block threshold for exactly those transactions, on the theory that a costly
    miss deserves a tighter line. Lowering the bar where the score is uninformative does not
    catch more fraud, it declines everything: that segment blocked 100% of transactions at a
    100% false-positive rate. A segment the model cannot rank is a segment it must not
    auto-decline in.
    """
    # With no audit on disk there is nothing to reason from, and refusing every block would
    # disable the product rather than protect it. A gap *inside* an audit that does exist is
    # a different matter: the auditor ran and produced no measurement for this segment,
    # usually because the holdout held too few of these transactions to score. That is an
    # unproven segment, and unproven is not the same as safe.
    if not _segment_auc:
        return True, {"checked": [], "floor": _SEGMENT_AUC_FLOOR, "unreliable": [],
                      "note": "no bias audit available; segment gating inactive"}

    checks: list[dict[str, Any]] = []
    unmeasured: list[str] = []
    for dimension, stratum in (
        ("by_amount_tier", _amount_tier_for_audit(amount)),
        ("by_merchant_risk", "high_risk" if merchant_cat_risk > 0 else "standard"),
    ):
        dim_map = _segment_auc.get(dimension)
        if not dim_map:
            continue  # the auditor does not report this dimension at all
        m = dim_map.get(stratum)
        if not m:
            unmeasured.append(f"{dimension}:{stratum}")
            continue
        reasons = []
        if m["n"] < _SEGMENT_MIN_AUDIT_ROWS:
            reasons.append(f"only {m['n']} audited rows")
        if m["auc"] < _SEGMENT_AUC_FLOOR:
            reasons.append(f"auc {m['auc']:.3f} below {_SEGMENT_AUC_FLOOR}")
        fpr, precision = m["fpr"], m.get("precision")
        if fpr > _SEGMENT_FPR_HARD_CAP:
            reasons.append(f"fpr {fpr:.3f} above the hard cap {_SEGMENT_FPR_HARD_CAP}")
        elif fpr > _SEGMENT_FPR_CEILING:
            # Over the ceiling but under the cap: allowed only where the false positives are
            # paid for by precision, which is the case in genuinely fraud-dense segments.
            if precision is None or precision < _SEGMENT_PRECISION_FLOOR:
                shown = "undefined" if precision is None else f"{precision:.3f}"
                reasons.append(
                    f"fpr {fpr:.3f} above {_SEGMENT_FPR_CEILING} "
                    f"and precision {shown} below {_SEGMENT_PRECISION_FLOOR}"
                )
        checks.append({"dimension": dimension, "stratum": stratum, **m, "failed": reasons})

    failing = [c for c in checks if c["failed"]]
    unreliable = [f"{c['dimension']}:{c['stratum']}" for c in failing] + unmeasured
    meta = {
        "checked": checks,
        "auc_floor": _SEGMENT_AUC_FLOOR,
        "fpr_ceiling": _SEGMENT_FPR_CEILING,
        "fpr_hard_cap": _SEGMENT_FPR_HARD_CAP,
        "precision_floor": _SEGMENT_PRECISION_FLOOR,
        "min_audit_rows": _SEGMENT_MIN_AUDIT_ROWS,
        "unreliable": unreliable,
        "unmeasured": unmeasured,
        "reasons": {f"{c['dimension']}:{c['stratum']}": c["failed"] for c in failing},
    }
    return (not unreliable), meta


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _get_models_path() -> Path:
    return packaged_fraud_models_dir()


def _ensure_models():
    global _lgb_model, _sklearn_model, _iso_model, _platt_calibrator, _isotonic_calibrator, _ensemble_calibrator, _shap_explainer, _models_loaded
    global _model_load_mode, _model_load_errors
    if _models_loaded:
        return
    _model_load_errors = []
    base = _get_models_path()
    lgb_path = base / "lgb_fraud.txt"
    sklearn_path = base / "sklearn_fraud.joblib"
    iso_path = base / "isolation_forest.joblib"
    platt_path = base / "platt_calibrator.joblib"
    isotonic_path = base / "isotonic_calibrator.joblib"
    import joblib
    strict_loading = _env_bool("STRICT_MODEL_LOADING", bool(settings.strict_model_loading))
    heuristic_allowed = _env_bool("ALLOW_HEURISTIC_FALLBACK", bool(settings.allow_heuristic_fallback))
    try:
        import lightgbm as lgb
        if lgb_path.exists():
            _lgb_model = lgb.Booster(model_file=str(lgb_path))
            # Loud on a feature-count mismatch: columns bind positionally, so an artifact
            # trained against a different FEATURE_NAMES would score shifted inputs and still
            # look healthy. Better to fall back to the rules engine than to be confidently wrong.
            _assert_booster_feature_count(_lgb_model, str(lgb_path))
            import shap
            _shap_explainer = shap.TreeExplainer(_lgb_model)
    except Exception:
        if strict_loading:
            raise RuntimeError(f"Failed to load LightGBM fraud model from {lgb_path}.")
        _model_load_errors.append(f"LightGBM load failed (strict off): {lgb_path}")
    if _lgb_model is None and sklearn_path.exists():
        try:
            _sklearn_model = joblib.load(sklearn_path)
        except Exception:
            if strict_loading:
                raise RuntimeError(f"Failed to load sklearn fraud model from {sklearn_path}.")
            _model_load_errors.append(f"Sklearn load failed (strict off): {sklearn_path}")
    if iso_path.exists():
        try:
            _iso_model = joblib.load(iso_path)
        except Exception:
            if strict_loading:
                raise RuntimeError(f"Failed to load isolation forest model from {iso_path}.")
            _model_load_errors.append(f"Isolation forest load failed (strict off): {iso_path}")
    if platt_path.exists():
        try:
            _platt_calibrator = joblib.load(platt_path)
        except Exception:
            _model_load_errors.append(f"Platt calibrator load failed: {platt_path}")
    if isotonic_path.exists():
        try:
            _isotonic_calibrator = joblib.load(isotonic_path)
        except Exception:
            _model_load_errors.append(f"Isotonic calibrator load failed: {isotonic_path}")
    ensemble_cal_path = base / "ensemble_calibrator.joblib"
    if ensemble_cal_path.exists():
        try:
            _ensemble_calibrator = joblib.load(ensemble_cal_path)
        except Exception:
            _model_load_errors.append(f"Ensemble calibrator load failed: {ensemble_cal_path}")
    card_path = base / "model_card.json"
    if card_path.exists():
        try:
            import json as _json

            _card = _json.loads(card_path.read_text(encoding="utf-8"))
            _rate = ((_card or {}).get("training_data") or {}).get("fraud_rate_train")
            if _rate is not None and 0.0 < float(_rate) < 1.0:
                global _training_prior
                _training_prior = float(_rate)
        except Exception:
            _model_load_errors.append(f"Model card load failed: {card_path}")
    bias_path = base / "bias_audit.json"
    if bias_path.exists():
        try:
            import json as _json

            _audit = _json.loads(bias_path.read_text(encoding="utf-8"))
            _segment_auc.clear()
            for dim, strata in (_audit or {}).items():
                if not isinstance(strata, dict):
                    continue
                for stratum, m in strata.items():
                    if isinstance(m, dict) and m.get("auc") is not None:
                        tp = int(m.get("tp") or 0)
                        fp = int(m.get("fp") or 0)
                        _segment_auc.setdefault(dim, {})[str(stratum)] = {
                            "auc": float(m["auc"]),
                            "n": int(m.get("n") or 0),
                            "fpr": float(m.get("fpr") or 0.0),
                            # None when the segment blocked nothing: precision is undefined
                            # rather than zero, and a segment that declines no one needs no
                            # justification for the declines it did not make.
                            "precision": (tp / (tp + fp)) if (tp + fp) else None,
                        }
        except Exception:
            _model_load_errors.append(f"Bias audit load failed: {bias_path}")
    if _lgb_model is None and _sklearn_model is None:
        msg = (
            "No primary fraud model loaded. "
            f"Checked {lgb_path} and {sklearn_path}. "
            "Set STRICT_MODEL_LOADING=false only if you intentionally want fallback mode."
        )
        if strict_loading:
            raise RuntimeError(msg)
        if heuristic_allowed:
            _model_load_mode = "heuristic"
            logger.warning("Fraud scoring using heuristic fallback (models not loaded).")
        else:
            _model_load_mode = "none"
            logger.error(
                "Fraud models not loaded and heuristic fallback disabled. "
                "Set ALLOW_HEURISTIC_FALLBACK=true or restore model files."
            )
    else:
        _model_load_mode = "model"
    _models_loaded = True


def get_fraud_model_status() -> Dict[str, Any]:
    """Expose model load mode/errors for health checks and debugging."""
    return {
        "models_loaded": bool(_models_loaded),
        "mode": _model_load_mode,
        "has_lgb": _lgb_model is not None,
        "has_sklearn": _sklearn_model is not None,
        "has_iso": _iso_model is not None,
        "errors": list(_model_load_errors),
    }


def ensure_fraud_models_loaded() -> Dict[str, Any]:
    """Fail-fast (when strict) by loading fraud models during app startup."""
    _ensure_models()
    return get_fraud_model_status()


def _fraud_policy_from_tenant(tone_config: dict | None) -> Dict[str, Any]:
    """
    Extract per-tenant fraud policy weights/thresholds from TenantBank.tone_config.

    Falls back to sensible defaults if not set:
        model_weight=0.5, iso_weight=0.2, rule_weight=0.2, network_weight=0.1,
        block_threshold=0.80, otp_threshold=0.55, shadow_mode=False.
    """
    cfg = tone_config or {}
    pw = cfg.get("fraud_policy") or {}
    model_w = float(pw.get("model_weight", 0.5))
    iso_w = float(pw.get("iso_weight", 0.2))
    rule_w = float(pw.get("rule_weight", 0.2))
    network_w = float(pw.get("network_weight", 0.1))
    graph_w = float(pw.get("graph_weight", 0.15))
    adaptive_w = float(pw.get("adaptive_weight", 0.05))
    total = model_w + iso_w + rule_w + network_w
    if total <= 0:
        model_w, iso_w, rule_w, network_w = 0.5, 0.2, 0.2, 0.1
    else:
        model_w = model_w / total
        iso_w = iso_w / total
        rule_w = rule_w / total
        network_w = network_w / total
    # graph/adaptive stay explicit components; clamp to sane ranges.
    graph_w = min(max(graph_w, 0.0), 0.30)
    adaptive_w = min(max(adaptive_w, 0.0), 0.20)

    block_th = float(pw.get("fraud_block_threshold", cfg.get("fraud_block_threshold", 0.80)))
    otp_th = float(pw.get("fraud_otp_threshold", cfg.get("fraud_otp_threshold", 0.55)))

    shadow_mode = bool(pw.get("shadow_mode", cfg.get("fraud_shadow_mode", False)))

    return {
        "model_weight": model_w,
        "iso_weight": iso_w,
        "rule_weight": rule_w,
        "network_weight": network_w,
        "graph_weight": graph_w,
        "adaptive_weight": adaptive_w,
        "block_threshold": block_th,
        "otp_threshold": otp_th,
        "shadow_mode": shadow_mode,
    }


def _derive_customer_segment(fv: dict, fraud_policy_cfg: dict | None = None) -> str:
    """
    Lightweight segmentation based on current feature vector.

    Segments:
        - LOW_RISK_LONG_TENURE
        - NEW_CUSTOMER
        - HIGH_RISK_REGION
        - HIGH_VELOCITY_USER
    """
    risk = float(fv.get("customer_risk_score", 0.0) or 0.0)
    days_since = float(fv.get("days_since_last_txn", 999.0) or 999.0)
    txn_24h = float(fv.get("txn_count_24h", 0.0) or 0.0)
    country = (fv.get("location_country") or "").upper()

    cfg = fraud_policy_cfg or {}
    suspicious_countries = frozenset(cfg.get("heuristic_suspicious_countries") or DEFAULT_SUSPICIOUS_COUNTRIES)
    velocity_1h_threshold = int(cfg.get("heuristic_velocity_1h_threshold", DEFAULT_VELOCITY_1H_THRESHOLD))

    high_risk_country = country in suspicious_countries
    high_velocity = txn_24h >= float(velocity_1h_threshold) * 2

    # New or thin-file customer: very few recent transactions
    if days_since > 300 or (txn_24h == 0 and days_since > 60):
        return "NEW_CUSTOMER"
    # Long-tenure, consistently low-risk profile
    if risk < 0.2 and days_since < 120 and not high_velocity and not high_risk_country:
        return "LOW_RISK_LONG_TENURE"
    if high_risk_country:
        return "HIGH_RISK_REGION"
    if high_velocity:
        return "HIGH_VELOCITY_USER"
    # Fallback based on risk level
    if risk >= 0.7:
        return "HIGH_RISK_REGION"
    return "NEW_CUSTOMER" if risk > 0.4 else "LOW_RISK_LONG_TENURE"


def _feature_vector_to_array(fv: dict) -> np.ndarray:
    return np.array([[fv.get(name, 0.0) for name in FEATURE_NAMES]], dtype=np.float32)


def _assert_booster_feature_count(booster, source: str) -> None:
    """Refuse a model whose feature count disagrees with FEATURE_NAMES.

    Features bind to the model POSITIONALLY (see _feature_vector_to_array), so if
    FEATURE_NAMES gains or loses an entry while an older artifact is loaded, every column
    silently shifts and the model keeps returning confident scores computed from the wrong
    inputs. A rename is harmless; a resize is not, and nothing detected it before. Adding or
    removing a feature must be paired with a retrain — this makes forgetting loud.
    """
    try:
        expected = int(booster.num_feature())
    except Exception:  # noqa: BLE001 - backend does not expose it; nothing to check
        return
    if expected != len(FEATURE_NAMES):
        raise ValueError(
            f"Model at {source} expects {expected} features but FEATURE_NAMES has "
            f"{len(FEATURE_NAMES)}. Features bind positionally, so scoring would use "
            f"shifted columns. Retrain against the current feature list."
        )


def _normalize_artifact_uri(artifact_uri: str | None) -> str | None:
    if not artifact_uri:
        return None
    raw = str(artifact_uri).strip()
    if not raw:
        return None
    if raw.startswith("file://"):
        return raw[len("file://") :]
    return raw


def _resolve_artifact_dir(artifact_uri: str | None) -> Path | None:
    norm = _normalize_artifact_uri(artifact_uri)
    if not norm:
        return None
    p = fetch_artifact_uri_to_local_path(norm)
    if p is None:
        return None
    if p.is_file():
        return p.parent
    return p


def resolve_fraud_feature_importances_json_path(artifact_uri: str | None) -> Path | None:
    """
    Path to feature_importances.json co-located with lgb_fraud.txt for this artifact bundle, if present.
    Used by the fraud API so ops see importances for the same routed bundle scoring uses.
    """
    d = _resolve_artifact_dir(artifact_uri)
    if d is None or not d.is_dir():
        return None
    p = d / "feature_importances.json"
    return p if p.is_file() else None


def resolve_fraud_artifact_bundle_dir(artifact_uri: str | None) -> Path | None:
    """Directory that would hold lgb_fraud.txt for this artifact_uri, if resolvable."""
    return _resolve_artifact_dir(artifact_uri)


def _load_artifact_bundle(artifact_uri: str) -> dict[str, Any]:
    cache_key = str(artifact_uri)
    cached = _ARTIFACT_CACHE.get(cache_key)
    if cached is not None:
        return cached
    out: dict[str, Any] = {
        "lgb": None,
        "sklearn": None,
        "iso": None,
        "platt": None,
        "isotonic": None,
        "status": "missing",
    }
    d = _resolve_artifact_dir(artifact_uri)
    if d is None or not d.exists():
        _ARTIFACT_CACHE[cache_key] = out
        return out
    import joblib

    lgb_path = d / "lgb_fraud.txt"
    sklearn_path = d / "sklearn_fraud.joblib"
    iso_path = d / "isolation_forest.joblib"
    platt_path = d / "platt_calibrator.joblib"
    isotonic_path = d / "isotonic_calibrator.joblib"
    ensemble_cal_path = d / "ensemble_calibrator.joblib"
    try:
        out["ensemble_calibrator"] = (
            joblib.load(ensemble_cal_path) if ensemble_cal_path.exists() else None
        )
    except Exception:
        out["ensemble_calibrator"] = None
    try:
        import lightgbm as lgb

        if lgb_path.exists():
            out["lgb"] = lgb.Booster(model_file=str(lgb_path))
    except Exception:
        out["lgb"] = None
    if out["lgb"] is None and sklearn_path.exists():
        try:
            out["sklearn"] = joblib.load(sklearn_path)
        except Exception:
            out["sklearn"] = None
    if iso_path.exists():
        try:
            out["iso"] = joblib.load(iso_path)
        except Exception:
            out["iso"] = None
    if platt_path.exists():
        try:
            out["platt"] = joblib.load(platt_path)
        except Exception:
            out["platt"] = None
    if isotonic_path.exists():
        try:
            out["isotonic"] = joblib.load(isotonic_path)
        except Exception:
            out["isotonic"] = None
    out["status"] = "model" if (out["lgb"] is not None or out["sklearn"] is not None) else "missing"
    _ARTIFACT_CACHE[cache_key] = out
    return out


def _score_lgb(fv: dict, *, artifact_uri: str | None = None, strict_artifact: bool = False) -> float:
    X = _feature_vector_to_array(fv)
    lgb_model = _lgb_model
    sk_model = _sklearn_model
    platt_cal = _platt_calibrator
    iso_cal = _isotonic_calibrator
    if artifact_uri:
        bundle = _load_artifact_bundle(artifact_uri)
        lgb_model = bundle.get("lgb")
        sk_model = bundle.get("sklearn")
        platt_cal = bundle.get("platt")
        iso_cal = bundle.get("isotonic")
    if lgb_model is not None:
        raw = float(lgb_model.predict(X)[0])
    elif sk_model is not None:
        raw = float(sk_model.predict_proba(X)[0][1])
    else:
        raw = None
    if raw is not None:
        method = str(os.getenv("FRAUD_CALIBRATION_METHOD", "isotonic")).strip().lower()
        try:
            if method == "platt" and platt_cal is not None:
                cal = float(platt_cal.predict_proba(np.array([[raw]], dtype=np.float32))[0][1])
                return max(0.0, min(1.0, cal))
            if method == "isotonic" and iso_cal is not None:
                cal = float(iso_cal.predict(np.array([raw], dtype=np.float32))[0])
                return max(0.0, min(1.0, cal))
        except Exception:
            pass
        return max(0.0, min(1.0, raw))
    if strict_artifact and artifact_uri:
        raise RuntimeError(f"Fraud model artifact not loadable: {artifact_uri}")
    if not _env_bool("ALLOW_HEURISTIC_FALLBACK", bool(settings.allow_heuristic_fallback)):
        raise RuntimeError(
            "Fraud model unavailable and heuristic fallback is disabled. "
            "Set ALLOW_HEURISTIC_FALLBACK=true only for non-production recovery."
        )
    amount = fv.get("amount", 0)
    ratio = fv.get("amount_vs_avg_ratio", 1.0)
    new_dev = fv.get("is_new_device", 0)
    txn_1h = fv.get("txn_count_1h", 0)
    return min(0.95, 0.1 + (amount / 50000) * 0.2 + ratio * 0.15 + new_dev * 0.25 + min(txn_1h, 5) * 0.08)


async def _rule_score_from_fv(
    db,
    tenant_id: str | None,
    fv: dict,
    tenant_tone_config: dict | None = None,
) -> tuple[float, list[str]]:
    fraud_policy = ((tenant_tone_config or {}).get("fraud_policy") or {})
    amount_threshold = float(fraud_policy.get("heuristic_amount_threshold", DEFAULT_AMOUNT_THRESHOLD))
    velocity_1h_threshold = int(fraud_policy.get("heuristic_velocity_1h_threshold", DEFAULT_VELOCITY_1H_THRESHOLD))
    suspicious_countries = fraud_policy.get("heuristic_suspicious_countries")
    return await rule_engine_score(
        db=db,
        tenant_id=tenant_id,
        feature_vector=fv,
        amount_threshold=amount_threshold,
        velocity_1h_threshold=velocity_1h_threshold,
        suspicious_countries=suspicious_countries,
        policy=fraud_policy,
    )


async def _stub_score(
    db,
    tenant_id: str | None,
    fv: dict,
    model_weight: float,
    iso_weight: float,
    rule_weight: float,
    network_weight: float = 0.0,
    tenant_tone_config: dict | None = None,
    model_artifact_uri: str | None = None,
    strict_artifact: bool = False,
    apply_calibration: bool = True,
) -> tuple[float, float | None, float, float, list[str]]:
    lgbm = _score_lgb(fv, artifact_uri=model_artifact_uri, strict_artifact=strict_artifact)
    iso_anomaly = None
    if _iso_model is not None:
        X = _feature_vector_to_array(fv)
        pred = _iso_model.predict(X)[0]
        iso_anomaly = 1.0 if pred == -1 else 0.0
    rule_sc, rule_reasons = await _rule_score_from_fv(db, tenant_id, fv, tenant_tone_config=tenant_tone_config)
    network_risk = compute_network_risk_score(fv)
    return (
        round(lgbm, 5),
        round(iso_anomaly, 5) if iso_anomaly is not None else None,
        round(rule_sc, 5),
        round(network_risk, 5),
        rule_reasons,
    )


def _stub_explain(fv: dict) -> tuple[dict, list[str]]:
    farr = _feature_vector_to_array(fv)
    impacts = {
        "amount": float(fv.get("amount", 0)) / 10000.0,
        "amount_vs_avg_ratio": (float(fv.get("amount_vs_avg_ratio", 1)) - 1) * 0.1,
        "is_new_device": float(fv.get("is_new_device", 0)) * 0.2,
        "txn_count_1h": float(fv.get("txn_count_1h", 0)) * 0.05,
        "customer_risk_score": float(fv.get("customer_risk_score", 0)) * 0.15,
        "merchant_cat_risk": float(fv.get("merchant_cat_risk", 0)) * 0.2,
        "days_since_last_txn": 0.05 if fv.get("days_since_last_txn", 0) > 30 else -0.02,
    }
    shap_values = {name: impacts.get(name, 0.0) for name in FEATURE_NAMES}
    sorted_ = sorted(
        [(n, shap_values[n]) for n in FEATURE_NAMES],
        key=lambda x: abs(x[1]),
        reverse=True,
    )[:5]
    reason_codes = []
    for name, val in sorted_:
        if name not in REASON_MAP:
            continue
        if val > 0.05:
            reason_codes.append(REASON_MAP[name]["high"])
        elif val < -0.05:
            reason_codes.append(REASON_MAP[name]["low"])
    if not reason_codes:
        reason_codes.append("Transaction within normal patterns")
    return shap_values, reason_codes


async def _dynamic_thresholds_from_history(
    db,
    tenant_id: str | None,
    current_feature_vector: dict,
    fraud_policy_cfg: dict,
    segment: str,
    corridor: str | None,
    channel: str | None,
    base_block_threshold: float,
    base_otp_threshold: float,
) -> tuple[float, float, dict]:
    """
    Compute rolling percentile thresholds over recent historical FraudScore rows
    for the same (segment + corridor(country) + channel) bucket.
    """
    if not tenant_id:
        return base_block_threshold, base_otp_threshold, {"used": False}

    enabled = bool(fraud_policy_cfg.get("dynamic_threshold_enabled", True))
    if not enabled:
        return base_block_threshold, base_otp_threshold, {"used": False}

    lookback_days = int(fraud_policy_cfg.get("dynamic_threshold_lookback_days", 7))
    limit = int(fraud_policy_cfg.get("dynamic_threshold_limit", 5000))
    min_samples = int(fraud_policy_cfg.get("dynamic_threshold_min_samples", 300))
    block_q = float(fraud_policy_cfg.get("dynamic_threshold_block_percentile", 0.98))
    otp_q = float(fraud_policy_cfg.get("dynamic_threshold_otp_percentile", 0.90))
    max_block_delta = float(fraud_policy_cfg.get("dynamic_threshold_max_block_delta", 0.20))
    max_otp_delta = float(fraud_policy_cfg.get("dynamic_threshold_max_otp_delta", 0.20))
    # Loosening is capped far tighter than tightening. The percentiles are taken over recent
    # traffic, attacker traffic included, so a slow build-up of high-scoring attempts used to
    # drag the 98th percentile, and with it the block line, up by as much as 0.20 — the attack
    # paying for its own way through. Lowering a threshold in response to riskier traffic is
    # the safe direction and keeps the full delta; raising it is limited to a small nudge.
    max_block_raise = float(fraud_policy_cfg.get("dynamic_threshold_max_block_raise", 0.05))
    max_otp_raise = float(fraud_policy_cfg.get("dynamic_threshold_max_otp_raise", 0.05))
    max_block_raise = min(max(max_block_raise, 0.0), max_block_delta)
    max_otp_raise = min(max(max_otp_raise, 0.0), max_otp_delta)

    # Defensive bounds (percentiles and ordering).
    block_q = min(max(block_q, 0.7), 0.999)
    otp_q = min(max(otp_q, 0.5), 0.999)
    if otp_q >= block_q:
        otp_q = max(0.01, block_q - 0.05)

    corridor_norm = (corridor or "").upper() or None
    channel_norm = channel or None
    cache_key = (
        tenant_id,
        segment,
        corridor_norm,
        channel_norm,
        lookback_days,
        limit,
        min_samples,
        block_q,
        otp_q,
        max_block_delta,
        max_otp_delta,
        max_block_raise,
        max_otp_raise,
    )
    cached = _DYN_THRESH_CACHE.get(cache_key)
    if cached:
        block_cached, otp_cached, expires_at = cached
        if time.time() < expires_at:
            return block_cached, otp_cached, {
                "used": True,
                "cached": True,
                "segment": segment,
                "corridor": corridor_norm,
                "channel": channel_norm,
            }
        _DYN_THRESH_CACHE.pop(cache_key, None)

    now = datetime.utcnow()
    since = now - timedelta(days=lookback_days)

    rows = await db.execute(
        select(FraudScore.ensemble_score, FraudScore.feature_vector).where(
            FraudScore.tenant_id == tenant_id,
            FraudScore.created_at >= since,
        ).order_by(FraudScore.created_at.desc()).limit(limit)
    )
    hist_rows = rows.all()
    matched_scores: list[float] = []

    for ens, hist_fv in hist_rows:
        if not hist_fv:
            continue
        hist_corridor = (hist_fv.get("location_country") or "").upper() or None
        hist_channel = hist_fv.get("channel") or None
        if corridor_norm is not None and hist_corridor != corridor_norm:
            continue
        if corridor_norm is None and hist_corridor:
            continue
        if channel_norm is not None and hist_channel != channel_norm:
            continue
        if channel_norm is None and hist_channel:
            continue
        hist_segment = _derive_customer_segment(hist_fv, fraud_policy_cfg=fraud_policy_cfg)
        if hist_segment != segment:
            continue
        matched_scores.append(float(ens))

    if len(matched_scores) < min_samples:
        return base_block_threshold, base_otp_threshold, {
            "used": False,
            "matched_samples": len(matched_scores),
            "min_samples": min_samples,
        }

    arr = np.asarray(matched_scores, dtype=np.float32)
    dyn_block = float(np.quantile(arr, block_q))
    dyn_otp = float(np.quantile(arr, otp_q))

    # Ensure sensible ordering.
    dyn_otp = min(dyn_otp, dyn_block * 0.95)

    # Clamp to avoid huge drift vs tenant base thresholds.
    dyn_block = max(0.50, min(0.99, dyn_block))
    dyn_otp = max(0.25, min(0.90, dyn_otp))

    dyn_block = min(base_block_threshold + max_block_raise, max(base_block_threshold - max_block_delta, dyn_block))
    dyn_otp = min(base_otp_threshold + max_otp_raise, max(base_otp_threshold - max_otp_delta, dyn_otp))

    _DYN_THRESH_CACHE[cache_key] = (dyn_block, dyn_otp, time.time() + _DYN_THRESH_CACHE_TTL_SECONDS)
    return dyn_block, dyn_otp, {
        "used": True,
        "matched_samples": len(matched_scores),
        "lookback_days": lookback_days,
        "limit": limit,
        "block_percentile": block_q,
        "otp_percentile": otp_q,
    }


async def score_and_explain(
    db,
    tenant_id: str | None,
    feature_vector: dict,
    tenant_tone_config: dict | None = None,
    model_artifact_uri: str | None = None,
    strict_artifact: bool = False,
    apply_calibration: bool = True,
) -> tuple[
    float,
    float | None,
    float,
    float,
    float,
    str,
    str,
    dict,
    list[str],
    list[str],
    float,
    dict,
]:
    """
    Returns: lgbm_score, iso_score, rule_score, network_risk_score, ensemble_score, decision, confidence,
             shap_values, reason_codes, rule_reasons, graph_risk_score.
    Decision uses per-tenant thresholds:
        BLOCK if score >= block_threshold;
        REQUEST_OTP if score >= otp_threshold;
        else APPROVE.
    """
    _ensure_models()
    policy = _fraud_policy_from_tenant(tenant_tone_config)
    fraud_policy_cfg = ((tenant_tone_config or {}) or {}).get("fraud_policy") or {}
    lgbm_score, iso_score, rule_score_val, network_risk_score, rule_reasons = await _stub_score(
        db,
        tenant_id,
        feature_vector,
        model_weight=policy["model_weight"],
        iso_weight=policy["iso_weight"],
        rule_weight=policy["rule_weight"],
        network_weight=policy.get("network_weight", 0.1),
        tenant_tone_config=tenant_tone_config,
        model_artifact_uri=model_artifact_uri,
        strict_artifact=strict_artifact,
    )
    graph_risk_score = float(feature_vector.get("graph_risk_score", 0) or 0)
    graph_weight = float(policy.get("graph_weight", 0.15))
    if tenant_id:
        try:
            _state, block_th_adj, otp_th_adj, adaptive_modifier, graph_weight_override = await get_adaptive_state_and_modifier(
                db, tenant_id, policy["block_threshold"], policy["otp_threshold"]
            )
            if graph_weight_override and graph_weight_override > 0:
                graph_weight = float(graph_weight_override)
        except Exception:
            block_th_adj = policy["block_threshold"]
            otp_th_adj = policy["otp_threshold"]
            adaptive_modifier = 0.0
    else:
        block_th_adj = policy["block_threshold"]
        otp_th_adj = policy["otp_threshold"]
        adaptive_modifier = 0.0
    model_weight = float(policy["model_weight"])
    iso_weight = float(policy["iso_weight"])
    rule_weight = float(policy["rule_weight"])
    network_weight = float(policy["network_weight"])
    adaptive_weight = float(policy["adaptive_weight"])
    core_sum = model_weight + iso_weight + rule_weight + network_weight
    if core_sum <= 0:
        model_weight, iso_weight, rule_weight, network_weight = 0.5, 0.2, 0.2, 0.1
        core_sum = 1.0
    primary_budget = max(0.0, 1.0 - graph_weight - adaptive_weight)
    model_weight = (model_weight / core_sum) * primary_budget
    iso_weight = (iso_weight / core_sum) * primary_budget
    rule_weight = (rule_weight / core_sum) * primary_budget
    network_weight = (network_weight / core_sum) * primary_budget

    ensemble_score = round(
        min(
            0.99999,
            model_weight * lgbm_score
            + iso_weight * (iso_score if iso_score is not None else 0.0)
            + rule_weight * rule_score_val
            + network_weight * network_risk_score
            + graph_weight * graph_risk_score
            + adaptive_weight * adaptive_modifier,
        ),
        5,
    )
    if _lgb_model is not None and _shap_explainer is not None:
        X = _feature_vector_to_array(feature_vector)
        shap_vals = _shap_explainer.shap_values(X)
        if isinstance(shap_vals, list):
            shap_vals = shap_vals[1]
        else:
            shap_vals = shap_vals
        shap_values = dict(zip(FEATURE_NAMES, map(float, shap_vals[0])))
        sorted_ = sorted(
            [(FEATURE_NAMES[i], shap_vals[0][i]) for i in range(len(FEATURE_NAMES))],
            key=lambda x: abs(x[1]),
            reverse=True,
        )[:5]
        reason_codes = []
        for name, val in sorted_:
            if name in REASON_MAP and val > 0.05:
                reason_codes.append(REASON_MAP[name]["high"])
            elif name in REASON_MAP and val < -0.05:
                reason_codes.append(REASON_MAP[name]["low"])
        if not reason_codes:
            reason_codes.append("Transaction within normal patterns")
    else:
        shap_values, reason_codes = _stub_explain(feature_vector)

    # Add safer and more specific velocity narratives.
    txn_velocity_zscore_1h = float(feature_vector.get("txn_velocity_zscore_1h", 0.0) or 0.0)
    txn_count_1h_challenged = float(feature_vector.get("txn_count_1h_challenged", 0.0) or 0.0)
    if txn_velocity_zscore_1h >= 2.0 and not any("frequency" in r.lower() for r in reason_codes):
        reason_codes.append("Transaction frequency spike versus your recent baseline")
    challenged_threshold = int((((tenant_tone_config or {}).get("fraud_policy") or {}).get("challenged_txn_1h_threshold", 3)))
    if txn_count_1h_challenged >= challenged_threshold:
        reason_codes.append("Multiple challenged transactions were observed in the last hour")

    # Segment/corridor/channel dynamic thresholds via rolling percentiles
    # (keeps corridor bias down without hardcoding fixed thresholds).
    corridor = (feature_vector.get("location_country") or "").upper() or None
    channel = feature_vector.get("channel") or None
    segment = _derive_customer_segment(feature_vector, fraud_policy_cfg=fraud_policy_cfg)
    block_threshold, otp_threshold, dynamic_meta = await _dynamic_thresholds_from_history(
        db=db,
        tenant_id=tenant_id,
        current_feature_vector=feature_vector,
        fraud_policy_cfg=fraud_policy_cfg,
        segment=segment,
        corridor=corridor,
        channel=channel,
        base_block_threshold=block_th_adj,
        base_otp_threshold=otp_th_adj,
    )
    risk = float(feature_vector.get("customer_risk_score", 0.0) or 0.0)

    if segment == "LOW_RISK_LONG_TENURE" and risk < 0.2:
        # Be more tolerant: reduce false positives
        block_threshold = min(0.99, block_threshold + 0.05)
        otp_threshold = min(0.99, otp_threshold + 0.05)
    elif segment in ("NEW_CUSTOMER", "HIGH_RISK_REGION", "HIGH_VELOCITY_USER") or risk >= 0.7:
        # Be stricter: catch more fraud at the cost of more challenges
        block_threshold = max(0.5, block_threshold - 0.1)
        otp_threshold = max(0.3, otp_threshold - 0.1)

    # Adjust thresholds further based on network_risk_score:
    #   - For low-risk, down-weight small network anomalies so they don't cause OTPs.
    #   - For high-risk segments, treat strong network signals as an extra reason to challenge/block.
    if network_risk_score is not None:
        if segment == "LOW_RISK_LONG_TENURE" and network_risk_score < 0.3:
            block_threshold = min(0.99, block_threshold + 0.02)
            otp_threshold = min(0.99, otp_threshold + 0.02)
        elif segment in ("NEW_CUSTOMER", "HIGH_RISK_REGION", "HIGH_VELOCITY_USER") and network_risk_score >= 0.6:
            block_threshold = max(0.4, block_threshold - 0.05)
            otp_threshold = max(0.25, otp_threshold - 0.05)

    # Optional cost-based threshold policy by segment.
    # Defaults can be overridden in tone_config.fraud_policy.segment_cost_policy.
    cost_cfg = dict((fraud_policy_cfg or {}).get("segment_cost_policy") or {})
    seg_cfg = dict(cost_cfg.get(segment) or {})
    fp_cost = float(seg_cfg.get("fp_cost", 1.0))
    fn_cost = float(seg_cfg.get("fn_cost", 4.0))
    if fp_cost > 0 and fn_cost > 0:
        bayes_cut = fp_cost / (fp_cost + fn_cost)
        otp_threshold = min(otp_threshold, max(0.2, min(0.9, bayes_cut)))
        block_threshold = min(block_threshold, max(otp_threshold + 0.05, min(0.98, bayes_cut + 0.15)))

    # ── Cost-sensitive threshold: high-value transactions block at lower score ──
    # A transaction worth 100× the average is 100× more costly to miss.
    # Tighten block_threshold by up to 0.15 for very large amounts.
    amount = float(feature_vector.get("amount", 0.0) or 0.0)
    amount_log = float(feature_vector.get("amount_log_scaled", 0.0) or 0.0)
    segment_reliable, segment_meta = _segment_reliability(
        amount, float(feature_vector.get("merchant_cat_risk", 0.0) or 0.0)
    )
    if amount > 0 and amount_log > 0 and segment_reliable:
        # amount_log_scaled: 0=zero, ~0.48 at 1000, ~0.65 at 10000, ~1.0 at 100000
        amount_tightening = amount_log * 0.15  # max -0.15 on block threshold
        block_threshold = max(0.45, block_threshold - amount_tightening)
        otp_threshold = max(0.25, otp_threshold - amount_tightening * 0.5)
    elif amount > 0 and amount_log > 0:
        # Segment the audit could not vouch for: leave the block line where it is. Tightening
        # it here is what turned an unrankable segment into a blanket decline.
        otp_threshold = max(0.25, otp_threshold - amount_log * 0.075)

    # ── Impossible travel override: always REQUEST_OTP at minimum ─────────────
    # ── Ensemble calibration ──────────────────────────────────────────────────
    # Turn the blended score into an actual probability of fraud, before any threshold
    # sees it. The LightGBM component was already calibrated, but the weighted blend that
    # follows destroys that property: measured on held-out data, a blended 0.475 carried a
    # 92.9% fraud rate while a 0.118 carried 6.3%. The ranking was sound and the number was
    # not, which makes every threshold, limit and customer-facing explanation derived from
    # it wrong. Calibration is fitted on the *blended* score for exactly that reason.
    #
    # Deliberately applied here, at the boundary between scoring and decisioning, so it is
    # unaffected by how the features were produced — the feature-store migration can replace
    # everything upstream without touching this.
    if apply_calibration:
        cal = _ensemble_calibrator
        if model_artifact_uri:
            cal = _load_artifact_bundle(model_artifact_uri).get("ensemble_calibrator", cal)
        if cal is not None:
            try:
                ensemble_score = round(
                    float(np.clip(cal.predict(np.array([ensemble_score], dtype=np.float64))[0], 0.0, 1.0)),
                    5,
                )
            except Exception as exc:  # noqa: BLE001 - never fail a score on calibration
                from app.observability import record_feature_degraded

                record_feature_degraded(str(tenant_id or ""), "ensemble_calibration", str(exc))

    # ── Cost-based thresholds ─────────────────────────────────────────────────
    # Only meaningful on a calibrated score, which is why this sits directly after the
    # calibration block. A fixed cutoff assumes every mistake costs the same; it does not,
    # so the cutoff is derived from the money at stake on this transaction and falls as the
    # amount rises. Off unless the tenant opts in, because it needs their real cost figures.
    cost_meta: dict | None = None
    if bool(fraud_policy_cfg.get("cost_based_thresholds_enabled", False)) and apply_calibration:
        try:
            from app.services.cost_thresholds import cost_based_thresholds

            cost_meta = cost_based_thresholds(
                float(feature_vector.get("amount", 0.0) or 0.0), fraud_policy_cfg
            )
            # cost_based_thresholds returns cutoffs in real-world probability: "block above a
            # 13% chance of fraud" is a statement about live traffic. The ensemble score is a
            # probability conditional on the enriched training mix instead, so comparing the
            # two directly declines far more than the arithmetic intends — the same score
            # means a much smaller real risk than its face value. Move the cutoffs into the
            # model's space rather than moving the score, so the stored probability, its SHAP
            # attribution and the customer-facing explanation all stay as they were.
            deploy_prior = float(getattr(settings, "fraud_deployment_prior", 0.0) or 0.0)
            if _training_prior and 0.0 < deploy_prior < 1.0:
                from app.services.calibration import prior_shift

                cost_meta = {
                    **cost_meta,
                    "block_threshold_real_world": cost_meta["block_threshold"],
                    "otp_threshold_real_world": cost_meta["otp_threshold"],
                    "deployment_prior": deploy_prior,
                    "training_prior": _training_prior,
                    "block_threshold": prior_shift(
                        cost_meta["block_threshold"],
                        train_prior=deploy_prior, deploy_prior=_training_prior,
                    ),
                    "otp_threshold": prior_shift(
                        cost_meta["otp_threshold"],
                        train_prior=deploy_prior, deploy_prior=_training_prior,
                    ),
                }
            block_threshold = cost_meta["block_threshold"]
            otp_threshold = cost_meta["otp_threshold"]
        except Exception as exc:  # noqa: BLE001 - fall back to the configured thresholds
            from app.observability import record_feature_degraded

            record_feature_degraded(str(tenant_id or ""), "cost_based_thresholds", str(exc))
            cost_meta = None

    impossible_travel = float(feature_vector.get("impossible_travel", 0.0) or 0.0)
    if impossible_travel >= 1.0:
        otp_threshold = min(otp_threshold, ensemble_score - 0.001)  # force at least OTP

    # ── Low biometric confidence: tighten OTP threshold ───────────────────────
    bio_confidence = float(feature_vector.get("biometric_confidence", 0.5) or 0.5)
    if bio_confidence < 0.3:
        otp_threshold = max(0.2, otp_threshold - 0.08)
        block_threshold = max(otp_threshold + 0.1, block_threshold - 0.05)

    if ensemble_score >= block_threshold:
        if segment_reliable:
            decision = "BLOCK"
            confidence = "HIGH"
        else:
            # The score cleared the line, but the last audit says the model cannot rank this
            # segment, so the line means nothing here. Step down to a challenge rather than
            # decline on a number that carries no evidence — the customer keeps a route
            # through, the transaction still gets friction, and the case reaches a human.
            decision = "REQUEST_OTP"
            confidence = "LOW"
    elif ensemble_score >= otp_threshold:
        decision = "REQUEST_OTP"
        confidence = "MEDIUM"
    else:
        # Multi-stage decisions below full OTP threshold
        # High rule-driven risk -> manual review
        if rule_score_val >= 0.8:
            decision = "MANUAL_REVIEW"
            confidence = "MEDIUM"
        # Borderline high risk -> soft decline (ask customer to re-attempt/confirm)
        elif ensemble_score >= otp_threshold * 0.8:
            decision = "SOFT_DECLINE"
            confidence = "LOW"
        # Slightly elevated risk -> limited approval (e.g. smaller limits / extra checks)
        elif ensemble_score >= otp_threshold * 0.5:
            decision = "LIMITED_APPROVAL"
            confidence = "MEDIUM"
        else:
            decision = "APPROVE"
            confidence = "HIGH" if ensemble_score < 0.3 else "MEDIUM"

    effective_policy_snapshot = {
        "segment": segment,
        "dynamic_thresholds": dynamic_meta,
        "effective_weights": {
            "model_weight": float(model_weight),
            "iso_weight": float(iso_weight),
            "rule_weight": float(rule_weight),
            "network_weight": float(network_weight),
            "graph_weight": float(graph_weight),
            "adaptive_weight": float(adaptive_weight),
        },
        "thresholds": {
            "block_threshold": float(block_threshold),
            "otp_threshold": float(otp_threshold),
        },
        # Recorded on every decision, not only the downgraded ones: a reviewer asking why a
        # transaction was or was not blocked needs to see the evidence the policy had about
        # the model's competence in that segment.
        "segment_reliability": {
            "reliable": bool(segment_reliable),
            "auto_block_withheld": bool(not segment_reliable and ensemble_score >= block_threshold),
            **segment_meta,
        },
        "model_mode": _model_load_mode,
    }

    return (
        lgbm_score,
        iso_score,
        rule_score_val,
        network_risk_score,
        ensemble_score,
        decision,
        confidence,
        shap_values,
        reason_codes,
        rule_reasons,
        graph_risk_score,
        effective_policy_snapshot,
    )


def recommended_action(decision: str) -> str:
    """
    Map high-level fraud decision to concrete policy action.

    Actions:
        - SMS_OTP
        - APP_PUSH_CHALLENGE
        - CALLBACK
        - MANUAL_REVIEW_QUEUE
        - CARD_TEMP_LOCK
        - PROCEED / PROCEED_WITH_LIMIT (backwards-compatible)
    """
    if decision == "APPROVE":
        return "PROCEED"
    if decision == "BLOCK":
        return "CARD_TEMP_LOCK"
    if decision == "REQUEST_OTP":
        return "SMS_OTP"
    if decision == "SOFT_DECLINE":
        return "APP_PUSH_CHALLENGE"
    if decision == "LIMITED_APPROVAL":
        return "PROCEED_WITH_LIMIT"
    if decision == "MANUAL_REVIEW":
        return "MANUAL_REVIEW_QUEUE,CALLBACK"
    if decision == "DECLINE":
        return "CARD_TEMP_LOCK"
    return "HOLD_AND_NOTIFY"
