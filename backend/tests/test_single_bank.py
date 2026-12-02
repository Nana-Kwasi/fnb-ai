"""Single-bank build: one bank, implied everywhere, impossible to add a second."""

import asyncio
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select


def _run(coro):
    return asyncio.run(coro)


def test_exactly_one_bank_and_it_is_cached():
    from app.bank import bank_id, ensure_single_bank
    from app.database import AsyncAdminSessionLocal
    from app.models import TenantBank

    async def go():
        async with AsyncAdminSessionLocal() as db:
            n = (await db.execute(select(func.count(TenantBank.id)))).scalar()
            assert n == 1
            first = await ensure_single_bank(db)
            await db.rollback()
            assert await bank_id(db) == first

    _run(go())


def test_other_bank_ids_are_not_found():
    from app.auth.platform_deps import ensure_tenant_access
    from app.bank import bank_id
    from app.database import AsyncAdminSessionLocal

    ctx = SimpleNamespace(legacy=False, user_id=uuid.uuid4(), role="analyst")

    async def go():
        async with AsyncAdminSessionLocal() as db:
            the_id = await bank_id(db)
            await ensure_tenant_access(db, ctx, the_id)          # our bank: allowed
            await ensure_tenant_access(db, ctx, str(the_id))     # as text too
            with pytest.raises(HTTPException) as e:
                await ensure_tenant_access(db, ctx, uuid.uuid4())
            assert e.value.status_code == 404

    _run(go())


def test_onboarding_endpoint_is_gone():
    from app.main import app

    paths = {getattr(r, "path", "") for r in app.routes}
    assert "/api/v1/admin/onboard" not in paths
