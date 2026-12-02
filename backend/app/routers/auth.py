import uuid
from datetime import datetime, timezone
from typing import List
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.permissions import ROLES, capabilities_for, normalise_role, role_catalogue
from app.auth.platform_deps import (
    AdminContext,
    create_access_token,
    get_jwt_admin_context,
    hash_password,
    verify_password,
)
from app.database import get_db
from app.models.platform_user import PlatformUser, PlatformUserTenant
from app.models.tenant import TenantBank

router = APIRouter()


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=1)
    #: Six-digit authenticator code. Required once the user has turned on two-factor sign-in.
    otp: str | None = None


class LoginOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    must_change_password: bool
    mfa_enabled: bool = False


class TenantBrief(BaseModel):
    id: str
    name: str
    country_code: str
    logo_url: str | None = None


class MeOut(BaseModel):
    email: str
    role: str
    must_change_password: bool
    is_owner: bool
    needs_bank_selection: bool
    default_tenant_id: str | None
    banks: List[TenantBrief]
    # What this person may do, so the console can show them their job and nothing else.
    # Sent as capabilities rather than the role name because the UI should never carry its own
    # copy of the role table — that is how a new role ends up visible on the server and
    # invisible in the navigation, or worse, the reverse.
    capabilities: List[str] = []
    role_label: str = ""
    #: Two-factor sign-in is turned on for this account.
    mfa_enabled: bool = False
    #: This particular session was opened with a code (needed to approve security changes).
    session_mfa: bool = False


class ChangePasswordIn(BaseModel):
    current_password: str
    new_password: str = Field(..., min_length=10, max_length=128)


#: Consecutive failed sign-ins before the account locks, and for how long.
MAX_FAILED_LOGINS = 5
LOCKOUT_MINUTES = 15
# Compared against when the email is unknown, so a miss costs the same time as a wrong password
# and response timing does not reveal which emails have accounts.
_DUMMY_HASH = hash_password("timing-equaliser-not-a-real-password")
#: Last accepted TOTP step per user, so one code cannot be used twice (process-local; codes
#: expire in ~90 seconds anyway).
_LAST_OTP_STEP: dict[str, int] = {}


def _aware(dt):
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=timezone.utc)


@router.post("/login", response_model=LoginOut)
async def login(payload: LoginIn, db: AsyncSession = Depends(get_db)):
    from datetime import timedelta

    from app.auth import totp
    from app.models.audit import AuditLog
    from app.services import secret_box

    email = str(payload.email).strip().lower()
    user = (
        await db.execute(select(PlatformUser).where(PlatformUser.email == email, PlatformUser.is_active.is_(True)))
    ).scalar_one_or_none()
    now = datetime.now(timezone.utc)
    if user is None:
        verify_password(payload.password, _DUMMY_HASH)
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    locked_until = _aware(user.locked_until)
    if locked_until is not None and locked_until > now:
        # Same message whether or not the password is right: a locked account must not become an
        # oracle for guessing.
        raise HTTPException(status_code=429, detail="Too many failed sign-ins. Try again later or ask an owner to unlock.")

    if not verify_password(payload.password, user.password_hash):
        user.failed_login_count = int(user.failed_login_count or 0) + 1
        if user.failed_login_count >= MAX_FAILED_LOGINS:
            user.locked_until = now + timedelta(minutes=LOCKOUT_MINUTES)
            user.failed_login_count = 0
            db.add(AuditLog(tenant_id=uuid.UUID(int=0), event_type="ADMIN_LOGIN_LOCKED",
                            entity_type="platform_user", actor_type="system", actor_id=str(user.id),
                            event_data={"email": email, "minutes": LOCKOUT_MINUTES}))
            from app.services.crisis_controls import _alert

            _alert("admin_login_locked", "warning", {"email": email})
        await db.commit()
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    mfa_ok = False
    if user.mfa_enabled:
        secret = secret_box.decrypt(user.mfa_secret_encrypted.encode("ascii")) if user.mfa_secret_encrypted else None
        if not payload.otp:
            raise HTTPException(status_code=401, detail={"code": "MFA_REQUIRED", "message": "Enter the 6-digit code from your authenticator app."})
        step = totp.verify(secret or "", payload.otp)
        if step is None or _LAST_OTP_STEP.get(str(user.id), -1) >= step:
            user.failed_login_count = int(user.failed_login_count or 0) + 1
            if user.failed_login_count >= MAX_FAILED_LOGINS:
                user.locked_until = now + timedelta(minutes=LOCKOUT_MINUTES)
                user.failed_login_count = 0
            await db.commit()
            raise HTTPException(status_code=401, detail={"code": "MFA_INVALID", "message": "That code is not valid."})
        _LAST_OTP_STEP[str(user.id)] = step
        mfa_ok = True

    user.failed_login_count = 0
    user.locked_until = None
    user.last_login_at = now
    user.updated_at = now
    await db.flush()
    token = create_access_token(user_id=user.id, email=user.email, role=user.role, mfa=mfa_ok)
    return LoginOut(access_token=token, must_change_password=bool(user.must_change_password),
                    mfa_enabled=bool(user.mfa_enabled))


class MfaCodeIn(BaseModel):
    code: str


class MfaDisableIn(BaseModel):
    password: str
    code: str


@router.post("/mfa/setup")
async def mfa_setup(db: AsyncSession = Depends(get_db), ctx: AdminContext = Depends(get_jwt_admin_context)):
    """Start two-factor enrolment: returns the secret once, as a QR-ready otpauth:// link."""
    from app.auth import totp
    from app.services import secret_box

    user = await db.get(PlatformUser, ctx.user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found.")
    if user.mfa_enabled:
        raise HTTPException(status_code=409, detail="Two-factor sign-in is already on.")
    secret = totp.new_secret()
    user.mfa_secret_encrypted = secret_box.encrypt(secret).decode("ascii")
    await db.flush()
    return {"secret": secret, "otpauth_uri": totp.provisioning_uri(secret, user.email)}


@router.post("/mfa/enable")
async def mfa_enable(payload: MfaCodeIn, db: AsyncSession = Depends(get_db),
                     ctx: AdminContext = Depends(get_jwt_admin_context)):
    """Confirm enrolment with a code; returns a new two-factor session token."""
    from app.auth import totp
    from app.services import secret_box

    user = await db.get(PlatformUser, ctx.user_id)
    if user is None or not user.mfa_secret_encrypted:
        raise HTTPException(status_code=400, detail="Start setup first.")
    secret = secret_box.decrypt(user.mfa_secret_encrypted.encode("ascii"))
    step = totp.verify(secret or "", payload.code)
    if step is None:
        raise HTTPException(status_code=400, detail="That code is not valid.")
    _LAST_OTP_STEP[str(user.id)] = step
    user.mfa_enabled = True
    user.updated_at = datetime.now(timezone.utc)
    await db.flush()
    return {"status": "ok", "access_token": create_access_token(user_id=user.id, email=user.email, role=user.role, mfa=True)}


@router.post("/mfa/disable")
async def mfa_disable(payload: MfaDisableIn, db: AsyncSession = Depends(get_db),
                      ctx: AdminContext = Depends(get_jwt_admin_context)):
    from app.auth import totp
    from app.services import secret_box

    user = await db.get(PlatformUser, ctx.user_id)
    if user is None or not user.mfa_enabled:
        raise HTTPException(status_code=400, detail="Two-factor sign-in is not on.")
    if not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=400, detail="Password is incorrect.")
    secret = secret_box.decrypt(user.mfa_secret_encrypted.encode("ascii")) if user.mfa_secret_encrypted else ""
    if totp.verify(secret or "", payload.code) is None:
        raise HTTPException(status_code=400, detail="That code is not valid.")
    user.mfa_enabled = False
    user.mfa_secret_encrypted = None
    user.sessions_valid_after = datetime.now(timezone.utc)
    await db.flush()
    return {"status": "ok"}


@router.post("/sign-out-everywhere")
async def sign_out_everywhere(db: AsyncSession = Depends(get_db),
                              ctx: AdminContext = Depends(get_jwt_admin_context)):
    """End every session this user has open, on every device."""
    user = await db.get(PlatformUser, ctx.user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found.")
    user.sessions_valid_after = datetime.now(timezone.utc)
    await db.flush()
    return {"status": "ok"}


@router.get("/roles")
async def roles(ctx: AdminContext = Depends(get_jwt_admin_context)):
    """The role catalogue, so the users screen renders a picker instead of a free-text field.

    Mounted at /api/v1/auth/roles.

    Served from the same table the server enforces against. A hardcoded list in the console is
    how a role ends up assignable in the UI and unknown to the API.
    """
    return {"roles": role_catalogue(ctx.role)}


@router.get("/me", response_model=MeOut)
async def me(db: AsyncSession = Depends(get_db), ctx: AdminContext = Depends(get_jwt_admin_context)):
    user = await db.get(PlatformUser, ctx.user_id)
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="User not found.")
    is_owner = user.role.lower() == "owner"
    caps = sorted(capabilities_for(user.role))
    role_label = ROLES[normalise_role(user.role)]["label"]
    all_rows = (
        await db.execute(
            select(TenantBank.id, TenantBank.name, TenantBank.country_code, TenantBank.logo_path).order_by(TenantBank.name.asc())
        )
    ).all()
    all_banks = [
        TenantBrief(
            id=str(r.id),
            name=r.name,
            country_code=r.country_code,
            logo_url=(f"/api/v1/admin/tenants/{r.id}/logo" if r.logo_path else None),
        )
        for r in all_rows
    ]
    if is_owner:
        return MeOut(
            email=user.email,
            role=user.role,
            must_change_password=bool(user.must_change_password),
            is_owner=True,
            needs_bank_selection=True,
            default_tenant_id=None,
            banks=all_banks,
            capabilities=caps,
            role_label=role_label,
            mfa_enabled=bool(user.mfa_enabled),
            session_mfa=bool(ctx.mfa),
        )
    links = (
        await db.execute(
            select(PlatformUserTenant.tenant_id).where(PlatformUserTenant.user_id == user.id),
        )
    ).all()
    tids = [row[0] for row in links]
    banks = [b for b in all_banks if UUID(b.id) in set(tids)]
    if len(tids) == 1:
        return MeOut(
            email=user.email,
            role=user.role,
            must_change_password=bool(user.must_change_password),
            is_owner=False,
            needs_bank_selection=False,
            default_tenant_id=str(tids[0]),
            banks=banks,
            capabilities=caps,
            role_label=role_label,
            mfa_enabled=bool(user.mfa_enabled),
            session_mfa=bool(ctx.mfa),
        )
    if len(tids) > 1:
        return MeOut(
            email=user.email,
            role=user.role,
            must_change_password=bool(user.must_change_password),
            is_owner=False,
            needs_bank_selection=True,
            default_tenant_id=None,
            banks=banks,
            capabilities=caps,
            role_label=role_label,
            mfa_enabled=bool(user.mfa_enabled),
            session_mfa=bool(ctx.mfa),
        )
    return MeOut(
        email=user.email,
        role=user.role,
        must_change_password=bool(user.must_change_password),
        is_owner=False,
        needs_bank_selection=False,
        default_tenant_id=None,
        banks=[],
        capabilities=caps,
        role_label=role_label,
        mfa_enabled=bool(user.mfa_enabled),
        session_mfa=bool(ctx.mfa),
    )


@router.post("/change-password")
async def change_password(
    payload: ChangePasswordIn,
    db: AsyncSession = Depends(get_db),
    ctx: AdminContext = Depends(get_jwt_admin_context),
):
    user = await db.get(PlatformUser, ctx.user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")
    if not verify_password(payload.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")
    user.password_hash = hash_password(payload.new_password)
    user.must_change_password = False
    user.updated_at = datetime.now(timezone.utc)
    # Every other session ends: if the password changed because it leaked, the thief's session
    # must go with it. iat has one-second resolution, so the cutoff is set a second back and the
    # fresh token below is issued after it.
    from datetime import timedelta

    user.sessions_valid_after = user.updated_at - timedelta(seconds=1)
    await db.flush()
    return {"status": "ok", "access_token": create_access_token(
        user_id=user.id, email=user.email, role=user.role, mfa=ctx.mfa)}
