from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

import bcrypt
from fastapi import Depends, Header, HTTPException
from jose import jwt
from sqlalchemy import select, text as sa_text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.legacy_admin import (
    ADMIN_RBAC_JSON,
    load_admin_rbac,
    resolve_legacy_x_admin_token,
)
from app.auth.permissions import (
    capabilities_for,
    has_capability,
    normalise_role,
    satisfies_legacy_roles,
)
from app.auth.provider import authenticate_token_via_provider
from app.config import settings
from app.database import get_db
from app.models.platform_user import PlatformUser, PlatformUserTenant

ALGORITHM = "HS256"


@dataclass
class AdminContext:
    user_id: uuid.UUID | None
    email: str | None
    role: str
    actor_id: str
    legacy: bool
    #: Session opened with a second factor. Required to approve two-person security changes.
    mfa: bool = False

    def to_audit_actor(self) -> str:
        return self.actor_id

    @property
    def capabilities(self) -> frozenset[str]:
        """What this caller may do, derived from their role.

        Legacy X-Admin-Token callers keep the breadth their configured role implies; they
        predate functional roles and are used by scripts and the fleet dashboard.
        """
        return capabilities_for(self.role)

    def can(self, capability: str) -> bool:
        return has_capability(self.role, capability)


def hash_password(password: str) -> str:
    # bcrypt limit 72 bytes; passlib is incompatible with bcrypt>=4.1 — use library directly
    raw = password.encode("utf-8")[:72]
    return bcrypt.hashpw(raw, bcrypt.gensalt(rounds=12)).decode("ascii")


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(plain.encode("utf-8")[:72], hashed.encode("ascii"))
    except (ValueError, TypeError):
        return False


def create_access_token(*, user_id: uuid.UUID, email: str, role: str, mfa: bool = False) -> str:
    minutes = max(5, int(settings.platform_jwt_expire_minutes))
    now = datetime.now(timezone.utc)
    exp = int((now + timedelta(minutes=minutes)).timestamp())
    payload = {
        "sub": str(user_id),
        "email": email,
        "role": role,
        "exp": exp,
        "iat": int(now.timestamp()),
        "typ": "platform",
        "mfa": bool(mfa),
    }
    return jwt.encode(payload, settings.secret_key, algorithm=ALGORITHM)


def decode_access_token(token: str) -> dict:
    from jose import jwt

    return jwt.decode(token, settings.secret_key, algorithms=[ALGORITHM])


async def _load_user(db: AsyncSession, user_id: uuid.UUID) -> PlatformUser | None:
    return (
        await db.execute(select(PlatformUser).where(PlatformUser.id == user_id, PlatformUser.is_active.is_(True)))
    ).scalar_one_or_none()


async def _load_user_by_email(db: AsyncSession, email: str | None) -> PlatformUser | None:
    e = str(email or "").strip().lower()
    if not e:
        return None
    return (
        await db.execute(select(PlatformUser).where(PlatformUser.email == e, PlatformUser.is_active.is_(True)))
    ).scalar_one_or_none()


async def resolve_admin_context(
    db: AsyncSession,
    authorization: str | None,
    x_admin_token: str | None,
) -> AdminContext:
    if authorization and authorization.lower().startswith("bearer "):
        raw = authorization.split(" ", 1)[1].strip()
        if raw:
            try:
                auth = await authenticate_token_via_provider(db, raw)
                uid = auth.user_id
                user = await _load_user(db, uid)
                if not user:
                    user = await _load_user_by_email(db, auth.email)
                if not user:
                    raise HTTPException(status_code=401, detail="User inactive or missing.")
                # Revoked by time: a password change or "sign out everywhere" ends every session
                # issued before it, including one a thief already holds.
                cutoff = getattr(user, "sessions_valid_after", None)
                if cutoff is not None:
                    cutoff_ts = (cutoff if cutoff.tzinfo else cutoff.replace(tzinfo=timezone.utc)).timestamp()
                    if auth.iat is None or auth.iat < int(cutoff_ts):
                        raise HTTPException(status_code=401, detail="Session has been revoked; sign in again.")
                role = str(auth.role or user.role).lower()
                if role != user.role.lower():
                    role = user.role.lower()
                return AdminContext(
                    user_id=user.id,
                    email=auth.email or user.email,
                    role=role,
                    actor_id=str(user.id),
                    legacy=False,
                    mfa=bool(auth.mfa),
                )
            except (ValueError, TypeError) as exc:
                raise HTTPException(status_code=401, detail="Invalid or expired token.") from exc

    if settings.admin_legacy_token_auth:
        leg = resolve_legacy_x_admin_token(x_admin_token)
        if leg:
            role, actor = leg
            return AdminContext(user_id=None, email=None, role=role, actor_id=actor, legacy=True)

    # Unauthenticated owner access for a bare local checkout. Never outside development: DEBUG
    # left on in a deployed environment must not open the console to the internet.
    if (
        settings.debug
        and (settings.environment or "").strip().lower() in {"development", "dev", "local", "test"}
        and (not ADMIN_RBAC_JSON.exists())
        and not (settings.admin_write_token or "").strip()
    ):
        return AdminContext(None, None, "owner", "open-admin", True)

    raise HTTPException(status_code=401, detail="Authentication required.")


async def get_jwt_admin_context(
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: AsyncSession = Depends(get_db),
) -> AdminContext:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Bearer token required.")
    ctx = await resolve_admin_context(db, authorization, None)
    if ctx.legacy or not ctx.user_id:
        raise HTTPException(status_code=401, detail="JWT session required.")
    return ctx


def require_platform_roles(required: set[str]) -> Callable:
    async def _dep(
        authorization: str | None = Header(default=None, alias="Authorization"),
        x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
        db: AsyncSession = Depends(get_db),
    ) -> AdminContext:
        ctx = await resolve_admin_context(db, authorization, x_admin_token)
        # Not a plain membership test any more. A fraud_manager is an editor in terms of how
        # much they can change, so it must satisfy {"editor","owner"} — otherwise every one of
        # the ~128 existing endpoints would 403 for the new roles and they could do nothing.
        # See app/auth/permissions.py: this is the LEVEL check; the DOMAIN check is
        # require_capability, applied where a domain boundary actually matters.
        if not satisfies_legacy_roles(ctx.role, required):
            raise HTTPException(status_code=403, detail="Insufficient platform role.")
        # Platform administration is legitimately cross-tenant (onboarding, fleet-wide
        # dashboards), so no single app.tenant_id applies. Lift RLS for the remainder of
        # this transaction only, and only after the platform role has been verified
        # above. Scoped with is_local=true so it cannot leak to the next request that
        # reuses this pooled connection.
        await db.execute(sa_text("SELECT set_config('app.rls_bypass', 'on', true)"))
        return ctx

    return _dep


def require_capability(capability: str) -> Callable:
    """Gate an endpoint on a capability rather than a role name.

    Prefer this for anything that belongs to one domain. `require_platform_roles` answers
    "is this person senior enough"; this answers "is this their job", and a fraud analyst
    being unable to read customer conversations is the second question, not the first.
    """

    async def _dep(
        authorization: str | None = Header(default=None, alias="Authorization"),
        x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
        db: AsyncSession = Depends(get_db),
    ) -> AdminContext:
        ctx = await resolve_admin_context(db, authorization, x_admin_token)
        if not ctx.can(capability):
            raise HTTPException(
                status_code=403,
                detail=f"Your role ({normalise_role(ctx.role)}) does not include {capability}.",
            )
        # Same reasoning as require_platform_roles: platform administration is legitimately
        # cross-tenant, and this is lifted only after the capability has been verified, only
        # for this transaction.
        await db.execute(sa_text("SELECT set_config('app.rls_bypass', 'on', true)"))
        return ctx

    return _dep


async def user_assigned_tenant_ids(db: AsyncSession, user_id: uuid.UUID) -> set[uuid.UUID]:
    """Single-bank build: every staff member works for the one bank."""
    from app.bank import bank_id

    return {await bank_id(db)}


async def ensure_tenant_access(db: AsyncSession, ctx: AdminContext, tenant_id: uuid.UUID) -> None:
    """Single-bank build: the only bank there is. Any other id is treated as not found.

    Which actions a person may take is still decided by their role's capabilities; this only
    answers "is this our bank", and there is exactly one.
    """
    from app.bank import bank_id

    if not ctx.legacy and not ctx.user_id:
        raise HTTPException(status_code=403, detail="Access denied.")
    try:
        tid = tenant_id if isinstance(tenant_id, uuid.UUID) else uuid.UUID(str(tenant_id))
    except (ValueError, TypeError):
        raise HTTPException(status_code=404, detail="Not found.")
    if tid != await bank_id(db):
        raise HTTPException(status_code=404, detail="Not found.")


async def visible_tenant_ids_for_list(db: AsyncSession, ctx: AdminContext) -> list[uuid.UUID] | None:
    """Single-bank build: always exactly the bank."""
    from app.bank import bank_id

    return [await bank_id(db)]
