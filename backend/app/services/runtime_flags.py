"""Per-tenant runtime feature flags (no restart needed, DB-backed so it's multi-worker safe).

These are for *operational, per-tenant* switches a bank admin may flip at runtime — like
enabling challenger (shadow) scoring for one bank. Platform-wide safety guardrails
(STRICT_MAPPER_ENFORCEMENT, ALLOW_MODEL_FALLBACK) intentionally stay deploy-controlled and
are NOT flippable here.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.tenant_extended import TenantFeatureFlag


async def get_tenant_flag(db: AsyncSession, tenant_id: uuid.UUID, flag_name: str, default: bool = False) -> bool:
    row = (await db.execute(
        select(TenantFeatureFlag).where(
            TenantFeatureFlag.tenant_id == tenant_id,
            TenantFeatureFlag.flag_name == flag_name,
        ).limit(1)
    )).scalar_one_or_none()
    return bool(row.is_enabled) if row is not None else default


async def set_tenant_flag(db: AsyncSession, tenant_id: uuid.UUID, flag_name: str, enabled: bool,
                          *, actor: str | None = None) -> bool:
    row = (await db.execute(
        select(TenantFeatureFlag).where(
            TenantFeatureFlag.tenant_id == tenant_id,
            TenantFeatureFlag.flag_name == flag_name,
        ).limit(1)
    )).scalar_one_or_none()
    now = datetime.now(timezone.utc)
    if row is None:
        row = TenantFeatureFlag(
            tenant_id=tenant_id, flag_name=flag_name, is_enabled=enabled,
            enabled_by=actor, enabled_at=now if enabled else None,
        )
        db.add(row)
    else:
        row.is_enabled = enabled
        row.enabled_by = actor
        row.enabled_at = now if enabled else None
        row.updated_at = now
    await db.flush()
    return enabled


async def shadow_scoring_enabled_for(db: AsyncSession, tenant_id: uuid.UUID) -> bool:
    """True if challenger (shadow) scoring should run for this tenant — either the global
    env switch is on, or this tenant has the runtime flag enabled."""
    from app.config import settings

    if settings.shadow_scoring_enabled:
        return True
    return await get_tenant_flag(db, tenant_id, "shadow_scoring", default=False)
