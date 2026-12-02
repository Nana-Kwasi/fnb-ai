"""The bank this platform serves.

This build serves exactly one bank (First National Bank Ghana by default). There is no onboarding,
no bank picker and no per-bank staff assignment: every signed-in staff member works for this
bank, and every bank API key belongs to it.

The database keeps its `tenant_id` columns, each holding this bank's id, so the schema, the 50
migrations, row-level security and the existing data all stay valid. What changed is that
nothing can create, list or switch to a second bank, and every access check resolves to this one.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import TenantBank

logger = logging.getLogger(__name__)

_bank_id: uuid.UUID | None = None


class SingleBankError(RuntimeError):
    pass


def _configured_id() -> uuid.UUID | None:
    raw = (getattr(settings, "bank_tenant_id", "") or "").strip()
    return uuid.UUID(raw) if raw else None


async def ensure_single_bank(db: AsyncSession) -> uuid.UUID:
    """Run at startup. Exactly one bank must exist; on an empty database it is created.

    More than one bank is refused rather than silently picking one: a second bank in the
    database means data that this build would quietly ignore, or worse, mix.
    """
    global _bank_id
    count = int((await db.execute(select(func.count(TenantBank.id)))).scalar() or 0)
    if count == 0:
        raw_key = f"bankai_live_{secrets.token_urlsafe(24)}"
        bank = TenantBank(
            id=_configured_id() or uuid.uuid4(),
            name=settings.bank_name,
            country_code=settings.bank_country_code,
            api_key_hash=hashlib.sha256(raw_key.encode()).hexdigest(),
            api_key_prefix=raw_key[:8],
        )
        db.add(bank)
        await db.flush()
        # The key is not logged. Issue the bank's integration key from the console
        # (rotate API key), which shows it once to the person who asked for it.
        logger.warning("Created %s on an empty database. Rotate its API key in the console "
                       "to issue the key your systems will use.", settings.bank_name)
        _bank_id = bank.id
        return _bank_id
    if count > 1:
        raise SingleBankError(
            f"This is a single-bank build but the database holds {count} banks. Remove the "
            "others (back up first) before starting."
        )
    bank = (await db.execute(select(TenantBank))).scalars().one()
    pinned = _configured_id()
    if pinned is not None and bank.id != pinned:
        raise SingleBankError(
            f"BANK_TENANT_ID is {pinned} but the database's bank is {bank.id} ({bank.name})."
        )
    _bank_id = bank.id
    await _link_all_staff(db, bank.id)
    return _bank_id


async def _link_all_staff(db: AsyncSession, the_id: uuid.UUID) -> None:
    """Every staff account belongs to the bank.

    Agent routing and incident paging find staff through these links. Owners used to have none
    (they saw every bank), which in a single-bank build would leave them out of routing.
    """
    from datetime import datetime, timezone

    from app.models.platform_user import PlatformUser, PlatformUserTenant

    linked = set((await db.execute(
        select(PlatformUserTenant.user_id).where(PlatformUserTenant.tenant_id == the_id)
    )).scalars().all())
    users = (await db.execute(select(PlatformUser.id))).scalars().all()
    now = datetime.now(timezone.utc)
    for uid in users:
        if uid not in linked:
            db.add(PlatformUserTenant(user_id=uid, tenant_id=the_id, created_at=now))
    await db.flush()


async def bank_id(db: AsyncSession) -> uuid.UUID:
    """This bank's id. Resolved once, then cached for the life of the process."""
    global _bank_id
    if _bank_id is None:
        pinned = _configured_id()
        if pinned is not None:
            _bank_id = pinned
        else:
            ids = (await db.execute(select(TenantBank.id).limit(2))).scalars().all()
            if len(ids) != 1:
                raise SingleBankError(f"Expected exactly one bank, found {len(ids)}.")
            _bank_id = ids[0]
    return _bank_id


async def the_bank(db: AsyncSession) -> TenantBank:
    bank = await db.get(TenantBank, await bank_id(db))
    if bank is None:
        raise SingleBankError("The bank row is missing.")
    return bank
