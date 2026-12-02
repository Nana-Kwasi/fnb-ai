"""Two-person control for anything that weakens fraud protection.

The usual way into a bank's fraud system is not through the model but through one person who
can switch it off: a phished admin, a bribed insider, a stolen session. So every change that
makes the system *less* protective is split in two. One person requests it with a reason; a
different person with the same authority approves it within 24 hours, or it expires.

Changes that make the system *more* protective (raise an emergency level, lock an account,
lower a threshold, turn the kill switch on) take effect immediately with one person, because
in an incident speed matters and the worst they can do is add friction.

One break-glass exception: a single person may put a bank's fraud model into shadow mode,
because a model blocking every customer at 3am cannot wait for a second approver. It expires
by itself after SHADOW_BREAK_GLASS_HOURS and pages everyone on the critical channel.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select

from app.models.audit import AuditLog
from app.models.security_controls import SecurityChangeRequest

REQUEST_TTL_HOURS = 24
SHADOW_BREAK_GLASS_HOURS = 2

KIND_FRAUD_POLICY = "FRAUD_POLICY_CHANGE"
KIND_CRISIS_LOWER = "CRISIS_LOWER"
KIND_CRISIS_AUTO_MODE = "CRISIS_AUTO_MODE"
KIND_IP_ALLOWLIST = "IP_ALLOWLIST_CHANGE"
KINDS = {KIND_FRAUD_POLICY, KIND_CRISIS_LOWER, KIND_CRISIS_AUTO_MODE, KIND_IP_ALLOWLIST}

# Policy keys where a higher value means *less* protection, with the value the engine uses when
# the key is unset (so sending the default for the first time is not mistaken for loosening).
_LOOSER_WHEN_HIGHER: dict[str, float] = {
    "fraud_block_threshold": 0.80,
    "fraud_otp_threshold": 0.55,
    "approve_max_amount": 1_000_000.0,
    "approve_max_txn_1h": 1_000.0,
    "request_otp_block_amount": 1_000_000.0,
    "request_otp_block_txn_1h": 1_000.0,
    "request_otp_block_network_risk": 0.99,
    "limited_approval_max_amount": 250.0,
    "limited_approval_max_txn_1h": 4.0,
    "limited_approval_escalate_ratio": 0.90,
    "limited_approval_escalate_network_risk": 0.60,
    "heuristic_amount_threshold": 50_000.0,
    "heuristic_velocity_1h_threshold": 10.0,
    "velocity_zscore_threshold": 2.0,
    "challenged_txn_1h_threshold": 3.0,
    "dynamic_threshold_max_block_raise": 0.05,
    "dynamic_threshold_max_otp_raise": 0.05,
    "momo_recipient_otp_risk": 0.5,
    "momo_recipient_block_risk": 0.85,
}
_DEFAULT_WEIGHTS = {"model_weight": 0.5, "iso_weight": 0.2, "rule_weight": 0.2,
                    "network_weight": 0.1, "graph_weight": 0.15}
# Boolean keys where True -> False means less protection, with their defaults.
_PROTECTIVE_FLAGS = {"scoring_enabled": True, "kill_switch": False, "momo_recipient_rules": False,
                     "dynamic_threshold_enabled": True}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _num(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def weakening_reasons(prev: dict, nxt: dict) -> list[str]:
    """Which parts of prev -> nxt reduce protection. Empty means the change is safe to apply."""
    out: list[str] = []
    for k, default in _PROTECTIVE_FLAGS.items():
        before = bool(prev.get(k, default))
        after = bool(nxt.get(k, before))
        if k == "dynamic_threshold_enabled":
            continue  # dynamic thresholds can now only nudge upward slightly; off is not looser
        if before and not after:
            out.append(f"{k} switched off")
    if not bool(prev.get("shadow_mode", False)) and bool(nxt.get("shadow_mode", False)):
        out.append("shadow_mode switched on")
    for k, default in _LOOSER_WHEN_HIGHER.items():
        b = _num(prev.get(k))
        b = default if b is None else b
        a = _num(nxt.get(k))
        if a is not None and a > b + 1e-9:
            out.append(f"{k} raised {b} -> {a}")
    before_c = {str(c).upper() for c in (prev.get("heuristic_suspicious_countries") or [])}
    after_raw = nxt.get("heuristic_suspicious_countries")
    after_c = before_c if after_raw is None else {str(c).upper() for c in after_raw}
    removed = sorted(before_c - after_c)
    if removed:
        out.append(f"suspicious countries removed: {', '.join(removed)}")
    for k, default in _DEFAULT_WEIGHTS.items():
        b = _num(prev.get(k))
        b = default if b is None else b
        a = _num(nxt.get(k))
        if a is not None and abs(a - b) > 1e-9:
            # Reweighting can be used to mute a component; treat as sensitive.
            out.append(f"{k} changed {b} -> {a}")
    return out


def shadow_break_glass(policy: dict, actor: str) -> dict:
    """Mark shadow mode as a time-boxed single-person break-glass."""
    policy = dict(policy)
    policy["shadow_mode"] = True
    policy["shadow_mode_expires_at"] = (_now() + timedelta(hours=SHADOW_BREAK_GLASS_HOURS)).isoformat()
    policy["shadow_mode_set_by"] = actor
    return policy


def shadow_mode_active(policy: dict) -> bool:
    """Shadow mode, honouring a break-glass expiry."""
    if not bool(policy.get("shadow_mode", False)):
        return False
    exp = policy.get("shadow_mode_expires_at")
    if not exp:
        return True
    try:
        return datetime.fromisoformat(str(exp)) > _now()
    except ValueError:
        return False


async def create_request(db, *, tenant_id, kind: str, payload: dict, reason: str,
                         actor: str) -> SecurityChangeRequest:
    if kind not in KINDS:
        raise ValueError(kind)
    if not reason or len(reason.strip()) < 10:
        raise HTTPException(status_code=422, detail="A reason of at least 10 characters is required.")
    row = SecurityChangeRequest(
        id=uuid.uuid4(), tenant_id=tenant_id, kind=kind, payload=payload, reason=reason.strip()[:2000],
        status="PENDING", requested_by=actor, requested_at=_now(),
        expires_at=_now() + timedelta(hours=REQUEST_TTL_HOURS),
    )
    db.add(row)
    db.add(AuditLog(tenant_id=tenant_id, event_type="SECURITY_CHANGE_REQUESTED", entity_type="security",
                    entity_id=row.id, actor_type="user", actor_id=actor,
                    event_data={"kind": kind, "payload": payload, "reason": reason}))
    await db.flush()
    from app.services.crisis_controls import _alert

    _alert("security_change_requested", "warning",
           {"tenant_id": str(tenant_id), "kind": kind, "requested_by": actor, "request_id": str(row.id)})
    return row


async def decide(db, *, request_id: uuid.UUID, actor: str, approve: bool) -> SecurityChangeRequest:
    row = (await db.execute(
        select(SecurityChangeRequest).where(SecurityChangeRequest.id == request_id).with_for_update()
    )).scalars().first()
    if row is None:
        raise HTTPException(status_code=404, detail="Change request not found.")
    if row.status != "PENDING":
        raise HTTPException(status_code=409, detail=f"Request is already {row.status.lower()}.")
    expires = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
    if expires <= _now():
        row.status = "EXPIRED"
        await db.flush()
        raise HTTPException(status_code=409, detail="Request expired; raise a new one.")
    if row.requested_by == actor:
        raise HTTPException(status_code=403, detail="A second person must approve this change.")
    row.status = "APPROVED" if approve else "REJECTED"
    row.decided_by = actor
    row.decided_at = _now()
    if approve:
        await _apply(db, row, actor)
    db.add(AuditLog(tenant_id=row.tenant_id,
                    event_type="SECURITY_CHANGE_APPROVED" if approve else "SECURITY_CHANGE_REJECTED",
                    entity_type="security", entity_id=row.id, actor_type="user", actor_id=actor,
                    event_data={"kind": row.kind, "payload": row.payload, "requested_by": row.requested_by}))
    await db.flush()
    return row


async def _apply(db, row: SecurityChangeRequest, approver: str) -> None:
    from app.models import TenantBank
    from app.services import crisis_controls

    bank = await db.get(TenantBank, row.tenant_id)
    if bank is None:
        raise HTTPException(status_code=404, detail="Tenant not found")
    who = f"{row.requested_by}+{approver}"
    p = dict(row.payload or {})

    if row.kind == KIND_FRAUD_POLICY:
        policy = dict((bank.tone_config or {}).get("fraud_policy") or {})
        policy.update(p.get("update") or {})
        if p.get("update", {}).get("shadow_mode") is True:
            # Approved by two people: no break-glass expiry.
            policy.pop("shadow_mode_expires_at", None)
        bank.tone_config = {**(bank.tone_config or {}), "fraud_policy": policy}
    elif row.kind == KIND_CRISIS_LOWER:
        await crisis_controls.set_level(db, bank.id, p["level"], reason=f"Lowered by two-person approval: {row.reason}",
                                        actor=who, auto=False)
    elif row.kind == KIND_CRISIS_AUTO_MODE:
        state = await crisis_controls._state_row(db, bank.id)
        if state is None:
            from app.models.security_controls import TenantEmergencyState

            state = TenantEmergencyState(tenant_id=bank.id, level="NORMAL", auto=False, streak=0)
            db.add(state)
        state.auto_mode = p["mode"]
        crisis_controls.invalidate(bank.id)
    elif row.kind == KIND_IP_ALLOWLIST:
        sec = dict((bank.tone_config or {}).get("security") or {})
        sec["api_ip_allowlist"] = list(p.get("allowlist") or [])
        bank.tone_config = {**(bank.tone_config or {}), "security": sec}
    await db.flush()


def serialise(row: SecurityChangeRequest) -> dict[str, Any]:
    return {
        "id": str(row.id), "tenant_id": str(row.tenant_id), "kind": row.kind, "payload": row.payload,
        "reason": row.reason, "status": row.status, "requested_by": row.requested_by,
        "requested_at": row.requested_at.isoformat() if row.requested_at else None,
        "decided_by": row.decided_by,
        "decided_at": row.decided_at.isoformat() if row.decided_at else None,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
    }
