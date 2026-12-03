"""Endpoints the customer app calls directly: loans and the branch / ATM finder.

Both read the same bank data the customer-care assistant uses and the bank maintains in the
admin console (Products & places), so the app, the chat and the console never disagree about a
rate or an address.

Authenticated like the chat: the bank's API key plus the customer's signed app token.
"""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.database import get_db
from app.middleware.auth import resolve_tenant
from app.middleware.end_user_auth import resolve_end_user
from app.models import TenantBank
from app.models.customer import Customer
from app.services import loan_service, locations

router = APIRouter()


def _f(v) -> float | None:
    return None if v is None else float(v)


async def _customer(db, bank: TenantBank, external_id: str) -> Customer | None:
    return (await db.execute(select(Customer).where(
        Customer.tenant_id == bank.id, Customer.external_id == external_id))).scalars().first()


# ── Branches, ATMs and agents ───────────────────────────────────────────────────────────────


@router.get("/locations")
async def find_locations(
    kind: str | None = Query(None, description="branch | atm | agent"),
    lat: float | None = None,
    lon: float | None = None,
    q: str | None = Query(None, description="Town, area or name"),
    bank: TenantBank = Depends(resolve_tenant),
    _customer_id: str = Depends(resolve_end_user),
    db=Depends(get_db),
):
    """Nearest first when the phone's location is given."""
    rows = await locations.search(
        db, tenant_id=bank.id, kind=(kind or None), place=(q or None), lat=lat, lon=lon,
    )
    out = []
    for item in rows:
        r = item["row"]
        out.append({
            "id": str(r.id), "kind": r.kind, "name": r.name, "address": r.address, "city": r.city,
            "region": r.region, "latitude": _f(r.latitude), "longitude": _f(r.longitude),
            "services": list(r.services or []), "opening_hours": r.opening_hours,
            "phone": r.phone, "is_24h": bool(getattr(r, "is_24h", False)),
            "distance_km": None if item["distance_km"] is None else round(float(item["distance_km"]), 2),
        })
    return {"locations": out}


# ── Loans ───────────────────────────────────────────────────────────────────────────────────


def _product_out(p) -> dict:
    return {
        "product_key": p.product_key, "name": p.name, "summary": p.summary, "currency": p.currency,
        "min_amount": _f(p.min_amount), "max_amount": _f(p.max_amount),
        "min_term_months": p.min_term_months, "max_term_months": p.max_term_months,
        "annual_rate_pct": _f(p.annual_rate_pct), "arrangement_fee_pct": _f(p.arrangement_fee_pct),
        "requirements": p.requirements or {},
    }


@router.get("/loan-products")
async def loan_products(
    bank: TenantBank = Depends(resolve_tenant),
    _customer_id: str = Depends(resolve_end_user),
    db=Depends(get_db),
):
    return {"products": [_product_out(p) for p in await loan_service.list_products(db, bank.id)]}


class LoanQuoteIn(BaseModel):
    product_key: str
    amount: float = Field(..., gt=0)
    term_months: int | None = Field(None, gt=0, le=360)


async def _check(db, bank, customer_id: str, payload: LoanQuoteIn):
    product = next((p for p in await loan_service.list_products(db, bank.id)
                    if p.product_key == payload.product_key), None)
    if product is None:
        raise HTTPException(status_code=404, detail="Loan product not found")
    cust = await _customer(db, bank, customer_id)
    check = await loan_service.pre_check(
        db, bank=bank, customer=cust, product=product,
        amount=Decimal(str(payload.amount)), term_months=payload.term_months,
    )
    return cust, check


def _check_out(check) -> dict:
    monthly = _f(check.monthly)
    return {
        "product_key": check.product.product_key, "product_name": check.product.name,
        "amount": _f(check.amount), "term_months": check.term_months,
        "annual_rate_pct": _f(check.product.annual_rate_pct), "monthly": monthly,
        "total_interest": _f(loan_service.total_cost(check.monthly, check.term_months or 0, check.amount))
        if monthly is not None and check.term_months else None,
        "fee": _f(check.fee), "passed": check.passed, "failed": check.failed,
        "unchecked": check.unchecked,
    }


@router.post("/loans/quote")
async def loan_quote(
    payload: LoanQuoteIn,
    bank: TenantBank = Depends(resolve_tenant),
    customer_id: str = Depends(resolve_end_user),
    db=Depends(get_db),
):
    """Monthly repayment and what the bank's criteria say, before applying."""
    _, check = await _check(db, bank, customer_id, payload)
    return _check_out(check)


@router.post("/loans/apply")
async def loan_apply(
    payload: LoanQuoteIn,
    bank: TenantBank = Depends(resolve_tenant),
    customer_id: str = Depends(resolve_end_user),
    db=Depends(get_db),
):
    """Submit an application. A pre-check, not a decision: the bank's credit team decides."""
    cust, check = await _check(db, bank, customer_id, payload)
    if check.failed:
        raise HTTPException(status_code=422, detail={"code": "NOT_ELIGIBLE", "reasons": check.failed})
    row = await loan_service.create_application(
        db, bank=bank, customer=cust, customer_external_id=customer_id, check=check,
    )
    await db.commit()
    return {"reference": row.reference_code, "status": row.status, **_check_out(check)}


@router.get("/loans/applications")
async def loan_applications(
    bank: TenantBank = Depends(resolve_tenant),
    customer_id: str = Depends(resolve_end_user),
    db=Depends(get_db),
):
    rows = await loan_service.applications_for(db, bank.id, customer_id, limit=20)
    return {"applications": [{
        "reference": r.reference_code, "product_name": r.product_name, "amount": _f(r.amount),
        "currency": r.currency, "term_months": r.term_months, "monthly": _f(r.estimated_monthly),
        "status": r.status, "created_at": r.created_at.isoformat() if r.created_at else None,
    } for r in rows]}
