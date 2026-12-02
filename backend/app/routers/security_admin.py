"""Admin console: crisis controls and two-person approvals.

Mounted at /api/v1/admin/security. Everything that raises protection acts at once; everything
that lowers it becomes a change request for a second person (see security_governance).
"""

from __future__ import annotations

import ipaddress
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.permissions import FRAUD_MANAGE, FRAUD_VIEW
from app.auth.platform_deps import AdminContext, ensure_tenant_access, require_capability
from app.database import get_db
from app.models import TenantBank
from app.models.customer import Customer
from app.models.security_controls import AccountLockdown, SecurityChangeRequest
from app.services import crisis_controls as cc
from app.services import security_governance as gov

router = APIRouter()


async def _bank(db: AsyncSession, ctx: AdminContext, tenant_id: uuid.UUID) -> TenantBank:
    await ensure_tenant_access(db, ctx, tenant_id)
    bank = await db.get(TenantBank, tenant_id)
    if bank is None:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return bank


# ── Crisis level ─────────────────────────────────────────────────────────────────────────────


@router.get("/tenants/{tenant_id}/crisis")
async def crisis_overview(
    tenant_id: uuid.UUID,
    ctx: AdminContext = Depends(require_capability(FRAUD_VIEW)),
    db: AsyncSession = Depends(get_db),
):
    bank = await _bank(db, ctx, tenant_id)
    row = await cc._state_row(db, bank.id)
    cc.invalidate(bank.id)
    state = await cc.current_state(db, bank.id)
    locks = (await db.execute(
        select(AccountLockdown, Customer.external_id)
        .join(Customer, Customer.id == AccountLockdown.customer_id)
        .where(AccountLockdown.tenant_id == bank.id, AccountLockdown.status == "ACTIVE")
        .order_by(AccountLockdown.locked_at.desc()).limit(200)
    )).all()
    pending = (await db.execute(
        select(SecurityChangeRequest).where(
            SecurityChangeRequest.tenant_id == bank.id, SecurityChangeRequest.status == "PENDING")
        .order_by(SecurityChangeRequest.requested_at.desc())
    )).scalars().all()
    sec = (bank.tone_config or {}).get("security") or {}
    return {
        "state": state,
        "evidence": row.evidence if row else None,
        "last_evaluated_at": row.last_evaluated_at.isoformat() if row and row.last_evaluated_at else None,
        "policy": cc.policy(bank),
        "locked_accounts": [
            {"id": str(l.id), "account_id": ext, "reason": l.reason, "source": l.source, "mode": l.mode,
             "locked_at": l.locked_at.isoformat(), "evidence": l.evidence}
            for l, ext in locks
        ],
        "pending_requests": [gov.serialise(r) for r in pending],
        "api_ip_allowlist": list(sec.get("api_ip_allowlist") or []),
    }


class LevelIn(BaseModel):
    level: str
    reason: str = Field(..., min_length=10, max_length=2000)


@router.post("/tenants/{tenant_id}/crisis/raise")
async def crisis_raise(
    tenant_id: uuid.UUID,
    payload: LevelIn,
    ctx: AdminContext = Depends(require_capability(FRAUD_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """Raise the emergency level now. One person is enough: raising only adds protection."""
    bank = await _bank(db, ctx, tenant_id)
    level = payload.level.upper()
    if level not in cc.LEVELS:
        raise HTTPException(status_code=422, detail=f"level must be one of {cc.LEVELS}")
    current = (await cc.current_state(db, bank.id))["level"]
    if cc._RANK[level] <= cc._RANK[current]:
        raise HTTPException(status_code=409, detail=f"Already at {current}; use lower to step down.")
    await cc.set_level(db, bank.id, level, reason=payload.reason, actor=ctx.actor_id, auto=False)
    await db.commit()
    return await cc.current_state(db, bank.id)


@router.post("/tenants/{tenant_id}/crisis/lower")
async def crisis_lower(
    tenant_id: uuid.UUID,
    payload: LevelIn,
    ctx: AdminContext = Depends(require_capability(FRAUD_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """Ask to lower the level. Needs a second person; the detector also lowers automatically."""
    bank = await _bank(db, ctx, tenant_id)
    level = payload.level.upper()
    if level not in cc.LEVELS:
        raise HTTPException(status_code=422, detail=f"level must be one of {cc.LEVELS}")
    current = (await cc.current_state(db, bank.id))["level"]
    if cc._RANK[level] >= cc._RANK[current]:
        raise HTTPException(status_code=409, detail=f"Already at {current}.")
    req = await gov.create_request(db, tenant_id=bank.id, kind=gov.KIND_CRISIS_LOWER,
                                   payload={"level": level, "from": current}, reason=payload.reason,
                                   actor=ctx.actor_id)
    await db.commit()
    return {"status": "pending_second_approval", "request": gov.serialise(req)}


class AutoModeIn(BaseModel):
    mode: str  # enforce | observe
    reason: str = Field(..., min_length=10, max_length=2000)


@router.post("/tenants/{tenant_id}/crisis/auto-mode")
async def crisis_auto_mode(
    tenant_id: uuid.UUID,
    payload: AutoModeIn,
    ctx: AdminContext = Depends(require_capability(FRAUD_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """enforce takes effect now; observe (log-only) needs a second person."""
    bank = await _bank(db, ctx, tenant_id)
    mode = payload.mode.lower()
    if mode not in ("enforce", "observe"):
        raise HTTPException(status_code=422, detail="mode must be enforce or observe")
    if mode == "observe":
        req = await gov.create_request(db, tenant_id=bank.id, kind=gov.KIND_CRISIS_AUTO_MODE,
                                       payload={"mode": mode}, reason=payload.reason, actor=ctx.actor_id)
        await db.commit()
        return {"status": "pending_second_approval", "request": gov.serialise(req)}
    row = await cc._state_row(db, bank.id)
    if row is None:
        from app.models.security_controls import TenantEmergencyState

        row = TenantEmergencyState(tenant_id=bank.id, level=cc.NORMAL, auto=False, streak=0)
        db.add(row)
    row.auto_mode = "enforce"
    await db.commit()
    cc.invalidate(bank.id)
    return await cc.current_state(db, bank.id)


@router.post("/tenants/{tenant_id}/crisis/evaluate")
async def crisis_evaluate_now(
    tenant_id: uuid.UUID,
    ctx: AdminContext = Depends(require_capability(FRAUD_VIEW)),
    db: AsyncSession = Depends(get_db),
):
    """Run one detector tick now and return the reading (the level still needs persistence to move)."""
    bank = await _bank(db, ctx, tenant_id)
    out = await cc.evaluate_tenant(db, bank)
    await db.commit()
    return out


# ── Account locks ────────────────────────────────────────────────────────────────────────────


class LockIn(BaseModel):
    account_id: str
    reason: str = Field(..., min_length=5, max_length=500)


class ReleaseIn(BaseModel):
    account_id: str
    verification_method: str = Field(..., min_length=3, max_length=100)


async def _customer(db, bank, account_id: str) -> Customer:
    cust = (await db.execute(select(Customer).where(
        Customer.tenant_id == bank.id, Customer.external_id == account_id))).scalars().first()
    if cust is None:
        raise HTTPException(status_code=404, detail="Account not found")
    return cust


@router.post("/tenants/{tenant_id}/accounts/lock")
async def admin_lock_account(
    tenant_id: uuid.UUID,
    payload: LockIn,
    ctx: AdminContext = Depends(require_capability(FRAUD_VIEW)),
    db: AsyncSession = Depends(get_db),
):
    """Any fraud-desk member can lock an account: locking only adds protection."""
    bank = await _bank(db, ctx, tenant_id)
    cust = await _customer(db, bank, payload.account_id)
    row = await cc.lock_account(db, tenant_id=bank.id, customer_id=cust.id, reason=payload.reason,
                                source="analyst", actor=ctx.actor_id, mode="enforce")
    await db.commit()
    return {"status": "locked", "lock_id": str(row.id)}


@router.post("/tenants/{tenant_id}/accounts/release")
async def admin_release_account(
    tenant_id: uuid.UUID,
    payload: ReleaseIn,
    ctx: AdminContext = Depends(require_capability(FRAUD_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """Unlock after the customer has been re-verified; the account enters a step-up cooldown."""
    bank = await _bank(db, ctx, tenant_id)
    cust = await _customer(db, bank, payload.account_id)
    row = await cc.release_account(db, tenant_id=bank.id, customer_id=cust.id, actor=ctx.actor_id,
                                   method=payload.verification_method,
                                   cooldown_hours=int(cc.policy(bank)["cooldown_hours"]))
    await db.commit()
    if row is None:
        return {"status": "not_locked"}
    return {"status": "released", "cooldown_until": row.cooldown_until.isoformat() if row.cooldown_until else None}


# ── API key IP allowlist ─────────────────────────────────────────────────────────────────────


class AllowlistIn(BaseModel):
    allowlist: list[str]
    reason: str = Field(..., min_length=10, max_length=2000)


@router.put("/tenants/{tenant_id}/api-ip-allowlist")
async def set_api_ip_allowlist(
    tenant_id: uuid.UUID,
    payload: AllowlistIn,
    ctx: AdminContext = Depends(require_capability(FRAUD_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """Networks allowed to use this bank's API key. Narrowing applies now; widening needs two people."""
    bank = await _bank(db, ctx, tenant_id)
    nets = []
    for raw in payload.allowlist:
        try:
            nets.append(str(ipaddress.ip_network(raw.strip(), strict=False)))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"Not an IP or CIDR: {raw}") from exc
    current = list(((bank.tone_config or {}).get("security") or {}).get("api_ip_allowlist") or [])
    cur_nets = [ipaddress.ip_network(n) for n in current]
    new_nets = [ipaddress.ip_network(n) for n in nets]
    # Narrowing: every new network sits inside one already allowed (or there was no list and the
    # new list is non-empty, which restricts an open key).
    narrowing = bool(new_nets) and (
        not cur_nets or all(any(n.version == c.version and n.subnet_of(c) for c in cur_nets) for n in new_nets)
    )
    if not narrowing:
        req = await gov.create_request(db, tenant_id=bank.id, kind=gov.KIND_IP_ALLOWLIST,
                                       payload={"allowlist": nets, "previous": current},
                                       reason=payload.reason, actor=ctx.actor_id)
        await db.commit()
        return {"status": "pending_second_approval", "request": gov.serialise(req)}
    sec = dict((bank.tone_config or {}).get("security") or {})
    sec["api_ip_allowlist"] = nets
    bank.tone_config = {**(bank.tone_config or {}), "security": sec}
    from app.models.audit import AuditLog

    db.add(AuditLog(tenant_id=bank.id, event_type="API_IP_ALLOWLIST_SET", entity_type="security",
                    actor_type="user", actor_id=ctx.actor_id,
                    event_data={"previous": current, "allowlist": nets, "reason": payload.reason}))
    await db.commit()
    return {"status": "applied", "allowlist": nets}


# ── Two-person approvals ─────────────────────────────────────────────────────────────────────


@router.get("/change-requests")
async def list_change_requests(
    tenant_id: uuid.UUID | None = Query(None),
    status: str | None = Query("PENDING"),
    ctx: AdminContext = Depends(require_capability(FRAUD_VIEW)),
    db: AsyncSession = Depends(get_db),
):
    q = select(SecurityChangeRequest).order_by(SecurityChangeRequest.requested_at.desc()).limit(200)
    if tenant_id is not None:
        await ensure_tenant_access(db, ctx, tenant_id)
        q = q.where(SecurityChangeRequest.tenant_id == tenant_id)
    else:
        from app.auth.platform_deps import visible_tenant_ids_for_list

        visible = await visible_tenant_ids_for_list(db, ctx)
        if visible is not None:
            q = q.where(SecurityChangeRequest.tenant_id.in_(visible))
    if status:
        q = q.where(SecurityChangeRequest.status == status.upper())
    rows = (await db.execute(q)).scalars().all()
    return [gov.serialise(r) for r in rows]


async def _decide(db, ctx, request_id: uuid.UUID, approve: bool):
    # The second person must have signed in with a second factor. Otherwise a pair of phished
    # passwords is as good as two people, which is the thing this control exists to prevent.
    if approve and (ctx.legacy or not ctx.mfa):
        raise HTTPException(
            status_code=403,
            detail="Approving a security change needs a two-factor sign-in. Turn on two-factor "
                   "in your account settings, then sign in again.",
        )
    req = await db.get(SecurityChangeRequest, request_id)
    if req is None:
        raise HTTPException(status_code=404, detail="Change request not found.")
    await ensure_tenant_access(db, ctx, req.tenant_id)
    row = await gov.decide(db, request_id=request_id, actor=ctx.actor_id, approve=approve)
    await db.commit()
    from app.services.crisis_controls import invalidate

    invalidate(row.tenant_id)
    return gov.serialise(row)


@router.post("/change-requests/{request_id}/approve")
async def approve_change_request(
    request_id: uuid.UUID,
    ctx: AdminContext = Depends(require_capability(FRAUD_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    return await _decide(db, ctx, request_id, True)


@router.post("/change-requests/{request_id}/reject")
async def reject_change_request(
    request_id: uuid.UUID,
    ctx: AdminContext = Depends(require_capability(FRAUD_VIEW)),
    db: AsyncSession = Depends(get_db),
):
    return await _decide(db, ctx, request_id, False)
