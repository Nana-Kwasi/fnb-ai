"""Phase 2 customer features: airtime & data, foreign currency, save & invest, letters.

Products and fees follow First National Bank Ghana's Personal Pricing Guide (November 2026):
  * Prepaid airtime and data for MTN, Telecel and AT — free through the app.
  * Foreign currency accounts in USD, GBP and EUR (minimum opening deposit 500 in the currency).
  * Fixed Deposit, Flexi-Fixed, 32-Day Interest Plus, 7-Day Notice and Call Deposit.
  * Letters: account confirmation GHS 50, confirmation to auditors GHS 200, introductory letter
    supporting a Visa application GHS 150.

Exchange rates, deposit rates and data-bundle prices are not published in the guide. The values
here are INDICATIVE placeholders, labelled as such in every response; the bank's treasury and
product feeds replace them in a real integration.
"""

from __future__ import annotations

import io
import re
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, Numeric, String, select
from sqlalchemy.orm import Mapped, mapped_column

import main as m

router = APIRouter()
INDICATIVE = "Indicative — live rates come from the bank's treasury feed."


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


# ── Airtime & data ──────────────────────────────────────────────────────────────────────────

NETWORKS = {
    "MTN": {"name": "MTN", "prefixes": ("024", "054", "055", "059", "025", "053")},
    "TELECEL": {"name": "Telecel", "prefixes": ("020", "050")},
    "AT": {"name": "AT", "prefixes": ("026", "056", "027", "057")},
}

# Products per network and category, the way the bank's prepaid menu lists them.
PREPAID_CATEGORIES = [("DATA", "Data Bundle"), ("SOCIAL", "Social Bundle"), ("VIDEO", "Video Bundle"), ("AIRTIME", "Airtime")]
PREPAID = {
    "MTN": {
        "DATA": [("MTN-D20", "1.39 GB", 20.0), ("MTN-D10", "837.55 MB", 10.0), ("MTN-D3", "406.89 MB", 3.0),
                 ("MTN-D1", "41.46 MB", 1.0), ("MTN-D05", "20.73 MB", 0.5)],
        "SOCIAL": [("MTN-S3", "WhatsApp + Facebook · 1 day", 3.0), ("MTN-S10", "Social pack · 7 days", 10.0),
                   ("MTN-S25", "Social pack · 30 days", 25.0)],
        "VIDEO": [("MTN-V5", "YouTube 1 GB · 1 day", 5.0), ("MTN-V20", "YouTube 5 GB · 7 days", 20.0),
                  ("MTN-V50", "YouTube 15 GB · 30 days", 50.0)],
    },
    "TELECEL": {
        "DATA": [("TEL-D20", "1.5 GB", 20.0), ("TEL-D10", "750 MB", 10.0), ("TEL-D5", "350 MB", 5.0), ("TEL-D1", "40 MB", 1.0)],
        "SOCIAL": [("TEL-S5", "Social pack · 3 days", 5.0), ("TEL-S20", "Social pack · 30 days", 20.0)],
        "VIDEO": [("TEL-V10", "Video 2 GB · 7 days", 10.0), ("TEL-V40", "Video 12 GB · 30 days", 40.0)],
    },
    "AT": {
        "DATA": [("AT-D20", "2 GB", 20.0), ("AT-D10", "900 MB", 10.0), ("AT-D5", "400 MB", 5.0), ("AT-D1", "45 MB", 1.0)],
        "SOCIAL": [("AT-S5", "Social pack · 7 days", 5.0), ("AT-S15", "Social pack · 30 days", 15.0)],
        "VIDEO": [("AT-V10", "Video 3 GB · 7 days", 10.0), ("AT-V30", "Video 10 GB · 30 days", 30.0)],
    },
}
# Kept for older clients: plain data bundles.
BUNDLES = {net: cats["DATA"] for net, cats in PREPAID.items()}


def _local_number(phone: str) -> str:
    d = re.sub(r"\D", "", phone or "")
    if d.startswith("233") and len(d) == 12:
        d = "0" + d[3:]
    if len(d) == 9:
        d = "0" + d
    return d


def network_of(phone: str) -> str | None:
    d = _local_number(phone)
    return next((k for k, v in NETWORKS.items() if d[:3] in v["prefixes"]), None) if len(d) == 10 else None


@router.get("/api/prepaid/catalogue")
async def prepaid_catalogue(username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    user = await session.get(m.CBUser, username)
    mine = _local_number(getattr(user, "phone", "") or "")
    return {
        "networks": [{"key": k, "name": v["name"]} for k, v in NETWORKS.items()],
        "categories": [{"key": k, "label": l} for k, l in PREPAID_CATEGORIES],
        "products": {net: {cat: [{"code": c, "label": l, "price": p} for c, l, p in items] for cat, items in cats.items()}
                     for net, cats in PREPAID.items()},
        "bundles": {k: [{"code": c, "label": l, "price": p} for c, l, p in b] for k, b in BUNDLES.items()},
        "airtime_amounts": [5, 10, 20, 50, 100],
        "my_phone": mine if len(mine) == 10 else None,
        "my_network": network_of(mine) if len(mine) == 10 else None,
        "fee": 0.0,
        "note": "Prepaid purchases in the app are free.",
    }


class PrepaidIn(BaseModel):
    from_account_id: str
    phone: str
    network: str | None = None
    kind: str = "airtime"  # airtime | data | social | video
    amount: float | None = None
    bundle_code: str | None = None
    device_id: str | None = None


@router.post("/api/prepaid/buy")
async def prepaid_buy(payload: PrepaidIn, username: str = Depends(m._get_current_username),
                      session=Depends(m.get_session)):
    phone = _local_number(payload.phone)
    if len(phone) != 10:
        raise HTTPException(status_code=422, detail="Enter a 10-digit Ghana number, e.g. 0244123456")
    detected = network_of(phone)
    net = (payload.network or detected or "").upper()
    if net not in NETWORKS:
        raise HTTPException(status_code=422, detail="Choose MTN, Telecel or AT")
    if detected and detected != net:
        raise HTTPException(status_code=422,
                            detail=f"{phone} looks like a {NETWORKS[detected]['name']} number, not {NETWORKS[net]['name']}.")
    kind = (payload.kind or "airtime").upper()
    if kind in ("DATA", "SOCIAL", "VIDEO"):
        bundle = next((b for b in PREPAID[net][kind] if b[0] == payload.bundle_code), None)
        if bundle is None:
            raise HTTPException(status_code=422, detail="Choose a product from the list")
        label = dict(PREPAID_CATEGORIES)[kind]
        amount, what = bundle[2], f"{NETWORKS[net]['name']} {label.lower()} {bundle[1]}"
    else:
        amount = float(payload.amount or 0)
        if amount < 1 or amount > 1000:
            raise HTTPException(status_code=422, detail="Airtime must be between GHS 1 and GHS 1,000")
        what = f"{NETWORKS[net]['name']} airtime"
    src = await m._owned_account(session, username, payload.from_account_id)
    if float(src.balance) < amount:
        raise HTTPException(status_code=409, detail="There is not enough in that account")
    ref = _id("cb-pp")
    # Scored like any payment leaving the account: airtime is a classic way to drain a taken-over
    # account in small amounts. A hold is not offered for prepaid; a challenged purchase is refused.
    try:
        await m.score_for_fraud(transaction_id=ref, account_id=src.account_id, amount=amount,
                                currency=src.currency, merchant_category="AIRTIME",
                                counterparty_ref=phone, device_id=payload.device_id)
    except m.FraudRefused as exc:
        if exc.decision in m.FRAUD_CHALLENGE:
            raise HTTPException(status_code=409, detail="We couldn't complete this purchase because it "
                                "needs extra checks. Nothing left your account — please call 0800 770 522.") from exc
        raise
    src.balance = float(src.balance) - amount
    session.add(m.Transaction(transaction_id=ref, account_id=src.account_id, amount=-amount,
                              currency=src.currency, merchant=f"{what} {phone}", at=_now(),
                              status="COMPLETED", type="prepaid"))
    await m._notify(session, username, title="Prepaid purchase",
                    body=f"{what} for {phone}: {src.currency} {amount:,.2f}",
                    category="Transactions", amount=amount, currency=src.currency)
    await session.commit()
    return {"status": "COMPLETED", "transaction_id": ref, "network": NETWORKS[net]["name"],
            "phone": phone, "description": what, "amount": amount, "balance": float(src.balance)}


@router.get("/api/prepaid/recent")
async def prepaid_recent(username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    """Numbers recently topped up, for one-tap repeat purchases."""
    ids = [r[0] for r in (await session.execute(
        select(m.Account.account_id).where(m.Account.username == username))).all()]
    rows = (await session.execute(select(m.Transaction).where(
        m.Transaction.account_id.in_(ids or [""]), m.Transaction.type == "prepaid",
    ).order_by(m.Transaction.at.desc()).limit(30))).scalars().all()
    seen, out = set(), []
    for t in rows:
        mt = re.search(r"(0\d{9})$", t.merchant or "")
        if mt and mt.group(1) not in seen:
            seen.add(mt.group(1))
            out.append({"phone": mt.group(1), "network": network_of(mt.group(1)),
                        "last": t.merchant, "amount": abs(float(t.amount))})
    return {"recent": out[:8]}


# ── Foreign currency ────────────────────────────────────────────────────────────────────────

#: Mid-market GHS per unit (indicative) and the bank's spread each side.
MID = {"USD": 11.40, "GBP": 14.60, "EUR": 12.55}
SPREAD = 0.015


def rates_table() -> list[dict]:
    return [{"currency": c, "mid": v, "bank_buys": round(v * (1 - SPREAD), 4),
             "bank_sells": round(v * (1 + SPREAD), 4)} for c, v in MID.items()]


def convert(amount: float, from_ccy: str, to_ccy: str) -> tuple[float, float]:
    """(converted amount, effective rate) — the bank buys what it receives, sells what it gives."""
    if from_ccy == to_ccy:
        return amount, 1.0
    ghs = amount if from_ccy == "GHS" else amount * MID[from_ccy] * (1 - SPREAD)
    out = ghs if to_ccy == "GHS" else ghs / (MID[to_ccy] * (1 + SPREAD))
    return round(out, 2), round(out / amount, 6)


@router.get("/api/fx/rates")
async def fx_rates():
    import features4 as _f4  # live rates; imported here because features4 imports this module

    await _f4.refresh_rates()
    live = _f4.RATE_SOURCE["source"] == "market"
    return {"base": "GHS", "rates": rates_table(), "as_of": _now().isoformat(), "source": _f4.RATE_SOURCE["source"],
            "note": "Live market rates with First National Bank's spread." if live else INDICATIVE}


class FxIn(BaseModel):
    from_account_id: str
    to_account_id: str
    amount: float = Field(..., gt=0)


async def _fx_accounts(session, username, payload: FxIn):
    src = await m._owned_account(session, username, payload.from_account_id)
    dst = await m._owned_account(session, username, payload.to_account_id)
    if src.account_id == dst.account_id:
        raise HTTPException(status_code=422, detail="Choose two different accounts")
    for a in (src, dst):
        if a.currency not in ("GHS", *MID):
            raise HTTPException(status_code=422, detail=f"{a.currency} is not supported")
    if src.currency == dst.currency:
        raise HTTPException(status_code=422, detail="Both accounts are in the same currency — use a transfer")
    # Bank of Ghana: a Foreign Currency Account (FCA) may only be funded from abroad. Foreign
    # currency bought in Ghana — from cedis, or out of an FEA — belongs in a Foreign Exchange
    # Account (FEA).
    if fx_kind(dst) == "fca" and fx_kind(src) in ("local", "fea"):
        raise HTTPException(status_code=422, detail=(
            "Foreign currency bought in Ghana can't go into a Foreign Currency Account (FCA) — those take money "
            "from abroad only. Choose your Foreign Exchange Account (FEA), or open one in Foreign currency."))
    return src, dst


def fx_kind(acc) -> str:
    """local (cedis) | fca | fea."""
    if (acc.currency or "").upper() == "GHS":
        return "local"
    return "fea" if (acc.account_type or "").lower() == "fea" else "fca"


@router.post("/api/fx/quote")
async def fx_quote(payload: FxIn, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    import features4 as _f4  # live rates; imported here because features4 imports this module

    await _f4.refresh_rates()
    src, dst = await _fx_accounts(session, username, payload)
    out, rate = convert(payload.amount, src.currency, dst.currency)
    return {"from_currency": src.currency, "to_currency": dst.currency, "amount": payload.amount,
            "converted": out, "rate": rate, "fee": 0.0,
            "note": "Live market rate" if _f4.RATE_SOURCE["source"] == "market" else INDICATIVE}


@router.post("/api/fx/convert")
async def fx_convert(payload: FxIn, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    import features4 as _f4  # live rates; imported here because features4 imports this module

    await _f4.refresh_rates()
    """Between the customer's own accounts. The money never leaves them, so it is not held."""
    src, dst = await _fx_accounts(session, username, payload)
    if float(src.balance) < payload.amount:
        raise HTTPException(status_code=409, detail="There is not enough in that account")
    out, rate = convert(payload.amount, src.currency, dst.currency)
    ref = _id("cb-fx")
    src.balance = float(src.balance) - payload.amount
    dst.balance = float(dst.balance) + out
    label = f"{src.currency}→{dst.currency} @ {rate:g}"
    session.add(m.Transaction(transaction_id=ref, account_id=src.account_id, amount=-payload.amount,
                              currency=src.currency, merchant=f"Currency exchange {label}", at=_now(),
                              status="COMPLETED", type="fx_out"))
    session.add(m.Transaction(transaction_id=ref, account_id=dst.account_id, amount=out,
                              currency=dst.currency, merchant=f"Currency exchange {label}", at=_now(),
                              status="COMPLETED", type="fx_in"))
    await m._notify(session, username, title="Currency exchanged",
                    body=f"{src.currency} {payload.amount:,.2f} → {dst.currency} {out:,.2f}",
                    category="Transactions", amount=payload.amount, currency=src.currency)
    await session.commit()
    return {"status": "COMPLETED", "transaction_id": ref, "converted": out, "rate": rate,
            "from_balance": float(src.balance), "to_balance": float(dst.balance)}


class OpenFcaIn(BaseModel):
    currency: str


@router.post("/api/accounts/open-fca")
async def open_fca(payload: OpenFcaIn, username: str = Depends(m._get_current_username),
                   session=Depends(m.get_session)):
    """Retired: opening a foreign account now goes through /api/accounts/foreign (form + code)."""
    raise HTTPException(status_code=410, detail="Update the app to open a foreign currency account.")
    ccy = payload.currency.upper()
    if ccy not in MID:
        raise HTTPException(status_code=422, detail="USD, GBP or EUR")
    existing = (await session.execute(select(m.Account).where(
        m.Account.username == username, m.Account.currency == ccy))).scalars().first()
    if existing is not None:
        raise HTTPException(status_code=409, detail=f"You already have a {ccy} account ({existing.account_id})")
    acc = m.Account(account_id=f"acc-{uuid.uuid4().hex[:8]}", username=username, balance=0.0,
                    currency=ccy, name=f"Foreign Currency Account ({ccy})")
    if hasattr(acc, "product_name"):
        acc.product_name = f"Foreign Currency Account ({ccy})"
    if hasattr(acc, "account_type"):
        acc.account_type = "foreign_currency"
    session.add(acc)
    await m._notify(session, username, title="Foreign currency account opened",
                    body=f"Your {ccy} account {acc.account_id} is open. Fund it with at least {ccy} 500.",
                    category="Accounts", kind="account")
    await session.commit()
    return {"account_id": acc.account_id, "currency": ccy, "minimum_opening_deposit": 500}


# ── Save & invest ───────────────────────────────────────────────────────────────────────────

class Investment(m.Base):
    __tablename__ = "cb_investments"

    investment_id: Mapped[str] = mapped_column(String, primary_key=True)
    username: Mapped[str] = mapped_column(String, index=True)
    product_key: Mapped[str] = mapped_column(String)
    name: Mapped[str] = mapped_column(String)
    principal: Mapped[float] = mapped_column(Numeric(18, 2))
    currency: Mapped[str] = mapped_column(String, default="GHS")
    rate_pct: Mapped[float] = mapped_column(Numeric(6, 3))
    source_account_id: Mapped[str] = mapped_column(String)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    matures_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notice_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # ACTIVE | NOTICE_GIVEN | WITHDRAWN
    status: Mapped[str] = mapped_column(String, default="ACTIVE")


#: key, name, minimum, term choices in days (None = no fixed term), notice days, indicative rate %
PRODUCTS = [
    ("FIXED_DEPOSIT", "Fixed Deposit", 10000, [91, 182, 365], 0, {91: 18.0, 182: 19.0, 365: 20.0},
     "Lock in a rate for a fixed term. The investment period ranges from 7 days to 5 years."),
    ("FLEXI_FIXED", "Flexi-Fixed Deposit", 100, [365], 0, {365: 15.0},
     "A fixed term, but you can add to it at any time."),
    ("DAY32", "32-Day Interest Plus", 1000, [None], 32, {None: 14.0},
     "Higher interest; give 32 days' notice to withdraw."),
    ("NOTICE7", "7-Day Notice", 1000, [None], 7, {None: 12.0},
     "Give 7 days' notice to withdraw."),
    ("CALL", "Call Deposit", 1000, [None], 0, {None: 10.0},
     "Withdraw any time and add money whenever you like."),
]


def _product(key):
    p = next((p for p in PRODUCTS if p[0] == key), None)
    if p is None:
        raise HTTPException(status_code=404, detail="Unknown product")
    return p


@router.get("/api/investments/products")
async def investment_products():
    return {"products": [{
        "key": k, "name": n, "minimum": mn,
        "terms": [{"days": d, "rate_pct": r[d]} for d in t], "notice_days": nd, "summary": su,
    } for k, n, mn, t, nd, r, su in PRODUCTS],
        "treasury_bills": "Treasury Bills and Bonds are available to Private Clients through their Private Banker.",
        "note": "Indicative rates — the bank confirms the rate when you invest."}


def _accrued(inv: Investment, at: datetime | None = None) -> float:
    end = min(at or _now(), inv.matures_at) if inv.matures_at else (at or _now())
    days = max(0.0, (end - inv.started_at).total_seconds() / 86400)
    return round(float(inv.principal) * float(inv.rate_pct) / 100 * days / 365, 2)


def _inv_out(inv: Investment) -> dict:
    return {"investment_id": inv.investment_id, "product_key": inv.product_key, "name": inv.name,
            "principal": float(inv.principal), "currency": inv.currency, "rate_pct": float(inv.rate_pct),
            "interest_to_date": _accrued(inv), "started_at": inv.started_at.isoformat(),
            "matures_at": inv.matures_at.isoformat() if inv.matures_at else None,
            "notice_until": inv.notice_until.isoformat() if inv.notice_until else None,
            "status": inv.status}


@router.get("/api/investments")
async def my_investments(username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    rows = (await session.execute(select(Investment).where(
        Investment.username == username, Investment.status != "WITHDRAWN",
    ).order_by(Investment.started_at.desc()))).scalars().all()
    return {"investments": [_inv_out(i) for i in rows]}


class InvestIn(BaseModel):
    product_key: str
    from_account_id: str
    amount: float = Field(..., gt=0)
    term_days: int | None = None


@router.post("/api/investments")
async def invest(payload: InvestIn, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    key, name, minimum, terms, notice, rates, _ = _product(payload.product_key)
    term = payload.term_days if payload.term_days in terms else terms[0]
    if payload.amount < minimum:
        raise HTTPException(status_code=422, detail=f"The minimum for {name} is GHS {minimum:,.0f}")
    src = await m._owned_account(session, username, payload.from_account_id)
    if src.currency != "GHS":
        raise HTTPException(status_code=422, detail="Invest from a cedi account")
    if float(src.balance) < payload.amount:
        raise HTTPException(status_code=409, detail="There is not enough in that account")
    inv = Investment(investment_id=_id("inv"), username=username, product_key=key,
                     name=name + (f" · {term} days" if term else ""), principal=payload.amount,
                     currency="GHS", rate_pct=rates[term], source_account_id=src.account_id,
                     started_at=_now(), matures_at=_now() + timedelta(days=term) if term else None)
    src.balance = float(src.balance) - payload.amount
    session.add(inv)
    session.add(m.Transaction(transaction_id=inv.investment_id, account_id=src.account_id,
                              amount=-payload.amount, currency="GHS", merchant=f"Invested: {inv.name}",
                              at=_now(), status="COMPLETED", type="investment"))
    await m._notify(session, username, title="Investment opened",
                    body=f"GHS {payload.amount:,.2f} in {inv.name} at {rates[term]}% a year.",
                    category="Accounts", amount=payload.amount, currency="GHS")
    await session.commit()
    return _inv_out(inv)


@router.post("/api/investments/{investment_id}/withdraw")
async def withdraw(investment_id: str, username: str = Depends(m._get_current_username),
                   session=Depends(m.get_session)):
    inv = await session.get(Investment, investment_id)
    if inv is None or inv.username != username or inv.status == "WITHDRAWN":
        raise HTTPException(status_code=404, detail="Investment not found")
    _, name, _, _, notice, _, _ = _product(inv.product_key)
    now = _now()
    if inv.matures_at and now < inv.matures_at:
        raise HTTPException(status_code=409, detail=f"This matures on {inv.matures_at.date().isoformat()}. "
                                                    "Breaking it early is done at a branch and may cost interest.")
    if notice and (inv.notice_until is None or now < inv.notice_until):
        if inv.notice_until is None:
            inv.notice_until = now + timedelta(days=notice)
            inv.status = "NOTICE_GIVEN"
            await session.commit()
        return {"status": "NOTICE_GIVEN", "available_on": inv.notice_until.date().isoformat(),
                "message": f"Notice given. Your money will be available on {inv.notice_until.date().isoformat()}."}
    payout = round(float(inv.principal) + _accrued(inv, now), 2)
    src = await m._owned_account(session, username, inv.source_account_id)
    src.balance = float(src.balance) + payout
    inv.status = "WITHDRAWN"
    session.add(m.Transaction(transaction_id=_id("cb-inv"), account_id=src.account_id, amount=payout,
                              currency="GHS", merchant=f"Withdrawn: {inv.name}", at=now,
                              status="COMPLETED", type="investment_return"))
    await session.commit()
    return {"status": "WITHDRAWN", "paid": payout, "to_account": src.account_id}


# ── Letters ─────────────────────────────────────────────────────────────────────────────────

class LetterRequest(m.Base):
    __tablename__ = "cb_letter_requests"

    letter_id: Mapped[str] = mapped_column(String, primary_key=True)
    username: Mapped[str] = mapped_column(String, index=True)
    kind: Mapped[str] = mapped_column(String)
    account_id: Mapped[str] = mapped_column(String)
    addressed_to: Mapped[str | None] = mapped_column(String, nullable=True)
    fee: Mapped[float] = mapped_column(Numeric(18, 2))
    # READY (download now) | REQUESTED (prepared by the branch)
    status: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


LETTERS = {
    "confirmation": ("Account confirmation letter", 50.0, True),
    "auditor": ("Confirmation to auditors", 200.0, False),
    "visa": ("Introductory letter for a Visa application", 150.0, False),
}


@router.get("/api/letters")
async def letters(username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    rows = (await session.execute(select(LetterRequest).where(LetterRequest.username == username)
                                  .order_by(LetterRequest.created_at.desc()).limit(20))).scalars().all()
    return {
        "types": [{"kind": k, "name": n, "fee": f, "instant": i} for k, (n, f, i) in LETTERS.items()],
        "requests": [{"letter_id": r.letter_id, "kind": r.kind, "name": LETTERS[r.kind][0],
                      "account_id": r.account_id, "fee": float(r.fee), "status": r.status,
                      "created_at": r.created_at.isoformat()} for r in rows],
    }


class LetterIn(BaseModel):
    kind: str
    account_id: str
    addressed_to: str | None = None


@router.post("/api/letters")
async def request_letter(payload: LetterIn, username: str = Depends(m._get_current_username),
                         session=Depends(m.get_session)):
    if payload.kind not in LETTERS:
        raise HTTPException(status_code=422, detail="Unknown letter type")
    name, fee, instant = LETTERS[payload.kind]
    acc = await m._owned_account(session, username, payload.account_id)
    if float(acc.balance) < fee:
        raise HTTPException(status_code=409, detail=f"The GHS {fee:,.0f} fee needs to be in this account")
    row = LetterRequest(letter_id=_id("ltr"), username=username, kind=payload.kind, account_id=acc.account_id,
                        addressed_to=(payload.addressed_to or "")[:120] or None, fee=fee,
                        status="READY" if instant else "REQUESTED", created_at=_now())
    acc.balance = float(acc.balance) - fee
    session.add(row)
    session.add(m.Transaction(transaction_id=row.letter_id, account_id=acc.account_id, amount=-fee,
                              currency=acc.currency, merchant=f"Bank charge: {name}", at=_now(),
                              status="COMPLETED", type="bank_charge"))
    await m._notify(session, username, title=name,
                    body=("Ready to download in the app." if instant
                          else "Requested. Your branch will have it ready in 2 working days."),
                    category="Accounts", kind="account")
    await session.commit()
    return {"letter_id": row.letter_id, "status": row.status, "fee": fee}


@router.get("/api/letters/{letter_id}/pdf")
async def letter_pdf(letter_id: str, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    row = await session.get(LetterRequest, letter_id)
    if row is None or row.username != username:
        raise HTTPException(status_code=404, detail="Letter not found")
    if row.status != "READY":
        raise HTTPException(status_code=409, detail="This letter is prepared by your branch")
    acc = await m._owned_account(session, username, row.account_id)
    user = await session.get(m.CBUser, username)
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.lib import colors
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=22 * mm, rightMargin=22 * mm, topMargin=22 * mm)
    ss = getSampleStyleSheet()
    teal = ss["Title"].clone("t", textColor=colors.HexColor("#007D77"), alignment=0)
    body = ss["Normal"].clone("b", fontSize=11, leading=16)
    who = getattr(user, "full_name", None) or username
    story = [
        Paragraph("First National Bank Ghana", teal),
        Paragraph(row.created_at.strftime("%d %B %Y"), body), Spacer(1, 8 * mm),
        Paragraph(f"To: {row.addressed_to or 'Whom It May Concern'}", body), Spacer(1, 6 * mm),
        Paragraph("<b>ACCOUNT CONFIRMATION</b>", body), Spacer(1, 4 * mm),
        Paragraph(f"We confirm that <b>{who}</b> holds the following account with First National Bank "
                  f"Ghana Limited:", body), Spacer(1, 4 * mm),
        Paragraph(f"Account number: {acc.account_id}<br/>Account: {getattr(acc, 'product_name', None) or acc.name}"
                  f"<br/>Currency: {acc.currency}", body), Spacer(1, 6 * mm),
        Paragraph("This letter confirms the existence of the account only and is issued at the "
                  "customer's request without liability on the part of the bank.", body),
        Spacer(1, 14 * mm),
        Paragraph(f"Reference: {row.letter_id}<br/>Verify this letter on 0800 770 522.", body),
    ]
    doc.build(story)
    return Response(content=buf.getvalue(), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="FNB-letter-{letter_id}.pdf"'})
