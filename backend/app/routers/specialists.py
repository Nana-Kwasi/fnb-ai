"""Admin API for the product directory: who at the bank handles what.

The product list is not a constant in this file, and it is no longer the raw intent list
either. It comes from ``product_catalogue``, which names each product the way the bank's own
published material names it and records which assistant intents reach it — so an administrator
staffing "Home loans" is staffing the exact product a customer was just read back, rather than
an internal id called MORTGAGE that appeared on no customer-facing list. See that module for
why the two vocabularies had to be reconciled rather than picked between.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import List

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select, text as sa_text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.permissions import CARE_MANAGE, CARE_VIEW
from app.auth.platform_deps import AdminContext, ensure_tenant_access, require_capability
from app.database import get_db
from app.models import AuditLog
from app.models.product_specialist import AdvisorBooking, ProductSpecialist
from app.services import product_catalogue

router = APIRouter()


class SpecialistIn(BaseModel):
    product_key: str = Field(min_length=2, max_length=64)
    full_name: str = Field(min_length=2, max_length=160)
    email: EmailStr
    job_title: str | None = Field(default=None, max_length=160)
    phone: str | None = Field(default=None, max_length=40)
    office_location: str | None = Field(default=None, max_length=240)
    priority: int = Field(default=100, ge=1, le=999)
    is_active: bool = True


class SpecialistOut(BaseModel):
    """Deliberately NOT inheriting SpecialistIn's strict EmailStr.

    Validating an address on the way IN is right — it stops a typo being saved. Validating on
    the way OUT means one unusual row anywhere in the table returns a 500 for the whole list
    and the screen goes blank. Seen immediately: a seeded `@…​.test` address (a reserved TLD)
    took down the entire directory endpoint. Reads are permissive; writes are strict.
    """

    id: str
    product_key: str
    product_label: str
    full_name: str
    email: str
    job_title: str | None = None
    phone: str | None = None
    office_location: str | None = None
    priority: int = 100
    is_active: bool = True


class BookingOut(BaseModel):
    reference: str
    product_key: str
    product_label: str
    customer_external_id: str
    customer_name: str | None
    specialist_name: str | None
    preferred_at_text: str | None
    meeting_mode: str
    status: str
    delivery_detail: str | None
    created_at: datetime


async def _scope(db: AsyncSession, ctx: AdminContext, tenant_id: uuid.UUID) -> None:
    """Authorise, then bind the connection to the tenant.

    Both halves matter: product_specialists is RLS-FORCED and Depends(get_db) runs as the
    NOBYPASSRLS app role, so without the set_config every query returns nothing and an empty
    directory looks exactly like a bank that has not filled one in.
    """
    await ensure_tenant_access(db, ctx, tenant_id)
    await db.execute(
        sa_text("SELECT set_config('app.tenant_id', :tid, true)"), {"tid": str(tenant_id)}
    )


async def _label_for(db: AsyncSession, tenant_id: uuid.UUID, key: str) -> str:
    return await product_catalogue.label_for(db, tenant_id, key)


@router.get("/tenants/{tenant_id}/products")
async def products(
    tenant_id: uuid.UUID,
    ctx: AdminContext = Depends(require_capability(CARE_VIEW)),
    db: AsyncSession = Depends(get_db),
):
    """The bank's products, named as customers see them, and whether anyone owns each.

    Two flags carry the whole screen:

      * `staffed: false` — the assistant can answer about this and has nobody to hand it to.
      * `routable: false` — the bank publishes this product but the assistant cannot recognise
        a question about it, so no booking will ever be offered no matter who is assigned.
        Staffing one of these is wasted effort until the assistant is trained on it, and that
        used to be invisible because the screen only ever listed things it *could* route.
    """
    await _scope(db, ctx, tenant_id)
    owned = {
        r[0]
        for r in (
            await db.execute(
                select(ProductSpecialist.product_key).where(
                    ProductSpecialist.tenant_id == tenant_id,
                    ProductSpecialist.is_active.is_(True),
                )
            )
        ).all()
    }
    products = await product_catalogue.catalogue(db, tenant_id)
    out = []
    for p in products:
        d = p.as_dict()
        # A directory row saved before the catalogue existed stores an intent id rather than a
        # product key. It still belongs to this product, and reading it as unstaffed would show
        # an empty directory to a bank that had already filled one in.
        d["staffed"] = p.key in owned or any(i in owned for i in p.intents)
        out.append(d)
    return {"products": out}


@router.get("/tenants/{tenant_id}/specialists", response_model=List[SpecialistOut])
async def list_specialists(
    tenant_id: uuid.UUID,
    ctx: AdminContext = Depends(require_capability(CARE_VIEW)),
    db: AsyncSession = Depends(get_db),
):
    await _scope(db, ctx, tenant_id)
    rows = (
        await db.execute(
            select(ProductSpecialist)
            .where(ProductSpecialist.tenant_id == tenant_id)
            .order_by(ProductSpecialist.product_key, ProductSpecialist.priority)
        )
    ).scalars().all()
    return [
        SpecialistOut(
            id=str(r.id), product_key=r.product_key, product_label=await _label_for(db, tenant_id, r.product_key),
            full_name=r.full_name, email=r.email, job_title=r.job_title, phone=r.phone,
            office_location=r.office_location, priority=r.priority, is_active=r.is_active,
        )
        for r in rows
    ]


@router.post("/tenants/{tenant_id}/specialists", response_model=SpecialistOut)
async def create_specialist(
    tenant_id: uuid.UUID,
    payload: SpecialistIn = Body(...),
    ctx: AdminContext = Depends(require_capability(CARE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    await _scope(db, ctx, tenant_id)
    key = payload.product_key.strip().upper()
    known = {p.key for p in await product_catalogue.catalogue(db, tenant_id)}
    if key not in known:
        raise HTTPException(
            status_code=400,
            detail=(
                f"{key} is not one of this bank's products. It must be something the assistant "
                f"can recognise or the bank has published, or a customer could never reach "
                f"this person."
            ),
        )
    row = ProductSpecialist(
        tenant_id=tenant_id, product_key=key, full_name=payload.full_name.strip(),
        email=str(payload.email).strip().lower(), job_title=payload.job_title,
        phone=payload.phone, office_location=payload.office_location,
        priority=payload.priority, is_active=payload.is_active,
    )
    db.add(row)
    db.add(AuditLog(
        tenant_id=tenant_id, event_type="PRODUCT_SPECIALIST_CREATED",
        entity_type="product_specialist", entity_id=row.id,
        actor_type="admin", actor_id=ctx.to_audit_actor(),
        event_data={"product_key": key, "email": row.email, "name": row.full_name},
    ))
    await db.flush()
    return SpecialistOut(
        id=str(row.id), product_key=row.product_key, product_label=await _label_for(db, tenant_id, row.product_key),
        full_name=row.full_name, email=row.email, job_title=row.job_title, phone=row.phone,
        office_location=row.office_location, priority=row.priority, is_active=row.is_active,
    )


@router.patch("/tenants/{tenant_id}/specialists/{specialist_id}", response_model=SpecialistOut)
async def update_specialist(
    tenant_id: uuid.UUID,
    specialist_id: uuid.UUID,
    payload: SpecialistIn = Body(...),
    ctx: AdminContext = Depends(require_capability(CARE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    await _scope(db, ctx, tenant_id)
    row = (
        await db.execute(
            select(ProductSpecialist).where(
                ProductSpecialist.tenant_id == tenant_id,
                ProductSpecialist.id == specialist_id,
            )
        )
    ).scalars().first()
    if row is None:
        raise HTTPException(status_code=404, detail="Not found")
    row.product_key = payload.product_key.strip().upper()
    row.full_name = payload.full_name.strip()
    row.email = str(payload.email).strip().lower()
    row.job_title = payload.job_title
    row.phone = payload.phone
    row.office_location = payload.office_location
    row.priority = payload.priority
    row.is_active = payload.is_active
    row.updated_at = datetime.now(timezone.utc)
    await db.flush()
    return SpecialistOut(
        id=str(row.id), product_key=row.product_key, product_label=await _label_for(db, tenant_id, row.product_key),
        full_name=row.full_name, email=row.email, job_title=row.job_title, phone=row.phone,
        office_location=row.office_location, priority=row.priority, is_active=row.is_active,
    )


@router.delete("/tenants/{tenant_id}/specialists/{specialist_id}")
async def delete_specialist(
    tenant_id: uuid.UUID,
    specialist_id: uuid.UUID,
    ctx: AdminContext = Depends(require_capability(CARE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """Remove someone from the directory.

    Their past bookings survive — the foreign key is ON DELETE SET NULL and the name and email
    were copied onto each booking when it was made. A person leaving must not erase the record
    of appointments customers were told about.
    """
    await _scope(db, ctx, tenant_id)
    row = (
        await db.execute(
            select(ProductSpecialist).where(
                ProductSpecialist.tenant_id == tenant_id,
                ProductSpecialist.id == specialist_id,
            )
        )
    ).scalars().first()
    if row is None:
        raise HTTPException(status_code=404, detail="Not found")
    db.add(AuditLog(
        tenant_id=tenant_id, event_type="PRODUCT_SPECIALIST_REMOVED",
        entity_type="product_specialist", entity_id=row.id,
        actor_type="admin", actor_id=ctx.to_audit_actor(),
        event_data={"product_key": row.product_key, "name": row.full_name},
    ))
    await db.delete(row)
    await db.flush()
    return {"removed": True}


@router.get("/tenants/{tenant_id}/bookings", response_model=List[BookingOut])
async def list_bookings(
    tenant_id: uuid.UUID,
    limit: int = 100,
    ctx: AdminContext = Depends(require_capability(CARE_VIEW)),
    db: AsyncSession = Depends(get_db),
):
    """What the assistant has booked. Newest first.

    Worth watching for `status: failed` — that is a customer who was told someone would call
    and nobody was actually notified.
    """
    await _scope(db, ctx, tenant_id)
    rows = (
        await db.execute(
            select(AdvisorBooking)
            .where(AdvisorBooking.tenant_id == tenant_id)
            .order_by(AdvisorBooking.created_at.desc())
            .limit(min(limit, 300))
        )
    ).scalars().all()
    return [
        BookingOut(
            reference=r.reference_code, product_key=r.product_key,
            product_label=await _label_for(db, tenant_id, r.product_key),
            customer_external_id=r.customer_external_id, customer_name=r.customer_name,
            specialist_name=r.specialist_name, preferred_at_text=r.preferred_at_text,
            meeting_mode=r.meeting_mode, status=r.status,
            delivery_detail=r.delivery_detail, created_at=r.created_at,
        )
        for r in rows
    ]
