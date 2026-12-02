"""Automatic crisis controls: the model decides when to pull up the drawbridge.

Two layers, both automatic, both built so that ordinary traffic never trips them.

1. Account lockdown — one customer is compromised.
   Triggered in the scoring path by high-precision takeover patterns only (a blocked payment
   from a new device in a new place, repeated challenged attempts from a new device), or when
   the customer or bank reports fraud. While locked, every payment from the account is
   blocked, whatever the model says. Customer-care chat stays open on purpose: the real
   customer reporting the theft must still be able to reach the bank. Released by the bank
   after it has verified the customer (POST /fraud/accounts/{id}/release), into a cooldown
   during which payments from new devices or to new payees still need step-up.

2. Bank-wide emergency level — the bank is under attack.
   NORMAL -> HEIGHTENED -> LOCKDOWN, moved by a detector that runs every five minutes over the
   model's own live scores (labels arrive days late; scores arrive now). Each signal is
   measured against that bank's own 7-day baseline AND an absolute floor, so a quiet bank is
   not tripped by three odd payments and a busy one is not tripped by its normal Friday.

   What keeps it from interrupting the bank when nothing is wrong:
     * corroboration — HEIGHTENED needs two independent signals, LOCKDOWN three, one of which
       must be account-takeover breadth at a high multiple of baseline;
     * persistence  — a reading must hold for two consecutive evaluations before a level rises;
     * staging      — no jump from NORMAL to LOCKDOWN; HEIGHTENED must have held first;
     * hysteresis   — levels fall back automatically, but only after a sustained calm period;
     * time-box     — an automatic LOCKDOWN steps down to HEIGHTENED after a maximum duration
                      and pages people, so a stuck detector cannot hold a bank offline;
     * observe mode — per bank, the controls can run log-only to calibrate before enforcing.

   Effects:
     HEIGHTENED  payments from a new device, to a new payee, from a new location, or above the
                 heightened amount cap need step-up (REQUEST_OTP). Everyone else is untouched.
     LOCKDOWN    the "detach": all payments are blocked, the customer app's sessions on this
                 platform are refused, and GET /fraud/protection-status tells the bank's app and
                 gateway to suspend app access until the level drops.

People can always raise a level or lock an account at once. Lowering a level a person set, or
switching the automatic controls to observe-only, needs a second person (see
security_change_requests) — so one phished admin cannot quietly switch the protection off.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, func, select, text

from app.models.audit import AuditLog
from app.models.security_controls import AccountLockdown, TenantEmergencyState

logger = logging.getLogger(__name__)

NORMAL, HEIGHTENED, LOCKDOWN = "NORMAL", "HEIGHTENED", "LOCKDOWN"
LEVELS = (NORMAL, HEIGHTENED, LOCKDOWN)
_RANK = {lvl: i for i, lvl in enumerate(LEVELS)}

PROCEED = frozenset({"APPROVE", "LIMITED_APPROVAL"})
RISKY_DECISIONS = ("BLOCK", "REQUEST_OTP", "MANUAL_REVIEW", "SOFT_DECLINE")

# Defaults. Every one can be overridden per bank in tone_config["crisis_policy"].
DEFAULTS: dict[str, Any] = {
    # detector windows
    "window_minutes": 15,
    "baseline_days": 7,
    # signal floors (absolute) and multipliers (vs the bank's own baseline)
    "risk_rate_min_scored": 50,
    "risk_rate_min_flagged": 20,
    "risk_rate_multiplier": 3.0,
    "risk_rate_min_lift": 0.05,
    "ato_min_accounts": 10,
    "ato_multiplier": 5.0,
    "mule_min_senders": 10,
    "locks_min": 5,
    "locks_multiplier": 5.0,
    "reports_min_per_hour": 5,
    "reports_multiplier": 4.0,
    # lockdown needs takeover breadth at this level
    "lockdown_ato_min_accounts": 25,
    "lockdown_ato_multiplier": 10.0,
    # state machine (in evaluations; the job runs every 5 minutes)
    "raise_after_evals": 2,
    "heightened_min_minutes_before_lockdown": 15,
    "lockdown_to_heightened_calm_evals": 6,
    "heightened_to_normal_calm_evals": 12,
    "auto_lockdown_max_minutes": 240,
    # effects
    "heightened_amount_cap": 5_000.0,
    "cooldown_hours": 72,
    # per-account auto-lock triggers
    "auto_lock_score": 0.95,
    "auto_lock_challenged_1h": 3,
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def policy(bank) -> dict[str, Any]:
    cfg = dict(DEFAULTS)
    override = ((getattr(bank, "tone_config", None) or {}).get("crisis_policy") or {})
    for k, v in override.items():
        if k in DEFAULTS and v is not None:
            cfg[k] = type(DEFAULTS[k])(v)
    return cfg


# ── State, cached briefly so the scoring path pays one lookup every few seconds ─────────────

_STATE_TTL = 5.0
_state_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def invalidate(tenant_id) -> None:
    _state_cache.pop(str(tenant_id), None)


async def _state_row(db, tenant_id) -> TenantEmergencyState | None:
    return await db.get(TenantEmergencyState, tenant_id if isinstance(tenant_id, uuid.UUID) else uuid.UUID(str(tenant_id)))


async def current_state(db, tenant_id) -> dict[str, Any]:
    """{'level', 'enforced_level', 'auto', 'auto_mode', 'reason', 'set_at'}.

    enforced_level is what the scoring path acts on: an automatic level in observe mode is
    reported but not enforced. A level a person set is always enforced.
    """
    key = str(tenant_id)
    hit = _state_cache.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    row = None
    try:
        row = await _state_row(db, tenant_id)
    except Exception:  # noqa: BLE001 - never fail a score on the crisis lookup
        logger.warning("crisis_state_lookup_failed", exc_info=True)
    if row is None:
        state = {"level": NORMAL, "enforced_level": NORMAL, "auto": False, "auto_mode": "enforce",
                 "reason": None, "set_at": None}
    else:
        observe = row.auto and (row.auto_mode or "enforce") == "observe"
        state = {
            "level": row.level,
            "enforced_level": NORMAL if observe else row.level,
            "auto": bool(row.auto),
            "auto_mode": row.auto_mode or "enforce",
            "reason": row.reason,
            "set_at": row.set_at.isoformat() if row.set_at else None,
        }
    _state_cache[key] = (time.monotonic() + _STATE_TTL, state)
    return state


async def _audit(db, tenant_id, event_type: str, data: dict, *, actor: str, entity_id=None) -> None:
    db.add(AuditLog(
        tenant_id=tenant_id if isinstance(tenant_id, uuid.UUID) else uuid.UUID(str(tenant_id)),
        event_type=event_type[:50],
        entity_type="security",
        entity_id=entity_id,
        actor_type="system" if actor.startswith("auto") else "user",
        actor_id=actor[:255],
        event_data=data,
    ))


def _alert(event_type: str, severity: str, payload: dict) -> None:
    """Fire-and-forget to the alert / paging webhooks without blocking the event loop."""
    try:
        from app.services.alerting import send_alert

        loop = asyncio.get_running_loop()
        loop.run_in_executor(None, lambda: send_alert(event_type, severity=severity, payload=payload))
    except Exception:  # noqa: BLE001
        logger.warning("crisis_alert_failed", exc_info=True)


async def set_level(db, tenant_id, level: str, *, reason: str, actor: str, auto: bool,
                    evidence: dict | None = None) -> TenantEmergencyState:
    if level not in LEVELS:
        raise ValueError(f"level must be one of {LEVELS}")
    tid = tenant_id if isinstance(tenant_id, uuid.UUID) else uuid.UUID(str(tenant_id))
    row = await _state_row(db, tid)
    previous = row.level if row else NORMAL
    if row is None:
        row = TenantEmergencyState(tenant_id=tid, level=NORMAL, auto=False, streak=0, auto_mode="enforce")
        db.add(row)
    row.level = level
    row.reason = reason
    row.set_by = actor
    row.set_at = _now()
    row.auto = auto
    row.streak = 0
    if evidence is not None:
        row.evidence = evidence
    await _audit(db, tid, "CRISIS_LEVEL_CHANGED",
                 {"from": previous, "to": level, "reason": reason, "auto": auto,
                  "auto_mode": row.auto_mode, "evidence": evidence}, actor=actor)
    await db.flush()
    invalidate(tid)
    if previous != level:
        severity = "critical" if level == LOCKDOWN or previous == LOCKDOWN else "warning"
        _alert("crisis_level_changed", severity,
               {"tenant_id": str(tid), "from": previous, "to": level, "reason": reason,
                "auto": auto, "observe_only": auto and row.auto_mode == "observe"})
    return row


# ── Account lockdown ─────────────────────────────────────────────────────────────────────────


async def active_lock(db, tenant_id, customer_id) -> AccountLockdown | None:
    return (await db.execute(
        select(AccountLockdown).where(
            AccountLockdown.tenant_id == tenant_id,
            AccountLockdown.customer_id == customer_id,
            AccountLockdown.status == "ACTIVE",
            AccountLockdown.mode == "enforce",
        ).limit(1)
    )).scalars().first()


async def in_cooldown(db, tenant_id, customer_id) -> bool:
    row = (await db.execute(
        select(AccountLockdown.cooldown_until).where(
            AccountLockdown.tenant_id == tenant_id,
            AccountLockdown.customer_id == customer_id,
            AccountLockdown.status == "RELEASED",
            AccountLockdown.cooldown_until > _now(),
        ).limit(1)
    )).first()
    return row is not None


async def lock_account(db, *, tenant_id, customer_id, reason: str, source: str, actor: str,
                       mode: str = "enforce", evidence: dict | None = None) -> AccountLockdown:
    """Lock (or, in observe mode, record that we would have locked). Idempotent."""
    existing = (await db.execute(
        select(AccountLockdown).where(
            AccountLockdown.tenant_id == tenant_id,
            AccountLockdown.customer_id == customer_id,
            AccountLockdown.status == "ACTIVE",
        ).limit(1)
    )).scalars().first()
    if existing is not None:
        # An observe-only record is upgraded when an enforcing source arrives.
        if existing.mode != "enforce" and mode == "enforce":
            existing.mode = "enforce"
            existing.reason = reason
            existing.source = source
            await db.flush()
        return existing
    row = AccountLockdown(
        id=uuid.uuid4(), tenant_id=tenant_id, customer_id=customer_id, status="ACTIVE",
        reason=reason, source=source, locked_by=actor, locked_at=_now(), mode=mode,
        evidence=evidence,
    )
    db.add(row)
    await _audit(db, tenant_id, "ACCOUNT_LOCKED" if mode == "enforce" else "ACCOUNT_LOCK_OBSERVED",
                 {"customer_id": str(customer_id), "reason": reason, "source": source,
                  "evidence": evidence}, actor=actor, entity_id=row.id)
    await db.flush()
    if mode == "enforce":
        _alert("account_locked", "warning",
               {"tenant_id": str(tenant_id), "customer_id": str(customer_id), "reason": reason,
                "source": source})
    return row


async def release_account(db, *, tenant_id, customer_id, actor: str, method: str,
                          cooldown_hours: int) -> AccountLockdown | None:
    row = (await db.execute(
        select(AccountLockdown).where(
            AccountLockdown.tenant_id == tenant_id,
            AccountLockdown.customer_id == customer_id,
            AccountLockdown.status == "ACTIVE",
        ).limit(1)
    )).scalars().first()
    if row is None:
        return None
    row.status = "RELEASED"
    row.released_by = actor
    row.released_at = _now()
    row.cooldown_until = _now() + timedelta(hours=max(0, int(cooldown_hours)))
    await _audit(db, tenant_id, "ACCOUNT_RELEASED",
                 {"customer_id": str(customer_id), "verification_method": method,
                  "cooldown_until": row.cooldown_until.isoformat()}, actor=actor, entity_id=row.id)
    await db.flush()
    return row


# ── Hooks for the scoring path ───────────────────────────────────────────────────────────────


async def pre_score_block(db, bank, customer) -> str | None:
    """A reason to block before the model is consulted, or None.

    Overrides shadow mode and scoring-off: these are emergency controls, not model judgements.
    """
    state = await current_state(db, bank.id)
    if state["enforced_level"] == LOCKDOWN:
        return "PROTECTIVE_LOCKDOWN: the bank is in emergency lockdown; payments are paused."
    if customer is not None:
        try:
            lock = await active_lock(db, bank.id, customer.id)
        except Exception:  # noqa: BLE001
            logger.warning("account_lock_lookup_failed", exc_info=True)
            lock = None
        if lock is not None:
            return "ACCOUNT_LOCKED: this account is locked pending identity verification."
    return None


async def _is_new_payee(db, tenant_id, customer_id, counterparty_ref, current_tx_id) -> bool:
    if not counterparty_ref:
        return False
    from app.models.transaction import Transaction

    seen = (await db.execute(
        select(Transaction.id).where(
            Transaction.tenant_id == tenant_id,
            Transaction.customer_id == customer_id,
            Transaction.counterparty_ref == counterparty_ref,
            Transaction.id != current_tx_id,
        ).limit(1)
    )).first()
    return seen is None


def _takeover_trigger(fv: dict, decision: str, ensemble: float, cfg: dict) -> str | None:
    """High-precision account-takeover patterns. Deliberately narrow: a false lock is costly."""
    new_device = float(fv.get("is_new_device", 0) or 0) >= 1
    if not new_device:
        return None
    new_location = float(fv.get("is_new_location", 0) or 0) >= 1
    if decision == "BLOCK" and (new_location or ensemble >= float(cfg["auto_lock_score"])):
        return "Blocked payment from a new device" + (" in a new location" if new_location else " at very high risk")
    challenged = float(fv.get("txn_count_1h_challenged", 0) or 0)
    if challenged >= float(cfg["auto_lock_challenged_1h"]) and decision in ("BLOCK", "REQUEST_OTP"):
        return f"{int(challenged)} challenged payments in an hour from a new device"
    return None


async def post_score_adjust(db, *, bank, customer, txn, payload, fv: dict, decision: str,
                            ensemble: float) -> tuple[str, list[str], bool]:
    """(decision, notes, force_enforce). force_enforce bypasses shadow mode."""
    cfg = policy(bank)
    notes: list[str] = []
    state = await current_state(db, bank.id)

    # 1. Automatic account lock on a takeover pattern.
    if customer is not None:
        trigger = _takeover_trigger(fv, decision, float(ensemble), cfg)
        if trigger:
            mode = "observe" if state["auto_mode"] == "observe" else "enforce"
            await lock_account(
                db, tenant_id=bank.id, customer_id=customer.id, reason=trigger,
                source="auto:takeover_pattern", actor="auto:crisis_controls", mode=mode,
                evidence={"score": float(ensemble), "decision": decision,
                          "is_new_device": fv.get("is_new_device"),
                          "is_new_location": fv.get("is_new_location"),
                          "txn_count_1h_challenged": fv.get("txn_count_1h_challenged")},
            )
            if mode == "enforce":
                return "BLOCK", [f"Account locked automatically: {trigger}."], True
            notes.append(f"Would lock account (observe mode): {trigger}.")

    # 2. Step-up for risky-shaped payments under HEIGHTENED, or for a recently released account.
    if decision not in PROCEED:
        return decision, notes, False
    heightened = state["enforced_level"] == HEIGHTENED
    cooling = customer is not None and await in_cooldown(db, bank.id, customer.id)
    if not (heightened or cooling):
        return decision, notes, False

    why: list[str] = []
    if float(fv.get("is_new_device", 0) or 0) >= 1:
        why.append("new device")
    if float(fv.get("is_new_location", 0) or 0) >= 1:
        why.append("new location")
    amount = float(getattr(payload, "amount", 0) or 0)
    if amount > float(cfg["heightened_amount_cap"]):
        why.append(f"amount above {cfg['heightened_amount_cap']:,.0f}")
    if customer is not None and txn is not None and await _is_new_payee(
        db, bank.id, customer.id, getattr(payload, "counterparty_ref", None), txn.id
    ):
        why.append("new payee")
    if not why:
        return decision, notes, False
    context = "heightened protection is active" if heightened else "account recently recovered"
    return "REQUEST_OTP", notes + [f"Step-up required ({context}): {', '.join(why)}."], True


# ── The detector ─────────────────────────────────────────────────────────────────────────────


async def _signals(db, tenant_id, cfg: dict, now: datetime) -> dict[str, Any]:
    from app.models.fraud import FraudScore
    from app.models.fraud_extra import FraudAlert
    from app.models.transaction import Transaction

    w = timedelta(minutes=int(cfg["window_minutes"]))
    since = now - w
    base_start = now - timedelta(days=int(cfg["baseline_days"]))
    base_end = now - timedelta(hours=1)
    n_windows = max(1.0, (base_end - base_start) / w)
    naive = lambda d: d.replace(tzinfo=None)  # noqa: E731 - columns are stored without tz on some tables

    def scored(start, end):
        return and_(FraudScore.tenant_id == tenant_id, FraudScore.created_at >= naive(start),
                    FraudScore.created_at < naive(end))

    async def count_scores(start, end, risky: bool) -> float:
        q = select(func.count(FraudScore.id)).where(scored(start, end))
        if risky:
            q = q.where(FraudScore.decision.in_(RISKY_DECISIONS))
        return float((await db.execute(q)).scalar() or 0)

    total_w = await count_scores(since, now, False)
    risky_w = await count_scores(since, now, True)
    total_b = await count_scores(base_start, base_end, False)
    risky_b = await count_scores(base_start, base_end, True)
    rate_w = risky_w / total_w if total_w else 0.0
    rate_b = risky_b / total_b if total_b else 0.0

    # Account-takeover breadth: distinct accounts with a risky decision on a new device.
    dialect = db.bind.dialect.name if getattr(db, "bind", None) is not None else "postgresql"
    if dialect == "postgresql":
        new_dev = text("(fraud_scores.feature_vector->>'is_new_device')::float >= 1")
    else:
        new_dev = text("CAST(json_extract(fraud_scores.feature_vector, '$.is_new_device') AS REAL) >= 1")

    async def ato_accounts(start, end) -> float:
        q = (select(func.count(func.distinct(Transaction.customer_id)))
             .select_from(FraudScore).join(Transaction, Transaction.id == FraudScore.transaction_id)
             .where(scored(start, end), FraudScore.decision.in_(RISKY_DECISIONS), new_dev))
        return float((await db.execute(q)).scalar() or 0)

    ato_w = await ato_accounts(since, now)
    ato_b = (await ato_accounts(base_start, base_end)) / n_windows

    # Mule concentration: most distinct senders paying one counterparty inside the window.
    mule_q = (select(func.count(func.distinct(Transaction.customer_id)).label("n"))
              .where(Transaction.tenant_id == tenant_id, Transaction.counterparty_ref.is_not(None),
                     Transaction.tx_timestamp >= naive(since))
              .group_by(Transaction.counterparty_ref).order_by(text("n DESC")).limit(1))
    mule_w = float((await db.execute(mule_q)).scalar() or 0)

    async def locks(start, end) -> float:
        return float((await db.execute(select(func.count(AccountLockdown.id)).where(
            AccountLockdown.tenant_id == tenant_id, AccountLockdown.source.like("auto:%"),
            AccountLockdown.locked_at >= start, AccountLockdown.locked_at < end))).scalar() or 0)

    locks_w = await locks(since, now)
    locks_b = (await locks(base_start, base_end)) / n_windows

    async def reports(start, end) -> float:
        return float((await db.execute(select(func.count(FraudAlert.id)).where(
            FraudAlert.tenant_id == tenant_id, FraudAlert.alert_type == "CUSTOMER_REPORTED",
            FraudAlert.created_at >= naive(start), FraudAlert.created_at < naive(end)))).scalar() or 0)

    reports_h = await reports(now - timedelta(hours=1), now)
    reports_b = (await reports(base_start, base_end)) / max(1.0, (base_end - base_start) / timedelta(hours=1))

    fired: dict[str, bool] = {
        "risk_rate": (total_w >= cfg["risk_rate_min_scored"] and risky_w >= cfg["risk_rate_min_flagged"]
                      and rate_w >= max(rate_b * cfg["risk_rate_multiplier"], rate_b + cfg["risk_rate_min_lift"])),
        "takeover_breadth": ato_w >= max(cfg["ato_min_accounts"], ato_b * cfg["ato_multiplier"]),
        "mule_concentration": mule_w >= cfg["mule_min_senders"],
        "auto_locks": locks_w >= max(cfg["locks_min"], locks_b * cfg["locks_multiplier"]),
        "customer_reports": reports_h >= max(cfg["reports_min_per_hour"], reports_b * cfg["reports_multiplier"]),
    }
    severe_takeover = ato_w >= max(cfg["lockdown_ato_min_accounts"], ato_b * cfg["lockdown_ato_multiplier"])
    n = sum(fired.values())
    if n >= 3 and fired["takeover_breadth"] and severe_takeover:
        target = LOCKDOWN
    elif n >= 2:
        target = HEIGHTENED
    else:
        target = NORMAL
    return {
        "target": target,
        "fired": [k for k, v in fired.items() if v],
        "values": {
            "scored_in_window": total_w, "flagged_in_window": risky_w,
            "flag_rate": round(rate_w, 4), "baseline_flag_rate": round(rate_b, 4),
            "takeover_accounts": ato_w, "baseline_takeover_accounts": round(ato_b, 2),
            "max_senders_to_one_payee": mule_w,
            "auto_locks": locks_w, "baseline_auto_locks": round(locks_b, 2),
            "customer_reports_last_hour": reports_h, "baseline_reports_per_hour": round(reports_b, 2),
        },
        "evaluated_at": now.isoformat(),
    }


async def evaluate_tenant(db, bank, *, now: datetime | None = None) -> dict[str, Any]:
    """One detector tick for one bank. Moves the level at most one step."""
    now = now or _now()
    cfg = policy(bank)
    reading = await _signals(db, bank.id, cfg, now)
    row = await _state_row(db, bank.id)
    if row is None:
        row = TenantEmergencyState(tenant_id=bank.id, level=NORMAL, auto=False, streak=0, auto_mode="enforce")
        db.add(row)
        await db.flush()
    row.evidence = reading
    row.last_evaluated_at = now
    current, target = row.level, reading["target"]
    action = "hold"

    if _RANK[target] > _RANK[current]:
        row.streak = max(0, row.streak) + 1
        if row.streak >= int(cfg["raise_after_evals"]):
            step = LEVELS[_RANK[current] + 1]
            held_long_enough = (
                step != LOCKDOWN
                or (row.set_at is not None
                    and now - row.set_at >= timedelta(minutes=int(cfg["heightened_min_minutes_before_lockdown"])))
            )
            if held_long_enough:
                await set_level(db, bank.id, step, actor="auto:detector", auto=True, evidence=reading,
                                reason="Automatic: " + ", ".join(reading["fired"]))
                action = f"raised to {step}"
    elif _RANK[target] < _RANK[current]:
        # A level a person set is never lowered by the detector.
        if not row.auto:
            row.streak = 0
        else:
            row.streak = min(0, row.streak) - 1
            calm_needed = int(cfg["lockdown_to_heightened_calm_evals"] if current == LOCKDOWN
                              else cfg["heightened_to_normal_calm_evals"])
            if -row.streak >= calm_needed:
                step = LEVELS[_RANK[current] - 1]
                await set_level(db, bank.id, step, actor="auto:detector", auto=True, evidence=reading,
                                reason=f"Automatic: signals normal for {calm_needed} checks")
                action = f"lowered to {step}"
    else:
        row.streak = 0

    # Time-box an automatic lockdown so a stuck detector cannot hold a bank offline.
    if (row.level == LOCKDOWN and row.auto and row.set_at is not None
            and now - row.set_at >= timedelta(minutes=int(cfg["auto_lockdown_max_minutes"]))):
        await set_level(db, bank.id, HEIGHTENED, actor="auto:detector", auto=True, evidence=reading,
                        reason="Automatic lockdown reached its maximum duration; people must decide")
        _alert("crisis_lockdown_timeboxed", "critical", {"tenant_id": str(bank.id), "evidence": reading})
        action = "lockdown time-boxed to HEIGHTENED"

    await db.flush()
    invalidate(bank.id)
    return {"tenant_id": str(bank.id), "level": row.level, "action": action, **reading}


async def run_crisis_detector() -> dict[str, Any]:
    """Scheduler entry point: evaluate every active bank."""
    from app.database import AsyncAdminSessionLocal
    from app.models import TenantBank

    results = []
    async with AsyncAdminSessionLocal() as db:
        banks = (await db.execute(select(TenantBank).where(TenantBank.is_active.is_(True)))).scalars().all()
        for bank in banks:
            try:
                results.append(await evaluate_tenant(db, bank))
                await db.commit()
            except Exception as exc:  # noqa: BLE001 - one bank's failure must not stop the others
                await db.rollback()
                logger.error("crisis_detector_failed tenant=%s: %s", bank.id, exc, exc_info=True)
    return {"ok": True, "evaluated": len(results),
            "changes": [r for r in results if r["action"] != "hold"]}
