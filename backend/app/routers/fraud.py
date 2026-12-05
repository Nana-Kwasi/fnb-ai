import time
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import BaseModel, computed_field
from sqlalchemy import select, func, and_, text

from app.database import get_db
from app.config import settings
from app.middleware.auth import resolve_tenant
from app.models import (
    TenantBank,
    Customer,
    Transaction,
    FraudScore,
    FraudAlert,
    CustomerBehaviourProfile,
    Blacklist,
    DeviceFingerprint,
    AuditLog,
    MerchantRisk,
)
from app.models.calibration import CalibrationArtifact
from app.models.model_registry import InferenceTrace, TenantMapper
from app.services import crisis_controls, fraud_escalation
from app.services.calibration import apply_calibration
from app.services.feature_engine import build_feature_vector
from app.services.feature_store import build_feature_vector_online
from app.services.fraud_engine import (
    score_and_explain,
    recommended_action,
    MODEL_VERSION,
    _get_models_path,
    resolve_fraud_artifact_bundle_dir,
    resolve_fraud_feature_importances_json_path,
)
from app.services.mapper_validation import validate_and_dry_run
from app.services.model_routing import resolve_model_route, resolve_shadow_candidate
from app.services.runtime_flags import shadow_scoring_enabled_for
from app.services.tenant_registry_gate import tenant_has_registered_model
from app.services.mcc import resolve_category
from app.services.fraud_ring import (
    update_entity_maps,
    get_tenant_graph_data,
    build_graph_and_rings,
    apply_fraud_outcome,
)
from app.services.transaction_fingerprint import (
    compute_transaction_fingerprint,
    store_fingerprint,
)
from app.observability import (
    FraudScoringTimer,
    record_fraud_decision,
    get_logger as _obs_logger,
)

router = APIRouter()
_logger = _obs_logger(__name__)

DECISION_NORMALIZATION = {
    "REQUEST_OT": "REQUEST_OTP",
    "LIMITED_AP": "LIMITED_APPROVAL",
    "MANUAL_REV": "MANUAL_REVIEW",
    "SOFT_DECLI": "SOFT_DECLINE",
}

class TransactionIn(BaseModel):
    transaction_id: str
    account_id: str
    amount: float
    currency: str
    merchant_category: str | None = None
    # Merchant Category Code from the card rails (ISO 18245). A bank sending a raw card feed
    # supplies this and the platform derives merchant_category from it; a bank that has already
    # categorised its own feed sends merchant_category and this is ignored. See services/mcc.py.
    mcc: str | None = None
    merchant_id: str | None = None
    # Human-readable merchant name, so a customer can ask for "my MTN payments" rather than
    # only by category. Optional: an account-to-account transfer has no merchant.
    merchant_name: str | None = None
    location: str | None = None
    device_id: str | None = None
    ip_address: str | None = None
    channel: str | None = None
    timestamp: str
    # Where the money went. counterparty_account_id is this bank's own account reference
    # (resolved to a customer); counterparty_ref is an external account/bank reference.
    # Both optional — a card purchase has neither.
    counterparty_account_id: str | None = None
    counterparty_ref: str | None = None
    # "debit" or "credit". Optional: a card-authorisation feed is all debits and may not say so,
    # and a bank that omits it gets NULL rather than a guess.
    direction: str | None = None
    # Optional behavioral biometrics from mobile SDK
    biometrics: dict | None = None


def _direction_of(payload: "TransactionIn") -> str | None:
    """"debit", "credit", or None when the bank's feed does not say.

    Normalised rather than stored raw: feeds spell this a dozen ways ("DR", "OUT", "outgoing",
    "C", "credit"), and a column holding all of them is a column nothing can filter on. Anything
    unrecognised becomes NULL, which the assistant reports honestly — better than mapping an
    unknown token onto "debit" and quietly relabelling somebody's salary as spending.
    """
    raw = str(getattr(payload, "direction", "") or "").strip().lower()
    if not raw:
        return None
    if raw in ("debit", "dr", "d", "out", "outgoing", "outflow", "withdrawal", "payment"):
        return "debit"
    if raw in ("credit", "cr", "c", "in", "incoming", "inflow", "deposit", "receipt"):
        return "credit"
    return None


def _feature_store_serving_enabled() -> bool:
    """Serve features from the online store. On by default now that the shadow run agreed."""
    import os

    return str(os.getenv("FEATURE_STORE_SERVING", "1")).strip().lower() in {"1", "true", "yes", "on"}


def _shadow_sample_rate() -> float:
    """Fraction of requests to re-score through the offline path for comparison.

    Sampled rather than universal: the whole point of the cutover is not paying for 17
    aggregate queries per authorisation, and comparing every request would reintroduce
    exactly that cost. A small sample is enough to notice the paths diverging.
    """
    import os

    try:
        return max(0.0, min(1.0, float(os.getenv("FEATURE_STORE_SHADOW_SAMPLE", "0.05"))))
    except ValueError:
        return 0.05


# ── Idempotency ───────────────────────────────────────────────────────────────
# An authorisation stream retries: gateway timeouts, network blips, PSP replays. Without a
# guard each retry created a NEW transaction row, which inflated the customer's own velocity
# features and corrupted the history the model reads — the damage compounds silently and
# lands in the model's inputs, not just in the ledger.
#
# transaction_id is the natural key: it is the bank's own reference for the payment, already
# required, and already unique per attempt. A replay with the same id and the same payload
# returns the original decision verbatim; the same id with a DIFFERENT payload is a caller
# bug and gets a 409 rather than a silently different answer.

def _request_fingerprint(payload: "TransactionIn") -> str:
    import hashlib
    import json as _json

    material = _json.dumps({
        "account_id": payload.account_id, "amount": payload.amount,
        "currency": payload.currency, "merchant_id": payload.merchant_id,
        "merchant_category": payload.merchant_category, "device_id": payload.device_id,
        "ip_address": payload.ip_address, "timestamp": payload.timestamp,
    }, sort_keys=True)
    return hashlib.sha256(material.encode()).hexdigest()


async def _replay_fraud_score(db, tenant_id, payload: "TransactionIn"):
    """Return the original decision if this transaction was already scored."""
    from app.models.idempotency_key import IdempotencyKey

    scope = f"fraud_score:{tenant_id}"
    row = (await db.execute(
        select(IdempotencyKey).where(
            IdempotencyKey.scope == scope,
            IdempotencyKey.idempotency_key == payload.transaction_id,
        )
    )).scalar_one_or_none()
    if row is None:
        return None
    if row.request_fingerprint != _request_fingerprint(payload):
        raise HTTPException(
            status_code=409,
            detail="transaction_id reused with a different payload; use a new transaction_id.",
        )
    return row.response_json if isinstance(row.response_json, dict) else None


async def _remember_fraud_score(db, tenant_id, payload: "TransactionIn", response: dict) -> None:
    from app.models.idempotency_key import IdempotencyKey

    db.add(IdempotencyKey(
        scope=f"fraud_score:{tenant_id}",
        idempotency_key=payload.transaction_id,
        request_fingerprint=_request_fingerprint(payload),
        status_code=200,
        response_json=response,
    ))


async def _commit_or_replay(db, tenant_id, payload: "TransactionIn"):
    """Commit a new decision; if a concurrent retry of the same transaction got there first,
    return that decision instead of failing.

    The bank retries a fraud call that timed out with the same transaction_id. If the first call
    was still running, both score and both try to store the decision; the unique key stops the
    second, which must then answer with the first's decision rather than a 500.
    """
    from sqlalchemy.exc import IntegrityError

    try:
        await db.commit()
        return None
    except IntegrityError:
        await db.rollback()
        stored = await _replay_fraud_score(db, tenant_id, payload)
        if stored is None:
            raise
        return stored


def _snapshot_threshold(snapshot, name: str):
    """Pull a threshold out of the policy snapshot, which nests them under "thresholds"."""
    if not isinstance(snapshot, dict):
        return None
    value = (snapshot.get("thresholds") or {}).get(name, snapshot.get(name))
    if value is None:
        return None
    try:
        return Decimal(str(round(float(value), 5)))
    except (TypeError, ValueError):
        return None


def _packaged_model_version() -> str:
    """A version string that identifies the shared fallback artifact.

    MODEL_VERSION is a source constant ("1.0.0") that is the same for every build and every
    retrain, so an audit row carrying it cannot answer "which model scored this?". The
    packaged model card records when it was trained, which does identify it.
    """
    import json
    from functools import lru_cache

    @lru_cache(maxsize=1)
    def _v() -> str:
        try:
            from app.model_paths import packaged_fraud_models_dir

            card = json.loads((packaged_fraud_models_dir() / "model_card.json").read_text())
            trained = (card.get("model_details") or {}).get("trained_at") \
                or (card.get("training_infrastructure") or {}).get("trained_at")
            auc = (card.get("performance_metrics") or {}).get("auc_roc")
            if trained:
                return f"packaged@{str(trained)[:19]}"
            if auc is not None:
                return f"packaged-auc{auc}"
        except Exception:  # noqa: BLE001
            pass
        return f"packaged-{MODEL_VERSION}"

    return _v()


def _env_bool_shadow() -> bool:
    import os

    return str(os.getenv("FEATURE_STORE_SHADOW_ENABLED", "")).strip().lower() in {"1", "true", "yes", "on"}


#: The only decisions that let money move. Everything else, including a decision added to the
#: engine after an integration was written, means "do not complete this payment yet".
PROCEED_DECISIONS = frozenset({"APPROVE", "LIMITED_APPROVAL"})

#: Prefix of the control note written when recipient-risk rules raise a decision. Recipient risk
#: is the shape of authorised-push-payment scams (several payments to a new number in minutes,
#: somebody talked through it on a call), where the customer will confirm whatever is asked.
RECIPIENT_RISK_NOTE = "Recipient risk"


def _cooling_off_minutes(bank, decision: str, notes: list[str]) -> int | None:
    """Minutes the bank should wait after the customer confirms, before sending.

    A one-time code proves the account holder's phone approved the payment; it does not stop a
    customer who is being coached on the phone, because the caller simply asks for the code. A
    short, cancellable pause does: scam calls depend on urgency, and most victims realise once
    the call ends. Only for challenged payments where recipient-risk rules fired.
    """
    if decision not in ("REQUEST_OTP", "SOFT_DECLINE"):
        return None
    if not any(str(n).startswith(RECIPIENT_RISK_NOTE) for n in (notes or [])):
        return None
    mins = _policy_float(((bank.tone_config or {}).get("fraud_policy") or {}), "scam_cooling_off_minutes", 15.0)
    return int(mins) if mins and mins > 0 else None


def proceed_for(decision: str | None) -> bool:
    return (decision or "").strip().upper() in PROCEED_DECISIONS


class FraudScoreOut(BaseModel):
    transaction_id: str
    decision: str
    fraud_score: float
    confidence: str
    reasons: list[str]
    recommended_action: str
    processing_time_ms: int
    # Features that could not be computed and fell back to a neutral value. Empty on a
    # healthy score. A consumer must be able to tell "this account looks clean" from
    # "we could not tell", because the two produce an identical-looking low score.
    degraded_features: list[str] = []

    # Optional blocks, present only when asked for via ?include=. Both describe *this*
    # transaction. Cross-customer evidence is deliberately not reachable from here — see
    # ScoreDetailOut.graph_evidence.
    shap_values: dict | None = None
    model_score: float | None = None
    anomaly_score: float | None = None
    rule_score: float | None = None
    network_risk_score: float | None = None
    graph_risk_score: float | None = None

    # What the model would have done if it were enforcing. Present only while the tenant is in
    # shadow mode or has scoring switched off; `decision` is APPROVE in both those states.
    #
    # This field is the whole reason those states are usable. Without it a shadow tenant gets an
    # unbroken run of APPROVE and learns nothing, which is indistinguishable from having no
    # model at all — so the judgement is reported here and enforcement is what gets withheld.
    shadow_decision: str | None = None
    #: "shadow" (judging, not enforcing) or "off" (not scoring at all). None when enforcing.
    enforcement: str | None = None
    #: Present when this payment matches a scam pattern: after the customer approves it, hold it
    #: this many minutes (cancellable) before sending. Integrators should show a scam warning.
    cooling_off_minutes: int | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def proceed(self) -> bool:
        """True only for APPROVE and LIMITED_APPROVAL. Integrate on this, not on `decision`.

        Gateways that check `decision` against a list of "stop" values let anything they did not
        list straight through: MANUAL_REVIEW, an empty string, or a decision added later. This
        flag is an allowlist, so an unknown decision fails closed.
        """
        return proceed_for(self.decision)


# Values accepted by ?include= on POST /fraud/score.
_SCORE_INCLUDE_SHAP = "shap"
_SCORE_INCLUDE_COMPONENTS = "components"
_SCORE_INCLUDE_ALLOWED = {_SCORE_INCLUDE_SHAP, _SCORE_INCLUDE_COMPONENTS}


_SCORE_INCLUDE_FIELDS = {
    _SCORE_INCLUDE_SHAP: ("shap_values",),
    _SCORE_INCLUDE_COMPONENTS: (
        "model_score", "anomaly_score", "rule_score",
        "network_risk_score", "graph_risk_score",
    ),
}



# ── Enforcement state ────────────────────────────────────────────────────────
# Two ways a tenant can be non-enforcing, and they mean different things:
#
#   shadow mode  — the model runs, scores, and records its judgement. It simply does not get
#                  to act on it. This is what a bank is put into for the first weeks: you can
#                  measure exactly what it would have stopped without a single real customer
#                  being turned away.
#   scoring off  — the model does not run at all. The switch for "something is wrong, take it
#                  out of the path now" and for a tenant who has not gone live yet.
#
# Both return APPROVE, and neither is allowed to touch a payment. That last part is the fix:
# shadow mode used to return the real BLOCK and only suppress the alerts, so a bank honouring
# the response declined real customers while nobody was told — no case, no notification, no
# question to the customer. It was the one combination worse than either extreme.


def _fraud_policy(bank) -> dict:
    pol = (getattr(bank, "tone_config", None) or {}).get("fraud_policy")
    return pol if isinstance(pol, dict) else {}


def _enforcement_state(bank) -> str | None:
    """"off", "shadow", or None when the tenant is enforcing normally."""
    pol = _fraud_policy(bank)
    if not bool(pol.get("scoring_enabled", True)):
        return "off"
    from app.services.security_governance import shadow_mode_active

    # A one-person break-glass shadow mode expires by itself (see security_governance).
    if shadow_mode_active(pol):
        return "shadow"
    return None


def _held_back(decision: str, state: str | None) -> tuple[str, str | None]:
    """Split a judgement into (what we return, what we would have done).

    Returns APPROVE whenever the tenant is not enforcing, so no caller can decline a payment
    on the strength of a decision the tenant never authorised us to act on.
    """
    if state is None:
        return decision, None
    return "APPROVE", decision



def _scoring_enabled(bank) -> bool:
    """False when the tenant has fraud scoring switched off entirely.

    Defaults to True, so an existing tenant with no such key set is unaffected.
    """
    return bool(_fraud_policy(bank).get("scoring_enabled", True))


def _scoring_off_response(payload, t0: float) -> dict:
    """The response when the model is not in the path.

    APPROVE with an explicit reason rather than a silent pass: a caller reading only
    `decision` behaves correctly, and a caller reading `reasons` or `enforcement` can tell
    this apart from a transaction the model looked at and liked. Those two must never be
    indistinguishable — it is the difference between "checked, fine" and "not checked".
    """
    return FraudScoreOut(
        transaction_id=payload.transaction_id,
        decision="APPROVE",
        fraud_score=0.0,
        confidence="low",
        reasons=["SCORING_DISABLED: fraud scoring is switched off for this tenant"],
        recommended_action=recommended_action("APPROVE"),
        processing_time_ms=int((time.perf_counter() - t0) * 1000),
        degraded_features=[],
        enforcement="off",
    ).model_dump()


def _crisis_block_response(payload, t0: float, reason: str) -> dict:
    """BLOCK from an emergency control (account lock or bank lockdown), not from the model."""
    return FraudScoreOut(
        transaction_id=payload.transaction_id,
        decision="BLOCK",
        fraud_score=1.0,
        confidence="HIGH",
        reasons=[reason],
        recommended_action=recommended_action("BLOCK"),
        processing_time_ms=int((time.perf_counter() - t0) * 1000),
        degraded_features=[],
    ).model_dump()


def _apply_score_include(data: dict, include_parts: set[str]) -> dict:
    """Drop the optional blocks the caller did not ask for.

    Applied to freshly scored and replayed responses alike. The stored copy always holds
    every block, so a retry that asks for different extras than the original call still gets
    a correct answer instead of whichever shape happened to be persisted first.
    """
    out = dict(data)
    for part, fields in _SCORE_INCLUDE_FIELDS.items():
        if part not in include_parts:
            for f in fields:
                out.pop(f, None)
    return out


def _parse_score_include(include: str | None) -> set[str]:
    """Parse ?include=shap,components.

    "graph" is intentionally not accepted. Graph evidence names other customers' accounts
    and devices, and this response is the one gateways forward to the end-user application;
    it is available on POST /fraud/score/detail, which is investigator-facing. An unknown
    value is rejected rather than ignored, so a caller who misspells "shap" finds out at
    integration time instead of silently receiving a response without the field.
    """
    if not include:
        return set()
    requested = {p.strip().lower() for p in include.split(",") if p.strip()}
    unknown = requested - _SCORE_INCLUDE_ALLOWED
    if unknown:
        detail = f"Unsupported include value(s): {', '.join(sorted(unknown))}."
        if "graph" in unknown:
            detail += (
                " Graph evidence describes other customers' accounts and is not available on"
                " this endpoint; use POST /api/v1/fraud/score/detail, which is intended for"
                " investigators rather than for forwarding to an end-user application."
            )
        else:
            detail += f" Supported: {', '.join(sorted(_SCORE_INCLUDE_ALLOWED))}."
        raise HTTPException(status_code=400, detail=detail)
    return requested


class PredictIn(BaseModel):
    account_id: str
    amount: float
    currency: str = "USD"
    device_id: str | None = None
    ip_address: str | None = None
    location: str | None = None
    merchant_id: str | None = None


class PredictOut(BaseModel):
    risk_score: float
    decision: str
    reason: str
    #: See FraudScoreOut. APPROVE is returned while non-enforcing; the judgement lands here.
    shadow_decision: str | None = None
    enforcement: str | None = None
    model_score: float | None = None
    anomaly_score: float | None = None
    rule_score: float | None = None
    processing_time_ms: int

    @computed_field  # type: ignore[prop-decorator]
    @property
    def proceed(self) -> bool:
        """True only for APPROVE and LIMITED_APPROVAL. Integrate on this, not on `decision`.

        Gateways that check `decision` against a list of "stop" values let anything they did not
        list straight through: MANUAL_REVIEW, an empty string, or a decision added later. This
        flag is an allowlist, so an unknown decision fails closed.
        """
        return proceed_for(self.decision)


class ScoreDetailOut(BaseModel):
    transaction_id: str
    risk_score: float
    model_score: float
    anomaly_score: float | None
    rule_score: float
    network_risk_score: float | None = None
    graph_risk_score: float | None = None
    decision: str
    #: See FraudScoreOut. APPROVE is returned while non-enforcing; the judgement lands here.
    shadow_decision: str | None = None
    enforcement: str | None = None
    reasons: list[str]
    rule_reasons: list[str]
    shap_values: dict
    processing_time_ms: int
    # Evidence behind the graph signal: which shared device/IP/phone, how many accounts sit
    # on it, how many are confirmed fraud, and the hop distance to the nearest confirmed
    # fraud. Investigator-facing ONLY — it describes other customers' accounts, so it is
    # deliberately absent from FraudScoreOut, which the gateway forwards to the customer app.
    graph_evidence: dict = {}

    @computed_field  # type: ignore[prop-decorator]
    @property
    def proceed(self) -> bool:
        """True only for APPROVE and LIMITED_APPROVAL. Integrate on this, not on `decision`.

        Gateways that check `decision` against a list of "stop" values let anything they did not
        list straight through: MANUAL_REVIEW, an empty string, or a decision added later. This
        flag is an allowlist, so an unknown decision fails closed.
        """
        return proceed_for(self.decision)


class AlertOut(BaseModel):
    alert_id: str
    transaction_id: str
    account_id: str | None
    alert_type: str
    severity: str
    status: str
    created_at: str


class AlertStatusUpdate(BaseModel):
    status: str
    assigned_to: UUID | None = None


class AlertDispositionIn(BaseModel):
    """A reviewer's verdict. This, not the status, is what becomes a training label."""
    disposition: str          # CONFIRMED_FRAUD | FALSE_POSITIVE | CONFIRMED_LEGIT | SUSPECTED_FRAUD | INCONCLUSIVE
    disposed_by: str
    notes: str | None = None


class ChargebackRecord(BaseModel):
    external_tx_id: str
    ruling: str = "CONFIRMED_FRAUD"
    received_at: str | None = None   # when the ruling became known; drives label timing
    reason: str | None = None


class ChargebackIngestIn(BaseModel):
    records: list[ChargebackRecord]


class CustomerReportIn(BaseModel):
    external_tx_id: str
    reported_by: str | None = None
    notes: str | None = None


class CustomerRiskOut(BaseModel):
    account_id: str
    risk_score: float
    avg_transaction: float | None
    max_transaction: float | None
    usual_location: str | None
    transaction_frequency_7d: float | None


class DeviceCheckOut(BaseModel):
    device_id: str
    is_known: bool
    risk: str
    reason: str | None


class TransactionSummaryOut(BaseModel):
    transaction_id: str
    account_id: str
    amount: float
    currency: str
    merchant_category: str | None
    location_country: str | None
    channel: str | None
    status: str
    decision: str | None
    fraud_score: float | None
    created_at: str


class TransactionDetailOut(BaseModel):
    transaction_id: str
    external_tx_id: str | None
    account_id: str
    amount: float
    currency: str
    merchant_category: str | None
    location_country: str | None
    channel: str | None
    status: str
    tx_timestamp: str
    decision: str | None
    confidence: str | None
    fraud_score: float | None
    lgbm_score: float | None
    anomaly_score: float | None
    rule_score: float | None
    model_version: str | None
    processing_time_ms: int | None
    reasons: list[str] | None
    shap_values: dict | None
    feature_vector: dict | None


class NetworkNodeOut(BaseModel):
    id: str
    type: str


class NetworkEdgeOut(BaseModel):
    source: str
    target: str
    rel: str


class NodeRiskOut(BaseModel):
    node_id: str
    risk_score: float


class NetworkGraphOut(BaseModel):
    nodes: list[NetworkNodeOut]
    edges: list[NetworkEdgeOut]
    risk_scores: list[NodeRiskOut] | None = None


_RING_MERGE_OVERLAP = 0.6


def _merge_overlapping_rings(rings: list[dict]) -> list[dict]:
    """Collapse rings describing the same group of accounts into one case.

    One mule ring shares several entities at once — two handsets and an egress IP — and the
    detector emits a separate ring per entity. Presented raw, an analyst sees the same eleven
    accounts four times and the queue reads as four times more fraud than exists. Rings whose
    member sets overlap by at least _RING_MERGE_OVERLAP (Jaccard) are merged, keeping every
    entity as evidence on a single case.
    """
    indexed = [r for r in rings if r.get("members")]
    passthrough = [r for r in rings if not r.get("members")]
    sets = [set(r["members"]) for r in indexed]

    parent = list(range(len(indexed)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(indexed)):
        for j in range(i + 1, len(indexed)):
            a, b = sets[i], sets[j]
            union = len(a | b)
            if union and len(a & b) / union >= _RING_MERGE_OVERLAP:
                parent[find(i)] = find(j)

    groups: dict[int, list[int]] = {}
    for i in range(len(indexed)):
        groups.setdefault(find(i), []).append(i)

    merged: list[dict] = []
    for members_idx in groups.values():
        parts = [indexed[i] for i in members_idx]
        if len(parts) == 1:
            r = dict(parts[0])
            r["entities"] = [{"type": r["type"], "entity_id": r.get("entity_id")}]
            merged.append(r)
            continue
        all_members = sorted(set().union(*(set(p["members"]) for p in parts)))
        entities = [{"type": p["type"], "entity_id": p.get("entity_id")} for p in parts]
        # Name the case after the entity binding the most accounts.
        primary = max(parts, key=lambda p: p.get("account_count") or 0)
        merged.append({
            "type": "entity_cluster",
            "entity_id": primary.get("entity_id"),
            "account_count": len(all_members),
            "members": all_members,
            "entities": entities,
        })
    return merged + passthrough


class FraudRingMember(BaseModel):
    customer_id: str
    external_id: str | None = None
    confirmed_fraud_transactions: int = 0
    transactions: int = 0
    total_amount: float = 0.0


class FraudRingOut(BaseModel):
    type: str
    entity_id: str | None
    account_count: int | None
    nodes: list[str] | None
    size: int | None
    # Every entity binding this cluster (a ring usually shares more than one).
    entities: list[dict] = []
    # Case-file fields. Without these a ring is only a signal that something exists; with
    # them an investigator can open it, see who is in it, how much moved, how much of it is
    # already proven fraud, and whether it is still active.
    members: list[FraudRingMember] = []
    confirmed_fraud_accounts: int = 0
    confirmed_fraud_transactions: int = 0
    total_amount: float = 0.0
    first_seen: str | None = None
    last_seen: str | None = None
    priority: str = "LOW"


class NetworkAnalyticsOut(BaseModel):
    accounts_per_device: list[dict]
    fraud_clusters: list[dict]
    shared_ip_usage: list[dict]
    high_risk_merchants: list[dict]


class OutcomeIn(BaseModel):
    transaction_id: str
    classification: str  # CONFIRMED_FRAUD, FALSE_POSITIVE, CONFIRMED_LEGIT
    source: str | None = None
    notes: str | None = None


class MetricsSummaryOut(BaseModel):
    total: int
    by_decision: dict
    avg_ensemble_score: float | None


class FeatureImportanceOut(BaseModel):
    feature: str
    importance_gain: float


class FeatureImportancesMeta(BaseModel):
    """How /api/v1/fraud/feature-importances resolved the JSON file."""

    route_source: str | None = None
    model_version: str | None = None
    artifact_uri: str | None = None
    resolved_from: str
    reason: str | None = None


class FeatureImportancesResponse(BaseModel):
    features: list[FeatureImportanceOut]
    meta: FeatureImportancesMeta


def _location_country(payload: TransactionIn) -> str | None:
    if not payload.location or len(payload.location) < 2:
        return None
    return payload.location[:2].upper()


def _policy_float(cfg: dict, key: str, default: float) -> float:
    try:
        return float(cfg.get(key, default))
    except (TypeError, ValueError):
        return float(default)


def _policy_bool(cfg: dict, key: str, default: bool = False) -> bool:
    return bool(cfg.get(key, default))


def _enforce_decision_controls(
    *,
    bank: TenantBank,
    payload: TransactionIn | PredictIn,
    feature_vector: dict,
    ensemble_score: float,
    network_risk_score: float | None,
    decision: str,
    #: Recipient-based risk from momo_risk, 0–1, and the human-readable reasons behind it.
    #: Passed in rather than computed here because it needs the database, and this function is
    #: deliberately pure so its decisions can be reasoned about from its inputs alone.
    momo_risk: float = 0.0,
    momo_reasons: list[str] | None = None,
) -> tuple[str, list[str]]:
    """
    Enforce hard controls so decisions are policy-backed, not just labels.

    Controls (tenant-configurable via tone_config.fraud_policy):
      - kill_switch (bool): force BLOCK for all transactions.
      - approve_max_amount / approve_max_txn_1h: cap APPROVE before escalating to REQUEST_OTP.
      - request_otp_block_amount / request_otp_block_txn_1h / request_otp_block_network_risk:
        when REQUEST_OTP should be escalated to BLOCK in real-time.
      - limited_approval_max_amount (float): maximum amount allowed for LIMITED_APPROVAL.
      - limited_approval_max_txn_1h (int): max 1h velocity allowed for LIMITED_APPROVAL.
      - limited_approval_escalate_ratio (float): if score is near OTP threshold, escalate to REQUEST_OTP.
      - limited_approval_escalate_network_risk (float): if network risk is high, escalate to REQUEST_OTP.
    """
    cfg = ((bank.tone_config or {}).get("fraud_policy") or {})
    notes: list[str] = []

    if _policy_bool(cfg, "kill_switch", False):
        return "BLOCK", ["Kill switch enabled: all transactions are blocked."]

    # Recipient risk, for transfer networks.
    #
    # The model scores the sender's behaviour: amount, velocity, device, merchant. On a network
    # where money moves between people rather than to shops, that misses the thing that
    # actually identifies fraud — the recipient. One number collecting from many senders, or
    # three payments to a stranger inside ten minutes, is the documented shape of a mule
    # account and of somebody being talked through a transfer on the phone. Ghana's own numbers
    # say this is where the fraud is: 97% of 2025's cases were at payment providers, not banks.
    #
    # Applied as a control rather than folded into the score, because the score is calibrated
    # and these are rules with no probability behind them. Off unless a tenant turns it on:
    # a card issuer has no recipients to reason about, and silently changing an existing
    # tenant's decisions is not something a deploy should do.
    if _policy_bool(cfg, "momo_recipient_rules", False):
        otp_at = _policy_float(cfg, "momo_recipient_otp_risk", 0.5)
        block_at = _policy_float(cfg, "momo_recipient_block_risk", 0.85)
        # The note says why the decision moved; the detail lives on the score row, which the
        # caller populates. Returning both put the same finding on screen twice.
        if momo_risk >= block_at and decision in ("APPROVE", "LIMITED_APPROVAL", "REQUEST_OTP"):
            return "BLOCK", [f"{RECIPIENT_RISK_NOTE} {momo_risk:.2f} at or above {block_at:.2f}."]
        if momo_risk >= otp_at and decision in ("APPROVE", "LIMITED_APPROVAL"):
            return "REQUEST_OTP", [f"{RECIPIENT_RISK_NOTE} {momo_risk:.2f} at or above {otp_at:.2f}."]
        # Below the thresholds the signals are recorded on the score row by the caller, which
        # is where an analyst reads them. Repeating them in the decision note would print the
        # same finding twice and make one pattern look like two.

    amount = float(getattr(payload, "amount", 0.0) or 0.0)
    txn_count_1h = float(feature_vector.get("txn_count_1h", 0.0) or 0.0)
    txn_count_1h_non_challenged = float(feature_vector.get("txn_count_1h_non_challenged", txn_count_1h) or 0.0)
    otp_threshold = _policy_float(cfg, "fraud_otp_threshold", 0.55)

    # APPROVE controls: if safe band is breached, challenge with OTP
    if decision == "APPROVE":
        # Model-first defaults: keep APPROVE overrides effectively disabled
        # unless the tenant explicitly sets stricter caps.
        approve_max_amount = _policy_float(cfg, "approve_max_amount", 1_000_000.0)
        approve_max_txn_1h = _policy_float(cfg, "approve_max_txn_1h", 1_000.0)
        if amount > approve_max_amount:
            return "REQUEST_OTP", [f"Escalated from APPROVE: amount {amount:.2f} exceeds approve cap {approve_max_amount:.2f}."]
        if txn_count_1h_non_challenged > approve_max_txn_1h:
            return "REQUEST_OTP", [f"Escalated from APPROVE: txn_count_1h_non_challenged {txn_count_1h_non_challenged:.0f} exceeds approve cap {approve_max_txn_1h:.0f}."]
        return decision, notes

    # REQUEST_OTP controls: if stronger risk gates are hit, force BLOCK
    if decision == "REQUEST_OTP":
        # Model-first defaults: REQUEST_OTP -> BLOCK requires explicit
        # tightening by tenant policy.
        otp_block_amount = _policy_float(cfg, "request_otp_block_amount", 1_000_000.0)
        otp_block_txn_1h = _policy_float(cfg, "request_otp_block_txn_1h", 1_000.0)
        otp_block_network = _policy_float(cfg, "request_otp_block_network_risk", 0.99)
        if amount > otp_block_amount:
            return "BLOCK", [f"Escalated from REQUEST_OTP: amount {amount:.2f} exceeds block cap {otp_block_amount:.2f}."]
        if txn_count_1h > otp_block_txn_1h:
            return "BLOCK", [f"Escalated from REQUEST_OTP: txn_count_1h {txn_count_1h:.0f} exceeds block cap {otp_block_txn_1h:.0f}."]
        if network_risk_score is not None and float(network_risk_score) >= otp_block_network:
            return "BLOCK", [f"Escalated from REQUEST_OTP: network_risk_score {float(network_risk_score):.3f} exceeds {otp_block_network:.3f}."]
        return decision, notes

    if decision != "LIMITED_APPROVAL":
        return decision, notes

    max_amount = _policy_float(cfg, "limited_approval_max_amount", 250.0)
    max_txn_1h = _policy_float(cfg, "limited_approval_max_txn_1h", 4.0)
    escalate_ratio = _policy_float(cfg, "limited_approval_escalate_ratio", 0.90)
    escalate_network = _policy_float(cfg, "limited_approval_escalate_network_risk", 0.60)

    # Hard limits for limited approvals
    if amount > max_amount:
        return "REQUEST_OTP", [f"Escalated: amount {amount:.2f} exceeds LIMITED_APPROVAL cap {max_amount:.2f}."]
    if txn_count_1h > max_txn_1h:
        return "REQUEST_OTP", [f"Escalated: txn_count_1h {txn_count_1h:.0f} exceeds LIMITED_APPROVAL cap {max_txn_1h:.0f}."]

    # Real-time escalation when risk is close to OTP threshold or network looks risky
    if ensemble_score >= otp_threshold * escalate_ratio:
        return "REQUEST_OTP", [f"Escalated: score {ensemble_score:.3f} is near OTP threshold {otp_threshold:.3f}."]
    if network_risk_score is not None and float(network_risk_score) >= escalate_network:
        return "REQUEST_OTP", [f"Escalated: network_risk_score {float(network_risk_score):.3f} exceeds {escalate_network:.3f}."]

    notes.append(f"LIMITED_APPROVAL enforced with caps (amount<={max_amount:.2f}, txn_count_1h<={max_txn_1h:.0f}).")
    return decision, notes


def _alert_profile_for_decision(decision: str, risk_score: float) -> tuple[str, str] | None:
    """
    Decision-aware alert routing profile.
    Returns (alert_type, severity) or None when no alert should be created.
    """
    if decision == "BLOCK":
        severity = "CRITICAL" if risk_score >= 0.90 else "HIGH"
        return "FRAUD_RISK_BLOCK", severity
    if decision == "REQUEST_OTP":
        severity = "HIGH" if risk_score >= 0.75 else "MEDIUM"
        return "STEP_UP_REQUIRED", severity
    if decision == "MANUAL_REVIEW":
        severity = "HIGH" if risk_score >= 0.70 else "MEDIUM"
        return "MANUAL_REVIEW_QUEUE", severity
    if decision == "SOFT_DECLINE":
        severity = "MEDIUM" if risk_score >= 0.60 else "LOW"
        return "SOFT_DECLINE_REVIEW", severity
    if decision == "LIMITED_APPROVAL":
        if risk_score >= 0.70:
            return "LIMITED_APPROVAL_WATCH", "MEDIUM"
        return None
    return None


def _add_alert_if_needed(
    *,
    db,
    bank: TenantBank,
    customer: Customer,
    txn: Transaction,
    decision: str,
    risk_score: float,
) -> None:
    profile = _alert_profile_for_decision(decision, risk_score)
    if profile is None:
        return
    alert_type, severity = profile
    db.add(
        FraudAlert(
            tenant_id=bank.id,
            transaction_id=txn.id,
            customer_id=customer.id,
            alert_type=alert_type,
            severity=severity,
            status="OPEN",
        )
    )


async def _ensure_customer(db, bank: TenantBank, account_id: str):
    result = await db.execute(
        select(Customer).where(
            Customer.tenant_id == bank.id,
            Customer.external_id == account_id,
        )
    )
    customer = result.scalar_one_or_none()
    if not customer:
        customer = Customer(tenant_id=bank.id, external_id=account_id)
        db.add(customer)
        await db.flush()
    return customer


def _trace_payload(
    route_source: str,
    model_registry_id: str | None,
    mapper_id: str | None,
    policy_snapshot: dict | None,
    mapper_validation: dict | None = None,
    transaction_id: str | None = None,
) -> dict:
    return {
        "route_source": route_source,
        "model_registry_id": model_registry_id,
        "mapper_id": mapper_id,
        "transaction_id": transaction_id,
        "policy_snapshot": policy_snapshot or {},
        "mapper_validation": mapper_validation or {},
    }


async def _validate_fraud_mapper_contract(
    db,
    *,
    route,
    raw_payload: dict,
) -> tuple[dict | None, dict]:
    if not route.mapper_id:
        # Non-strict mode may use model defaults without an active mapper.
        return None, {"validated": False, "reason": "no_active_mapper"}
    mapper = await db.get(TenantMapper, route.mapper_id)
    if not mapper:
        raise HTTPException(status_code=422, detail={"code": "mapper_not_configured", "errors": ["Active mapper not found."]})
    canonical, errors = validate_and_dry_run(
        model_type="fraud",
        contract_version=route.contract_version or mapper.contract_version,
        mapping_json=dict(mapper.mapping_json or {}),
        raw_payload=raw_payload,
    )
    if errors:
        raise HTTPException(status_code=422, detail={"code": "mapper_contract_validation_failed", "errors": errors})
    return canonical, {
        "validated": True,
        "mapper_id": str(mapper.id),
        "mapper_version": mapper.mapper_version,
        "contract_version": route.contract_version or mapper.contract_version,
    }


async def _resolve_active_calibration(db, *, tenant_id, model_version: str) -> CalibrationArtifact | None:
    return (
        await db.execute(
            select(CalibrationArtifact).where(
                CalibrationArtifact.tenant_id == tenant_id,
                CalibrationArtifact.model_type == "fraud",
                CalibrationArtifact.model_version == model_version,
                CalibrationArtifact.status == "active",
            )
        )
    ).scalar_one_or_none()


def _shadow_decision_from_policy(score: float, policy_snapshot: dict | None) -> str:
    p = dict(policy_snapshot or {})
    block_t = float(p.get("fraud_block_threshold") or 0.85)
    otp_t = float(p.get("fraud_otp_threshold") or 0.65)
    if score >= block_t:
        return "BLOCK"
    if score >= otp_t:
        return "REQUEST_OTP"
    return "APPROVE"



def _checked_tx_timestamp(raw: str | None) -> datetime:
    """The transaction time the scorer will use, or a 422.

    Every velocity window ("transactions in the hour before this one") is measured back from
    this value, and it comes from the caller. It used to be taken on trust, and an unreadable
    value silently became "now". Spreading a burst of payments across made-up past timestamps
    put each one in an empty window, so velocity rules never fired. Now a timestamp must parse
    and must be close to the server clock; anything else is refused rather than guessed.

    The window is FRAUD_TIMESTAMP_MAX_PAST_SECONDS / FRAUD_TIMESTAMP_MAX_FUTURE_SECONDS
    (default 15 minutes behind, 2 minutes ahead): enough for authorisation queues and clock
    drift, too little to step outside a one-hour velocity window.
    """
    from datetime import timezone as _tz

    try:
        ts = datetime.fromisoformat(str(raw or "").strip().replace("Z", "+00:00"))
    except Exception:  # noqa: BLE001
        raise HTTPException(
            status_code=422,
            detail="timestamp must be an ISO-8601 datetime, e.g. 2026-12-02T10:15:00Z",
        )
    ts_utc = ts.astimezone(_tz.utc) if ts.tzinfo else ts.replace(tzinfo=_tz.utc)
    now = datetime.now(_tz.utc)
    max_past = int(getattr(settings, "fraud_timestamp_max_past_seconds", 900) or 900)
    max_future = int(getattr(settings, "fraud_timestamp_max_future_seconds", 120) or 120)
    if ts_utc < now - timedelta(seconds=max_past):
        raise HTTPException(
            status_code=422,
            detail=(
                f"timestamp is more than {max_past}s in the past. Real-time scoring needs the "
                "authorisation time; send historical transactions through the training upload."
            ),
        )
    if ts_utc > now + timedelta(seconds=max_future):
        raise HTTPException(
            status_code=422,
            detail=f"timestamp is more than {max_future}s in the future; check the caller's clock.",
        )
    return ts

@router.post(
    "/predict",
    response_model=PredictOut,
    deprecated=True,
    summary="[Deprecated] Score a transaction — use POST /fraud/score",
)
async def predict(
    payload: PredictIn,
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
):
    """
    **Deprecated — use `POST /api/v1/fraud/score`.**

    An earlier, narrower form of the same call. It accepts no `transaction_id`, so retries
    cannot be made idempotent and a timeout may score the same payment twice; and no
    `timestamp` or `channel`, so time-of-day and channel signals are unavailable to the model.
    It also predates `degraded_features`, which means a caller cannot distinguish a clean
    result from one the engine could not fully compute.

    Existing integrations keep working. New ones should use `/fraud/score`, whose request
    body is a superset of this one.
    """
    t0 = time.perf_counter()
    tx_ts = datetime.utcnow()
    customer = await _ensure_customer(db, bank, payload.account_id)
    route = await resolve_model_route(
        db,
        tenant_id=bank.id,
        model_type="fraud",
        strict_mapper=bool(settings.strict_mapper_enforcement),
    )
    _canonical_payload, mapper_validation_meta = await _validate_fraud_mapper_contract(
        db,
        route=route,
        raw_payload={
            "transaction_id": f"pred-{int(t0)}",
            "account_id": payload.account_id,
            "amount": payload.amount,
            "currency": payload.currency,
            "channel": "api",
            "device_id": payload.device_id,
            "ip_address": payload.ip_address,
            "merchant_id": payload.merchant_id,
            "location_country": (payload.location[:2].upper() if payload.location and len(payload.location) >= 2 else None),
            "tx_timestamp": tx_ts.isoformat(),
            "velocity_1h": None,
        },
    )
    loc_country = payload.location[:2].upper() if payload.location and len(payload.location) >= 2 else None

    ip_hash = payload.ip_address[:64] if payload.ip_address else None
    txn = Transaction(
        tenant_id=bank.id,
        customer_id=customer.id,
        external_tx_id=f"pred-{int(t0)}",
        amount=Decimal(str(payload.amount)),
        currency=payload.currency,
        merchant_category=None,
        merchant_id=payload.merchant_id,
        device_id=payload.device_id,
        ip_address_hash=ip_hash,
        location_country=loc_country,
        channel="api",
        tx_timestamp=tx_ts,
        status="PENDING",
    )
    db.add(txn)
    await db.flush()
    # Scoring switched off for this tenant — the model is not consulted. See the note on
    # the same short-circuit in /fraud/score.
    _crisis_reason = await crisis_controls.pre_score_block(db, bank, customer)
    if _crisis_reason:
        txn.status = "DECLINED"
        await db.commit()
        return PredictOut(
            risk_score=1.0,
            decision="BLOCK",
            reason=_crisis_reason,
            processing_time_ms=int((time.perf_counter() - t0) * 1000),
        )
    if not _scoring_enabled(bank):
        await db.commit()
        return PredictOut(
            risk_score=0.0,
            decision="APPROVE",
            reason="SCORING_DISABLED: fraud scoring is switched off for this tenant",
            processing_time_ms=int((time.perf_counter() - t0) * 1000),
            enforcement="off",
        )

    fv = await build_feature_vector(
        db, str(bank.id), str(customer.id),
        payload.amount, payload.currency, None, payload.merchant_id,
        payload.device_id, "api", tx_ts, float(customer.risk_score),
        location_country=loc_country,
        ip_address=ip_hash,
        biometrics=getattr(payload, "biometrics", None),
    )
    lgbm, iso_sc, rule_sc, network_risk, ensemble, decision, confidence, shap, reason_codes, rule_reasons, _graph_risk, policy_snapshot = await score_and_explain(
        db,
        str(bank.id),
        fv,
        tenant_tone_config=bank.tone_config,
        model_artifact_uri=route.artifact_uri,
        strict_artifact=bool(route.model_registry_id),
    )
    raw_ensemble = float(ensemble)
    calibration = await _resolve_active_calibration(db, tenant_id=bank.id, model_version=route.model_version)
    if calibration:
        ensemble = apply_calibration(
            raw_ensemble,
            method=calibration.method,
            params=dict(calibration.params_json or {}),
        )
    shadow_meta = None
    if await shadow_scoring_enabled_for(db, bank.id):
        shadow = await resolve_shadow_candidate(db, tenant_id=bank.id, model_type="fraud")
        if shadow:
            _, _, _, _, shadow_raw_ensemble, _, _, _, _, _, _, _ = await score_and_explain(
                db,
                str(bank.id),
                fv,
                tenant_tone_config=bank.tone_config,
                model_artifact_uri=shadow.artifact_uri,
                strict_artifact=True,
            )
            shadow_cal = await _resolve_active_calibration(db, tenant_id=bank.id, model_version=shadow.version)
            shadow_score = apply_calibration(
                float(shadow_raw_ensemble),
                method=(shadow_cal.method if shadow_cal else "none"),
                params=(dict(shadow_cal.params_json or {}) if shadow_cal else {}),
            )
            shadow_meta = {
                "candidate_model_registry_id": str(shadow.id),
                "candidate_model_version": shadow.version,
                "candidate_score": round(float(shadow_score), 6),
                "candidate_decision": _shadow_decision_from_policy(float(shadow_score), policy_snapshot),
                "candidate_calibration_id": str(shadow_cal.id) if shadow_cal else None,
                "candidate_calibration_method": shadow_cal.method if shadow_cal else "none",
            }
    effective_decision, control_notes = _enforce_decision_controls(
        bank=bank,
        payload=payload,
        feature_vector=fv,
        ensemble_score=float(ensemble),
        network_risk_score=float(network_risk) if network_risk is not None else None,
        decision=decision,
    )
    effective_decision, _crisis_notes, _crisis_force = await crisis_controls.post_score_adjust(
        db, bank=bank, customer=customer, txn=txn, payload=payload, fv=fv,
        decision=effective_decision, ensemble=float(ensemble),
    )
    control_notes = list(control_notes or []) + list(_crisis_notes)
    reason = "; ".join(rule_reasons) if rule_reasons else "; ".join(reason_codes[:3])
    if not reason:
        reason = "Model and rule evaluation"
    if control_notes:
        reason = f"{reason}; {' '.join(control_notes)}"

    decision_db = DECISION_NORMALIZATION.get((effective_decision or ""), (effective_decision or ""))
    confidence_db = (confidence or "")[:6]
    score_row = FraudScore(
        tenant_id=bank.id,
        transaction_id=txn.id,
        lgbm_score=Decimal(str(lgbm)),
        isolation_score=Decimal(str(iso_sc)) if iso_sc is not None else None,
        rule_score=Decimal(str(rule_sc)),
        ensemble_score=Decimal(str(ensemble)),
        decision=decision_db,
        confidence=confidence_db,
        shap_values=shap,
        reason_codes=reason_codes,
        feature_vector=fv,
        model_version=MODEL_VERSION,
        processing_ms=int((time.perf_counter() - t0) * 1000),
    )
    score_row.model_version = route.model_version or MODEL_VERSION
    db.add(score_row)
    enforcement = _enforcement_state(bank)
    # Emergency step-ups and automatic account locks are enforced even in shadow mode.
    returned_decision, would_have = (
        (effective_decision, None) if _crisis_force else _held_back(effective_decision, enforcement)
    )
    if enforcement is None or _crisis_force:
        _add_alert_if_needed(
            db=db,
            bank=bank,
            customer=customer,
            txn=txn,
            decision=effective_decision,
            risk_score=float(ensemble),
        )
    await update_entity_maps(db, bank.id, customer.id, payload.device_id, ip_hash, payload.merchant_id, tx_ts)
    fp_id = fv.get("_fingerprint_id") or compute_transaction_fingerprint(
        str(customer.id), payload.device_id, ip_hash, payload.merchant_id,
        float(payload.amount), tx_ts.hour,
    )
    await store_fingerprint(db, bank.id, txn.id, fp_id, payload.device_id, ip_hash, payload.merchant_id)
    db.add(
        InferenceTrace(
            tenant_id=bank.id,
            model_type="fraud",
            model_version=route.model_version,
            mapper_version=route.mapper_version,
            contract_version=route.contract_version,
            decision=effective_decision,
            processing_ms=int((time.perf_counter() - t0) * 1000),
            trace_json=_trace_payload(
                route.source,
                route.model_registry_id,
                route.mapper_id,
                policy_snapshot,
                {
                    **mapper_validation_meta,
                    "calibration_id": str(calibration.id) if calibration else None,
                    "calibration_method": calibration.method if calibration else "none",
                    "shadow": shadow_meta,
                },
                transaction_id=str(txn.id),
            ),
        )
    )
    await db.flush()
    return PredictOut(
        risk_score=round(ensemble, 4),
        decision=returned_decision,
        reason=reason,
        shadow_decision=would_have,
        enforcement=enforcement,
        model_score=round(lgbm, 4),
        anomaly_score=round(iso_sc, 4) if iso_sc is not None else None,
        rule_score=round(rule_sc, 4),
        processing_time_ms=int((time.perf_counter() - t0) * 1000),
    )


@router.post(
    "/score",
    response_model=FraudScoreOut,
    response_model_exclude_none=True,
    summary="Score a transaction for fraud",
    response_description="The decision, the score behind it, and the reasons for it.",
)
async def score_transaction(
    payload: TransactionIn,
    include: str | None = Query(
        None,
        description=(
            "Comma-separated extras: `shap` for per-feature contributions, `components` for "
            "the individual model/anomaly/rule/network/graph scores behind the blend. "
            "Omit for the lean response."
        ),
        examples=["shap,components"],
    ),
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
):
    """
    Score a payment and get the decision to act on.

    This is the call to put in the authorisation path. Send the transaction, act on
    `decision`: `APPROVE`, `REQUEST_OTP`, `MANUAL_REVIEW`, `SOFT_DECLINE`,
    `LIMITED_APPROVAL` or `BLOCK`. `recommended_action` restates that as a concrete
    instruction, and `reasons` carries the human-readable drivers to show an analyst or log.

    **Send the same `transaction_id` to retry safely.** A repeated call replays the original
    decision instead of re-scoring, so a network timeout cannot turn one payment into two
    scored events or two rows in the customer's velocity history.

    **Check `degraded_features` before trusting a low score.** When a feature could not be
    computed it falls back to a neutral value, and the result looks identical to a genuinely
    clean transaction. A non-empty list means "we could not fully tell", not "this is fine".

    `?include=shap,components` returns the evidence behind the score. Cross-customer graph
    evidence is not available here by design — it names other people's accounts, and this
    response is routinely forwarded to the end-user's app. Use `/fraud/score/detail` for that.

    Scores are only as good as the outcomes you send back: pair this with
    `POST /fraud/outcome` or the model never learns from what it got wrong.
    """
    t0 = time.perf_counter()
    include_parts = _parse_score_include(include)

    # A retry must not become a second transaction. Checked before anything is written.
    replayed = await _replay_fraud_score(db, bank.id, payload)
    if replayed is not None:
        return FraudScoreOut(**_apply_score_include(replayed, include_parts))

    # A fraud score is meaningless for a non-positive amount, and persisting one corrupts the
    # customer's velocity aggregates. Reversals and refunds are a different flow, not a
    # negative authorisation.
    if payload.amount is None or float(payload.amount) <= 0:
        raise HTTPException(
            status_code=422,
            detail="amount must be greater than zero; refunds and reversals are not scored here.",
        )

    tx_ts = _checked_tx_timestamp(payload.timestamp)

    customer = await _ensure_customer(db, bank, payload.account_id)
    route = await resolve_model_route(
        db,
        tenant_id=bank.id,
        model_type="fraud",
        strict_mapper=bool(settings.strict_mapper_enforcement),
    )
    _canonical_payload, mapper_validation_meta = await _validate_fraud_mapper_contract(
        db,
        route=route,
        raw_payload={
            "transaction_id": payload.transaction_id,
            "account_id": payload.account_id,
            "amount": payload.amount,
            "currency": payload.currency,
            "channel": payload.channel or "api",
            "device_id": payload.device_id,
            "ip_address": payload.ip_address,
            "merchant_id": payload.merchant_id or payload.merchant_category,
            "location_country": _location_country(payload),
            "tx_timestamp": payload.timestamp,
            "velocity_1h": None,
        },
    )
    loc_country = _location_country(payload)

    ip_hash = payload.ip_address[:64] if payload.ip_address else None
    merchant_entity_id = payload.merchant_id or payload.merchant_category
    txn = Transaction(
        tenant_id=bank.id,
        customer_id=customer.id,
        external_tx_id=payload.transaction_id,
        amount=Decimal(str(payload.amount)),
        currency=payload.currency,
        # MCC -> category when the bank sends a raw card feed; the bank's own stated
        # category wins when it supplies one. See services/mcc.resolve_category.
        merchant_category=resolve_category(
            mcc=payload.mcc, merchant_category=payload.merchant_category
        ),
        merchant_name=payload.merchant_name,
        merchant_id=merchant_entity_id,
        device_id=payload.device_id,
        ip_address_hash=ip_hash,
        location_country=loc_country,
        channel=payload.channel,
        direction=_direction_of(payload),
        # Who was on the other side. The column and the request field both existed and nothing
        # ever joined them, so `counterparty_ref` sat empty on all 461,268 rows — which is
        # survivable for card fraud, where the merchant is the signal, and disqualifying for
        # mobile money, where the receiving number *is* the fraud: one wallet draining fifty,
        # a mule cashing out within minutes, "wrong transfer, please send it back".
        counterparty_ref=(getattr(payload, "counterparty_ref", None) or None),
        tx_timestamp=tx_ts,
        status="PENDING",
    )
    db.add(txn)
    await db.flush()

    # Scoring switched off for this tenant. Everything is approved and the model is not
    # consulted at all — no features, no inference, no alert. The transaction is still written,
    # because a hole in the history is not free: velocity, baselines and the customer's own
    # statement are all built from these rows, and a gap in them outlives the outage that
    # caused it.
    # Emergency controls come before everything, including shadow mode and scoring-off: a
    # locked account or a bank in lockdown is not a model judgement to be held back.
    _crisis_reason = await crisis_controls.pre_score_block(db, bank, customer)
    if _crisis_reason:
        txn.status = "DECLINED"
        _crisis_out = _crisis_block_response(payload, t0, _crisis_reason)
        await _remember_fraud_score(db, bank.id, payload, _crisis_out)
        _first = await _commit_or_replay(db, bank.id, payload)
        return FraudScoreOut(**_apply_score_include(_first or _crisis_out, include_parts))
    if not _scoring_enabled(bank):
        _off = _scoring_off_response(payload, t0)
        await _remember_fraud_score(db, bank.id, payload, _off)
        _first = await _commit_or_replay(db, bank.id, payload)
        return FraudScoreOut(**_apply_score_include(_first or _off, include_parts))

    # Features come from the online store: one indexed lookup instead of the 17 sequential
    # aggregates the offline builder runs, which were 98% of authorisation latency. A shadow
    # run on live traffic agreed with the offline path on 136/136 decisions with a maximum
    # score difference of 0.0 before this was switched over.
    #
    # The offline builder remains the fallback and the training path. If the store is
    # unavailable or a profile is missing, correctness wins over latency: the request pays
    # the slow path rather than scoring on an incomplete picture, and the fallback is
    # counted so a silently degrading store is visible.
    fv = None
    if _feature_store_serving_enabled():
        try:
            fv = await build_feature_vector_online(
                db, str(bank.id), str(customer.id),
                payload.amount, payload.currency, payload.merchant_category, merchant_entity_id,
                payload.device_id, payload.channel, tx_ts, float(customer.risk_score),
                location_country=loc_country,
                ip_address=ip_hash,
            )
        except Exception as _fs_exc:  # noqa: BLE001
            from app.observability import record_feature_degraded

            record_feature_degraded(str(bank.id), "feature_store_serving", str(_fs_exc))
            fv = None

    if fv is None:
        fv = await build_feature_vector(
            db, str(bank.id), str(customer.id),
            payload.amount, payload.currency, payload.merchant_category, merchant_entity_id,
            payload.device_id, payload.channel, tx_ts, float(customer.risk_score),
            location_country=loc_country,
            ip_address=ip_hash,
            biometrics=getattr(payload, "biometrics", None),
        )

    lgbm_score, iso_score, rule_score_val, network_risk_score, ensemble_score, decision, confidence, shap_values, reason_codes, rule_reasons, graph_risk_score, policy_snapshot = await score_and_explain(
        db,
        str(bank.id),
        fv,
        tenant_tone_config=bank.tone_config,
        model_artifact_uri=route.artifact_uri,
        strict_artifact=bool(route.model_registry_id),
    )
    raw_ensemble = float(ensemble_score)
    calibration = await _resolve_active_calibration(db, tenant_id=bank.id, model_version=route.model_version)
    if calibration:
        ensemble_score = apply_calibration(
            raw_ensemble,
            method=calibration.method,
            params=dict(calibration.params_json or {}),
        )
    shadow_meta = None
    if await shadow_scoring_enabled_for(db, bank.id):
        shadow = await resolve_shadow_candidate(db, tenant_id=bank.id, model_type="fraud")
        if shadow:
            _, _, _, _, shadow_raw_ensemble, _, _, _, _, _, _, _ = await score_and_explain(
                db,
                str(bank.id),
                fv,
                tenant_tone_config=bank.tone_config,
                model_artifact_uri=shadow.artifact_uri,
                strict_artifact=True,
            )
            shadow_cal = await _resolve_active_calibration(db, tenant_id=bank.id, model_version=shadow.version)
            shadow_score = apply_calibration(
                float(shadow_raw_ensemble),
                method=(shadow_cal.method if shadow_cal else "none"),
                params=(dict(shadow_cal.params_json or {}) if shadow_cal else {}),
            )
            shadow_meta = {
                "candidate_model_registry_id": str(shadow.id),
                "candidate_model_version": shadow.version,
                "candidate_score": round(float(shadow_score), 6),
                "candidate_decision": _shadow_decision_from_policy(float(shadow_score), policy_snapshot),
                "candidate_calibration_id": str(shadow_cal.id) if shadow_cal else None,
                "candidate_calibration_method": shadow_cal.method if shadow_cal else "none",
            }
    # Look at who is receiving the money. Only when the tenant has asked for it, and only when
    # this payment names a recipient — a card purchase has none, and paying to query for one
    # would be a round trip per authorisation for nothing.
    momo_risk, momo_reasons = 0.0, []
    if (
        ((bank.tone_config or {}).get("fraud_policy") or {}).get("momo_recipient_rules")
        and getattr(payload, "counterparty_ref", None)
    ):
        try:
            from app.services import momo_risk as _momo

            _sigs = await _momo.signals_for(
                db,
                tenant_id=bank.id,
                customer=customer,
                amount=payload.amount,
                counterparty_ref=payload.counterparty_ref,
                at=tx_ts,
            )
            momo_risk = _momo.combine(_sigs)
            momo_reasons = [sig.detail for sig in _sigs]
        except Exception:  # noqa: BLE001 — a recipient lookup must never fail an authorisation
            _logger.warning("momo_recipient_rules_failed", exc_info=True)
    effective_decision, control_notes = _enforce_decision_controls(
        bank=bank,
        payload=payload,
        feature_vector=fv,
        ensemble_score=float(ensemble_score),
        network_risk_score=float(network_risk_score) if network_risk_score is not None else None,
        decision=decision,
        momo_risk=momo_risk,
        momo_reasons=momo_reasons,
    )
    effective_decision, _crisis_notes, _crisis_force = await crisis_controls.post_score_adjust(
        db, bank=bank, customer=customer, txn=txn, payload=payload, fv=fv,
        decision=effective_decision, ensemble=float(ensemble_score),
    )
    control_notes = list(control_notes or []) + list(_crisis_notes)
    if momo_reasons:
        # On the score row, so the console and the case snapshot show them next to the model's
        # own reasons rather than only in the decision note.
        #
        # De-duplicated: below the escalation thresholds the control layer already adds these
        # to its notes, and a reason printed twice reads as two findings when it is one.
        _seen = set(reason_codes or [])
        reason_codes = list(reason_codes or []) + [
            r for r in momo_reasons if r not in _seen
        ]
    # Persist network_risk_score inside the feature vector for analytics.
    fv["network_risk_score"] = float(network_risk_score)

    # What the model decided, and what we are actually allowed to do about it. `effective_decision`
    # stays the judgement throughout — it is what gets scored, stored and reported — while
    # `returned_decision` is what the bank is told. They differ only when this tenant is not
    # enforcing, and the transaction status follows the latter: a payment we did not stop must
    # not be recorded as declined.
    enforcement = _enforcement_state(bank)
    shadow_mode = enforcement is not None and not _crisis_force
    # Emergency step-ups and automatic account locks are enforced even in shadow mode.
    returned_decision, would_have = (
        (effective_decision, None) if _crisis_force else _held_back(effective_decision, enforcement)
    )

    if returned_decision == "BLOCK":
        txn.status = "DECLINED"
    elif returned_decision == "REQUEST_OTP":
        txn.status = "PENDING_REVIEW"
    elif returned_decision == "LIMITED_APPROVAL":
        txn.status = "PENDING_REVIEW"

    decision_db = DECISION_NORMALIZATION.get((effective_decision or ""), (effective_decision or ""))
    confidence_db = (confidence or "")[:6]
    score_row = FraudScore(
        tenant_id=bank.id,
        transaction_id=txn.id,
        lgbm_score=Decimal(str(lgbm_score)),
        isolation_score=Decimal(str(iso_score)) if iso_score is not None else None,
        rule_score=Decimal(str(rule_score_val)),
        ensemble_score=Decimal(str(ensemble_score)),
        decision=decision_db,
        confidence=confidence_db,
        shap_values=shap_values,
        reason_codes=reason_codes,
        feature_vector=fv,
        model_version=MODEL_VERSION,
        processing_ms=int((time.perf_counter() - t0) * 1000),
        # What the score was actually compared against, so the decision can be reconstructed.
        block_threshold=_snapshot_threshold(policy_snapshot, "block_threshold"),
        otp_threshold=_snapshot_threshold(policy_snapshot, "otp_threshold"),
        policy_snapshot=policy_snapshot if isinstance(policy_snapshot, dict) else None,
    )
    # Identify the model that actually scored. route.model_version is set for a registered
    # per-tenant model; the shared fallback has no registry row, so record which packaged
    # artifact it was rather than a build constant that identifies nothing.
    # resolve_model_route returns MODEL_VERSION for the shared-fallback route, so an `or`
    # here would never fire. Anything that is not a real registry version is the packaged
    # artifact, and the audit row should say which one.
    score_row.model_version = (
        route.model_version
        if route.model_version and route.model_version != MODEL_VERSION
        else _packaged_model_version()
    )
    db.add(score_row)

    if not shadow_mode:
        _add_alert_if_needed(
            db=db,
            bank=bank,
            customer=customer,
            txn=txn,
            decision=effective_decision,
            risk_score=float(ensemble_score),
        )
    await update_entity_maps(
        db, bank.id, customer.id,
        payload.device_id, ip_hash, merchant_entity_id, tx_ts,
    )
    fp_id = fv.get("_fingerprint_id") or compute_transaction_fingerprint(
        str(customer.id), payload.device_id, ip_hash, merchant_entity_id,
        float(payload.amount), tx_ts.hour,
    )
    await store_fingerprint(db, bank.id, txn.id, fp_id, payload.device_id, ip_hash, merchant_entity_id)

    audit = AuditLog(
        tenant_id=bank.id,
        event_type="FRAUD_SCORE",
        entity_type="transaction",
        entity_id=txn.id,
        actor_type="api",
        event_data={
            "transaction_id": payload.transaction_id,
            "decision": effective_decision,
            "ensemble_score": float(ensemble_score),
            "policy_snapshot": policy_snapshot,
            "rule_reasons": rule_reasons,
            "control_notes": control_notes,
        },
    )
    db.add(audit)
    db.add(
        InferenceTrace(
            tenant_id=bank.id,
            model_type="fraud",
            model_version=route.model_version,
            mapper_version=route.mapper_version,
            contract_version=route.contract_version,
            decision=effective_decision,
            processing_ms=int((time.perf_counter() - t0) * 1000),
            trace_json=_trace_payload(
                route.source,
                route.model_registry_id,
                route.mapper_id,
                policy_snapshot,
                {
                    **mapper_validation_meta,
                    "calibration_id": str(calibration.id) if calibration else None,
                    "calibration_method": calibration.method if calibration else "none",
                    "shadow": shadow_meta,
                },
                transaction_id=str(txn.id),
            ),
        )
    )
    await db.flush()

    # A stopped payment that nobody is told about is the worst thing this endpoint can produce: the
    # customer finds out from the merchant, and the fraud team finds out when they phone in. Open
    # the case and write the explanation into their conversation now, while the context is here.
    #
    # Skipped while the tenant is not enforcing. The payment really did go through — APPROVE is
    # what the bank was told — so telling the customer it was stopped would be a lie.
    if not shadow_mode:
        blocked_case = await fraud_escalation.escalate_blocked_transaction(
            db,
            bank,
            customer_external_id=payload.account_id,
            decision=effective_decision,
            amount=payload.amount,
            currency=getattr(payload, "currency", None),
            merchant=getattr(payload, "merchant_name", None) or getattr(payload, "merchant_id", None),
            transaction_id=payload.transaction_id,
            risk_score=float(ensemble_score),
            reasons=list(reason_codes or []),
            confidence=confidence_db,
        )
        # The customer hears about it by email too, or is told in chat that they have no email.
        if str(effective_decision or "").upper() in (
            fraud_escalation.BLOCKING_DECISIONS | fraud_escalation.HELD_DECISIONS
        ):
            from app.services.fraud_hold import notify_customer_of_hold

            notify_customer_of_hold(
                bank,
                customer_external_id=payload.account_id,
                decision=effective_decision,
                amount=payload.amount,
                currency=getattr(payload, "currency", None),
                transaction_id=payload.transaction_id,
            )
        if blocked_case is not None:
            await fraud_escalation.notify_blocked(
                db,
                bank,
                customer_external_id=payload.account_id,
                amount=payload.amount,
                currency=getattr(payload, "currency", None),
            )
        else:
            # Not blocked, but challenged — an OTP step-up or a partial approval. The customer
            # was silently made to jump through a hoop and told nothing about why; the payment
            # they were confirming is exactly the one worth mentioning, and it is also the one
            # most likely to be fraud they can spot faster than any analyst.
            told = await fraud_escalation.notify_challenged(
                db,
                bank,
                customer_external_id=payload.account_id,
                decision=effective_decision,
                amount=payload.amount,
                currency=getattr(payload, "currency", None),
                merchant=getattr(payload, "merchant_name", None)
                or getattr(payload, "merchant_id", None),
                transaction_id=payload.transaction_id,
            )
            if told:
                await fraud_escalation.notify_challenged_push(
                    db,
                    bank,
                    customer_external_id=payload.account_id,
                    amount=payload.amount,
                    currency=getattr(payload, "currency", None),
                )

    # Ask the account holder directly, now, whether this was them.
    #
    # The confirmation flow existed but only spoke when spoken to: the question waited until
    # the customer next opened the chat, which for a payment being challenged this second is
    # hours too late. The whole value of asking is that the one person who knows can answer in
    # seconds, before a second attempt goes through — and a "no" freezes the card and opens the
    # case on their word rather than on a threshold.
    if not shadow_mode:
        asked = await fraud_escalation.ask_customer_about_transaction(
            db,
            bank,
            customer_external_id=payload.account_id,
            decision=effective_decision,
            amount=payload.amount,
            currency=getattr(payload, "currency", None),
            merchant=getattr(payload, "merchant_name", None)
            or getattr(payload, "merchant_id", None),
            transaction_id=payload.transaction_id,
        )
        if asked:
            await fraud_escalation.notify_confirm_request_push(
                db,
                bank,
                customer_external_id=payload.account_id,
                amount=payload.amount,
                currency=getattr(payload, "currency", None),
            )

    processing_ms = int((time.perf_counter() - t0) * 1000)

    # Emit Prometheus metrics
    record_fraud_decision(str(bank.id), effective_decision, float(ensemble_score))
    _logger.info(
        "fraud_scored",
        tenant_id=str(bank.id),
        decision=effective_decision,
        ensemble_score=float(ensemble_score),
        processing_ms=processing_ms,
        impossible_travel=float(fv.get("impossible_travel", 0.0)),
        biometric_confidence=float(fv.get("biometric_confidence", 0.5)),
    )

    # Shadow the online feature path. Scheduled AFTER the authoritative result is built and
    # never awaited, so it cannot add latency to the decision or fail the request. Off unless
    # FEATURE_STORE_SHADOW_ENABLED is set.
    import random as _random

    if _env_bool_shadow() and _random.random() < _shadow_sample_rate():
        import asyncio as _asyncio

        from app.services.feature_shadow import run_shadow_comparison

        _asyncio.ensure_future(run_shadow_comparison(
            str(bank.id),
            transaction_ref=payload.transaction_id,
            customer_id=str(customer.id), amount=float(payload.amount),
            currency=payload.currency, merchant_category=payload.merchant_category,
            merchant_id=payload.merchant_id, device_id=payload.device_id,
            channel=payload.channel, tx_timestamp=tx_ts,
            customer_risk_score=float(customer.risk_score),
            location_country=_location_country(payload), ip_address=payload.ip_address,
            authoritative_score=float(ensemble_score),
            authoritative_decision=effective_decision,
            offline_features=dict(fv),
        ))

    # Built in full regardless of ?include= so the remembered copy can serve any later retry;
    # the caller's selection is applied on the way out.
    full = FraudScoreOut(
        transaction_id=payload.transaction_id,
        # The held-back decision, not the raw judgement. In shadow mode and with scoring off
        # this is always APPROVE; `shadow_decision` below carries what the model actually said.
        decision=returned_decision,
        fraud_score=float(ensemble_score),
        confidence=confidence,
        reasons=reason_codes + rule_reasons + control_notes,
        recommended_action=recommended_action(returned_decision),
        processing_time_ms=processing_ms,
        shadow_decision=would_have,
        enforcement=enforcement,
        degraded_features=list(fv.get("_degraded_features") or []),
        shap_values=shap_values or {},
        model_score=float(lgbm_score),
        anomaly_score=None if iso_score is None else float(iso_score),
        rule_score=float(rule_score_val),
        network_risk_score=None if network_risk_score is None else float(network_risk_score),
        graph_risk_score=None if graph_risk_score is None else float(graph_risk_score),
        cooling_off_minutes=_cooling_off_minutes(bank, returned_decision, control_notes),
    ).model_dump()

    # Remember the decision so a retry replays it rather than re-scoring and re-inserting.
    await _remember_fraud_score(db, bank.id, payload, full)
    _first = await _commit_or_replay(db, bank.id, payload)
    return FraudScoreOut(**_apply_score_include(_first or full, include_parts))


@router.post(
    "/score/detail",
    response_model=ScoreDetailOut,
    summary="Score a transaction with full investigator evidence",
    response_description="The score, its components, per-feature attribution and network evidence.",
)
async def score_transaction_detail(
    payload: TransactionIn,
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
):
    """
    The same scoring as `/fraud/score`, with the evidence an investigator needs to justify it.

    Adds `shap_values` (what pushed this score up or down), the individual component scores,
    and `graph_evidence` — the shared device, IP or counterparty linking this account to
    others, how many of those are confirmed fraud, and the hop distance to the nearest one.

    **Do not forward this response to an end-user application.** `graph_evidence` describes
    *other customers'* accounts and devices. It exists so a fraud analyst can see why a ring
    was flagged; surfacing it to the customer whose payment was scored would disclose third
    parties' data. `/fraud/score` is the endpoint intended for the customer-facing path, and
    its `?include=shap,components` returns the same per-transaction evidence without the
    cross-customer part.

    Same request body as `/fraud/score`. Note that this endpoint does not carry the retry
    replay behaviour, so treat it as an analyst tool rather than an authorisation-path call.
    """
    t0 = time.perf_counter()
    tx_ts = _checked_tx_timestamp(payload.timestamp)
    customer = await _ensure_customer(db, bank, payload.account_id)
    route = await resolve_model_route(
        db,
        tenant_id=bank.id,
        model_type="fraud",
        strict_mapper=bool(settings.strict_mapper_enforcement),
    )
    _canonical_payload, mapper_validation_meta = await _validate_fraud_mapper_contract(
        db,
        route=route,
        raw_payload={
            "transaction_id": payload.transaction_id,
            "account_id": payload.account_id,
            "amount": payload.amount,
            "currency": payload.currency,
            "channel": payload.channel or "api",
            "device_id": payload.device_id,
            "ip_address": payload.ip_address,
            "merchant_id": payload.merchant_id or payload.merchant_category,
            "location_country": _location_country(payload),
            "tx_timestamp": payload.timestamp,
            "velocity_1h": None,
        },
    )
    loc_country = _location_country(payload)
    ip_hash = payload.ip_address[:64] if payload.ip_address else None
    merchant_entity_id = payload.merchant_id or payload.merchant_category
    txn = Transaction(
        tenant_id=bank.id,
        customer_id=customer.id,
        external_tx_id=payload.transaction_id,
        amount=Decimal(str(payload.amount)),
        currency=payload.currency,
        # MCC -> category when the bank sends a raw card feed; the bank's own stated
        # category wins when it supplies one. See services/mcc.resolve_category.
        merchant_category=resolve_category(
            mcc=payload.mcc, merchant_category=payload.merchant_category
        ),
        merchant_name=payload.merchant_name,
        merchant_id=merchant_entity_id,
        device_id=payload.device_id,
        ip_address_hash=ip_hash,
        location_country=loc_country,
        channel=None,
        direction=_direction_of(payload),
        # Who was on the other side. The column and the request field both existed and nothing
        # ever joined them, so `counterparty_ref` sat empty on all 461,268 rows — which is
        # survivable for card fraud, where the merchant is the signal, and disqualifying for
        # mobile money, where the receiving number *is* the fraud: one wallet draining fifty,
        # a mule cashing out within minutes, "wrong transfer, please send it back".
        counterparty_ref=(getattr(payload, "counterparty_ref", None) or None),
        tx_timestamp=tx_ts,
        status="PENDING",
    )
    db.add(txn)
    await db.flush()
    # Scoring switched off for this tenant — the model is not consulted. See the note on
    # the same short-circuit in /fraud/score.
    _crisis_reason = await crisis_controls.pre_score_block(db, bank, customer)
    if _crisis_reason:
        txn.status = "DECLINED"
        await db.commit()
        return ScoreDetailOut(
            transaction_id=payload.transaction_id,
            risk_score=1.0,
            model_score=0.0,
            anomaly_score=None,
            rule_score=0.0,
            decision="BLOCK",
            reasons=[_crisis_reason],
            rule_reasons=[],
            shap_values={},
            processing_time_ms=int((time.perf_counter() - t0) * 1000),
        )
    if not _scoring_enabled(bank):
        await db.commit()
        return ScoreDetailOut(
            transaction_id=payload.transaction_id,
            risk_score=0.0,
            model_score=0.0,
            anomaly_score=None,
            rule_score=0.0,
            decision="APPROVE",
            enforcement="off",
            reasons=["SCORING_DISABLED: fraud scoring is switched off for this tenant"],
            rule_reasons=[],
            shap_values={},
            processing_time_ms=int((time.perf_counter() - t0) * 1000),
        )
    fv = await build_feature_vector(
        db, str(bank.id), str(customer.id),
        payload.amount, payload.currency, payload.merchant_category, merchant_entity_id,
        payload.device_id, payload.channel, tx_ts, float(customer.risk_score),
        location_country=loc_country,
        ip_address=ip_hash,
        biometrics=getattr(payload, "biometrics", None),
    )
    lgbm_score, iso_score, rule_score_val, network_risk_score, ensemble_score, decision, confidence, shap_values, reason_codes, rule_reasons, graph_risk_score, policy_snapshot = await score_and_explain(
        db,
        str(bank.id),
        fv,
        tenant_tone_config=bank.tone_config,
        model_artifact_uri=route.artifact_uri,
        strict_artifact=bool(route.model_registry_id),
    )
    raw_ensemble = float(ensemble_score)
    calibration = await _resolve_active_calibration(db, tenant_id=bank.id, model_version=route.model_version)
    if calibration:
        ensemble_score = apply_calibration(
            raw_ensemble,
            method=calibration.method,
            params=dict(calibration.params_json or {}),
        )
    shadow_meta = None
    if await shadow_scoring_enabled_for(db, bank.id):
        shadow = await resolve_shadow_candidate(db, tenant_id=bank.id, model_type="fraud")
        if shadow:
            _, _, _, _, shadow_raw_ensemble, _, _, _, _, _, _, _ = await score_and_explain(
                db,
                str(bank.id),
                fv,
                tenant_tone_config=bank.tone_config,
                model_artifact_uri=shadow.artifact_uri,
                strict_artifact=True,
            )
            shadow_cal = await _resolve_active_calibration(db, tenant_id=bank.id, model_version=shadow.version)
            shadow_score = apply_calibration(
                float(shadow_raw_ensemble),
                method=(shadow_cal.method if shadow_cal else "none"),
                params=(dict(shadow_cal.params_json or {}) if shadow_cal else {}),
            )
            shadow_meta = {
                "candidate_model_registry_id": str(shadow.id),
                "candidate_model_version": shadow.version,
                "candidate_score": round(float(shadow_score), 6),
                "candidate_decision": _shadow_decision_from_policy(float(shadow_score), policy_snapshot),
                "candidate_calibration_id": str(shadow_cal.id) if shadow_cal else None,
                "candidate_calibration_method": shadow_cal.method if shadow_cal else "none",
            }
    effective_decision, control_notes = _enforce_decision_controls(
        bank=bank,
        payload=payload,
        feature_vector=fv,
        ensemble_score=float(ensemble_score),
        network_risk_score=float(network_risk_score) if network_risk_score is not None else None,
        decision=decision,
    )
    effective_decision, _crisis_notes, _crisis_force = await crisis_controls.post_score_adjust(
        db, bank=bank, customer=customer, txn=txn, payload=payload, fv=fv,
        decision=effective_decision, ensemble=float(ensemble_score),
    )
    control_notes = list(control_notes or []) + list(_crisis_notes)
    fv["network_risk_score"] = float(network_risk_score)
    await update_entity_maps(db, bank.id, customer.id, payload.device_id, ip_hash, merchant_entity_id, tx_ts)
    fp_id = fv.get("_fingerprint_id") or compute_transaction_fingerprint(
        str(customer.id), payload.device_id, ip_hash, merchant_entity_id,
        float(payload.amount), tx_ts.hour,
    )
    await store_fingerprint(db, bank.id, txn.id, fp_id, payload.device_id, ip_hash, merchant_entity_id)
    decision_db = DECISION_NORMALIZATION.get((effective_decision or ""), (effective_decision or ""))
    confidence_db = (confidence or "")[:6]
    score_row = FraudScore(
        tenant_id=bank.id,
        transaction_id=txn.id,
        lgbm_score=Decimal(str(lgbm_score)),
        isolation_score=Decimal(str(iso_score)) if iso_score is not None else None,
        rule_score=Decimal(str(rule_score_val)),
        ensemble_score=Decimal(str(ensemble_score)),
        decision=decision_db,
        confidence=confidence_db,
        shap_values=shap_values,
        reason_codes=reason_codes,
        feature_vector=fv,
        model_version=MODEL_VERSION,
        processing_ms=int((time.perf_counter() - t0) * 1000),
    )
    score_row.model_version = route.model_version or MODEL_VERSION
    db.add(score_row)
    enforcement = _enforcement_state(bank)
    # Emergency step-ups and automatic account locks are enforced even in shadow mode.
    returned_decision, would_have = (
        (effective_decision, None) if _crisis_force else _held_back(effective_decision, enforcement)
    )
    if enforcement is None or _crisis_force:
        _add_alert_if_needed(
            db=db,
            bank=bank,
            customer=customer,
            txn=txn,
            decision=effective_decision,
            risk_score=float(ensemble_score),
        )
    db.add(
        InferenceTrace(
            tenant_id=bank.id,
            model_type="fraud",
            model_version=route.model_version,
            mapper_version=route.mapper_version,
            contract_version=route.contract_version,
            decision=effective_decision,
            processing_ms=int((time.perf_counter() - t0) * 1000),
            trace_json=_trace_payload(
                route.source,
                route.model_registry_id,
                route.mapper_id,
                policy_snapshot,
                {
                    **mapper_validation_meta,
                    "calibration_id": str(calibration.id) if calibration else None,
                    "calibration_method": calibration.method if calibration else "none",
                    "shadow": shadow_meta,
                },
                transaction_id=str(txn.id),
            ),
        )
    )
    await db.flush()
    # Only gather evidence when the graph actually contributed — it costs a graph walk, and
    # an entity list for an account with no shared entities is noise in the case file.
    graph_evidence: dict = {}
    if float(fv.get("graph_account_risk_score", 0.0)) > 0.0:
        from app.ml.graph_features import get_graph_evidence_from_db

        graph_evidence = await get_graph_evidence_from_db(
            db, str(bank.id), str(customer.id), as_of=tx_ts
        )

    return ScoreDetailOut(
        transaction_id=payload.transaction_id,
        risk_score=float(ensemble_score),
        model_score=float(lgbm_score),
        anomaly_score=float(iso_score) if iso_score is not None else None,
        rule_score=float(rule_score_val),
        network_risk_score=float(network_risk_score),
        graph_risk_score=float(graph_risk_score),
        decision=returned_decision,
        shadow_decision=would_have,
        enforcement=enforcement,
        reasons=reason_codes + control_notes,
        rule_reasons=rule_reasons,
        shap_values=shap_values,
        processing_time_ms=int((time.perf_counter() - t0) * 1000),
        graph_evidence=graph_evidence,
    )


@router.get("/alerts", response_model=list[AlertOut])
async def get_alerts(
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
    status: str | None = Query(None, description="OPEN, CLOSED"),
    limit: int = Query(50, le=200),
):
    q = select(FraudAlert).where(FraudAlert.tenant_id == bank.id).order_by(FraudAlert.created_at.desc()).limit(limit)
    if status:
        q = q.where(FraudAlert.status == status)
    r = await db.execute(q)
    alerts = list(r.scalars().all())
    out = []
    for a in alerts:
        acc = None
        if a.customer_id:
            c = (await db.execute(select(Customer).where(Customer.id == a.customer_id))).scalar_one_or_none()
            if c:
                acc = c.external_id
        out.append(AlertOut(
            alert_id=str(a.id),
            transaction_id=str(a.transaction_id),
            account_id=acc,
            alert_type=a.alert_type,
            severity=a.severity,
            status=a.status,
            created_at=a.created_at.isoformat() if a.created_at else "",
        ))
    return out


@router.patch("/alerts/{alert_id}", response_model=AlertOut)
async def update_alert_status(
    alert_id: UUID,
    payload: AlertStatusUpdate,
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
):
    allowed = {"OPEN", "CLOSED"}
    new_status = str(payload.status or "").upper()
    if new_status not in allowed:
        raise HTTPException(status_code=400, detail=f"status must be one of: {sorted(allowed)}")

    alert = (
        await db.execute(
            select(FraudAlert).where(FraudAlert.tenant_id == bank.id, FraudAlert.id == alert_id)
        )
    ).scalar_one_or_none()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")

    alert.status = new_status
    if payload.assigned_to is not None:
        alert.assigned_to = payload.assigned_to
    await db.flush()

    acc = None
    if alert.customer_id:
        c = (await db.execute(select(Customer).where(Customer.id == alert.customer_id))).scalar_one_or_none()
        if c:
            acc = c.external_id

    return AlertOut(
        alert_id=str(alert.id),
        transaction_id=str(alert.transaction_id),
        account_id=acc,
        alert_type=alert.alert_type,
        severity=alert.severity,
        status=alert.status,
        created_at=alert.created_at.isoformat() if alert.created_at else "",
    )


@router.get("/customer-risk/{account_id}", response_model=CustomerRiskOut)
async def customer_risk(
    account_id: str,
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
):
    cust = (await db.execute(select(Customer).where(Customer.tenant_id == bank.id, Customer.external_id == account_id))).scalar_one_or_none()
    if not cust:
        return CustomerRiskOut(account_id=account_id, risk_score=0.0, avg_transaction=None, max_transaction=None, usual_location=None, transaction_frequency_7d=None)
    prof = (await db.execute(
        select(CustomerBehaviourProfile).where(
            CustomerBehaviourProfile.tenant_id == bank.id,
            CustomerBehaviourProfile.customer_id == cust.id,
        )
    )).scalar_one_or_none()
    return CustomerRiskOut(
        account_id=account_id,
        risk_score=float(cust.risk_score),
        avg_transaction=float(prof.avg_transaction) if prof and prof.avg_transaction else None,
        max_transaction=float(prof.max_transaction) if prof and prof.max_transaction else None,
        usual_location=prof.usual_location_country if prof else None,
        transaction_frequency_7d=float(prof.transaction_frequency_7d) if prof and prof.transaction_frequency_7d else None,
    )


@router.post(
    "/device-check",
    response_model=DeviceCheckOut,
    summary="Check a device's reputation",
    response_description="Whether the device is known, and how risky it looks.",
)
async def device_check(
    payload: PredictIn,
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
):
    """
    Ask about a device before there is a payment to score.

    Intended for login, enrolment, adding a payee, or a password reset — the moments where an
    account takeover is worth catching but `/fraud/score` does not apply because no money is
    moving yet. `is_known` distinguishes a device seen on this account before from one that
    has never appeared; `risk` reflects blacklisting and how many accounts share the device.

    Lighter than `/fraud/score`: it looks only at the device, not the customer's velocity,
    merchant or network context. Use it as a gate on a session, not as a substitute for
    scoring the transaction that follows.
    """
    device_id = payload.device_id or "unknown"
    black = (await db.execute(
        select(Blacklist).where(
            Blacklist.tenant_id == bank.id,
            Blacklist.entity_type == "device",
            Blacklist.value == device_id,
        )
    )).scalar_one_or_none()
    if black:
        return DeviceCheckOut(device_id=device_id, is_known=False, risk="BLOCKED", reason=black.reason or "Device blacklisted")
    dev = (await db.execute(
        select(DeviceFingerprint).where(
            DeviceFingerprint.tenant_id == bank.id,
            DeviceFingerprint.device_id == device_id,
        )
    )).scalar_one_or_none()
    if dev:
        return DeviceCheckOut(device_id=device_id, is_known=True, risk="LOW", reason=None)
    return DeviceCheckOut(device_id=device_id, is_known=False, risk="NEW_DEVICE", reason="First time seen; may require OTP")


@router.get("/transactions", response_model=list[TransactionSummaryOut])
async def list_transactions(
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
    account_id: str | None = Query(None, description="Optional customer external_id to filter by account"),
    decision: str | None = Query(
        None,
        description="Comma-separated decisions to return, e.g. BLOCK or BLOCK,REQUEST_OTP. "
                    "Filtering happens in the query, so asking for BLOCK returns the most "
                    "recent blocks rather than whichever blocks fall inside a page of "
                    "recent activity.",
    ),
    limit: int = Query(50, le=200),
    offset: int = Query(0, ge=0, le=200000),
):
    """
    List recent transactions for this tenant, optionally filtered by customer external_id (account_id).
    Includes latest fraud decision and score if available.

    Without the ``decision`` filter this returns the most recent transactions whatever their
    outcome — and a caller that then filters the page itself sees nothing whenever the recent
    window happens to be one-sided. A tenant here held 1,621 blocked payments while its latest
    200 were all OTP challenges, so a client-side "blocked" view was empty and looked broken.
    """
    # Base query: join Transaction -> Customer (for external_id) and left join FraudScore
    tx = Transaction
    cust = Customer
    fs = FraudScore

    stmt = (
        select(
            tx.id,
            cust.external_id,
            tx.amount,
            tx.currency,
            tx.merchant_category,
            tx.location_country,
            tx.channel,
            tx.status,
            tx.tx_timestamp,
            fs.decision,
            fs.ensemble_score,
        )
        .join(cust, cust.id == tx.customer_id)
        .where(tx.tenant_id == bank.id)
        .outerjoin(
            fs,
            fs.transaction_id == tx.id,
        )
        .order_by(tx.tx_timestamp.desc())
        .offset(offset)
        .limit(limit)
    )
    if account_id:
        stmt = stmt.where(cust.external_id == account_id)
    if decision:
        wanted = {d.strip().upper() for d in decision.split(",") if d.strip()}
        if wanted:
            # Match against the stored value *and* its normalised form, because older rows
            # were written under earlier decision names and DECISION_NORMALIZATION is what
            # maps them onto today's vocabulary on the way out.
            stored = {k for k, v in DECISION_NORMALIZATION.items() if v in wanted}
            stmt = stmt.where(fs.decision.in_(wanted | stored))

    res = await db.execute(stmt)
    rows = res.all()
    out: list[TransactionSummaryOut] = []
    decision_norm = DECISION_NORMALIZATION
    for (
        tx_id,
        ext_id,
        amount,
        currency,
        mcc,
        loc_country,
        channel,
        status,
        tx_ts,
        decision,
        ensemble_score,
    ) in rows:
        dec = decision_norm.get(decision, decision)
        out.append(
            TransactionSummaryOut(
                transaction_id=str(tx_id),
                account_id=ext_id,
                amount=float(amount),
                currency=currency,
                merchant_category=mcc,
                location_country=loc_country,
                channel=channel,
                status=status,
                decision=dec,
                fraud_score=float(ensemble_score) if ensemble_score is not None else None,
                created_at=tx_ts.isoformat() if tx_ts else "",
            )
        )
    return out


def _transaction_detail_from_row(row, decision_norm):
    (
        tx_id,
        external_tx_id,
        ext_id,
        amount,
        currency,
        mcc,
        loc_country,
        channel,
        status,
        tx_ts,
        decision,
        confidence,
        ensemble_score,
        lgbm_score,
        iso_score,
        rule_score_val,
        model_version,
        processing_ms,
        reason_codes,
        shap_values,
        feature_vector,
    ) = row
    dec = decision_norm.get(decision, decision)
    return TransactionDetailOut(
        transaction_id=str(tx_id),
        external_tx_id=external_tx_id,
        account_id=ext_id,
        amount=float(amount),
        currency=currency,
        merchant_category=mcc,
        location_country=loc_country,
        channel=channel,
        status=status,
        tx_timestamp=tx_ts.isoformat() if tx_ts else "",
        decision=dec,
        confidence=confidence,
        fraud_score=float(ensemble_score) if ensemble_score is not None else None,
        lgbm_score=float(lgbm_score) if lgbm_score is not None else None,
        anomaly_score=float(iso_score) if iso_score is not None else None,
        rule_score=float(rule_score_val) if rule_score_val is not None else None,
        model_version=model_version,
        processing_time_ms=processing_ms,
        reasons=list(reason_codes) if reason_codes is not None else None,
        shap_values=shap_values,
        feature_vector=feature_vector,
    )


@router.get("/transactions/detail-by-external-id/{external_tx_id}", response_model=TransactionDetailOut)
async def transaction_detail_by_external_id(
    external_tx_id: str,
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
):
    """
    Fraud result for a transaction by core-banking (external) transaction id.
    Use this so the bank's core banking team can look up decision, score, reasons by their ledger id (e.g. cb-tr-xxx).
    """
    tx = Transaction
    cust = Customer
    fs = FraudScore
    decision_norm = DECISION_NORMALIZATION
    stmt = (
        select(
            tx.id,
            tx.external_tx_id,
            cust.external_id,
            tx.amount,
            tx.currency,
            tx.merchant_category,
            tx.location_country,
            tx.channel,
            tx.status,
            tx.tx_timestamp,
            fs.decision,
            fs.confidence,
            fs.ensemble_score,
            fs.lgbm_score,
            fs.isolation_score,
            fs.rule_score,
            fs.model_version,
            fs.processing_ms,
            fs.reason_codes,
            fs.shap_values,
            fs.feature_vector,
        )
        .join(cust, cust.id == tx.customer_id)
        .outerjoin(fs, fs.transaction_id == tx.id)
        .where(tx.tenant_id == bank.id, tx.external_tx_id == external_tx_id)
        .limit(1)
    )
    row = (await db.execute(stmt)).one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Transaction not found")
    return _transaction_detail_from_row(row, decision_norm)


@router.get("/transactions/{transaction_id}/detail", response_model=TransactionDetailOut)
async def transaction_detail(
    transaction_id: str,
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
):
    """
    Detailed view for a scored transaction (used by admin UI).
    """
    tx = Transaction
    cust = Customer
    fs = FraudScore
    decision_norm = DECISION_NORMALIZATION

    stmt = (
        select(
            tx.id,
            tx.external_tx_id,
            cust.external_id,
            tx.amount,
            tx.currency,
            tx.merchant_category,
            tx.location_country,
            tx.channel,
            tx.status,
            tx.tx_timestamp,
            fs.decision,
            fs.confidence,
            fs.ensemble_score,
            fs.lgbm_score,
            fs.isolation_score,
            fs.rule_score,
            fs.model_version,
            fs.processing_ms,
            fs.reason_codes,
            fs.shap_values,
            fs.feature_vector,
        )
        .join(cust, cust.id == tx.customer_id)
        .outerjoin(fs, fs.transaction_id == tx.id)
        .where(tx.tenant_id == bank.id, tx.id == transaction_id)
        .limit(1)
    )
    row = (await db.execute(stmt)).one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Transaction not found")
    return _transaction_detail_from_row(row, decision_norm)


@router.get("/network/graph", response_model=NetworkGraphOut)
async def get_network_graph(
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
    since_days: int = Query(30, ge=1, le=90),
):
    """Nodes and edges for fraud network visualization (accounts, devices, IPs, merchants); includes risk_scores per node."""
    dev_acc, ip_acc, mer_acc, conns = await get_tenant_graph_data(db, str(bank.id), since_days=since_days)
    G, rings = build_graph_and_rings(dev_acc, ip_acc, mer_acc, conns)
    nodes, edges, risk_scores = [], [], []
    if G is not None:
        for n in G.nodes():
            t = G.nodes[n].get("type", "account")
            nodes.append(NetworkNodeOut(id=n, type=t))
            deg = G.degree(n)
            rs = min(1.0, deg / 5.0) if t in ("device", "ip") else min(1.0, deg / 10.0)
            risk_scores.append(NodeRiskOut(node_id=n, risk_score=round(rs, 4)))
        for u, v, data in G.edges(data=True):
            edges.append(NetworkEdgeOut(source=u, target=v, rel=data.get("rel", "link")))
    else:
        seen = set()
        for dev, acc in dev_acc:
            a, d = f"acc:{acc}", f"dev:{dev}"
            if d not in seen:
                nodes.append(NetworkNodeOut(id=d, type="device"))
                seen.add(d)
            if a not in seen:
                nodes.append(NetworkNodeOut(id=a, type="account"))
                seen.add(a)
            edges.append(NetworkEdgeOut(source=d, target=a, rel="used_device"))
        for ip, acc in ip_acc:
            a, i = f"acc:{acc}", f"ip:{ip}"
            if i not in seen:
                nodes.append(NetworkNodeOut(id=i, type="ip"))
                seen.add(i)
            if a not in seen:
                nodes.append(NetworkNodeOut(id=a, type="account"))
                seen.add(a)
            edges.append(NetworkEdgeOut(source=i, target=a, rel="used_ip"))
    return NetworkGraphOut(nodes=nodes, edges=edges, risk_scores=risk_scores if risk_scores else None)


@router.get("/network/rings", response_model=list[FraudRingOut])
async def get_fraud_rings(
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
    since_days: int = Query(30, ge=1, le=90),
):
    """Detected device rings, IP rings, merchant hubs and circular flows, as case files.

    Each ring carries its members, how much each moved, how much is already confirmed
    fraud, the active window, and a priority — enough for an analyst to work it without a
    second round of queries.
    """
    dev_acc, ip_acc, mer_acc, conns = await get_tenant_graph_data(db, str(bank.id), since_days=since_days)
    _, rings = build_graph_and_rings(dev_acc, ip_acc, mer_acc, conns)
    rings = _merge_overlapping_rings(rings)

    # One pass over the union of members rather than a query per ring.
    all_members = {m for r in rings for m in (r.get("members") or [])}
    stats: dict[str, dict] = {}
    if all_members:
        rows = (await db.execute(
            text("""
                select t.customer_id::text, c.external_id,
                       count(*) as txns,
                       coalesce(sum(t.amount), 0) as total_amount,
                       count(*) filter (where f.classification = 'CONFIRMED_FRAUD') as fraud_txns,
                       min(t.tx_timestamp) as first_seen,
                       max(t.tx_timestamp) as last_seen
                from transactions t
                join customers c on c.id = t.customer_id
                left join fraud_outcomes f on f.transaction_id = t.id
                where t.tenant_id = :tid and t.customer_id::text = any(:members)
                group by t.customer_id, c.external_id
            """),
            {"tid": str(bank.id), "members": list(all_members)},
        )).all()
        for cid, ext, txns, amt, fraud_txns, first_seen, last_seen in rows:
            stats[cid] = {
                "external_id": ext, "transactions": int(txns), "total_amount": float(amt),
                "fraud_txns": int(fraud_txns), "first_seen": first_seen, "last_seen": last_seen,
            }

    out: list[FraudRingOut] = []
    for r in rings:
        member_ids = r.get("members") or []
        members, fraud_accounts, fraud_txns, total_amount = [], 0, 0, 0.0
        first_seen = last_seen = None
        for cid in member_ids:
            st = stats.get(cid, {})
            ftx = int(st.get("fraud_txns", 0))
            if ftx:
                fraud_accounts += 1
            fraud_txns += ftx
            total_amount += float(st.get("total_amount", 0.0))
            fs, ls = st.get("first_seen"), st.get("last_seen")
            if fs and (first_seen is None or fs < first_seen):
                first_seen = fs
            if ls and (last_seen is None or ls > last_seen):
                last_seen = ls
            members.append(FraudRingMember(
                customer_id=cid,
                external_id=st.get("external_id"),
                confirmed_fraud_transactions=ftx,
                transactions=int(st.get("transactions", 0)),
                total_amount=float(st.get("total_amount", 0.0)),
            ))
        # Worst offenders first, so a truncated view still shows the reason to open the case.
        members.sort(key=lambda m: (-m.confirmed_fraud_transactions, -m.total_amount))

        # Priority is driven by proven fraud in the ring, then by its breadth. A large ring
        # with no confirmed fraud is worth reviewing; one with several is worth acting on.
        if fraud_accounts >= 3:
            priority = "CRITICAL"
        elif fraud_accounts >= 1:
            priority = "HIGH"
        elif len(member_ids) >= 5:
            priority = "MEDIUM"
        else:
            priority = "LOW"

        out.append(FraudRingOut(
            type=r["type"],
            entity_id=r.get("entity_id"),
            account_count=r.get("account_count"),
            nodes=r.get("nodes"),
            size=r.get("size"),
            entities=r.get("entities") or [],
            members=members,
            confirmed_fraud_accounts=fraud_accounts,
            confirmed_fraud_transactions=fraud_txns,
            total_amount=round(total_amount, 2),
            first_seen=first_seen.isoformat() if first_seen else None,
            last_seen=last_seen.isoformat() if last_seen else None,
            priority=priority,
        ))

    order = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}
    out.sort(key=lambda r: (order[r.priority], -(r.confirmed_fraud_transactions), -(r.total_amount)))
    return out


@router.get("/network/analytics", response_model=NetworkAnalyticsOut)
async def get_network_analytics(
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
    since_days: int = Query(30, ge=1, le=90),
):
    """Aggregates: accounts per device, fraud clusters, shared IP usage, high-risk merchants."""
    dev_acc, ip_acc, _, _ = await get_tenant_graph_data(db, str(bank.id), since_days=since_days)
    dev_counts: dict[str, int] = {}
    for dev, acc in dev_acc:
        dev_counts[dev] = dev_counts.get(dev, 0) + 1
    accounts_per_device = [{"device_id": k, "account_count": v} for k, v in sorted(dev_counts.items(), key=lambda x: -x[1])[:50]]
    ip_counts: dict[str, int] = {}
    for ip, acc in ip_acc:
        ip_counts[ip] = ip_counts.get(ip, 0) + 1
    shared_ip = [{"ip": k, "account_count": v} for k, v in sorted(ip_counts.items(), key=lambda x: -x[1])[:50]]
    # Ranked by rate, but only among merchants with enough adjudicated transactions for the
    # rate to mean anything. Ordering on the raw rate alone put "100% (1 transaction)" at the
    # top of the list — true, worthless, and the sort guarantees the noisiest merchants
    # outrank the genuinely risky ones, because a single fraud always beats 41-out-of-80.
    #
    # If nothing clears the floor the list falls back to whatever exists, so a tenant early
    # in its life still sees something rather than an empty panel.
    MIN_LABELLED_FOR_RATE = 10
    base = select(
        MerchantRisk.merchant_id, MerchantRisk.fraud_rate, MerchantRisk.total_transactions
    ).where(MerchantRisk.tenant_id == bank.id)

    mr = (await db.execute(
        base.where(MerchantRisk.total_transactions >= MIN_LABELLED_FOR_RATE)
            .order_by(MerchantRisk.fraud_rate.desc())
            .limit(50)
    )).all()
    if not mr:
        mr = (await db.execute(
            base.order_by(MerchantRisk.fraud_rate.desc(), MerchantRisk.total_transactions.desc())
                .limit(50)
        )).all()
    high_risk_merchants = [{"merchant_id": m, "fraud_rate": float(r), "total_transactions": t} for m, r, t in mr]
    G, rings = build_graph_and_rings(dev_acc, ip_acc, [], [])
    fraud_clusters = [{"type": r["type"], "entity_id": r.get("entity_id"), "account_count": r.get("account_count")} for r in rings]
    return NetworkAnalyticsOut(
        accounts_per_device=accounts_per_device,
        fraud_clusters=fraud_clusters,
        shared_ip_usage=shared_ip,
        high_risk_merchants=high_risk_merchants,
    )


@router.post(
    "/outcome",
    summary="Tell us what a transaction turned out to be",
    response_description="Confirmation that the label was recorded.",
)
async def label_fraud_outcome(
    payload: OutcomeIn,
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
):
    """
    Report the truth about a transaction you previously scored.

    **This is half the integration, not an optional extra.** The model learns only from
    outcomes you send back. Without them it is frozen at the day it was trained, drift
    monitoring has nothing to compare against, and the accuracy figures in your reports
    describe a static snapshot rather than live performance.

    Send one whenever the answer becomes known: a confirmed fraud, a chargeback, a customer
    report, or an analyst clearing an alert as legitimate. Both directions matter — labelling
    only fraud teaches the model that everything it never hears about was fine.

    Timeliness matters more than volume. A label that arrives weeks late still helps
    retraining, but too late to inform the decisions made in between.
    """
    # Basic validation: ensure transaction belongs to this tenant.
    tx = (
        await db.execute(
            select(Transaction).where(
                and_(
                    Transaction.id == payload.transaction_id,
                    Transaction.tenant_id == bank.id,
                )
            )
        )
    ).scalar_one_or_none()
    if not tx:
        return {"status": "error", "detail": "Transaction not found for this tenant"}

    await apply_fraud_outcome(
        db=db,
        tenant_id=str(bank.id),
        transaction_id=str(tx.id),
        classification=payload.classification,
        source=payload.source,
        notes=payload.notes,
    )
    return {"status": "ok"}


@router.get("/metrics/summary", response_model=MetricsSummaryOut)
async def fraud_metrics_summary(
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
    days: int | None = Query(
        None, ge=1, le=3650,
        description="Restrict to the last N days. Omit to summarise all scored transactions.",
    ),
):
    """
    Decision totals for dashboards: how many transactions were scored, how they were decided,
    and the average score.

    Counted in the database over every matching row. It used to pull the most recent 500
    scores and tally them in Python, which reported the *sample* as the total: a tenant with
    1,153 blocks showed "total 500, BLOCK 2" because its latest 500 happened to be mostly
    approvals. The figure sat beside an alert count in the thousands and quietly contradicted
    it, which is worse than no figure at all — a number on a dashboard is trusted.
    """
    fs = FraudScore
    where = [fs.tenant_id == bank.id]
    if days:
        where.append(fs.created_at >= datetime.utcnow() - timedelta(days=days))

    rows = (await db.execute(
        select(fs.decision, func.count(), func.avg(fs.ensemble_score))
        .where(*where)
        .group_by(fs.decision)
    )).all()

    by_decision: dict[str, int] = {}
    total = 0
    weighted_sum = 0.0
    scored = 0
    for decision, count, avg_score in rows:
        count = int(count or 0)
        total += count
        if decision is not None:
            by_decision[decision] = by_decision.get(decision, 0) + count
        if avg_score is not None:
            weighted_sum += float(avg_score) * count
            scored += count

    avg = (weighted_sum / scored) if scored else None
    return MetricsSummaryOut(total=total, by_decision=by_decision, avg_ensemble_score=avg)


def _load_sorted_feature_importances(path: Path | str) -> list[FeatureImportanceOut]:
    import json

    p = Path(path)
    if not p.is_file():
        return []
    with open(p, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        return []
    fi = [
        FeatureImportanceOut(
            feature=str(item.get("feature")),
            importance_gain=float(item.get("importance_gain", 0.0)),
        )
        for item in data
        if isinstance(item, dict)
    ]
    fi.sort(key=lambda x: x.importance_gain, reverse=True)
    return fi[:50]


@router.get("/feature-importances", response_model=FeatureImportancesResponse)
async def get_feature_importances(
    bank: TenantBank = Depends(resolve_tenant),
    db: AsyncSession = Depends(get_db),
):
    """
    LightGBM gain importances from ``feature_importances.json`` (as written by ``app.ml.train``),
    preferring the **fraud artifact directory** returned by the same registry routing as live scoring
    (tenant active → global active → engine fallback without URI).

    If the routed bundle has no JSON beside ``lgb_fraud.txt``, falls back to the bundled default
    ``models/fraud`` (or ``MODEL_PATH``) directory so dashboards still show a baseline.

    Requires at least one **fraud** ``ModelRegistry`` row for this tenant.
    """
    if not await tenant_has_registered_model(db, tenant_id=bank.id, model_type="fraud"):
        raise HTTPException(
            status_code=403,
            detail="Register a fraud model for this tenant in Model registry before viewing feature importances.",
        )
    route = None
    try:
        route = await resolve_model_route(db, tenant_id=bank.id, model_type="fraud", strict_mapper=False)
    except HTTPException:
        route = None

    meta_base = FeatureImportancesMeta(
        route_source=route.source if route else None,
        model_version=route.model_version if route else None,
        artifact_uri=route.artifact_uri if route else None,
        resolved_from="none",
        reason=None,
    )

    if route and route.artifact_uri:
        routed_json = resolve_fraud_feature_importances_json_path(route.artifact_uri)
        if routed_json is not None:
            feats = _load_sorted_feature_importances(routed_json)
            return FeatureImportancesResponse(
                features=feats,
                meta=FeatureImportancesMeta(
                    route_source=route.source,
                    model_version=route.model_version,
                    artifact_uri=route.artifact_uri,
                    resolved_from="routed_artifact",
                    reason=None,
                ),
            )
        bdir = resolve_fraud_artifact_bundle_dir(route.artifact_uri)
        reason = "artifact_path_unresolved" if bdir is None else "missing_feature_importances_json"
        meta_base = FeatureImportancesMeta(
            route_source=route.source,
            model_version=route.model_version,
            artifact_uri=route.artifact_uri,
            resolved_from="global_default",
            reason=reason,
        )

    global_path = _get_models_path() / "feature_importances.json"
    feats = _load_sorted_feature_importances(global_path)
    if feats:
        return FeatureImportancesResponse(
            features=feats,
            meta=FeatureImportancesMeta(
                route_source=meta_base.route_source,
                model_version=meta_base.model_version,
                artifact_uri=meta_base.artifact_uri,
                resolved_from="global_default",
                reason=meta_base.reason,
            ),
        )

    return FeatureImportancesResponse(
        features=[],
        meta=FeatureImportancesMeta(
            route_source=meta_base.route_source,
            model_version=meta_base.model_version,
            artifact_uri=meta_base.artifact_uri,
            resolved_from="none",
            reason=meta_base.reason or "no_feature_importances_json_anywhere",
        ),
    )


# ── Feedback loop ─────────────────────────────────────────────────────────────
# Everything below exists so that human and network verdicts reach the model. Until these
# endpoints, an analyst could work an alert queue all week and the model would learn nothing:
# closing an alert wrote no outcome, so every label came from a seed script.

@router.post("/alerts/{alert_id}/disposition")
async def set_alert_disposition(
    alert_id: UUID,
    payload: AlertDispositionIn,
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
):
    """Record a reviewer's verdict on an alert, and derive the training label from it."""
    from app.services.fraud_feedback import record_alert_disposition

    try:
        result = await record_alert_disposition(
            db, tenant_id=bank.id, alert_id=alert_id,
            disposition=payload.disposition, disposed_by=payload.disposed_by,
            notes=payload.notes,
        )
    except LookupError:
        raise HTTPException(status_code=404, detail="Alert not found")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    await db.commit()
    return result


@router.post("/outcomes/chargebacks")
async def ingest_chargeback_file(
    payload: ChargebackIngestIn,
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
):
    """Ingest dispute/chargeback rulings — the authoritative label source.

    `received_at` matters: it becomes the label's known-at, so a ruling arriving weeks later
    cannot appear to have been available at authorisation time.
    """
    from app.services.fraud_feedback import ingest_chargebacks

    result = await ingest_chargebacks(
        db, tenant_id=bank.id, records=[r.model_dump() for r in payload.records]
    )
    await db.commit()
    return result


@router.post("/outcomes/customer-report")
async def report_unrecognised_transaction(
    payload: CustomerReportIn,
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
):
    """A customer does not recognise a transaction. Opens a case; does not label anything."""
    from app.services.fraud_feedback import record_customer_report

    tx = (await db.execute(
        select(Transaction).where(
            Transaction.tenant_id == bank.id,
            Transaction.external_tx_id == payload.external_tx_id,
        )
    )).scalars().first()
    if tx is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    result = await record_customer_report(
        db, tenant_id=bank.id, transaction_id=tx.id,
        reported_by=payload.reported_by, notes=payload.notes,
    )
    # The account holder says they did not make this payment, so someone else can move money
    # from their account. Lock it now; the bank releases it after verifying the customer.
    if tx.customer_id is not None:
        _state = await crisis_controls.current_state(db, bank.id)
        await crisis_controls.lock_account(
            db, tenant_id=bank.id, customer_id=tx.customer_id,
            reason="Customer reported a transaction they did not make",
            source="auto:customer_report", actor="auto:crisis_controls",
            mode="observe" if _state["auto_mode"] == "observe" else "enforce",
            evidence={"external_tx_id": payload.external_tx_id},
        )
        result = {**result, "account_locked": _state["auto_mode"] != "observe"}
    await db.commit()
    return result


class CustomerConfirmedIn(BaseModel):
    transaction_id: str
    account_id: str | None = None
    via: str = "app"


@router.post("/outcomes/customer-confirmed")
async def customer_confirmed_payment(
    payload: CustomerConfirmedIn,
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
):
    """The bank sent a held payment because its owner said it was them.

    Called by the bank after the money moved, never before: this records what happened, it does
    not authorise anything. Closes the alert with the customer's word as the label, and resolves
    the case the hold opened so the fraud desk does not work a finished payment.
    """
    from app.services.fraud_hold import record_customer_confirmation

    result = await record_customer_confirmation(
        db, bank, external_tx_id=payload.transaction_id, via=payload.via
    )
    await db.commit()
    return result


@router.get("/outcomes/health")
async def feedback_loop_health(
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
):
    """Is the loop turning? Label volume, sources, latency, and disposition rate."""
    from app.services.fraud_feedback import label_health

    return await label_health(db, tenant_id=bank.id)


# ── Crisis controls: what the bank's app and gateway ask, and how the bank reports compromise ──


class ProtectionStatusOut(BaseModel):
    #: NORMAL | HEIGHTENED | LOCKDOWN — the level being enforced right now.
    level: str
    #: normal | step_up | suspended. "suspended" is the detach signal: the bank's app should show
    #: a protective-maintenance screen and the gateway should refuse payment initiation.
    app_access: str
    #: Present when account_id was given.
    account_locked: bool | None = None
    account_in_cooldown: bool | None = None
    message: str
    #: Seconds the caller may cache this answer.
    cache_seconds: int = 15


@router.get("/protection-status", response_model=ProtectionStatusOut)
async def protection_status(
    account_id: str | None = Query(None, description="Optional: also report this account's lock state."),
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
):
    """
    Should the bank's app and gateway be open right now?

    Poll this from the gateway (and on app launch / resume). When `app_access` is `suspended`
    the platform has detected a serious attack and put the bank into protective lockdown: stop
    payment initiation and show customers a maintenance screen until it returns `normal`.
    `step_up` means heightened protection — keep the app open, expect more OTP challenges.

    Lockdown is decided automatically by the attack detector from live scoring evidence, and
    released automatically when the evidence clears.
    """
    state = await crisis_controls.current_state(db, bank.id)
    level = state["enforced_level"]
    access = {"NORMAL": "normal", "HEIGHTENED": "step_up", "LOCKDOWN": "suspended"}[level]
    message = {
        "NORMAL": "Normal operation.",
        "HEIGHTENED": "Heightened protection: some payments need extra verification.",
        "LOCKDOWN": "Protective lockdown: payments are paused while a security incident is handled.",
    }[level]
    out = ProtectionStatusOut(level=level, app_access=access, message=message)
    if account_id:
        cust = (await db.execute(select(Customer).where(
            Customer.tenant_id == bank.id, Customer.external_id == account_id))).scalars().first()
        if cust is None:
            out.account_locked, out.account_in_cooldown = False, False
        else:
            out.account_locked = await crisis_controls.active_lock(db, bank.id, cust.id) is not None
            out.account_in_cooldown = await crisis_controls.in_cooldown(db, bank.id, cust.id)
    return out


class AccountLockIn(BaseModel):
    account_id: str
    reason: str


class AccountReleaseIn(BaseModel):
    account_id: str
    #: How the bank re-verified the customer, e.g. branch_id_check, video_kyc, biometric_rebind.
    verification_method: str


@router.post("/accounts/lock")
async def bank_lock_account(
    payload: AccountLockIn,
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
):
    """The bank believes this account is compromised. Every payment from it is blocked until released."""
    cust = await _ensure_customer(db, bank, payload.account_id)
    row = await crisis_controls.lock_account(
        db, tenant_id=bank.id, customer_id=cust.id, reason=payload.reason[:500],
        source="bank_api", actor=f"bank_api:{bank.id}", mode="enforce",
    )
    await db.commit()
    return {"status": "locked", "account_id": payload.account_id, "locked_at": row.locked_at.isoformat()}


@router.post("/accounts/release")
async def bank_release_account(
    payload: AccountReleaseIn,
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
):
    """
    The bank has re-verified the customer: unlock the account.

    The account then enters a cooldown (default 72h) in which payments from a new device, to a
    new payee, from a new location or above the cap still need step-up, because a thief who
    phished the customer once may still hold their details.
    """
    method = (payload.verification_method or "").strip()
    if len(method) < 3:
        raise HTTPException(status_code=422, detail="verification_method is required (how the customer was re-verified).")
    cust = (await db.execute(select(Customer).where(
        Customer.tenant_id == bank.id, Customer.external_id == payload.account_id))).scalars().first()
    if cust is None:
        raise HTTPException(status_code=404, detail="Account not found")
    cfg = crisis_controls.policy(bank)
    row = await crisis_controls.release_account(
        db, tenant_id=bank.id, customer_id=cust.id, actor=f"bank_api:{bank.id}",
        method=method[:100], cooldown_hours=int(cfg["cooldown_hours"]),
    )
    await db.commit()
    if row is None:
        return {"status": "not_locked", "account_id": payload.account_id}
    return {"status": "released", "account_id": payload.account_id,
            "cooldown_until": row.cooldown_until.isoformat() if row.cooldown_until else None}


class FinalStatusIn(BaseModel):
    #: COMPLETED — the money moved. CANCELLED — it never will (customer cancelled, the hold
    #: expired, wrong codes, insufficient funds at confirmation).
    status: str
    detail: str | None = None


@router.post("/transactions/{external_tx_id}/final-status")
async def report_final_status(
    external_tx_id: str,
    payload: FinalStatusIn,
    bank: TenantBank = Depends(resolve_tenant),
    db=Depends(get_db),
):
    """
    Tell the platform how a scored payment ended.

    The score records the decision at authorisation time. A held payment then lives on: the
    customer approves it with a code, it may wait out a scam cooling-off, it may be cancelled.
    Without this the platform kept showing a payment that had long since been sent as
    "pending review", and analysts and reports had no way to tell sent from abandoned.
    """
    status = (payload.status or "").strip().upper()
    if status not in ("COMPLETED", "CANCELLED"):
        raise HTTPException(status_code=422, detail="status must be COMPLETED or CANCELLED")
    tx = (await db.execute(select(Transaction).where(
        Transaction.tenant_id == bank.id, Transaction.external_tx_id == external_tx_id,
    ))).scalars().first()
    if tx is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    previous = tx.status
    tx.status = status
    db.add(AuditLog(
        tenant_id=bank.id, event_type="TX_FINAL_STATUS", entity_type="transaction",
        entity_id=tx.id, actor_type="api",
        event_data={"external_tx_id": external_tx_id, "from": previous, "to": status,
                    "detail": (payload.detail or "")[:300]},
    ))
    await db.commit()
    return {"transaction_id": external_tx_id, "status": status}
