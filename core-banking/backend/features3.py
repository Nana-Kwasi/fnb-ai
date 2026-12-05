"""Phase 3 customer features: spending insights, cash rewards, insurance, service requests and
disputes, notification preferences.

Cash rewards follow First National Bank Ghana's Personal Pricing Guide (November 2026): card
purchases earn 0.3% back, or 1% in a month when the customer deposits at least the threshold
for their account (Gold GHS 1,500, Platinum GHS 7,000, Private Client GHS 25,000).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import JSON, DateTime, String, Text, select
from sqlalchemy.orm import Mapped, mapped_column

import main as m

router = APIRouter()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _month(month: str | None) -> tuple[datetime, datetime, str]:
    if month:
        try:
            start = datetime.strptime(month, "%Y-%m").replace(tzinfo=timezone.utc)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="month must be YYYY-MM") from exc
    else:
        start = _now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return start, (start + timedelta(days=32)).replace(day=1), start.strftime("%Y-%m")


async def _my_ids(session, username: str, currency: str | None = "GHS") -> list[str]:
    stmt = select(m.Account.account_id).where(m.Account.username == username)
    if currency:
        stmt = stmt.where(m.Account.currency == currency)
    return [r[0] for r in (await session.execute(stmt)).all()]


# ── Spending insights ───────────────────────────────────────────────────────────────────────

#: (category, keywords matched against the payee/description). First match wins.
CATEGORIES = [
    ("Airtime & data", ("airtime", "data ")),
    ("Food & groceries", ("shoprite", "melcom", "kfc", "restaurant", "food", "market", "pizza", "chicken")),
    ("Transport", ("uber", "bolt", "yango", "fuel", "shell", "goil", "total", "trotro")),
    ("Utilities", ("ecg", "electric", "water", "gwcl", "dstv", "gotv")),
    ("Shopping", ("jumia", "mall", "store", "shop", "boutique")),
    ("Health", ("pharmacy", "hospital", "clinic")),
    ("Education", ("school", "fees", "university", "college")),
    ("Bank charges", ("fee", "bank charge")),
]
#: Movements that are not spending: money moving between the customer's own pots.
NOT_SPENDING = {"transfer_debit", "transfer_credit", "transfer_in", "fx_out", "fx_in", "investment",
                "investment_return"}


def categorise(t) -> str:
    text = f"{t.merchant or ''} {t.type or ''}".lower()
    if (t.type or "") == "bank_charge":
        return "Bank charges"
    if (t.type or "") == "prepaid":
        return "Airtime & data"
    for name, words in CATEGORIES:
        if any(w in text for w in words):
            return name
    if (t.type or "") in ("payment_out", "scheduled_out"):
        return "Transfers to others"
    return "Other"


async def _month_summary(session, username: str, start, end) -> dict:
    ids = await _my_ids(session, username)
    rows = (await session.execute(select(m.Transaction).where(
        m.Transaction.account_id.in_(ids or [""]), m.Transaction.at >= start, m.Transaction.at < end,
    ))).scalars().all()
    spent, received, cats = 0.0, 0.0, {}
    for t in rows:
        amt = float(t.amount)
        if (t.type or "") in NOT_SPENDING:
            continue
        if amt < 0:
            spent += -amt
            c = categorise(t)
            cats[c] = round(cats.get(c, 0.0) + -amt, 2)
        else:
            received += amt
    return {"spent": round(spent, 2), "received": round(received, 2), "categories": cats, "count": len(rows)}


@router.get("/api/me/spending")
async def spending(month: str | None = Query(None), username: str = Depends(m._get_current_username),
                   session=Depends(m.get_session)):
    """Cedi spending by category for a month, against the month before."""
    start, end, label = _month(month)
    prev_start = (start - timedelta(days=1)).replace(day=1)
    cur = await _month_summary(session, username, start, end)
    prev = await _month_summary(session, username, prev_start, start)
    cats = sorted(cur["categories"].items(), key=lambda kv: -kv[1])
    change = None
    if prev["spent"]:
        change = round((cur["spent"] - prev["spent"]) / prev["spent"] * 100, 1)
    return {
        "month": label, "currency": "GHS", "spent": cur["spent"], "received": cur["received"],
        "net": round(cur["received"] - cur["spent"], 2),
        "categories": [{"name": n, "amount": a,
                        "share": round(a / cur["spent"] * 100, 1) if cur["spent"] else 0} for n, a in cats],
        "previous": {"month": prev_start.strftime("%Y-%m"), "spent": prev["spent"], "received": prev["received"]},
        "change_pct": change,
        "top_category": cats[0][0] if cats else None,
    }


# ── Cash rewards ────────────────────────────────────────────────────────────────────────────

TIERS = [("private", "Private Client", 25000.0), ("platinum", "Platinum", 7000.0),
         ("gold", "Gold", 1500.0), ("smart", "Smart", 1500.0)]
CARD_TYPES = {"payment"}  # card purchases (POS / online) from the card rail


def _tier(accounts) -> tuple[str, float]:
    names = " ".join(f"{getattr(a, 'product_name', '') or ''} {a.name or ''}".lower() for a in accounts)
    for key, label, threshold in TIERS:
        if key in names:
            return label, threshold
    return "Gold", 1500.0


@router.get("/api/me/rewards")
async def rewards(month: str | None = Query(None), username: str = Depends(m._get_current_username),
                  session=Depends(m.get_session)):
    start, end, label = _month(month)
    accounts = (await session.execute(select(m.Account).where(m.Account.username == username))).scalars().all()
    ids = [a.account_id for a in accounts if a.currency == "GHS"]
    rows = (await session.execute(select(m.Transaction).where(
        m.Transaction.account_id.in_(ids or [""]), m.Transaction.at >= start, m.Transaction.at < end,
    ))).scalars().all()
    card_spend = sum(-float(t.amount) for t in rows if (t.type or "") in CARD_TYPES and float(t.amount) < 0)
    deposits = sum(float(t.amount) for t in rows if (t.type or "") == "deposit" and float(t.amount) > 0)
    tier, threshold = _tier(accounts)
    rate = 1.0 if deposits >= threshold else 0.3
    return {
        "month": label, "tier": tier, "card_spend": round(card_spend, 2), "deposits": round(deposits, 2),
        "threshold": threshold, "rate_pct": rate, "earned": round(card_spend * rate / 100, 2),
        "to_next_rate": round(max(0.0, threshold - deposits), 2) if rate < 1 else 0.0,
        "how": f"Swipe your First National Bank Visa debit card instead of carrying cash. Deposit "
               f"GHS {threshold:,.0f} or more in a month to earn 1% back instead of 0.3%.",
    }


# ── Insurance ───────────────────────────────────────────────────────────────────────────────

INSURANCE = [
    {"key": "travel", "name": "Travel insurance",
     "summary": "Medical emergencies, lost luggage and cancelled trips while you travel."},
    {"key": "home", "name": "Home insurance",
     "summary": "Protects your home and what's in it against fire, theft and damage."},
    {"key": "motor", "name": "Motor insurance",
     "summary": "Comprehensive or third-party cover for your vehicle."},
    {"key": "credit_life", "name": "Credit life cover",
     "summary": "Settles your loan if the unexpected happens, so your family is not left with it."},
]


@router.get("/api/insurance/products")
async def insurance_products():
    return {"products": INSURANCE,
            "note": "Bancassurance through First National Bank's insurance partners. Ask for a call "
                    "back and an adviser will quote you."}


# ── Service requests and disputes ───────────────────────────────────────────────────────────

class ServiceRequest(m.Base):
    __tablename__ = "cb_service_requests"

    request_id: Mapped[str] = mapped_column(String, primary_key=True)
    reference: Mapped[str] = mapped_column(String, index=True)
    username: Mapped[str] = mapped_column(String, index=True)
    kind: Mapped[str] = mapped_column(String)
    transaction_id: Mapped[str | None] = mapped_column(String, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # OPEN | IN_PROGRESS | RESOLVED
    status: Mapped[str] = mapped_column(String, default="OPEN")
    updates: Mapped[list | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


KINDS = {
    "unauthorised": ("I didn't make this transaction", True),
    "failed": ("Payment failed but money left my account", True),
    "wrong_amount": ("Charged the wrong amount", True),
    "duplicate": ("Charged twice", True),
    "card": ("Problem with my card", False),
    "complaint": ("Complaint", False),
    "callback": ("Request a call back", False),
    "insurance": ("Insurance quote", False),
    "other": ("Something else", False),
}


def _req_out(r: ServiceRequest) -> dict:
    return {"request_id": r.request_id, "reference": r.reference, "kind": r.kind,
            "title": KINDS.get(r.kind, (r.kind, False))[0], "transaction_id": r.transaction_id,
            "description": r.description, "status": r.status, "updates": r.updates or [],
            "created_at": r.created_at.isoformat()}


@router.get("/api/service-requests")
async def list_requests(username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    rows = (await session.execute(select(ServiceRequest).where(ServiceRequest.username == username)
                                  .order_by(ServiceRequest.created_at.desc()).limit(30))).scalars().all()
    return {"kinds": [{"kind": k, "title": t, "needs_transaction": n} for k, (t, n) in KINDS.items()],
            "requests": [_req_out(r) for r in rows]}


class RequestIn(BaseModel):
    kind: str
    transaction_id: str | None = None
    description: str | None = None


async def _report_unauthorised(transaction_id: str, username: str) -> bool:
    """Tell the fraud platform the customer did not make this. It opens a case and locks the
    account so nothing else can leave it until the bank verifies the customer."""
    if not m.BANKAI_API_KEY:
        return False
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.post(f"{m.BANKAI_API_URL}/fraud/outcomes/customer-report",
                                  json={"external_tx_id": transaction_id, "reported_by": username,
                                        "notes": "Reported in the app as not made by the customer"},
                                  headers={"X-API-Key": m.BANKAI_API_KEY})
        return r.status_code < 300
    except Exception:  # noqa: BLE001
        return False


@router.post("/api/service-requests")
async def create_request(payload: RequestIn, username: str = Depends(m._get_current_username),
                         session=Depends(m.get_session)):
    if payload.kind not in KINDS:
        raise HTTPException(status_code=422, detail="Unknown request type")
    title, needs_tx = KINDS[payload.kind]
    if needs_tx:
        if not payload.transaction_id:
            raise HTTPException(status_code=422, detail="Choose the transaction this is about")
        ids = await _my_ids(session, username, currency=None)
        found = (await session.execute(select(m.Transaction.id).where(
            m.Transaction.transaction_id == payload.transaction_id,
            m.Transaction.account_id.in_(ids or [""])).limit(1))).first()
        if found is None:
            raise HTTPException(status_code=404, detail="Transaction not found")
    ref = f"SR-{uuid.uuid4().hex[:6].upper()}"
    first = "We've received your request and will update you here."
    flagged = False
    if payload.kind == "unauthorised":
        flagged = await _report_unauthorised(payload.transaction_id, username)
        if flagged:
            first = ("Our fraud team has your report. To protect you, payments from your account are "
                     "locked until we confirm it's you — we'll call you.")
    row = ServiceRequest(request_id=f"srq-{uuid.uuid4().hex[:10]}", reference=ref, username=username,
                         kind=payload.kind, transaction_id=payload.transaction_id,
                         description=(payload.description or "")[:1000] or None,
                         status="OPEN", updates=[{"at": _now().isoformat(), "text": first}],
                         created_at=_now())
    session.add(row)
    await m._notify(session, username, title=f"{title} — {ref}", body=first,
                    category="Security" if payload.kind == "unauthorised" else "Accounts",
                    kind="security" if payload.kind == "unauthorised" else "account")
    await session.commit()
    return {**_req_out(row), "fraud_reported": flagged}


# ── Notification preferences ────────────────────────────────────────────────────────────────

PREF_DEFAULTS = {
    "categories": {"Transactions": True, "Scheduled": True, "Accounts": True, "Cards": True,
                   "Offers": False, "Security": True},
    "channels": {"push": True, "sms": True, "email": True},
}


def prefs_of(user) -> dict:
    stored = getattr(user, "notification_prefs", None) or {}
    out = {"categories": dict(PREF_DEFAULTS["categories"]), "channels": dict(PREF_DEFAULTS["channels"])}
    out["categories"].update(stored.get("categories") or {})
    out["channels"].update(stored.get("channels") or {})
    out["categories"]["Security"] = True  # never switchable
    # SMS and email are how the bank reaches a customer when the app can't — always on.
    out["channels"]["sms"] = True
    out["channels"]["email"] = True
    return out


@router.get("/api/me/notification-preferences")
async def get_prefs(username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    return {**prefs_of(await session.get(m.CBUser, username)),
            "locked": ["Security", "sms", "email"],
            "note": "Security alerts — codes, locks and cancellations — are always sent."}


class PrefsIn(BaseModel):
    categories: dict[str, bool] | None = None
    channels: dict[str, bool] | None = None


@router.put("/api/me/notification-preferences")
async def set_prefs(payload: PrefsIn, username: str = Depends(m._get_current_username),
                    session=Depends(m.get_session)):
    user = await session.get(m.CBUser, username)
    cur = prefs_of(user)
    for k, v in (payload.categories or {}).items():
        if k in cur["categories"] and k != "Security":
            cur["categories"][k] = bool(v)
    for k, v in (payload.channels or {}).items():
        if k in cur["channels"] and k not in ("sms", "email"):
            cur["channels"][k] = bool(v)
    user.notification_prefs = cur
    await session.commit()
    return cur
