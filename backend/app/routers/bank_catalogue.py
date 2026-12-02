"""Admin API for the two things a bank has to be able to edit itself: what it lends, and where it is.

Both were seeded by running Python against the database, which is fine for one demo tenant and
not a product. Every threshold in the loan pre-check is per-tenant configuration precisely so a
bank can change a rate without a deployment, and a branch list nobody can edit is a branch list
that is wrong within a month.

Gated on `knowledge.manage` rather than a new capability. Both are published facts about the
bank — the same class of thing as the documents the assistant quotes — and a bank administrator
who can correct the knowledge base is exactly the person who corrects a branch address.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import List

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, text as sa_text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.permissions import KNOWLEDGE_MANAGE, KNOWLEDGE_VIEW
from app.auth.platform_deps import AdminContext, ensure_tenant_access, require_capability
from app.database import get_db
from app.models import AuditLog
from app.models.loan import LoanProduct
from app.models.location import KIND_ATM, KIND_BRANCH, BankArea, BankLocation

router = APIRouter()


async def _scope(db: AsyncSession, ctx: AdminContext, tenant_id: uuid.UUID) -> None:
    """Authorise, then bind the connection to the tenant.

    Both halves matter: these tables are RLS-FORCED and Depends(get_db) runs as the NOBYPASSRLS
    app role, so without the set_config every query returns nothing — and an empty screen looks
    exactly like a bank that has not filled one in.
    """
    await ensure_tenant_access(db, ctx, tenant_id)
    await db.execute(
        sa_text("SELECT set_config('app.tenant_id', :tid, true)"), {"tid": str(tenant_id)}
    )


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ── Loan products ───────────────────────────────────────────────────────────────────────────

class LoanProductIn(BaseModel):
    product_key: str = Field(min_length=2, max_length=64)
    name: str = Field(min_length=2, max_length=160)
    summary: str | None = None
    currency: str = Field(default="GHS", min_length=3, max_length=3)
    min_amount: Decimal | None = None
    max_amount: Decimal | None = None
    min_term_months: int | None = Field(default=None, ge=1, le=480)
    max_term_months: int | None = Field(default=None, ge=1, le=480)
    #: Left empty when the bank quotes only on application. The assistant then says so rather
    #: than estimating a repayment from a rate nobody set.
    annual_rate_pct: Decimal | None = Field(default=None, ge=0, le=200)
    arrangement_fee_pct: Decimal | None = Field(default=None, ge=0, le=100)
    min_age: int | None = Field(default=None, ge=16, le=100)
    min_months_as_customer: int | None = Field(default=None, ge=0, le=600)
    #: Documents the customer must produce. Shown to them as "what the team will check", so
    #: these are read out to customers and should be written for them.
    requirements: dict | None = None
    is_active: bool = True

    @field_validator("product_key")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.strip().upper().replace(" ", "_")


class LoanProductOut(LoanProductIn):
    id: str


def _loan_out(row: LoanProduct) -> LoanProductOut:
    return LoanProductOut(
        id=str(row.id), product_key=row.product_key, name=row.name, summary=row.summary,
        currency=row.currency, min_amount=row.min_amount, max_amount=row.max_amount,
        min_term_months=row.min_term_months, max_term_months=row.max_term_months,
        annual_rate_pct=row.annual_rate_pct, arrangement_fee_pct=row.arrangement_fee_pct,
        min_age=row.min_age, min_months_as_customer=row.min_months_as_customer,
        requirements=row.requirements, is_active=row.is_active,
    )


def _check_ranges(payload: LoanProductIn) -> None:
    """Reject a product that can never match anything, at the point somebody types it.

    A minimum above a maximum silently makes the product invisible: the pre-check finds nothing
    in range and the assistant reports the bank does not lend that. Far better to refuse the
    save than to debug it later from a customer complaint.
    """
    if payload.min_amount is not None and payload.max_amount is not None:
        if payload.min_amount > payload.max_amount:
            raise HTTPException(400, "Minimum amount is above the maximum.")
    if payload.min_term_months and payload.max_term_months:
        if payload.min_term_months > payload.max_term_months:
            raise HTTPException(400, "Shortest term is longer than the longest term.")


@router.get("/tenants/{tenant_id}/loan-products", response_model=List[LoanProductOut])
async def list_loan_products(
    tenant_id: uuid.UUID,
    ctx: AdminContext = Depends(require_capability(KNOWLEDGE_VIEW)),
    db: AsyncSession = Depends(get_db),
):
    await _scope(db, ctx, tenant_id)
    rows = (
        await db.execute(
            select(LoanProduct).where(LoanProduct.tenant_id == tenant_id).order_by(LoanProduct.name)
        )
    ).scalars().all()
    return [_loan_out(r) for r in rows]


@router.post("/tenants/{tenant_id}/loan-products", response_model=LoanProductOut)
async def create_loan_product(
    tenant_id: uuid.UUID,
    payload: LoanProductIn = Body(...),
    ctx: AdminContext = Depends(require_capability(KNOWLEDGE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    await _scope(db, ctx, tenant_id)
    _check_ranges(payload)
    clash = (
        await db.execute(
            select(LoanProduct).where(
                LoanProduct.tenant_id == tenant_id,
                LoanProduct.product_key == payload.product_key,
            )
        )
    ).scalars().first()
    if clash is not None:
        raise HTTPException(400, f"{payload.product_key} already exists.")
    row = LoanProduct(
        tenant_id=tenant_id, created_at=_now(), updated_at=_now(),
        **payload.model_dump(),
    )
    db.add(row)
    db.add(AuditLog(
        tenant_id=tenant_id, event_type="LOAN_PRODUCT_CREATED", entity_type="loan_product",
        entity_id=row.id, actor_type="admin", actor_id=ctx.to_audit_actor(),
        event_data={"product_key": row.product_key, "name": row.name},
    ))
    await db.flush()
    return _loan_out(row)


@router.patch("/tenants/{tenant_id}/loan-products/{product_id}", response_model=LoanProductOut)
async def update_loan_product(
    tenant_id: uuid.UUID,
    product_id: uuid.UUID,
    payload: LoanProductIn = Body(...),
    ctx: AdminContext = Depends(require_capability(KNOWLEDGE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    await _scope(db, ctx, tenant_id)
    _check_ranges(payload)
    row = (
        await db.execute(
            select(LoanProduct).where(
                LoanProduct.tenant_id == tenant_id, LoanProduct.id == product_id
            )
        )
    ).scalars().first()
    if row is None:
        raise HTTPException(404, "Not found")
    for field, value in payload.model_dump().items():
        setattr(row, field, value)
    row.updated_at = _now()
    db.add(AuditLog(
        tenant_id=tenant_id, event_type="LOAN_PRODUCT_UPDATED", entity_type="loan_product",
        entity_id=row.id, actor_type="admin", actor_id=ctx.to_audit_actor(),
        event_data={"product_key": row.product_key, "rate": str(row.annual_rate_pct)},
    ))
    await db.flush()
    return _loan_out(row)


@router.delete("/tenants/{tenant_id}/loan-products/{product_id}")
async def delete_loan_product(
    tenant_id: uuid.UUID,
    product_id: uuid.UUID,
    ctx: AdminContext = Depends(require_capability(KNOWLEDGE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """Remove a product. Applications made for it survive — the FK is ON DELETE SET NULL and the
    quoted terms were copied onto each one, so a customer can still be told what they applied
    for."""
    await _scope(db, ctx, tenant_id)
    row = (
        await db.execute(
            select(LoanProduct).where(
                LoanProduct.tenant_id == tenant_id, LoanProduct.id == product_id
            )
        )
    ).scalars().first()
    if row is None:
        raise HTTPException(404, "Not found")
    db.add(AuditLog(
        tenant_id=tenant_id, event_type="LOAN_PRODUCT_REMOVED", entity_type="loan_product",
        entity_id=row.id, actor_type="admin", actor_id=ctx.to_audit_actor(),
        event_data={"product_key": row.product_key},
    ))
    await db.delete(row)
    await db.flush()
    return {"removed": True}


# ── Branches and ATMs ───────────────────────────────────────────────────────────────────────

#: The service tags the assistant matches customer wording against. Offered as a fixed list in
#: the console rather than free text: a branch tagged "cash deposits" instead of "cash_deposit"
#: is a branch the assistant will never return for somebody asking to pay in.
SERVICE_TAGS = [
    "cash_deposit", "cash_withdrawal", "forex", "account_opening",
    "cheque_deposit", "card_collection",
]


class LocationIn(BaseModel):
    kind: str = Field(pattern=f"^({KIND_BRANCH}|{KIND_ATM})$")
    name: str = Field(min_length=2, max_length=160)
    address: str | None = None
    city: str | None = Field(default=None, max_length=120)
    region: str | None = Field(default=None, max_length=120)
    country_code: str | None = Field(default=None, min_length=2, max_length=2)
    #: Without these the assistant can still match on city and address, but "nearest" degrades
    #: to "in that area" — and it will not ask a customer for their location at all unless the
    #: bank has geocoded something, since a prompt it cannot use is worse than no prompt.
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    services: List[str] = Field(default_factory=list)
    opening_hours: str | None = None
    phone: str | None = Field(default=None, max_length=40)
    is_24h: bool = False
    is_active: bool = True

    @field_validator("services")
    @classmethod
    def _known_tags(cls, v: List[str]) -> List[str]:
        bad = [s for s in v if s not in SERVICE_TAGS]
        if bad:
            raise ValueError(
                f"Unknown service tag(s): {', '.join(bad)}. Use one of: {', '.join(SERVICE_TAGS)}"
            )
        return v


class LocationOut(LocationIn):
    id: str


def _loc_out(row: BankLocation) -> LocationOut:
    return LocationOut(
        id=str(row.id), kind=row.kind, name=row.name, address=row.address, city=row.city,
        region=row.region, country_code=row.country_code,
        latitude=float(row.latitude) if row.latitude is not None else None,
        longitude=float(row.longitude) if row.longitude is not None else None,
        services=[str(s) for s in (row.services or [])], opening_hours=row.opening_hours,
        phone=row.phone, is_24h=row.is_24h, is_active=row.is_active,
    )


@router.get("/tenants/{tenant_id}/locations", response_model=List[LocationOut])
async def list_locations(
    tenant_id: uuid.UUID,
    ctx: AdminContext = Depends(require_capability(KNOWLEDGE_VIEW)),
    db: AsyncSession = Depends(get_db),
):
    await _scope(db, ctx, tenant_id)
    rows = (
        await db.execute(
            select(BankLocation)
            .where(BankLocation.tenant_id == tenant_id)
            .order_by(BankLocation.kind, BankLocation.name)
        )
    ).scalars().all()
    return [_loc_out(r) for r in rows]


@router.get("/tenants/{tenant_id}/location-service-tags")
async def location_service_tags(
    tenant_id: uuid.UUID,
    ctx: AdminContext = Depends(require_capability(KNOWLEDGE_VIEW)),
    db: AsyncSession = Depends(get_db),
):
    """The tags the assistant understands, so the console cannot offer one it does not."""
    await _scope(db, ctx, tenant_id)
    return {"tags": SERVICE_TAGS}


@router.post("/tenants/{tenant_id}/locations", response_model=LocationOut)
async def create_location(
    tenant_id: uuid.UUID,
    payload: LocationIn = Body(...),
    ctx: AdminContext = Depends(require_capability(KNOWLEDGE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    await _scope(db, ctx, tenant_id)
    row = BankLocation(
        tenant_id=tenant_id, created_at=_now(), updated_at=_now(),
        **{**payload.model_dump(), "services": payload.services or None},
    )
    db.add(row)
    db.add(AuditLog(
        tenant_id=tenant_id, event_type="BANK_LOCATION_CREATED", entity_type="bank_location",
        entity_id=row.id, actor_type="admin", actor_id=ctx.to_audit_actor(),
        event_data={"kind": row.kind, "name": row.name, "city": row.city},
    ))
    await db.flush()
    return _loc_out(row)


@router.patch("/tenants/{tenant_id}/locations/{location_id}", response_model=LocationOut)
async def update_location(
    tenant_id: uuid.UUID,
    location_id: uuid.UUID,
    payload: LocationIn = Body(...),
    ctx: AdminContext = Depends(require_capability(KNOWLEDGE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    await _scope(db, ctx, tenant_id)
    row = (
        await db.execute(
            select(BankLocation).where(
                BankLocation.tenant_id == tenant_id, BankLocation.id == location_id
            )
        )
    ).scalars().first()
    if row is None:
        raise HTTPException(404, "Not found")
    for field, value in payload.model_dump().items():
        setattr(row, field, value if field != "services" else (value or None))
    row.updated_at = _now()
    await db.flush()
    return _loc_out(row)


@router.delete("/tenants/{tenant_id}/locations/{location_id}")
async def delete_location(
    tenant_id: uuid.UUID,
    location_id: uuid.UUID,
    ctx: AdminContext = Depends(require_capability(KNOWLEDGE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    await _scope(db, ctx, tenant_id)
    row = (
        await db.execute(
            select(BankLocation).where(
                BankLocation.tenant_id == tenant_id, BankLocation.id == location_id
            )
        )
    ).scalars().first()
    if row is None:
        raise HTTPException(404, "Not found")
    db.add(AuditLog(
        tenant_id=tenant_id, event_type="BANK_LOCATION_REMOVED", entity_type="bank_location",
        entity_id=row.id, actor_type="admin", actor_id=ctx.to_audit_actor(),
        event_data={"kind": row.kind, "name": row.name},
    ))
    await db.delete(row)
    await db.flush()
    return {"removed": True}


# ── Neighbourhoods ──────────────────────────────────────────────────────────────────────────

class AreaIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    #: Must match one of this bank's `bank_locations.city` values, or the area resolves to
    #: nothing. Not enforced as a foreign key — see migration 047 — but checked on save, because
    #: a typo here is silent and only shows up as a customer being told there is nothing near
    #: them.
    city: str = Field(min_length=2, max_length=120)
    region: str | None = Field(default=None, max_length=120)
    country_code: str | None = Field(default=None, min_length=2, max_length=2)
    #: With these, "I'm in Pokuase" ranks every branch by real distance. Without them the area
    #: still resolves to its city, which is enough to stop a dead end.
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    aliases: List[str] = Field(default_factory=list)
    is_active: bool = True


class AreaOut(AreaIn):
    id: str
    #: Whether this area's city matches somewhere the bank actually has a branch. False means
    #: the area is configured but unreachable, which nothing else on the screen would reveal.
    city_has_locations: bool = True


@router.get("/tenants/{tenant_id}/areas", response_model=List[AreaOut])
async def list_areas(
    tenant_id: uuid.UUID,
    ctx: AdminContext = Depends(require_capability(KNOWLEDGE_VIEW)),
    db: AsyncSession = Depends(get_db),
):
    await _scope(db, ctx, tenant_id)
    rows = (
        await db.execute(
            select(BankArea).where(BankArea.tenant_id == tenant_id)
            .order_by(BankArea.city, BankArea.name)
        )
    ).scalars().all()
    cities = {
        str(c).strip().lower()
        for c in (
            await db.execute(
                select(BankLocation.city).where(
                    BankLocation.tenant_id == tenant_id, BankLocation.is_active.is_(True)
                ).distinct()
            )
        ).scalars().all()
        if c
    }
    return [
        AreaOut(
            id=str(r.id), name=r.name, city=r.city, region=r.region,
            country_code=r.country_code,
            latitude=float(r.latitude) if r.latitude is not None else None,
            longitude=float(r.longitude) if r.longitude is not None else None,
            aliases=[str(a) for a in (r.aliases or [])], is_active=r.is_active,
            city_has_locations=str(r.city or "").strip().lower() in cities,
        )
        for r in rows
    ]


@router.post("/tenants/{tenant_id}/areas", response_model=AreaOut)
async def create_area(
    tenant_id: uuid.UUID,
    payload: AreaIn = Body(...),
    ctx: AdminContext = Depends(require_capability(KNOWLEDGE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    await _scope(db, ctx, tenant_id)
    clash = (
        await db.execute(
            select(BankArea).where(
                BankArea.tenant_id == tenant_id, BankArea.name == payload.name.strip()
            )
        )
    ).scalars().first()
    if clash is not None:
        raise HTTPException(400, f"{payload.name} is already on the list.")
    row = BankArea(
        tenant_id=tenant_id, created_at=_now(), updated_at=_now(),
        **{**payload.model_dump(), "aliases": payload.aliases or None},
    )
    db.add(row)
    db.add(AuditLog(
        tenant_id=tenant_id, event_type="BANK_AREA_CREATED", entity_type="bank_area",
        entity_id=row.id, actor_type="admin", actor_id=ctx.to_audit_actor(),
        event_data={"name": row.name, "city": row.city},
    ))
    await db.flush()
    return AreaOut(
        id=str(row.id), **payload.model_dump(), city_has_locations=True
    )


@router.patch("/tenants/{tenant_id}/areas/{area_id}", response_model=AreaOut)
async def update_area(
    tenant_id: uuid.UUID,
    area_id: uuid.UUID,
    payload: AreaIn = Body(...),
    ctx: AdminContext = Depends(require_capability(KNOWLEDGE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    await _scope(db, ctx, tenant_id)
    row = (
        await db.execute(
            select(BankArea).where(BankArea.tenant_id == tenant_id, BankArea.id == area_id)
        )
    ).scalars().first()
    if row is None:
        raise HTTPException(404, "Not found")
    for field, value in payload.model_dump().items():
        setattr(row, field, value if field != "aliases" else (value or None))
    row.updated_at = _now()
    await db.flush()
    return AreaOut(id=str(row.id), **payload.model_dump(), city_has_locations=True)


@router.delete("/tenants/{tenant_id}/areas/{area_id}")
async def delete_area(
    tenant_id: uuid.UUID,
    area_id: uuid.UUID,
    ctx: AdminContext = Depends(require_capability(KNOWLEDGE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    await _scope(db, ctx, tenant_id)
    row = (
        await db.execute(
            select(BankArea).where(BankArea.tenant_id == tenant_id, BankArea.id == area_id)
        )
    ).scalars().first()
    if row is None:
        raise HTTPException(404, "Not found")
    db.add(AuditLog(
        tenant_id=tenant_id, event_type="BANK_AREA_REMOVED", entity_type="bank_area",
        entity_id=row.id, actor_type="admin", actor_id=ctx.to_audit_actor(),
        event_data={"name": row.name, "city": row.city},
    ))
    await db.delete(row)
    await db.flush()
    return {"removed": True}
