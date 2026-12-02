import uuid
from datetime import datetime, timezone
from typing import List
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.permissions import ADMIN_USERS, ROLES, capabilities_for, normalise_role
from app.auth.platform_deps import AdminContext, get_jwt_admin_context, hash_password
from app.database import get_db
from app.models.audit import AuditLog
from app.models.platform_user import PlatformUser, PlatformUserTenant
from app.models.tenant import TenantBank

_SYSTEM_AUDIT_TENANT = uuid.UUID("00000000-0000-0000-0000-000000000000")


async def _audit_platform(db: AsyncSession, event_type: str, data: dict, actor: str) -> None:
    db.add(
        AuditLog(
            tenant_id=_SYSTEM_AUDIT_TENANT,
            event_type=event_type,
            entity_type="platform_user",
            actor_type="api",
            actor_id=actor,
            event_data=data,
        )
    )
    await db.flush()

router = APIRouter()


class PlatformUserOut(BaseModel):
    id: str
    email: str
    #: What customers see when this person answers a chat. Empty means they are shown the
    #: generic "Customer care" instead of a name guessed out of the email address.
    display_name: str = ""
    role: str
    is_active: bool
    must_change_password: bool
    tenant_ids: List[str]
    # Names alongside the ids. The console was rendering "Banks: e417ac14-0b07-4cb7-..." —
    # a UUID is an identifier for the system, not an answer for the person reading the screen.
    tenant_names: List[str] = []
    role_label: str = ""


def _validate_role(value: str | None) -> str | None:
    """Check the role against the registry rather than a hardcoded pattern.

    This was `pattern="^(viewer|editor|owner)$"`, which is how adding six roles to
    app/auth/permissions.py produced a 422 on every attempt to create a bank_admin: the picker
    offered the role, the server had it in its own table, and a regex written before those
    roles existed rejected it. A validation rule that duplicates a list is a copy that will go
    stale — read the list.
    """
    if value is None:
        return None
    role = str(value).strip().lower()
    if role not in ROLES:
        raise ValueError(f"Unknown role {role!r}. Valid roles: {', '.join(sorted(ROLES))}")
    return role


class CreatePlatformUserIn(BaseModel):
    email: EmailStr
    temporary_password: str = Field(..., min_length=10, max_length=128)
    role: str
    display_name: str | None = Field(default=None, max_length=120)
    tenant_ids: List[str] = Field(default_factory=list)

    _v_role = field_validator("role")(_validate_role)


class UpdatePlatformUserIn(BaseModel):
    role: str | None = None
    is_active: bool | None = None
    display_name: str | None = Field(default=None, max_length=120)
    tenant_ids: List[str] | None = None

    _v_role = field_validator("role")(_validate_role)


class SetPasswordIn(BaseModel):
    new_temporary_password: str = Field(..., min_length=10, max_length=128)


def _require_owner(ctx: AdminContext = Depends(get_jwt_admin_context)) -> AdminContext:
    """Gate user management on the capability, so a bank administrator can staff their own bank.

    Kept under the old name because several endpoints reference it; what changed is that it
    asks `admin.users` instead of hardcoding one role name.
    """
    if not ctx.can(ADMIN_USERS):
        raise HTTPException(
            status_code=403,
            detail=f"Your role ({normalise_role(ctx.role)}) cannot manage users.",
        )
    return ctx


def _guard_privilege_escalation(ctx: AdminContext, target_role: str | None) -> None:
    """Nobody may create or promote someone more powerful than themselves.

    Without this, opening user management to `admin.users` would let a bank administrator mint
    a platform `owner` and take over the fleet — the classic escalation, and the reason this
    endpoint was owner-only before. Compared by capability set rather than by a role ranking,
    so a new role cannot sneak past an ordering nobody remembered to update.
    """
    if target_role is None:
        return
    granting = capabilities_for(ctx.role)
    requested = capabilities_for(target_role)
    if ctx.legacy:
        return  # legacy X-Admin-Token is already unrestricted by design
    extra = requested - granting
    if extra:
        raise HTTPException(
            status_code=403,
            detail=(
                f"You cannot grant {normalise_role(target_role)}: it holds capabilities you do "
                f"not have ({', '.join(sorted(extra))})."
            ),
        )


class RoutingReadinessOut(BaseModel):
    tenant_id: str
    bank_name: str
    ready: bool
    #: Who a fraud incident raised today would actually be emailed to.
    recipients: List[dict]
    #: The role that is answering, which may be a fallback rather than the intended owner.
    answering_role: str | None = None
    email_mode: str
    problems: List[str]


@router.get("/users/routing-readiness", response_model=List[RoutingReadinessOut])
async def routing_readiness(
    db: AsyncSession = Depends(get_db),
    ctx: AdminContext = Depends(_require_owner),
):
    """Whether a fraud incident raised right now would reach a human, per bank.

    This exists because the failure it detects is silent. The assistant raises the case on the
    fraud queue whether or not anybody is staffed to receive it, so a bank with no fraud manager
    and no email connector looks exactly like a bank with both until a real customer reports a
    real theft and nobody is told. The Users screen is where that is fixed, so it is where the
    gap belongs.

    A bank answered only by the bank_admin fallback is reported as ready but flagged: it works,
    and it is not what the bank intended when it decided who owns fraud.
    """
    from app.models.action_connector import CAPABILITY_EMAIL_SEND
    from app.services import card_service, incident_routing

    # Scoped exactly the way the user list above is scoped: a bank administrator sees their own
    # banks and nobody else's. Reusing the same rule rather than inventing a second one, because
    # two definitions of "which banks may this person see" is how one of them ends up wrong.
    caller_is_platform = ROLES[normalise_role(ctx.role)]["scope"] == "platform" or ctx.legacy
    visible: set[str] | None = None
    if not caller_is_platform and ctx.user_id:
        rows = (await db.execute(
            select(PlatformUserTenant.tenant_id).where(PlatformUserTenant.user_id == ctx.user_id)
        )).all()
        visible = {str(r[0]) for r in rows}

    banks = (await db.execute(select(TenantBank))).scalars().all()
    out: List[RoutingReadinessOut] = []
    for b in banks:
        if visible is not None and str(b.id) not in visible:
            continue
        people = await incident_routing.recipients_for(db, b.id, incident_routing.KIND_FRAUD_UNAUTHORISED)
        connector = await card_service.get_connector(db, b.id, CAPABILITY_EMAIL_SEND)
        mode = connector.mode if connector is not None else "not_configured"

        problems: List[str] = []
        if not people:
            problems.append(
                "No fraud manager, fraud analyst or bank administrator. A reported fraud would "
                "sit on the queue with nobody told."
            )
        elif people[0].role == "bank_admin":
            problems.append(
                "Answered by the bank administrator because no fraud manager or analyst exists. "
                "It works, but fraud is going to whoever runs the console."
            )
        if mode == "not_configured":
            problems.append("No email connector, so nothing can be sent.")
        elif mode == "mirror":
            problems.append("Email connector is in mirror mode: messages are logged, not sent.")
        elif mode == "disabled":
            problems.append("Email sending is switched off for this bank.")

        out.append(RoutingReadinessOut(
            tenant_id=str(b.id),
            bank_name=b.name,
            ready=bool(people) and mode == "live",
            recipients=[{"email": p.email, "name": p.name, "role": p.role} for p in people],
            answering_role=people[0].role if people else None,
            email_mode=mode,
            problems=problems,
        ))
    return out


@router.get("/users", response_model=List[PlatformUserOut])
async def list_platform_users(
    db: AsyncSession = Depends(get_db),
    _owner: AdminContext = Depends(_require_owner),
):
    """People this admin may see — which is not everybody.

    A bank administrator manages their own bank's staff. Showing them the platform owners, and
    every user of every other bank on the platform, leaks the customer list of the business
    running the platform: a bank can enumerate its competitors from a user list. It is also
    just confusing — those are people they cannot manage and have no reason to know about.

    So the list is scoped to users who share at least one bank with the caller, and
    platform-scoped roles (owner) are hidden from anyone who is not one. Owners still see
    everyone, because somebody has to.
    """
    users = (await db.execute(select(PlatformUser).order_by(PlatformUser.created_at.asc()))).scalars().all()

    caller_is_platform = ROLES[normalise_role(_owner.role)]["scope"] == "platform" or _owner.legacy
    caller_tenants: set[str] = set()
    if not caller_is_platform and _owner.user_id:
        caller_tenants = {
            str(x[0])
            for x in (
                await db.execute(
                    select(PlatformUserTenant.tenant_id).where(
                        PlatformUserTenant.user_id == _owner.user_id
                    )
                )
            ).all()
        }

    out: list[PlatformUserOut] = []
    for u in users:
        tids = (
            await db.execute(select(PlatformUserTenant.tenant_id).where(PlatformUserTenant.user_id == u.id))
        ).all()
        if not caller_is_platform:
            # Never surface a platform-scoped account to a bank-scoped admin.
            if ROLES[normalise_role(u.role)]["scope"] == "platform":
                continue
            # And only people who work on a bank this admin also works on.
            if not ({str(x[0]) for x in tids} & caller_tenants):
                continue
        names = []
        if tids:
            names = [
                r[0]
                for r in (
                    await db.execute(
                        select(TenantBank.name)
                        .where(TenantBank.id.in_([x[0] for x in tids]))
                        .order_by(TenantBank.name)
                    )
                ).all()
            ]
        out.append(
            PlatformUserOut(
                id=str(u.id),
                email=u.email,
                display_name=u.display_name or "",
                role=u.role,
                is_active=u.is_active,
                must_change_password=u.must_change_password,
                tenant_ids=[str(x[0]) for x in tids],
                tenant_names=names,
                role_label=ROLES[normalise_role(u.role)]["label"],
            )
        )
    return out


@router.post("/users", response_model=PlatformUserOut)
async def create_platform_user(
    payload: CreatePlatformUserIn = Body(...),
    db: AsyncSession = Depends(get_db),
    _owner: AdminContext = Depends(_require_owner),
):
    _guard_privilege_escalation(_owner, payload.role)
    # A bank-scoped role with no bank is an account that can log in and see nothing.
    #
    # That is exactly what happened: a bank_admin was created with the bank field left blank —
    # it asked for raw comma-separated UUIDs, which nobody has to hand — and the user landed on
    # "Select a bank at login to load the tenant dashboard" with no way to fix it themselves and
    # nothing at creation time suggesting anything was wrong. Silence is the worst possible
    # response to a form that cannot work.
    #
    # Platform-scoped roles (owner) legitimately have no bank list: they see every bank.
    if ROLES[normalise_role(payload.role)]["scope"] == "bank" and not payload.tenant_ids:
        raise HTTPException(
            status_code=400,
            detail=(
                f"{ROLES[normalise_role(payload.role)]['label']} is a bank-scoped role and needs "
                f"at least one bank. Without one this account can sign in but has no data to "
                f"work on."
            ),
        )
    email = str(payload.email).strip().lower()
    exists = (await db.execute(select(PlatformUser).where(PlatformUser.email == email))).scalar_one_or_none()
    if exists:
        raise HTTPException(status_code=409, detail="Email already registered.")
    now = datetime.now(timezone.utc)
    user = PlatformUser(
        email=email,
        password_hash=hash_password(payload.temporary_password),
        role=payload.role.lower(),
        display_name=(payload.display_name or "").strip() or None,
        must_change_password=True,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    db.add(user)
    await db.flush()
    for tid in payload.tenant_ids:
        try:
            t_uuid = UUID(str(tid))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid tenant id: {tid}") from exc
        bank = (await db.execute(select(TenantBank).where(TenantBank.id == t_uuid))).scalar_one_or_none()
        if not bank:
            raise HTTPException(status_code=400, detail=f"Unknown tenant: {tid}")
        db.add(PlatformUserTenant(user_id=user.id, tenant_id=t_uuid, created_at=now))
    await db.flush()
    await _audit_platform(
        db,
        "PLATFORM_USER_CREATED",
        {"user_id": str(user.id), "email": user.email, "role": user.role, "tenant_ids": [str(t) for t in payload.tenant_ids]},
        actor=_owner.actor_id,
    )
    trows = (
        await db.execute(select(PlatformUserTenant.tenant_id).where(PlatformUserTenant.user_id == user.id))
    ).all()
    return PlatformUserOut(
        id=str(user.id),
        email=user.email,
        display_name=user.display_name or "",
        role=user.role,
        is_active=user.is_active,
        must_change_password=user.must_change_password,
        tenant_ids=[str(x[0]) for x in trows],
    )


@router.patch("/users/{user_id}", response_model=PlatformUserOut)
async def update_platform_user(
    user_id: UUID,
    payload: UpdatePlatformUserIn | None = Body(default=None),
    db: AsyncSession = Depends(get_db),
    _owner: AdminContext = Depends(_require_owner),
):
    user = await db.get(PlatformUser, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")
    payload = payload or UpdatePlatformUserIn()
    patch_in = payload.model_dump(exclude_unset=True)
    now = datetime.now(timezone.utc)
    if payload.role is not None:
        _guard_privilege_escalation(_owner, payload.role)
        user.role = payload.role.lower()
    if payload.is_active is not None:
        user.is_active = payload.is_active
    if payload.display_name is not None:
        # Blanking it is a real instruction, not a no-op: it puts this agent back on the
        # generic label, which is what a bank wants for a shared desk account.
        user.display_name = payload.display_name.strip() or None
    if payload.tenant_ids is not None:
        await db.execute(delete(PlatformUserTenant).where(PlatformUserTenant.user_id == user_id))
        for tid in payload.tenant_ids:
            try:
                u = UUID(str(tid))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"Invalid tenant id: {tid}") from exc
            bank = (await db.execute(select(TenantBank).where(TenantBank.id == u))).scalar_one_or_none()
            if not bank:
                raise HTTPException(status_code=400, detail=f"Unknown tenant: {tid}")
            db.add(PlatformUserTenant(user_id=user.id, tenant_id=u, created_at=now))
    user.updated_at = now
    await db.flush()
    if patch_in:
        await _audit_platform(
            db,
            "PLATFORM_USER_UPDATED",
            {
                "user_id": str(user.id),
                "patch": patch_in,
            },
            actor=_owner.actor_id,
        )
    trows = (
        await db.execute(select(PlatformUserTenant.tenant_id).where(PlatformUserTenant.user_id == user.id))
    ).all()
    return PlatformUserOut(
        id=str(user.id),
        email=user.email,
        display_name=user.display_name or "",
        role=user.role,
        is_active=user.is_active,
        must_change_password=user.must_change_password,
        tenant_ids=[str(x[0]) for x in trows],
    )


@router.post("/users/{user_id}/set-temporary-password")
async def set_temporary_password(
    user_id: UUID,
    payload: SetPasswordIn = Body(...),
    db: AsyncSession = Depends(get_db),
    _owner: AdminContext = Depends(_require_owner),
):
    user = await db.get(PlatformUser, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")
    user.password_hash = hash_password(payload.new_temporary_password)
    user.must_change_password = True
    user.updated_at = datetime.now(timezone.utc)
    await db.flush()
    await _audit_platform(
        db,
        "PLATFORM_USER_PASSWORD_RESET",
        {"user_id": str(user.id)},
        actor=_owner.actor_id,
    )
    return {"status": "ok"}
