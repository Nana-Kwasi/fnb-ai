"""Phase 1 customer features for the First National Bank app.

Dashboard, transaction search, PDF statements, beneficiary nicknames and favourites, receipts,
payment rails with the bank's published fees, card controls and replacement, and the inContact
alert threshold.

Fees follow First National Bank Ghana's Personal Pricing Guide (November 2026):
  ACH (online)              GHS 3.00
  ACH Express (online)      GHS 20.00
  RTGS (online)             GHS 30.00
  Ghana Instant Pay (GIP)   1% of the amount, capped at GHS 20.00
  Mobile money via GIP      1% of the amount, capped at GHS 20.00
  To another FNB account    free

Imported by main.py after its models and helpers exist; it uses them rather than redefining.
"""

from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import or_, select

import main as m

router = APIRouter()

# ── Payment rails ───────────────────────────────────────────────────────────────────────────

RAILS = [
    {"key": "GIP", "label": "GIP Instant Pay", "eta": "Arrives in seconds", "fee_text": "1% (max GHS 20)"},
    {"key": "MOMO", "label": "Mobile money (GIP)", "eta": "Arrives in seconds", "fee_text": "1% (max GHS 20)"},
    {"key": "ACH", "label": "ACH", "eta": "Next working day", "fee_text": "GHS 3.00"},
    {"key": "ACH_EXPRESS", "label": "ACH Express", "eta": "Same day", "fee_text": "GHS 20.00"},
    {"key": "RTGS", "label": "RTGS", "eta": "Same day, high value", "fee_text": "GHS 30.00"},
]
_RAIL_KEYS = {r["key"] for r in RAILS}
# Labels the app sent before rails existed.
_LEGACY = {"instant pay": "GIP", "same day": "ACH_EXPRESS", "standard (next working day)": "ACH"}

MOMO_PROVIDERS = ("mtn mobile money", "telecel cash", "at money", "airteltigo money", "vodafone cash")


def is_fnb(bank_name: str | None) -> bool:
    return "first national" in str(bank_name or "").lower() or str(bank_name or "").strip().upper() == "FNB"


def rail_for(payment_type: str | None, bank_name: str | None) -> str:
    """The rail a payment travels on. FNB-to-FNB is internal; mobile money defaults to MOMO."""
    if is_fnb(bank_name):
        return "FNB"
    raw = str(payment_type or "").strip()
    key = raw.upper() if raw.upper() in _RAIL_KEYS else _LEGACY.get(raw.lower())
    if key:
        return key
    if str(bank_name or "").strip().lower() in MOMO_PROVIDERS:
        return "MOMO"
    return "GIP"


def fee_for(rail: str, amount: float) -> float:
    amount = float(amount or 0)
    if rail == "FNB":
        return 0.0
    if rail in ("GIP", "MOMO"):
        return round(min(amount * 0.01, 20.0), 2)
    return {"ACH": 3.0, "ACH_EXPRESS": 20.0, "RTGS": 30.0}.get(rail, 0.0)


def rail_label(rail: str) -> str:
    if rail == "FNB":
        return "First National Bank (internal)"
    return next((r["label"] for r in RAILS if r["key"] == rail), rail)


class QuoteIn(BaseModel):
    recipient_id: str
    amount: float
    payment_type: str | None = None


@router.post("/api/payments/quote")
async def quote_payment(
    payload: QuoteIn,
    username: str = Depends(m._get_current_username),
    session=Depends(m.get_session),
):
    """What a payment will cost before the customer confirms it."""
    rcp = (await session.execute(select(m.Recipient).where(
        m.Recipient.recipient_id == payload.recipient_id, m.Recipient.username == username,
    ))).scalar_one_or_none()
    if rcp is None:
        raise HTTPException(status_code=404, detail="Recipient not found")
    rail = rail_for(payload.payment_type, rcp.bank_name)
    fee = fee_for(rail, payload.amount)
    eta = "Instant" if rail == "FNB" else next((r["eta"] for r in RAILS if r["key"] == rail), "")
    return {"rail": rail, "rail_label": rail_label(rail), "fee": fee,
            "total": round(float(payload.amount) + fee, 2), "eta": eta}


# ── Transactions: one list across all the customer's accounts ───────────────────────────────


def _tx_out(t: "m.Transaction") -> dict:
    return {
        "transaction_id": t.transaction_id,
        "account_id": t.account_id,
        "amount": float(t.amount),
        "currency": t.currency,
        "merchant": t.merchant,
        "at": t.at.isoformat() if t.at else None,
        "status": t.status,
        "type": t.type,
    }


async def _my_account_ids(session, username: str) -> list[str]:
    rows = (await session.execute(select(m.Account.account_id).where(m.Account.username == username))).all()
    return [r[0] for r in rows]


@router.get("/api/me/transactions")
async def my_transactions(
    q: str | None = Query(None, description="Search payee, reference or amount"),
    account_id: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    username: str = Depends(m._get_current_username),
    session=Depends(m.get_session),
):
    ids = await _my_account_ids(session, username)
    if account_id:
        if account_id not in ids:
            raise HTTPException(status_code=404, detail="Account not found")
        ids = [account_id]
    if not ids:
        return {"transactions": []}
    stmt = select(m.Transaction).where(m.Transaction.account_id.in_(ids))
    text = (q or "").strip()
    if text:
        like = f"%{text}%"
        conds = [m.Transaction.merchant.ilike(like), m.Transaction.transaction_id.ilike(like),
                 m.Transaction.type.ilike(like)]
        try:
            amt = float(text.replace(",", ""))
            conds += [m.Transaction.amount == amt, m.Transaction.amount == -amt]
        except ValueError:
            pass
        stmt = stmt.where(or_(*conds))
    rows = (await session.execute(stmt.order_by(m.Transaction.at.desc()).limit(limit))).scalars().all()
    return {"transactions": [_tx_out(t) for t in rows]}


# ── Dashboard ───────────────────────────────────────────────────────────────────────────────


@router.get("/api/me/dashboard")
async def dashboard(
    username: str = Depends(m._get_current_username),
    session=Depends(m.get_session),
):
    """Everything the home screen shows, in one call."""
    accounts = (await session.execute(select(m.Account).where(m.Account.username == username))).scalars().all()
    visible = [a for a in accounts if not getattr(a, "is_hidden", False)]
    ids = [a.account_id for a in accounts]
    recent = []
    if ids:
        recent = (await session.execute(
            select(m.Transaction).where(m.Transaction.account_id.in_(ids))
            .order_by(m.Transaction.at.desc()).limit(6)
        )).scalars().all()
    upcoming = (await session.execute(
        select(m.ScheduledPayment).where(
            m.ScheduledPayment.username == username,
            m.ScheduledPayment.status == "SCHEDULED",
        ).order_by(m.ScheduledPayment.run_on.asc()).limit(5)
    )).scalars().all()
    pending = (await session.execute(
        select(m.HeldPayment).where(
            m.HeldPayment.username == username, m.HeldPayment.status.in_(("HELD", "COOLING")),
        ).order_by(m.HeldPayment.created_at.desc()).limit(5)
    )).scalars().all()
    unread = (await session.execute(
        select(m.Notification.notification_id).where(
            m.Notification.username == username, m.Notification.read_at.is_(None))
    )).all()
    by_ccy: dict[str, float] = {}
    for a in visible:
        by_ccy[a.currency] = round(by_ccy.get(a.currency, 0.0) + float(a.balance), 2)
    return {
        "totals": [{"currency": c, "balance": v} for c, v in sorted(by_ccy.items())],
        "accounts": [{"account_id": a.account_id, "name": a.name, "currency": a.currency,
                      "balance": float(a.balance), "product_name": getattr(a, "product_name", None)}
                     for a in visible],
        "recent": [_tx_out(t) for t in recent],
        "upcoming": [{"scheduled_id": s.scheduled_id, "amount": float(s.amount), "currency": s.currency,
                      "run_on": s.run_on.isoformat() if s.run_on else None,
                      "to": getattr(s, "to_account_id", None) or getattr(s, "recipient_id", None)}
                     for s in upcoming],
        "pending": [{"transaction_id": h.transaction_id, "amount": float(h.amount), "currency": h.currency,
                     "status": h.status, "recipient": h.recipient_label,
                     "send_at": h.cooling_until.isoformat() if h.cooling_until else None}
                    for h in pending],
        "unread": len(unread),
    }


# ── Statements (PDF) ────────────────────────────────────────────────────────────────────────


def _month_bounds(month: str | None) -> tuple[datetime, datetime, str]:
    now = datetime.now(timezone.utc)
    if month:
        try:
            start = datetime.strptime(month, "%Y-%m").replace(tzinfo=timezone.utc)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="month must be YYYY-MM") from exc
    else:
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = (start + timedelta(days=32)).replace(day=1)
    return start, end, start.strftime("%B %Y")


@router.get("/api/statements/{account_id}")
async def statement_pdf(
    account_id: str,
    month: str | None = Query(None, description="YYYY-MM; defaults to this month"),
    username: str = Depends(m._get_current_username),
    session=Depends(m.get_session),
):
    """A month's statement as a PDF. Free in the app, as in the bank's pricing guide."""
    acc = await m._owned_account(session, username, account_id)
    user = await session.get(m.CBUser, username)
    start, end, label = _month_bounds(month)
    rows = (await session.execute(
        select(m.Transaction).where(
            m.Transaction.account_id == account_id, m.Transaction.at >= start, m.Transaction.at < end,
        ).order_by(m.Transaction.at.asc())
    )).scalars().all()
    later = (await session.execute(
        select(m.Transaction.amount).where(m.Transaction.account_id == account_id, m.Transaction.at >= end)
    )).all()
    closing = float(acc.balance) - sum(float(r[0]) for r in later)
    opening = closing - sum(float(t.amount) for t in rows)

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from reportlab.lib.styles import getSampleStyleSheet

    teal = colors.HexColor("#007D77")
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm,
                            topMargin=16 * mm, bottomMargin=16 * mm,
                            title=f"Statement {account_id} {label}")
    ss = getSampleStyleSheet()
    h = ss["Title"].clone("h", textColor=teal, alignment=0, fontSize=18)
    small = ss["Normal"].clone("s", fontSize=9, textColor=colors.HexColor("#4A6B69"))
    money = lambda v: f"{acc.currency} {v:,.2f}"  # noqa: E731
    story = [
        Paragraph("First National Bank", h),
        Paragraph(f"Account statement — {label}", ss["Heading3"]),
        Paragraph(f"{getattr(user, 'full_name', '') or username}<br/>"
                  f"{getattr(acc, 'product_name', None) or acc.name} · {account_id}", ss["Normal"]),
        Spacer(1, 6 * mm),
        Table([["Opening balance", money(opening)], ["Closing balance", money(closing)]],
              colWidths=[60 * mm, 50 * mm], hAlign="LEFT",
              style=TableStyle([("FONT", (0, 0), (-1, -1), "Helvetica", 10),
                                ("ALIGN", (1, 0), (1, -1), "RIGHT")])),
        Spacer(1, 6 * mm),
    ]
    data = [["Date", "Description", "Reference", "Amount"]]
    for t in rows:
        data.append([t.at.strftime("%d %b %Y") if t.at else "", (t.merchant or t.type or "")[:40],
                     t.transaction_id[-12:], money(float(t.amount))])
    if len(data) == 1:
        data.append(["", "No transactions this month", "", ""])
    tbl = Table(data, colWidths=[26 * mm, 80 * mm, 34 * mm, 38 * mm], repeatRows=1)
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), teal), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 9), ("FONT", (0, 1), (-1, -1), "Helvetica", 9),
        ("ALIGN", (3, 0), (3, -1), "RIGHT"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F2FAF9")]),
        ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#D5E5E3")),
    ]))
    story += [tbl, Spacer(1, 8 * mm),
              Paragraph("Generated in the First National Bank app. Statements viewed or downloaded "
                        "in the app are free. Call 0800 770 522 with any query.", small)]
    doc.build(story)
    fname = f"FNB-statement-{account_id}-{start.strftime('%Y-%m')}.pdf"
    return Response(content=buf.getvalue(), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


# ── Beneficiaries ───────────────────────────────────────────────────────────────────────────


class RecipientPatch(BaseModel):
    nickname: str | None = None
    is_favourite: bool | None = None


@router.patch("/api/recipients/{recipient_id}")
async def update_recipient(
    recipient_id: str,
    payload: RecipientPatch,
    username: str = Depends(m._get_current_username),
    session=Depends(m.get_session),
):
    """Nickname or favourite. Account details are not editable: a changed account number is a new
    beneficiary, so it gets the new-recipient checks rather than inheriting an old one's trust."""
    rcp = (await session.execute(select(m.Recipient).where(
        m.Recipient.recipient_id == recipient_id, m.Recipient.username == username,
    ))).scalar_one_or_none()
    if rcp is None:
        raise HTTPException(status_code=404, detail="Recipient not found")
    if payload.nickname is not None:
        rcp.nickname = payload.nickname.strip()[:40] or None
    if payload.is_favourite is not None:
        rcp.is_favourite = bool(payload.is_favourite)
    await session.commit()
    return {"recipient_id": rcp.recipient_id, "nickname": rcp.nickname, "is_favourite": rcp.is_favourite}


# ── Receipts ────────────────────────────────────────────────────────────────────────────────


@router.get("/api/receipts/{transaction_id}")
async def receipt(
    transaction_id: str,
    username: str = Depends(m._get_current_username),
    session=Depends(m.get_session),
):
    ids = await _my_account_ids(session, username)
    rows = (await session.execute(select(m.Transaction).where(
        m.Transaction.transaction_id == transaction_id, m.Transaction.account_id.in_(ids or [""]),
    ).order_by(m.Transaction.amount.asc()))).scalars().all()
    if not rows:
        raise HTTPException(status_code=404, detail="Transaction not found")
    main_leg = next((t for t in rows if (t.type or "") != "bank_charge"), rows[0])
    fees = [t for t in rows if (t.type or "") == "bank_charge"]
    return {
        "transaction_id": transaction_id,
        "date": main_leg.at.isoformat() if main_leg.at else None,
        "from_account": main_leg.account_id,
        "to": main_leg.merchant,
        "amount": abs(float(main_leg.amount)),
        "fee": abs(sum(float(f.amount) for f in fees)),
        "currency": main_leg.currency,
        "status": main_leg.status,
        "type": main_leg.type,
    }


# ── Card controls ───────────────────────────────────────────────────────────────────────────


class CardControlsIn(BaseModel):
    online: bool | None = None
    international: bool | None = None
    atm: bool | None = None
    contactless: bool | None = None
    daily_limit: float | None = None


def card_out(c: "m.Card") -> dict:
    return {
        "card_id": c.card_id, "last4": c.last4, "brand": c.brand, "card_type": c.card_type,
        "product_name": c.product_name, "expiry": c.expiry, "status": c.status,
        "account_id": c.account_id,
        "controls": {
            "online": c.online_enabled is not False, "international": bool(c.international_enabled),
            "atm": c.atm_enabled is not False, "contactless": c.contactless_enabled is not False,
            "daily_limit": float(c.daily_limit) if c.daily_limit is not None else None,
        },
    }


@router.patch("/api/cards/{card_id}/controls")
async def card_controls(
    card_id: str,
    payload: CardControlsIn,
    username: str = Depends(m._get_current_username),
    session=Depends(m.get_session),
):
    card = (await session.execute(select(m.Card).where(
        m.Card.card_id == card_id, m.Card.username == username))).scalar_one_or_none()
    if card is None:
        raise HTTPException(status_code=404, detail="Card not found")
    if card.status == "CANCELLED":
        raise HTTPException(status_code=409, detail="This card is cancelled and cannot be changed")
    for field, col in (("online", "online_enabled"), ("international", "international_enabled"),
                       ("atm", "atm_enabled"), ("contactless", "contactless_enabled")):
        v = getattr(payload, field)
        if v is not None:
            setattr(card, col, bool(v))
    if payload.daily_limit is not None:
        if payload.daily_limit < 0:
            raise HTTPException(status_code=422, detail="Limit cannot be negative")
        card.daily_limit = payload.daily_limit or None
    await m._notify(session, username, title="Card settings changed",
                    body=f"Settings for your card ending {card.last4} were updated.",
                    category="Security", kind="security")
    await session.commit()
    return card_out(card)


@router.post("/api/cards/{card_id}/replace")
async def replace_card(
    card_id: str,
    username: str = Depends(m._get_current_username),
    session=Depends(m.get_session),
):
    """Lost, stolen or damaged: the old card is cancelled for good and a new one is ordered."""
    import random
    import uuid as _uuid

    card = (await session.execute(select(m.Card).where(
        m.Card.card_id == card_id, m.Card.username == username))).scalar_one_or_none()
    if card is None:
        raise HTTPException(status_code=404, detail="Card not found")
    card.status = "CANCELLED"
    exp = (datetime.now(timezone.utc) + timedelta(days=365 * 4)).strftime("%m/%y")
    new = m.Card(card_id=f"card-{_uuid.uuid4().hex[:10]}", username=username, account_id=card.account_id,
                 last4=f"{random.randint(0, 9999):04d}", brand=card.brand, card_type=card.card_type,
                 product_name=card.product_name, expiry=exp, status="ORDERED")
    session.add(new)
    await m._notify(session, username, title="Replacement card ordered",
                    body=f"Your card ending {card.last4} is cancelled. A new card ending {new.last4} "
                         "is on its way — collect it at your branch.",
                    category="Security", kind="security")
    await session.commit()
    return {"cancelled": card.card_id, "new_card": card_out(new)}


# ── inContact alert threshold ───────────────────────────────────────────────────────────────


class AlertsIn(BaseModel):
    incontact_threshold: float | None = None


@router.get("/api/me/alerts")
async def get_alerts(username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    user = await session.get(m.CBUser, username)
    v = getattr(user, "incontact_threshold", None)
    return {"incontact_threshold": float(v) if v is not None else 0.0}


@router.put("/api/me/alerts")
async def set_alerts(payload: AlertsIn, username: str = Depends(m._get_current_username),
                     session=Depends(m.get_session)):
    """inContact: only transactions at or above this amount send an alert (security alerts always do)."""
    v = payload.incontact_threshold
    if v is not None and v < 0:
        raise HTTPException(status_code=422, detail="Threshold cannot be negative")
    user = await session.get(m.CBUser, username)
    user.incontact_threshold = v or None
    await session.commit()
    return {"incontact_threshold": float(v or 0)}
