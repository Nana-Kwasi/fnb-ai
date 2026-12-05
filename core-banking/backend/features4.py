"""Phase 4: closing the gaps with other Ghanaian banking apps, plus secure QR payments.

  * Standing orders (recurring payments) and an automatic runner for scheduled payments.
  * MoMo wallet linking (verified by a code sent to the wallet number) and wallet-to-bank top-up.
  * New card requests and in-app PIN reset (with a code).
  * Chequebook requests and stop-cheque (GHS 30, per the pricing guide).
  * Device management: every signed-in phone, removable; a removed phone is signed out.
  * Live exchange rates from a public market feed, with the bank's spread, falling back to
    indicative rates when the feed is unreachable.
  * Official, stamped statements with a verification code anyone can check.
  * Cardless cash vouchers for ATMs and CashPlus agents.
  * Self-enrolment for existing customers, and instant account opening with a Ghana Card.
    Both save their progress so they can be resumed.
  * QR payments that are signed by the bank (see the QR section for the security design).

Identity verification against the National Identification Authority (NIA) needs a licensed
provider. Until one is connected, KYC_PROVIDER=sandbox checks the Ghana Card format, requires a
selfie and marks the result "verified (sandbox)" so it can never be mistaken for a real check.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import os
import re
import secrets
import time
import uuid
from datetime import date, datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import JSON, Boolean, DateTime, Integer, LargeBinary, Numeric, String, Text, select
from sqlalchemy.orm import Mapped, mapped_column

import features2
import main as m
import otp_sms

router = APIRouter()

#: Test mode: codes also come back in the API response / in-app notifications, for testing
#: without a phone network. Must be off in production.
TEST_CODES = os.getenv("OTP_IN_NOTIFICATIONS", "true").strip().lower() in ("1", "true", "yes")
KYC_PROVIDER = os.getenv("KYC_PROVIDER", "sandbox").strip().lower()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


# ── One-time-code verifications (wallets, enrolment, onboarding, PIN reset) ─────────────────


class Verification(m.Base):
    __tablename__ = "cb_verifications"

    verification_id: Mapped[str] = mapped_column(String, primary_key=True)
    purpose: Mapped[str] = mapped_column(String)
    username: Mapped[str | None] = mapped_column(String, nullable=True)
    target_phone: Mapped[str | None] = mapped_column(String, nullable=True)
    payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    otp_hash: Mapped[str | None] = mapped_column(String, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    # PENDING | VERIFIED | USED | FAILED
    status: Mapped[str] = mapped_column(String, default="PENDING")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


async def start_verification(session, *, purpose: str, phone: str | None, username: str | None,
                             payload: dict | None, message: str) -> tuple[Verification, str]:
    code = otp_sms.new_code()
    v = Verification(verification_id=_id("ver"), purpose=purpose, username=username,
                     target_phone=phone, payload=payload or {}, expires_at=_now() + timedelta(minutes=10),
                     status="PENDING", created_at=_now())
    v.otp_hash = otp_sms.hash_code(v.verification_id, code)
    session.add(v)
    await otp_sms.send_sms(phone, message.format(code=code))
    if username and TEST_CODES:
        await m._notify(session, username, title=f"Your code: {code}", body=message.format(code=code),
                        category="Security", kind="security")
    return v, code


async def check_verification(session, verification_id: str, code: str, purpose: str,
                             username: str | None = None) -> Verification:
    v = await session.get(Verification, verification_id)
    if v is None or v.purpose != purpose or (username and v.username not in (None, username)):
        raise HTTPException(status_code=404, detail="Verification not found")
    if v.status != "PENDING":
        raise HTTPException(status_code=409, detail="This code has already been used")
    if v.expires_at < _now():
        raise HTTPException(status_code=400, detail="That code has expired — start again")
    if not otp_sms.code_matches(v.verification_id, code, v.otp_hash):
        v.attempts = int(v.attempts or 0) + 1
        if v.attempts >= 5:
            v.status = "FAILED"
        await session.commit()
        raise HTTPException(status_code=400, detail="That code is not right")
    v.status = "VERIFIED"
    return v


def _test(code: str) -> dict:
    """In test mode the code comes back so the flow can be exercised without SMS."""
    return {"test_code": code} if TEST_CODES else {}


# ── Standing orders ─────────────────────────────────────────────────────────────────────────

FREQUENCIES = {"WEEKLY": 7, "FORTNIGHTLY": 14, "MONTHLY": None}


def next_run(run_on: datetime, frequency: str) -> datetime:
    if frequency == "MONTHLY":
        month = run_on.month % 12 + 1
        year = run_on.year + (1 if run_on.month == 12 else 0)
        day = min(run_on.day, 28)
        return run_on.replace(year=year, month=month, day=day)
    return run_on + timedelta(days=FREQUENCIES[frequency])


class StandingOrderIn(BaseModel):
    from_account_id: str
    recipient_id: str | None = None
    to_account_id: str | None = None
    amount: float = Field(..., gt=0)
    frequency: str  # WEEKLY | FORTNIGHTLY | MONTHLY
    start_on: str  # YYYY-MM-DD
    occurrences: int | None = Field(None, ge=1, le=120)
    reference: str | None = None


@router.post("/api/standing-orders")
async def create_standing_order(payload: StandingOrderIn, username: str = Depends(m._get_current_username),
                                session=Depends(m.get_session)):
    freq = payload.frequency.upper()
    if freq not in FREQUENCIES:
        raise HTTPException(status_code=422, detail="Weekly, fortnightly or monthly")
    if bool(payload.recipient_id) == bool(payload.to_account_id):
        raise HTTPException(status_code=422, detail="Choose one recipient or one of your accounts")
    src = await m._owned_account(session, username, payload.from_account_id)
    if payload.to_account_id:
        await m._owned_account(session, username, payload.to_account_id)
    else:
        rcp = (await session.execute(select(m.Recipient).where(
            m.Recipient.recipient_id == payload.recipient_id, m.Recipient.username == username))).scalar_one_or_none()
        if rcp is None:
            raise HTTPException(status_code=404, detail="Recipient not found")
    try:
        start = datetime.fromisoformat(payload.start_on).replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="start_on must be YYYY-MM-DD") from exc
    if start.date() < _now().date():
        raise HTTPException(status_code=422, detail="The first payment can't be in the past")
    row = m.ScheduledPayment(
        scheduled_id=_id("so"), username=username, from_account_id=src.account_id,
        to_account_id=payload.to_account_id, recipient_id=payload.recipient_id, amount=payload.amount,
        currency=src.currency, run_on=start, my_reference=payload.reference, status="SCHEDULED",
    )
    row.frequency = freq
    row.occurrences_left = payload.occurrences
    session.add(row)
    await m._notify(session, username, title="Standing order set up",
                    body=f"{src.currency} {payload.amount:,.2f} {freq.lower()} from {start.date().isoformat()}"
                         + (f", {payload.occurrences} payments" if payload.occurrences else ", until you cancel"),
                    category="Scheduled", kind="scheduled")
    await session.commit()
    return {"scheduled_id": row.scheduled_id, "frequency": freq, "first_run": start.date().isoformat(),
            "occurrences": payload.occurrences}


async def scheduler_loop() -> None:
    """Run due scheduled payments and standing orders every minute; expire cash vouchers."""
    import asyncio

    while True:
        try:
            await asyncio.sleep(60)
            async with m.SessionLocal() as session:
                await m.run_due_now(session)
            async with m.SessionLocal() as session:
                await expire_vouchers(session)
        except asyncio.CancelledError:
            return
        except Exception:  # noqa: BLE001
            m.logger.exception("scheduler loop error")


# ── MoMo wallets ────────────────────────────────────────────────────────────────────────────


class Wallet(m.Base):
    __tablename__ = "cb_momo_wallets"

    wallet_id: Mapped[str] = mapped_column(String, primary_key=True)
    username: Mapped[str] = mapped_column(String, index=True)
    phone: Mapped[str] = mapped_column(String)
    network: Mapped[str] = mapped_column(String)
    name: Mapped[str | None] = mapped_column(String, nullable=True)
    linked_account_id: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[str] = mapped_column(String, default="LINKED")  # LINKED | UNLINKED
    linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class WalletIn(BaseModel):
    phone: str = Field(..., max_length=20)
    name: str | None = Field(None, max_length=30)
    linked_account_id: str | None = Field(None, max_length=40)


def _mask_phone(p: str) -> str:
    return f"{p[:3]}•••{p[-4:]}" if p and len(p) >= 7 else p


def _wallet_out(w) -> dict:
    return {"wallet_id": w.wallet_id, "phone": w.phone, "network": w.network, "name": w.name,
            "linked_account_id": w.linked_account_id, "status": "Active" if w.status == "LINKED" else w.status}


@router.get("/api/momo/wallets")
async def wallets(username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    rows = (await session.execute(select(Wallet).where(Wallet.username == username, Wallet.status == "LINKED"))).scalars().all()
    return {"wallets": [_wallet_out(w) for w in rows]}


@router.post("/api/momo/wallets/link")
async def link_wallet(payload: WalletIn, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    """Step 1: a code goes to the wallet number. Only its owner can finish linking it."""
    phone = features2._local_number(payload.phone)
    net = features2.network_of(phone)
    if not net:
        raise HTTPException(status_code=422, detail="Enter an MTN, Telecel or AT number")
    name = " ".join((payload.name or "").split())[:30]
    if len(name) < 2:
        raise HTTPException(status_code=422, detail="Give the wallet a name, e.g. My MTN wallet")
    _qr_limit(username, "wallet_link", 6, 3600)
    linked = None
    if payload.linked_account_id:
        linked = (await m._owned_account(session, username, payload.linked_account_id)).account_id
    dup = (await session.execute(select(Wallet).where(Wallet.username == username, Wallet.phone == phone,
                                                      Wallet.status == "LINKED"))).first()
    if dup:
        raise HTTPException(status_code=409, detail="This wallet is already linked")
    v, code = await start_verification(
        session, purpose="wallet_link", phone=phone, username=username,
        payload={"phone": phone, "network": net, "name": name, "linked": linked},
        message="First National Bank: {code} is your code to link this wallet to your bank account. Never share it.")
    await session.commit()
    return {"verification_id": v.verification_id, "network": features2.NETWORKS[net]["name"],
            "sent_to": _mask_phone(phone), **_test(code)}


class ResendIn(BaseModel):
    verification_id: str = Field(..., max_length=40)


@router.post("/api/momo/wallets/link/resend")
async def resend_wallet_code(payload: ResendIn, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    """A fresh code for a wallet link in progress; the old one stops working."""
    _qr_limit(username, "wallet_resend", 3, 600)
    old = await session.get(Verification, payload.verification_id)
    if old is None or old.purpose != "wallet_link" or old.username != username or old.status != "PENDING":
        raise HTTPException(status_code=404, detail="Start linking the wallet again")
    old.status = "REPLACED"
    v, code = await start_verification(
        session, purpose="wallet_link", phone=old.target_phone, username=username, payload=old.payload,
        message="First National Bank: {code} is your code to link this wallet to your bank account. Never share it.")
    await session.commit()
    return {"verification_id": v.verification_id, "sent_to": _mask_phone(old.target_phone), **_test(code)}


class WalletUpdateIn(BaseModel):
    name: str | None = Field(None, max_length=30)
    linked_account_id: str | None = Field(None, max_length=40)


@router.patch("/api/momo/wallets/{wallet_id}")
async def update_wallet(wallet_id: str, payload: WalletUpdateIn, username: str = Depends(m._get_current_username),
                        session=Depends(m.get_session)):
    w = await session.get(Wallet, wallet_id)
    if w is None or w.username != username or w.status != "LINKED":
        raise HTTPException(status_code=404, detail="Wallet not found")
    if payload.name is not None:
        name = " ".join(payload.name.split())[:30]
        if len(name) < 2:
            raise HTTPException(status_code=422, detail="Give the wallet a name")
        w.name = name
    if payload.linked_account_id:
        w.linked_account_id = (await m._owned_account(session, username, payload.linked_account_id)).account_id
    await session.commit()
    return _wallet_out(w)


class VerifyIn(BaseModel):
    verification_id: str
    code: str


@router.post("/api/momo/wallets/confirm")
async def confirm_wallet(payload: VerifyIn, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    v = await check_verification(session, payload.verification_id, payload.code, "wallet_link", username)
    v.status = "USED"
    p = v.payload or {}
    w = Wallet(wallet_id=_id("wal"), username=username, phone=p["phone"], linked_account_id=p.get("linked"),
               network=features2.NETWORKS[p["network"]]["name"], name=p.get("name"), status="LINKED", linked_at=_now())
    session.add(w)
    await m._notify(session, username, title="Wallet linked", body=f"{w.network} {w.phone} is linked to your account.",
                    category="Security", kind="security")
    await session.commit()
    return _wallet_out(w)


@router.delete("/api/momo/wallets/{wallet_id}")
async def unlink_wallet(wallet_id: str, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    w = await session.get(Wallet, wallet_id)
    if w is None or w.username != username:
        raise HTTPException(status_code=404, detail="Wallet not found")
    w.status = "UNLINKED"
    await session.commit()
    return {"status": "UNLINKED"}


class TopUpIn(BaseModel):
    wallet_id: str
    to_account_id: str
    amount: float = Field(..., gt=0, le=10000)


@router.post("/api/momo/topup")
async def momo_topup(payload: TopUpIn, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    """Pull money from a linked wallet into the account.

    In production this is a GIP/MoMo collection request: the network prompts the wallet owner to
    approve with their MoMo PIN on their own phone, and the bank credits only on success. Without
    a connected network, the sandbox treats the request as approved and labels it so.
    """
    w = await session.get(Wallet, payload.wallet_id)
    if w is None or w.username != username or w.status != "LINKED":
        raise HTTPException(status_code=404, detail="Wallet not found")
    dst = await m._owned_account(session, username, payload.to_account_id)
    if dst.currency != "GHS":
        raise HTTPException(status_code=422, detail="Top up a cedi account")
    ref = _id("cb-mm")
    dst.balance = float(dst.balance) + payload.amount
    session.add(m.Transaction(transaction_id=ref, account_id=dst.account_id, amount=payload.amount, currency="GHS",
                              merchant=f"From {w.network} wallet {w.phone}", at=_now(), status="COMPLETED",
                              type="momo_in"))
    await m._notify(session, username, title="Money in from MoMo", body=f"GHS {payload.amount:,.2f} from {w.network} {w.phone}",
                    category="Transactions", amount=payload.amount, currency="GHS")
    await session.commit()
    return {"status": "COMPLETED", "transaction_id": ref, "balance": float(dst.balance),
            "note": "Sandbox: approved automatically. Live, you approve it with your MoMo PIN on your phone."}


# ── Cards: new card request and PIN reset ───────────────────────────────────────────────────

CARD_PRODUCTS = {"GOLD": ("Gold Contactless Visa Debit", 35.0), "PLATINUM": ("Platinum Contactless Visa Debit", 60.0),
                 "SIGNATURE": ("Visa Signature Debit", 80.0)}


class CardRequestIn(BaseModel):
    account_id: str
    product: str = "GOLD"
    collection_branch: str | None = None


@router.post("/api/cards/request")
async def request_card(payload: CardRequestIn, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    key = payload.product.upper()
    if key not in CARD_PRODUCTS:
        raise HTTPException(status_code=422, detail="Gold, Platinum or Signature")
    name, fee = CARD_PRODUCTS[key]
    acc = await m._owned_account(session, username, payload.account_id)
    if float(acc.balance) < fee:
        raise HTTPException(status_code=409, detail=f"The GHS {fee:,.0f} card fee needs to be in this account")
    acc.balance = float(acc.balance) - fee
    card = m.Card(card_id=_id("card"), username=username, account_id=acc.account_id, last4=f"{secrets.randbelow(10000):04d}",
                  brand="VISA", card_type="Debit", product_name=name.upper(),
                  expiry=(_now() + timedelta(days=365 * 4)).strftime("%m/%y"), status="ORDERED")
    session.add(card)
    session.add(m.Transaction(transaction_id=card.card_id, account_id=acc.account_id, amount=-fee, currency=acc.currency,
                              merchant=f"Bank charge: {name} issuance", at=_now(), status="COMPLETED", type="bank_charge"))
    branch = payload.collection_branch or "your branch"
    await m._notify(session, username, title="Card ordered",
                    body=f"Your {name} ending {card.last4} will be ready to collect at {branch}.",
                    category="Cards", kind="account")
    await session.commit()
    return {"card_id": card.card_id, "last4": card.last4, "status": "ORDERED", "fee": fee, "collect_at": branch}


@router.post("/api/cards/{card_id}/pin/start")
async def pin_start(card_id: str, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    card = (await session.execute(select(m.Card).where(m.Card.card_id == card_id, m.Card.username == username))).scalar_one_or_none()
    if card is None or card.status in ("CANCELLED",):
        raise HTTPException(status_code=404, detail="Card not found")
    user = await session.get(m.CBUser, username)
    v, code = await start_verification(
        session, purpose="pin_reset", phone=getattr(user, "phone", None), username=username, payload={"card_id": card_id},
        message="First National Bank: {code} is your code to set a new card PIN. We will never ask for it.")
    await session.commit()
    return {"verification_id": v.verification_id, **_test(code)}


class PinIn(BaseModel):
    verification_id: str
    code: str
    new_pin: str


@router.post("/api/cards/{card_id}/pin/complete")
async def pin_complete(card_id: str, payload: PinIn, username: str = Depends(m._get_current_username),
                       session=Depends(m.get_session)):
    pin = re.sub(r"\D", "", payload.new_pin or "")
    if len(pin) != 4 or pin in ("0000", "1234", "1111", "4321") or len(set(pin)) == 1:
        raise HTTPException(status_code=422, detail="Choose 4 digits that aren't easy to guess")
    v = await check_verification(session, payload.verification_id, payload.code, "pin_reset", username)
    if (v.payload or {}).get("card_id") != card_id:
        raise HTTPException(status_code=409, detail="That code was for a different card")
    v.status = "USED"
    card = (await session.execute(select(m.Card).where(m.Card.card_id == card_id, m.Card.username == username))).scalar_one()
    card.pin_hash = hashlib.sha256(f"{card_id}:{pin}:{otp_sms._pepper().decode()}".encode()).hexdigest()
    await m._notify(session, username, title="Card PIN changed",
                    body=f"The PIN for your card ending {card.last4} was changed. Not you? Block the card now.",
                    category="Security", kind="security")
    await session.commit()
    return {"status": "PIN_SET", "card_id": card_id}


# ── Cheques ─────────────────────────────────────────────────────────────────────────────────


class ChequeRequest(m.Base):
    __tablename__ = "cb_cheque_requests"

    request_id: Mapped[str] = mapped_column(String, primary_key=True)
    username: Mapped[str] = mapped_column(String, index=True)
    account_id: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)  # BOOK | STOP
    detail: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ChequeBookIn(BaseModel):
    account_id: str
    leaves: int = 25
    collection_branch: str | None = None


class StopChequeIn(BaseModel):
    account_id: str
    cheque_number: str
    amount: float | None = None
    reason: str | None = None


@router.get("/api/cheques")
async def cheques(username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    rows = (await session.execute(select(ChequeRequest).where(ChequeRequest.username == username)
                                  .order_by(ChequeRequest.created_at.desc()).limit(20))).scalars().all()
    return {"requests": [{"request_id": r.request_id, "kind": r.kind, "account_id": r.account_id, "detail": r.detail,
                          "status": r.status, "created_at": r.created_at.isoformat()} for r in rows]}


@router.post("/api/cheques/book")
async def chequebook(payload: ChequeBookIn, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    if payload.leaves not in (25, 50):
        raise HTTPException(status_code=422, detail="25 or 50 leaves")
    acc = await m._owned_account(session, username, payload.account_id)
    row = ChequeRequest(request_id=_id("chq"), username=username, account_id=acc.account_id, kind="BOOK",
                        detail={"leaves": payload.leaves, "collect_at": payload.collection_branch or "your branch"},
                        status="ORDERED", created_at=_now())
    session.add(row)
    await m._notify(session, username, title="Chequebook ordered",
                    body=f"{payload.leaves}-leaf chequebook for {acc.account_id}, ready at {row.detail['collect_at']} in 5 working days.",
                    category="Accounts", kind="account")
    await session.commit()
    return {"request_id": row.request_id, "status": "ORDERED", "collect_at": row.detail["collect_at"]}


@router.post("/api/cheques/stop")
async def stop_cheque(payload: StopChequeIn, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    number = re.sub(r"\D", "", payload.cheque_number or "")
    if not 4 <= len(number) <= 10:
        raise HTTPException(status_code=422, detail="Enter the cheque number")
    acc = await m._owned_account(session, username, payload.account_id)
    fee = 30.0  # "Stop payments (cheques / direct debit)" — pricing guide
    if float(acc.balance) < fee:
        raise HTTPException(status_code=409, detail="The GHS 30 stop fee needs to be in this account")
    acc.balance = float(acc.balance) - fee
    row = ChequeRequest(request_id=_id("chq"), username=username, account_id=acc.account_id, kind="STOP",
                        detail={"cheque_number": number, "amount": payload.amount, "reason": payload.reason},
                        status="STOPPED", created_at=_now())
    session.add(row)
    session.add(m.Transaction(transaction_id=row.request_id, account_id=acc.account_id, amount=-fee, currency=acc.currency,
                              merchant=f"Bank charge: stop cheque {number}", at=_now(), status="COMPLETED", type="bank_charge"))
    await m._notify(session, username, title="Cheque stopped", body=f"Cheque {number} on {acc.account_id} will not be paid.",
                    category="Accounts", kind="account")
    await session.commit()
    return {"request_id": row.request_id, "status": "STOPPED", "fee": fee}


# ── Devices ─────────────────────────────────────────────────────────────────────────────────


class Device(m.Base):
    __tablename__ = "cb_devices"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    username: Mapped[str] = mapped_column(String, index=True)
    device_id: Mapped[str] = mapped_column(String, index=True)
    name: Mapped[str | None] = mapped_column(String, nullable=True)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


_seen_cache: dict[tuple[str, str], float] = {}


async def touch_device(session, username: str, device_id: str | None, name: str | None,
                       signing_in: bool = False) -> None:
    """Record the phone making this request; refuse it if the customer removed it.

    Called from sign-in checks. A removed phone keeps the saved password but can do nothing:
    the customer signs in again on it, deliberately, after removing it.
    """
    if not device_id:
        return
    device_id = device_id[:120]
    row = (await session.execute(select(Device).where(Device.username == username, Device.device_id == device_id))).scalars().first()
    now = _now()
    if row is None:
        row = Device(id=_id("dev"), username=username, device_id=device_id, name=(name or "Phone")[:80],
                     first_seen=now, last_seen=now, revoked=False)
        session.add(row)
        await m._notify(session, username, title="New device signed in",
                        body=f"{row.name} signed in to your account. Not you? Remove it in Settings → Devices and change your password.",
                        category="Security", kind="security")
        await session.commit()
        return
    if row.revoked:
        if not signing_in:
            raise HTTPException(status_code=401, detail="This phone was removed from your account. Sign in again to use it.")
        # A deliberate sign-in with the password brings it back — and says so, loudly.
        row.revoked = False
        row.last_seen = now
        await m._notify(session, username, title="Removed device signed in again",
                        body=f"{row.name} signed back in to your account. Not you? Change your password now.",
                        category="Security", kind="security")
        await session.commit()
        return
    key = (username, device_id)
    if time.monotonic() - _seen_cache.get(key, 0) > 300:
        _seen_cache[key] = time.monotonic()
        row.last_seen = now
        await session.commit()


@router.get("/api/me/devices")
async def devices(x_device_id: str | None = Header(None), username: str = Depends(m._get_current_username),
                  session=Depends(m.get_session)):
    rows = (await session.execute(select(Device).where(Device.username == username, Device.revoked.is_(False))
                                  .order_by(Device.last_seen.desc()))).scalars().all()
    return {"devices": [{"id": d.id, "name": d.name, "first_seen": d.first_seen.isoformat(),
                         "last_seen": d.last_seen.isoformat(), "this_device": d.device_id == x_device_id} for d in rows]}


@router.delete("/api/me/devices/{id}")
async def remove_device(id: str, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    d = await session.get(Device, id)
    if d is None or d.username != username:
        raise HTTPException(status_code=404, detail="Device not found")
    d.revoked = True
    await m._notify(session, username, title="Device removed", body=f"{d.name} can no longer use your account.",
                    category="Security", kind="security")
    await session.commit()
    return {"status": "REMOVED"}


# ── Live exchange rates ─────────────────────────────────────────────────────────────────────

_rates_at = 0.0
RATE_SOURCE = {"source": "indicative", "updated": None}


async def refresh_rates() -> None:
    """Market mid-rates from a public feed, at most every 10 minutes. The bank's spread is added
    on top. If the feed fails, the last good rates (or the indicative ones) stay in place."""
    global _rates_at
    if time.monotonic() - _rates_at < 600:
        return
    _rates_at = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.get("https://open.er-api.com/v6/latest/USD")
        d = r.json()
        ghs = float(d["rates"]["GHS"])
        features2.MID["USD"] = round(ghs, 4)
        features2.MID["GBP"] = round(ghs / float(d["rates"]["GBP"]), 4)
        features2.MID["EUR"] = round(ghs / float(d["rates"]["EUR"]), 4)
        RATE_SOURCE.update(source="market", updated=d.get("time_last_update_utc"))
    except Exception:  # noqa: BLE001
        m.logger.warning("live FX feed unavailable; keeping previous rates")


@router.get("/api/fx/live")
async def live_rates():
    await refresh_rates()
    live = RATE_SOURCE["source"] == "market"
    return {"base": "GHS", "rates": features2.rates_table(), "source": RATE_SOURCE["source"],
            "updated": RATE_SOURCE["updated"],
            "note": ("Live market rates with First National Bank's spread. The rate is fixed when you confirm."
                     if live else features2.INDICATIVE)}


# ── Official statements, verifiable ─────────────────────────────────────────────────────────


class IssuedDocument(m.Base):
    __tablename__ = "cb_issued_documents"

    code: Mapped[str] = mapped_column(String, primary_key=True)
    username: Mapped[str] = mapped_column(String, index=True)
    kind: Mapped[str] = mapped_column(String)
    account_id: Mapped[str] = mapped_column(String)
    period: Mapped[str | None] = mapped_column(String, nullable=True)
    digest: Mapped[str] = mapped_column(String)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # The exact file issued, so a verifier can see the bank's own copy and compare it line by line.
    pdf: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)


async def _render_statement(session, user, acc, d_from, d_to, code: str, official: bool = False) -> bytes:
    """Rows, running balance and the PDF for one account between two dates (inclusive)."""
    import statement_pdf as sp

    start = datetime(d_from.year, d_from.month, d_from.day, tzinfo=timezone.utc)
    end = datetime(d_to.year, d_to.month, d_to.day, tzinfo=timezone.utc) + timedelta(days=1)
    after_start = (await session.execute(select(m.Transaction).where(
        m.Transaction.account_id == acc.account_id, m.Transaction.at >= start).order_by(m.Transaction.at.asc()))).scalars().all()
    opening = float(acc.balance) - sum(float(t.amount) for t in after_start)
    rows, bal = [], opening
    for t in after_start:
        if t.at and t.at >= end:
            break
        bal += float(t.amount)
        rows.append(sp.Row(at=t.at, description=t.merchant or (t.type or "").replace("_", " ").capitalize(),
                           reference=t.transaction_id or "", amount=float(t.amount), balance=bal))
    address = None
    onb = (await session.execute(select(Onboarding).where(Onboarding.kind == "OPEN", Onboarding.status == "COMPLETED")
                                 .order_by(Onboarding.updated_at.desc()))).scalars().all()
    for o in onb:
        dd = o.data or {}
        if dd.get("ghana_card") and dd.get("ghana_card") == getattr(user, "ghana_card", None):
            address = ", ".join(x for x in (dd.get("residential_address"), dd.get("digital_address")) if x)
            break
    return sp.build_statement(
        holder=getattr(user, "full_name", None) or user.username, address=address,
        account_name=getattr(acc, "product_name", None) or acc.name or "Account", account_number=acc.account_id,
        currency=acc.currency, period_from=d_from, period_to=d_to, opening=opening, closing=bal, rows=rows,
        verification_code=code, official=official, issued=_now())


@router.get("/api/statements/{account_id}/range")
async def statement_range(account_id: str, start: str = Query(..., max_length=10), end: str = Query(..., max_length=10),
                          username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    """A statement for any dates the customer picks (up to 12 months). Free, and verifiable."""
    try:
        d_from, d_to = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Choose a start and end date") from exc
    today = _now().date()
    if d_from > d_to:
        raise HTTPException(status_code=422, detail="The start date must be before the end date")
    if d_to > today:
        raise HTTPException(status_code=422, detail="The end date can't be in the future")
    if (d_to - d_from).days > 366:
        raise HTTPException(status_code=422, detail="A statement can cover up to 12 months — choose a shorter period")
    if d_from < today - timedelta(days=365 * 7):
        raise HTTPException(status_code=422, detail="Statements go back up to 7 years")
    _qr_limit(username, "statement", 20, 3600)
    acc = await m._owned_account(session, username, account_id)
    user = await session.get(m.CBUser, username)
    code = f"FNB-{secrets.token_hex(4).upper()}-{secrets.token_hex(2).upper()}"
    pdf = await _render_statement(session, user, acc, d_from, d_to, code)
    session.add(IssuedDocument(code=code, username=username, kind="statement", account_id=account_id,
                               period=f"{d_from.isoformat()} to {d_to.isoformat()}",
                               digest=hashlib.sha256(pdf).hexdigest(), issued_at=_now(), pdf=pdf))
    await session.commit()
    return Response(content=pdf, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="FNB-statement-{account_id}-{d_from}-to-{d_to}.pdf"',
        "Cache-Control": "no-store"})


@router.post("/api/statements/{account_id}/official")
async def official_statement(account_id: str, months: int = Query(3, ge=1, le=12),
                             username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    """A stamped statement for embassies, landlords and lenders, with a verification code.

    Anyone holding the paper can check it is genuine at GET /api/verify/{code}: forged and edited
    bank statements are a common fraud, and a code the bank can confirm defeats them.
    Fee per the pricing guide's "ad-hoc statement request": GHS 50.
    """
    acc = await m._owned_account(session, username, account_id)
    fee = 50.0
    if float(acc.balance) < fee:
        raise HTTPException(status_code=409, detail="The GHS 50 fee needs to be in this account")
    user = await session.get(m.CBUser, username)
    end = _now()
    start = (end.replace(day=1) - timedelta(days=31 * (months - 1))).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    rows = (await session.execute(select(m.Transaction).where(
        m.Transaction.account_id == account_id, m.Transaction.at >= start).order_by(m.Transaction.at.asc()))).scalars().all()
    code = f"FNB-{secrets.token_hex(4).upper()}-{secrets.token_hex(2).upper()}"
    period = f"{start.date().isoformat()} to {end.date().isoformat()}"
    pdf = await _render_statement(session, user, acc, start.date(), end.date(), code, official=True)
    acc.balance = float(acc.balance) - fee
    session.add(IssuedDocument(code=code, username=username, kind="official_statement", account_id=account_id,
                               period=period, digest=hashlib.sha256(pdf).hexdigest(), issued_at=end, pdf=pdf))
    session.add(m.Transaction(transaction_id=code, account_id=account_id, amount=-fee, currency=acc.currency,
                              merchant="Bank charge: official statement", at=end, status="COMPLETED", type="bank_charge"))
    await session.commit()
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="FNB-official-statement-{code}.pdf"'})


@router.get("/api/verify/{code}")
async def verify_document(code: str, session=Depends(m.get_session)):
    """Public: is this bank document genuine? Shows only enough to match it against the paper."""
    d = await session.get(IssuedDocument, code.strip().upper())
    if d is None:
        return {"genuine": False, "message": "No document with this code was issued by First National Bank. Treat it as forged."}
    user = await session.get(m.CBUser, d.username)
    name = getattr(user, "full_name", None) or d.username
    masked = " ".join(p[0] + "•" * (len(p) - 1) for p in name.split())
    return {"genuine": True, "kind": d.kind.replace("_", " "), "account_ending": d.account_id[-4:], "holder": masked,
            "period": d.period, "issued": d.issued_at.date().isoformat(), "has_copy": d.pdf is not None}


@router.get("/api/verify/{code}/document")
async def verify_document_copy(code: str, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    """The bank's own copy of a verified document, to compare with the one you were handed.

    Signed-in customers only, rate-limited, and the account holder is told whenever someone else
    opens it — a statement is personal, and its owner should know when it is being checked.
    """
    _qr_limit(username, "verify_view", 10, 3600)
    d = await session.get(IssuedDocument, code.strip().upper())
    if d is None or d.pdf is None:
        raise HTTPException(status_code=404, detail="No copy is available for this code")
    if d.username != username:
        await m._notify(session, d.username, title="Your statement was checked",
                        body=f"Someone verified your {d.kind.replace('_', ' ')} ({d.code}) in the First National Bank app "
                             "and viewed the bank's copy. If you didn't share it, call 0800 770 522.",
                        category="Security", kind="security")
        await session.commit()
    return Response(content=d.pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="FNB-{d.code}.pdf"', "Cache-Control": "no-store"})


# ── Cardless cash vouchers ──────────────────────────────────────────────────────────────────


class Voucher(m.Base):
    __tablename__ = "cb_cash_vouchers"

    voucher_id: Mapped[str] = mapped_column(String, primary_key=True)
    username: Mapped[str] = mapped_column(String, index=True)
    account_id: Mapped[str] = mapped_column(String)
    number: Mapped[str] = mapped_column(String, index=True)
    pin_hash: Mapped[str] = mapped_column(String)
    amount: Mapped[float] = mapped_column(Numeric(18, 2))
    recipient_phone: Mapped[str | None] = mapped_column(String, nullable=True)
    # ACTIVE | REDEEMED | CANCELLED | EXPIRED
    status: Mapped[str] = mapped_column(String, default="ACTIVE")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def _voucher_pin_hash(number: str, pin: str) -> str:
    return hmac.new(otp_sms._pepper(), f"voucher:{number}:{pin}".encode(), hashlib.sha256).hexdigest()


class VoucherIn(BaseModel):
    from_account_id: str
    amount: float = Field(..., gt=0)
    recipient_phone: str | None = None
    device_id: str | None = None


@router.post("/api/vouchers")
async def create_voucher(payload: VoucherIn, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    """Cash at an ATM or CashPlus agent without a card.

    The voucher number goes to the person collecting (by SMS); the 4-digit PIN is shown only to
    the sender, who passes it on separately. Neither half alone withdraws anything. Unused
    vouchers expire after 24 hours and the money comes back.
    """
    amt = float(payload.amount)
    if amt % 10 or amt < 50 or amt > 10000:
        raise HTTPException(status_code=422, detail="Amounts from GHS 50 to GHS 10,000, in multiples of GHS 10")
    src = await m._owned_account(session, username, payload.from_account_id)
    if float(src.balance) < amt:
        raise HTTPException(status_code=409, detail="There is not enough in that account")
    user = await session.get(m.CBUser, username)
    # The voucher number goes to the customer's own registered phone, as at the bank.
    phone = features2._local_number(payload.recipient_phone or getattr(user, "phone", "") or "") or None
    ref = _id("cb-cv")
    try:
        await m.score_for_fraud(transaction_id=ref, account_id=src.account_id, amount=amt, currency=src.currency,
                                merchant_category="CASH_VOUCHER", counterparty_ref=phone, device_id=payload.device_id)
    except m.FraudRefused as exc:
        if exc.decision in m.FRAUD_CHALLENGE:
            raise HTTPException(status_code=409, detail="We couldn't create this voucher because it needs extra checks. "
                                "Nothing left your account — please call 0800 770 522.") from exc
        raise
    number = "".join(str(secrets.randbelow(10)) for _ in range(10))
    pin = f"{secrets.randbelow(9000) + 1000}"
    v = Voucher(voucher_id=ref, username=username, account_id=src.account_id, number=number,
                pin_hash=_voucher_pin_hash(number, pin), amount=amt, recipient_phone=phone, status="ACTIVE",
                attempts=0, expires_at=_now() + timedelta(hours=24), created_at=_now())
    src.balance = float(src.balance) - amt
    session.add(v)
    session.add(m.Transaction(transaction_id=ref, account_id=src.account_id, amount=-amt, currency=src.currency,
                              merchant=f"Cash voucher {number[-4:]}", at=_now(), status="COMPLETED", type="cash_voucher"))
    if phone:
        await otp_sms.send_sms(phone, f"First National Bank: cash withdrawal voucher {number} for GHS {amt:,.0f}. "
                                      "Use it with your PIN at an Agency Plus agent or FNB ATM within 24 hours. Never share it.")
    await session.commit()
    return {"voucher_id": ref, "number": number, "pin": pin, "amount": amt, "expires_at": v.expires_at.isoformat(),
            "message": "Give the PIN to the person collecting separately from the voucher number."}


@router.get("/api/vouchers")
async def list_vouchers(username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    rows = (await session.execute(select(Voucher).where(Voucher.username == username)
                                  .order_by(Voucher.created_at.desc()).limit(20))).scalars().all()
    now = _now()
    return {"vouchers": [{"voucher_id": v.voucher_id, "number_ending": v.number[-4:], "amount": float(v.amount),
                          "status": "EXPIRED" if v.status == "ACTIVE" and v.expires_at < now else v.status,
                          "created_at": v.created_at.isoformat(), "expires_at": v.expires_at.isoformat()} for v in rows]}


@router.get("/api/vouchers/{voucher_id}")
async def voucher_detail(voucher_id: str, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    """One voucher for its sender. The PIN is never shown again — it is stored only as a hash."""
    v = await session.get(Voucher, voucher_id)
    if v is None or v.username != username:
        raise HTTPException(status_code=404, detail="Voucher not found")
    status = v.status
    if status == "ACTIVE" and v.expires_at < _now():
        status = "EXPIRED"
    phone = v.recipient_phone or ""
    return {"voucher_id": v.voucher_id, "number": v.number, "amount": float(v.amount), "status": status,
            "from_account_ending": v.account_id[-4:],
            "recipient_phone": (phone[:3] + " ••• " + phone[-4:]) if len(phone) >= 7 else None,
            "created_at": v.created_at.isoformat(), "expires_at": v.expires_at.isoformat()}


async def _refund_voucher(session, v: Voucher, status: str, why: str) -> None:
    src = (await session.execute(select(m.Account).where(m.Account.account_id == v.account_id))).scalar_one()
    src.balance = float(src.balance) + float(v.amount)
    v.status = status
    session.add(m.Transaction(transaction_id=_id("cb-cvr"), account_id=v.account_id, amount=float(v.amount),
                              currency=src.currency, merchant=f"Cash voucher {v.number[-4:]} {why}", at=_now(),
                              status="COMPLETED", type="cash_voucher_refund"))


@router.post("/api/vouchers/{voucher_id}/cancel")
async def cancel_voucher(voucher_id: str, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    v = await session.get(Voucher, voucher_id)
    if v is None or v.username != username:
        raise HTTPException(status_code=404, detail="Voucher not found")
    if v.status != "ACTIVE":
        raise HTTPException(status_code=409, detail=f"This voucher is {v.status.lower()}")
    await _refund_voucher(session, v, "CANCELLED", "cancelled — refunded")
    await session.commit()
    return {"status": "CANCELLED", "refunded": float(v.amount)}


async def expire_vouchers(session) -> None:
    due = (await session.execute(select(Voucher).where(Voucher.status == "ACTIVE", Voucher.expires_at <= _now()))).scalars().all()
    for v in due:
        await _refund_voucher(session, v, "EXPIRED", "expired — refunded")
        await m._notify(session, v.username, title="Cash voucher expired",
                        body=f"Voucher ending {v.number[-4:]} wasn't used. GHS {float(v.amount):,.2f} is back in your account.",
                        category="Transactions", kind="transaction")
    if due:
        await session.commit()


class RedeemIn(BaseModel):
    number: str
    pin: str


@router.post("/api/service/vouchers/redeem")
async def redeem_voucher(payload: RedeemIn, session=Depends(m.get_session), _svc: None = Depends(m._require_service_key)):
    """Called by an ATM or CashPlus agent terminal (service key), never by the app."""
    v = (await session.execute(select(Voucher).where(Voucher.number == re.sub(r"\D", "", payload.number)))).scalars().first()
    if v is None or v.status != "ACTIVE" or v.expires_at <= _now():
        raise HTTPException(status_code=404, detail="Voucher not valid")
    if not hmac.compare_digest(v.pin_hash, _voucher_pin_hash(v.number, re.sub(r"\D", "", payload.pin))):
        v.attempts = int(v.attempts or 0) + 1
        if v.attempts >= 3:
            await _refund_voucher(session, v, "CANCELLED", "blocked after wrong PINs — refunded")
            await m._notify(session, v.username, title="Cash voucher blocked",
                            body=f"Three wrong PINs were tried on voucher ending {v.number[-4:]}. It's cancelled and refunded.",
                            category="Security", kind="security")
        await session.commit()
        raise HTTPException(status_code=403, detail="Wrong PIN")
    v.status = "REDEEMED"
    await m._notify(session, v.username, title="Cash voucher collected",
                    body=f"GHS {float(v.amount):,.2f} was collected with voucher ending {v.number[-4:]}.",
                    category="Transactions", kind="transaction")
    await session.commit()
    return {"status": "REDEEMED", "amount": float(v.amount)}


# ── Self-enrolment and account opening (saved and resumable) ────────────────────────────────


class Onboarding(m.Base):
    __tablename__ = "cb_onboarding"

    application_id: Mapped[str] = mapped_column(String, primary_key=True)
    kind: Mapped[str] = mapped_column(String)  # ENROL | OPEN
    data: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # STARTED | PHONE_VERIFIED | ID_CHECKED | COMPLETED
    status: Mapped[str] = mapped_column(String, default="STARTED")
    verification_id: Mapped[str | None] = mapped_column(String, nullable=True)
    resume_secret_hash: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


GHANA_CARD = re.compile(r"^GHA-\d{9}-\d$")
PRODUCTS = {"SMART": "Smart Account", "GOLD": "Gold Lifestyle Cheque Account", "LIFESTART": "Lifestart Student Account",
            "FUTURE_FORWARD": "Future Forward Youth Account"}


def _secret_hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


async def _load_app(session, application_id: str, resume_token: str) -> Onboarding:
    a = await session.get(Onboarding, application_id)
    if a is None or not hmac.compare_digest(a.resume_secret_hash, _secret_hash(resume_token or "")):
        raise HTTPException(status_code=404, detail="Application not found")
    return a


def _app_out(a: Onboarding) -> dict:
    d = dict(a.data or {})
    d.pop("selfie_sha256", None)
    return {"application_id": a.application_id, "kind": a.kind, "status": a.status, "data": d,
            "updated_at": a.updated_at.isoformat()}


class OpenStartIn(BaseModel):
    full_name: str = Field(..., max_length=120)
    phone: str = Field(..., max_length=20)
    email: str | None = Field(None, max_length=120)
    date_of_birth: str = Field(..., max_length=10)  # YYYY-MM-DD
    ghana_card: str = Field(..., max_length=20)
    product: str = Field("SMART", max_length=20)


NAME_RE = re.compile(r"^[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ'\-]*(\s+[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ'\-]*)+$")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,24}$")
GPS_RE = re.compile(r"^[A-Z]{2}-\d{3,4}-\d{4}$")
GH_MOBILE_PREFIXES = ("020", "023", "024", "025", "026", "027", "028", "050", "053", "054", "055", "056", "057", "059")


def valid_name(n: str) -> str:
    n = " ".join((n or "").split())
    if not (4 <= len(n) <= 120) or not NAME_RE.match(n):
        raise HTTPException(status_code=422, detail="Enter your full name as on your Ghana Card (first and last name, letters only)")
    return n


def valid_gh_mobile(p: str) -> str:
    phone = features2._local_number(p or "")
    if len(phone) != 10 or not phone.startswith(GH_MOBILE_PREFIXES):
        raise HTTPException(status_code=422, detail="Enter a valid Ghana mobile number, e.g. 024 123 4567")
    return phone


def valid_email(e: str | None) -> str:
    e = (e or "").strip()
    if e and not EMAIL_RE.match(e):
        raise HTTPException(status_code=422, detail="That email address doesn't look right")
    return e.lower()


@router.post("/api/onboarding/open")
async def open_start(payload: OpenStartIn, session=Depends(m.get_session)):
    """Instant account opening, step 1: details and Ghana Card; a code goes to the phone.

    Returns an application id and a resume token: the app keeps both so a customer who stops
    half-way carries on where they left off.
    """
    card = payload.ghana_card.strip().upper()
    if not GHANA_CARD.match(card):
        raise HTTPException(status_code=422, detail="Ghana Card number looks like GHA-123456789-0")
    _qr_limit(f"open:{card}", "onboarding", 5, 3600)
    full_name = valid_name(payload.full_name)
    try:
        dob = datetime.fromisoformat(payload.date_of_birth).date()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Enter a real date of birth") from exc
    age = (_now().date() - dob).days // 365
    if dob > _now().date() or age > 120:
        raise HTTPException(status_code=422, detail="Enter a real date of birth")
    if (await session.execute(select(m.CBUser.username).where(m.CBUser.ghana_card == card))).first():
        raise HTTPException(status_code=409, detail="This Ghana Card already has a First National Bank profile. "
                                                    "Use “Register for mobile banking” instead.")
    product = payload.product.upper()
    if product not in PRODUCTS:
        raise HTTPException(status_code=422, detail="Unknown account type")
    if product == "FUTURE_FORWARD" and age >= 25 or product != "FUTURE_FORWARD" and age < 18:
        raise HTTPException(status_code=422, detail="This account isn't available at your age — try Future Forward (under 25)")
    phone = valid_gh_mobile(payload.phone)
    _qr_limit(f"open:{phone}", "onboarding", 5, 3600)
    taken = (await session.execute(select(m.CBUser.username).where(m.CBUser.phone == phone))).first()
    if taken:
        raise HTTPException(status_code=409, detail="This number is already registered — use “Register for mobile banking”")
    resume = secrets.token_urlsafe(24)
    a = Onboarding(application_id=_id("onb"), kind="OPEN", status="STARTED", resume_secret_hash=_secret_hash(resume),
                   data={"full_name": full_name, "phone": phone, "email": valid_email(payload.email),
                         "date_of_birth": dob.isoformat(), "ghana_card": card, "product": product},
                   created_at=_now(), updated_at=_now())
    v, code = await start_verification(session, purpose="onboarding_phone", phone=phone, username=None,
                                       payload={"application_id": a.application_id},
                                       message="First National Bank: {code} is your code to open your account. Never share it.")
    a.verification_id = v.verification_id
    session.add(a)
    await session.commit()
    return {**_app_out(a), "resume_token": resume, **_test(code)}


class ResumeIn(BaseModel):
    resume_token: str


@router.post("/api/onboarding/{application_id}/resume")
async def onboarding_resume(application_id: str, payload: ResumeIn, session=Depends(m.get_session)):
    a = await _load_app(session, application_id, payload.resume_token)
    out = _app_out(a)
    if a.status == "STARTED":  # code may have expired — send a fresh one
        phone = (a.data or {}).get("phone")
        v, code = await start_verification(session, purpose="onboarding_phone", phone=phone, username=None,
                                           payload={"application_id": a.application_id},
                                           message="First National Bank: {code} is your code to continue. Never share it.")
        a.verification_id = v.verification_id
        await session.commit()
        out.update(_test(code))
    return out


class CodeIn(BaseModel):
    resume_token: str
    code: str


@router.post("/api/onboarding/{application_id}/verify-phone")
async def onboarding_phone(application_id: str, payload: CodeIn, session=Depends(m.get_session)):
    a = await _load_app(session, application_id, payload.resume_token)
    v = await check_verification(session, a.verification_id, payload.code, "onboarding_phone")
    v.status = "USED"
    a.status = "PHONE_VERIFIED"
    a.updated_at = _now()
    await session.commit()
    return _app_out(a)


class SelfieIn(BaseModel):
    resume_token: str
    image_base64: str


@router.post("/api/onboarding/{application_id}/identity")
async def onboarding_identity(application_id: str, payload: SelfieIn, session=Depends(m.get_session)):
    """Selfie + Ghana Card check. Sandbox until an NIA-licensed provider is connected."""
    a = await _load_app(session, application_id, payload.resume_token)
    if a.status not in ("PHONE_VERIFIED", "ID_CHECKED"):
        raise HTTPException(status_code=409, detail="Verify your phone number first")
    try:
        raw = base64.b64decode(payload.image_base64, validate=False)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail="The photo couldn't be read") from exc
    if len(raw) < 5_000:
        raise HTTPException(status_code=422, detail="Take a clear photo of your face")
    data = dict(a.data or {})
    data["selfie_sha256"] = hashlib.sha256(raw).hexdigest()
    if KYC_PROVIDER == "sandbox":
        data["kyc"] = {"provider": "sandbox", "result": "verified (sandbox)",
                       "note": "Format and selfie checked only. Not verified with the NIA."}
    else:  # pragma: no cover - a real provider plugs in here
        raise HTTPException(status_code=503, detail="Identity check provider not configured")
    a.data = data
    a.status = "ID_CHECKED"
    a.updated_at = _now()
    await session.commit()
    return _app_out(a)


OCCUPATIONS = ["Salaried employee", "Self-employed / trader", "Business owner", "Civil / public servant", "Student",
               "Unemployed", "Retired", "Farmer / fisher", "Artisan", "Professional (doctor, lawyer, engineer…)", "Other"]
SOURCES = ["Salary", "Business income", "Allowance from family", "Pension", "Investments", "Remittances from abroad",
           "Farming", "Other"]
INCOME_BANDS = ["Below GHS 1,000", "GHS 1,000 – 5,000", "GHS 5,000 – 20,000", "GHS 20,000 – 50,000", "Above GHS 50,000"]
PURPOSES = ["Salary / everyday banking", "Savings", "Business transactions", "School fees and allowances",
            "Receiving money from abroad", "Other"]
RELATIONSHIPS = ["Spouse", "Parent", "Child", "Sibling", "Relative", "Friend", "Guardian"]
GENDERS = ["Female", "Male"]


@router.get("/api/onboarding/options")
async def onboarding_options():
    """Choices for the account-opening form, so the app and the bank's rules can't drift apart."""
    return {"products": [{"key": k, "label": v} for k, v in PRODUCTS.items()], "occupations": OCCUPATIONS,
            "sources_of_funds": SOURCES, "income_bands": INCOME_BANDS, "purposes": PURPOSES,
            "relationships": RELATIONSHIPS, "genders": GENDERS}


class NextOfKinIn(BaseModel):
    full_name: str = Field(..., max_length=120)
    relationship: str = Field(..., max_length=30)
    phone: str = Field(..., max_length=20)


class ProfileIn(BaseModel):
    resume_token: str
    gender: str = Field(..., max_length=10)
    email: str | None = Field(None, max_length=120)
    digital_address: str = Field(..., max_length=12)
    residential_address: str = Field(..., max_length=160)
    occupation: str = Field(..., max_length=60)
    employer: str | None = Field(None, max_length=120)
    source_of_funds: str = Field(..., max_length=40)
    monthly_income: str = Field(..., max_length=40)
    purpose: str = Field(..., max_length=60)
    next_of_kin: NextOfKinIn


def _pick(value: str, allowed: list[str], what: str) -> str:
    if value not in allowed:
        raise HTTPException(status_code=422, detail=f"Choose your {what} from the list")
    return value


@router.post("/api/onboarding/{application_id}/profile")
async def onboarding_profile(application_id: str, payload: ProfileIn, session=Depends(m.get_session)):
    """Know-your-customer details banks in Ghana collect: address, work, money and next of kin."""
    a = await _load_app(session, application_id, payload.resume_token)
    if a.status not in ("ID_CHECKED", "PROFILE_DONE"):
        raise HTTPException(status_code=409, detail="Finish the identity check first")
    gps = payload.digital_address.strip().upper()
    if not GPS_RE.match(gps):
        raise HTTPException(status_code=422, detail="Digital address looks like GA-123-4567 (GhanaPost GPS)")
    addr = " ".join(payload.residential_address.split())
    if len(addr) < 5:
        raise HTTPException(status_code=422, detail="Enter your house number and street or area")
    occupation = _pick(payload.occupation, OCCUPATIONS, "occupation")
    employer = " ".join((payload.employer or "").split())[:120]
    if occupation in ("Salaried employee", "Civil / public servant") and len(employer) < 2:
        raise HTTPException(status_code=422, detail="Enter your employer's name")
    nok_phone = valid_gh_mobile(payload.next_of_kin.phone)
    d = dict(a.data or {})
    if nok_phone == d.get("phone"):
        raise HTTPException(status_code=422, detail="Your next of kin needs their own phone number")
    d.update({
        "gender": _pick(payload.gender, GENDERS, "gender"),
        "email": valid_email(payload.email) or d.get("email", ""),
        "digital_address": gps, "residential_address": addr, "occupation": occupation, "employer": employer,
        "source_of_funds": _pick(payload.source_of_funds, SOURCES, "source of funds"),
        "monthly_income": _pick(payload.monthly_income, INCOME_BANDS, "monthly income"),
        "purpose": _pick(payload.purpose, PURPOSES, "reason for the account"),
        "next_of_kin": {"full_name": valid_name(payload.next_of_kin.full_name),
                        "relationship": _pick(payload.next_of_kin.relationship, RELATIONSHIPS, "relationship"),
                        "phone": nok_phone},
    })
    a.data = d
    a.status = "PROFILE_DONE"
    a.updated_at = _now()
    await session.commit()
    return _app_out(a)


class CredentialsIn(BaseModel):
    resume_token: str
    username: str
    password: str


def _check_new_passcode(code: str) -> str:
    """The 5-digit app passcode chosen during registration; returns its hash."""
    import features5
    weak = features5._pc_weak(code)
    if weak:
        raise HTTPException(status_code=422, detail=weak)
    return features5._pc_hash(code)


def _check_credentials(username: str, password: str) -> None:
    if not re.match(r"^[a-zA-Z0-9_.]{4,30}$", username or ""):
        raise HTTPException(status_code=422, detail="Username: 4–30 letters, numbers, dots or underscores")
    if len(password or "") < 8 or password.isdigit() or password.isalpha():
        raise HTTPException(status_code=422, detail="Password: at least 8 characters, mixing letters and numbers")


@router.post("/api/onboarding/{application_id}/complete")
async def onboarding_complete(application_id: str, payload: CredentialsIn, session=Depends(m.get_session)):
    a = await _load_app(session, application_id, payload.resume_token)
    if a.status != "PROFILE_DONE":
        raise HTTPException(status_code=409, detail="Finish your details first")
    _check_credentials(payload.username, payload.password)
    if await session.get(m.CBUser, payload.username):
        raise HTTPException(status_code=409, detail="That username is taken")
    d = a.data or {}
    if (await session.execute(select(m.CBUser.username).where(m.CBUser.ghana_card == d["ghana_card"]))).first():
        raise HTTPException(status_code=409, detail="This Ghana Card already has a First National Bank profile.")
    user = m.CBUser(username=payload.username, password=m.hash_password(payload.password), full_name=d["full_name"],
                    email=d.get("email") or "", phone=d["phone"], country="GH", ghana_card=d["ghana_card"])
    session.add(user)
    acc = m.Account(account_id=f"acc-{uuid.uuid4().hex[:8]}", username=payload.username, balance=0.0, currency="GHS",
                    name=PRODUCTS[d["product"]])
    if hasattr(acc, "product_name"):
        acc.product_name = PRODUCTS[d["product"]]
    session.add(acc)
    a.status = "COMPLETED"
    a.updated_at = _now()
    await session.flush()
    await m._notify(session, payload.username, title="Welcome to First National Bank",
                    body=f"Your {PRODUCTS[d['product']]} ({acc.account_id}) is open. Fund it by MoMo top-up or a transfer.",
                    category="Accounts", kind="account")
    await session.commit()
    return {"status": "COMPLETED", "username": payload.username, "account_id": acc.account_id,
            "product": PRODUCTS[d["product"]], "kyc": d.get("kyc")}


class EnrolStartIn(BaseModel):
    account_number: str = Field(..., max_length=40)
    phone: str = Field(..., max_length=20)
    ghana_card: str = Field(..., max_length=20)


@router.post("/api/onboarding/enrol")
async def enrol_start(payload: EnrolStartIn, session=Depends(m.get_session)):
    """Existing customer, no app login yet: prove you hold the phone on file for the account."""
    number = payload.account_number.strip()
    _qr_limit(f"enrol:{number}", "onboarding", 5, 3600)
    card = payload.ghana_card.strip().upper()
    if not GHANA_CARD.match(card):
        raise HTTPException(status_code=422, detail="Ghana Card number looks like GHA-123456789-0")
    acc = await session.get(m.Account, number)
    phone = features2._local_number(payload.phone)
    user = await session.get(m.CBUser, acc.username) if acc is not None else None
    # Same answer whatever is wrong: no probing for account numbers. All three must match what
    # the bank holds — account, the phone on file, and the Ghana Card on file.
    if (user is None or features2._local_number(user.phone or "") != phone
            or not user.ghana_card or not hmac.compare_digest(user.ghana_card, card)):
        raise HTTPException(status_code=404, detail="We couldn't match those details with our records. "
                                                    "Check them, or visit a branch with your Ghana Card.")
    resume = secrets.token_urlsafe(24)
    a = Onboarding(application_id=_id("enr"), kind="ENROL", status="STARTED", resume_secret_hash=_secret_hash(resume),
                   data={"username": user.username, "account_ending": acc.account_id[-4:]},
                   created_at=_now(), updated_at=_now())
    v, code = await start_verification(session, purpose="onboarding_phone", phone=phone, username=None,
                                       payload={"application_id": a.application_id},
                                       message="First National Bank: {code} is your code to set up the app. Never share it.")
    a.verification_id = v.verification_id
    session.add(a)
    await session.commit()
    return {"application_id": a.application_id, "resume_token": resume, "status": a.status, **_test(code)}


class EnrolCompleteIn(BaseModel):
    resume_token: str
    code: str
    password: str
    passcode: str = Field(..., max_length=5)


@router.post("/api/onboarding/enrol/{application_id}/complete")
async def enrol_complete(application_id: str, payload: EnrolCompleteIn, session=Depends(m.get_session)):
    a = await _load_app(session, application_id, payload.resume_token)
    if a.kind != "ENROL" or a.status == "COMPLETED":
        raise HTTPException(status_code=409, detail="This enrolment is already finished")
    v = await check_verification(session, a.verification_id, payload.code, "onboarding_phone")
    username = (a.data or {})["username"]
    _check_credentials(username, payload.password)
    passcode_hash = _check_new_passcode(payload.passcode)
    v.status = "USED"
    user = await session.get(m.CBUser, username)
    user.password = m.hash_password(payload.password)
    user.passcode_hash, user.passcode_failed = passcode_hash, 0
    a.status = "COMPLETED"
    await m._notify(session, username, title="App set up", body="You set up the First National Bank app on a new phone.",
                    category="Security", kind="security")
    await session.commit()
    return {"status": "COMPLETED", "username": username}


# ── Foreign currency accounts for existing customers ────────────────────────────────────────
#
# The way banks in Ghana do it: only for a customer already verified with a Ghana Card, through
# a short form (which kind of account, why, where the money will come from), a declaration and
# consent, then a code to the phone on file. Two kinds, as the Bank of Ghana separates them:
#   FCA — Foreign Currency Account: funded only from abroad (remittances, foreign income,
#         transfers in). No local cash; currency bought in Ghana can't be paid in.
#   FEA — Foreign Exchange Account: foreign cash and currency bought locally.

FOREIGN_TYPES = {
    "FCA": {"label": "Foreign Currency Account (FCA)",
            "summary": "For money from abroad — remittances, salary or income paid from outside Ghana.",
            "rules": ["Funded only by transfers from abroad", "No local cash deposits",
                      "Currency bought in Ghana can't be paid in"]},
    "FEA": {"label": "Foreign Exchange Account (FEA)",
            "summary": "For foreign cash and foreign currency you buy in Ghana.",
            "rules": ["Foreign cash deposits accepted", "Buy foreign currency from your cedi account",
                      "Money can't be moved from an FEA into an FCA"]},
}
FOREIGN_CURRENCIES = ["USD", "GBP", "EUR"]
FOREIGN_PURPOSES = ["Receiving money from family abroad", "Salary or income paid from abroad", "Savings in foreign currency",
                    "School fees abroad", "Travel", "Business or trade", "Other"]
FOREIGN_SOURCES = {
    "FCA": ["Remittances from abroad", "Salary paid from abroad", "Foreign business income", "Pension paid from abroad", "Other income from abroad"],
    "FEA": ["Foreign cash I hold", "Currency bought from my cedi account", "Export proceeds", "Local payments in foreign currency"],
}
FOREIGN_MONTHLY = ["Below 500", "500 – 2,000", "2,000 – 10,000", "Above 10,000"]


@router.get("/api/accounts/foreign/options")
async def foreign_options(username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    held = (await session.execute(select(m.Account).where(m.Account.username == username, m.Account.currency != "GHS"))).scalars().all()
    have = [{"currency": a.currency, "type": features2.fx_kind(a).upper(), "account_id": a.account_id} for a in held]
    return {"types": [{"key": k, **v} for k, v in FOREIGN_TYPES.items()], "currencies": FOREIGN_CURRENCIES,
            "purposes": FOREIGN_PURPOSES, "sources": FOREIGN_SOURCES, "monthly_bands": FOREIGN_MONTHLY, "held": have}


class ForeignStartIn(BaseModel):
    account_type: str = Field(..., max_length=3)
    currency: str = Field(..., max_length=3)
    purpose: str = Field(..., max_length=60)
    source_of_funds: str = Field(..., max_length=60)
    expected_monthly: str = Field(..., max_length=30)
    declaration: bool


@router.post("/api/accounts/foreign/start")
async def foreign_start(payload: ForeignStartIn, username: str = Depends(m._get_current_username),
                        session=Depends(m.get_session)):
    kind, ccy = payload.account_type.upper(), payload.currency.upper()
    if kind not in FOREIGN_TYPES:
        raise HTTPException(status_code=422, detail="Choose FCA or FEA")
    if ccy not in FOREIGN_CURRENCIES:
        raise HTTPException(status_code=422, detail="Choose USD, GBP or EUR")
    if payload.purpose not in FOREIGN_PURPOSES:
        raise HTTPException(status_code=422, detail="Choose the main reason for the account")
    if payload.source_of_funds not in FOREIGN_SOURCES[kind]:
        raise HTTPException(status_code=422, detail="Choose where the money will come from")
    if payload.expected_monthly not in FOREIGN_MONTHLY:
        raise HTTPException(status_code=422, detail="Choose how much you expect each month")
    if not payload.declaration:
        raise HTTPException(status_code=422, detail="Please confirm the declaration")
    _qr_limit(username, "foreign_open", 5, 3600)
    user = await session.get(m.CBUser, username)
    if user.protect_until and user.protect_until > _now():
        raise HTTPException(status_code=423, detail=m.PROTECT_MESSAGE)
    has_local = (await session.execute(select(m.Account.account_id).where(
        m.Account.username == username, m.Account.currency == "GHS"))).first()
    if not has_local:
        raise HTTPException(status_code=409, detail="You need a cedi account with us first.")
    held = (await session.execute(select(m.Account).where(m.Account.username == username, m.Account.currency == ccy))).scalars().all()
    if any(features2.fx_kind(a) == kind.lower() for a in held):
        raise HTTPException(status_code=409, detail=f"You already have a {ccy} {kind}.")
    v, code = await start_verification(
        session, purpose="foreign_open", phone=getattr(user, "phone", None), username=username,
        payload={"type": kind, "currency": ccy, "purpose": payload.purpose, "source": payload.source_of_funds,
                 "monthly": payload.expected_monthly},
        message="First National Bank: {code} is your code to open a foreign currency account. Never share it.")
    await session.commit()
    return {"verification_id": v.verification_id, **_test(code)}


class ForeignCompleteIn(BaseModel):
    verification_id: str = Field(..., max_length=40)
    code: str = Field(..., max_length=6)


@router.post("/api/accounts/foreign/complete")
async def foreign_complete(payload: ForeignCompleteIn, username: str = Depends(m._get_current_username),
                           session=Depends(m.get_session)):
    v = await check_verification(session, payload.verification_id, payload.code, "foreign_open", username=username)
    d = v.payload or {}
    kind, ccy = d["type"], d["currency"]
    held = (await session.execute(select(m.Account).where(m.Account.username == username, m.Account.currency == ccy))).scalars().all()
    if any(features2.fx_kind(a) == kind.lower() for a in held):
        raise HTTPException(status_code=409, detail=f"You already have a {ccy} {kind}.")
    v.status = "USED"
    label = "Foreign Currency Account" if kind == "FCA" else "Foreign Exchange Account"
    acc = m.Account(account_id=f"acc-{uuid.uuid4().hex[:8]}", username=username, balance=0.0, currency=ccy,
                    name=f"{label} ({ccy})", product_name=f"{label} ({ccy})", account_type=kind.lower())
    session.add(acc)
    await m._notify(session, username, title=f"{ccy} {kind} opened",
                    body=(f"Your {label} in {ccy} ({acc.account_id}) is open. "
                          + ("Ask senders abroad to pay into it with your account number and our SWIFT details."
                             if kind == "FCA" else "Buy currency into it from your cedi account in Foreign currency.")),
                    category="Accounts", kind="account")
    await session.commit()
    return {"status": "OPENED", "account_id": acc.account_id, "currency": ccy, "type": kind, "name": acc.name}


# ── QR payments ─────────────────────────────────────────────────────────────────────────────
#
# Security design, against the known QR attacks (quishing, sticker-over-code swaps, replayed
# screenshots, tampered payloads, double-spend races, account-takeover cash-out):
#
#   1. Bank-signed codes only. A QR carries "FNBQR1.<random id>.<HMAC>" and nothing else — no
#      name, no account number, no amount. Payee, amount and expiry live in the bank's database,
#      so there is nothing in the picture a fraudster can edit, and nothing private to read.
#      Strict format: anything that is not exactly that shape is rejected before any lookup.
#   2. Links are never opened. A QR holding a web address is reported as a phishing warning —
#      the defence against "scan to verify your account" quishing.
#   3. The payee name the payer sees is the bank's own record of the account (masked), never
#      text from the code. A sticker placed over a genuine code shows the fraudster's name.
#   4. One code, one payment. Every receive code pays once and expires after 15 minutes;
#      making a new code voids the customer's older unused ones. A screenshot can't be replayed.
#   5. No double spend: the code and both accounts are row-locked while a payment runs, so two
#      payers racing the same code can't both succeed.
#   6. Limits: GHS 5,000 per QR payment and GHS 10,000 a day; GHS 1,000 a day from a phone
#      added in the last 24 hours (the usual shape of an account-takeover cash-out).
#   7. Rate limits on scanning and paying, so codes can't be enumerated or hammered.
#   8. Every QR payment is fraud-scored with the payee as counterparty, like any transfer.
#   9. Codes can be reported; three reports suspend one.
#  10. The signing key is separate from every other secret and can be rotated: the previous key
#      keeps verifying until its codes have expired (15 minutes).

QR_TTL_MINUTES = 15
QR_MAX_PAYMENT = 5000.0
QR_DAILY_LIMIT = 10000.0
QR_NEW_DEVICE_DAILY = 1000.0
_QR_RE = re.compile(r"^FNBQR1\.[0-9a-f]{24}\.[A-Za-z0-9_-]{24}$")


def _qr_keys() -> list[bytes]:
    keys = []
    for name in ("QR_SIGNING_KEY", "QR_SIGNING_KEY_PREVIOUS"):
        v = os.getenv(name)
        if v:
            keys.append(hashlib.sha256(("qr:" + v).encode()).digest())
    if not keys:  # local development only; production sets QR_SIGNING_KEY
        keys.append(hashlib.sha256(("qr:" + (os.getenv("CORE_BANKING_SERVICE_KEY") or "dev-qr")).encode()).digest())
    return keys


def _qr_sig(key: bytes, code_id: str) -> str:
    return base64.urlsafe_b64encode(hmac.new(key, ("FNBQR1." + code_id).encode(), hashlib.sha256).digest()[:18]).decode()


def sign_qr(code_id: str) -> str:
    return f"FNBQR1.{code_id}.{_qr_sig(_qr_keys()[0], code_id)}"


def verify_qr(payload: str) -> str | None:
    text = (payload or "").strip()
    if len(text) > 64 or not _QR_RE.match(text):
        return None
    _, code_id, sig = text.split(".")
    ok = False
    for key in _qr_keys():  # every key is checked, so timing doesn't reveal which one matched
        ok = hmac.compare_digest(_qr_sig(key, code_id), sig) or ok
    return code_id if ok else None


# Sliding-window limits per customer, in memory (one ledger process; Redis when there are more).
_qr_hits: dict[tuple[str, str], list[float]] = {}


def _qr_limit(username: str, kind: str, limit: int, window: int = 600) -> None:
    now = time.time()
    hits = [t for t in _qr_hits.get((username, kind), []) if now - t < window]
    if len(hits) >= limit:
        raise HTTPException(status_code=429, detail="Too many attempts. Wait a few minutes and try again.")
    hits.append(now)
    _qr_hits[(username, kind)] = hits


class QrCode(m.Base):
    __tablename__ = "cb_qr_codes"

    code_id: Mapped[str] = mapped_column(String, primary_key=True)
    kind: Mapped[str] = mapped_column(String)  # REQUEST | MERCHANT
    username: Mapped[str] = mapped_column(String, index=True)
    account_id: Mapped[str] = mapped_column(String)
    amount: Mapped[float | None] = mapped_column(Numeric(18, 2), nullable=True)
    note: Mapped[str | None] = mapped_column(String, nullable=True)
    single_use: Mapped[bool] = mapped_column(Boolean, default=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # ACTIVE | USED | SUSPENDED | EXPIRED | REPLACED
    status: Mapped[str] = mapped_column(String, default="ACTIVE")
    reports: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    paid_tx: Mapped[str | None] = mapped_column(String, nullable=True)
    paid_amount: Mapped[float | None] = mapped_column(Numeric(18, 2), nullable=True)
    paid_by: Mapped[str | None] = mapped_column(String, nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


QR_BACKFILL = (
    "ALTER TABLE cb_momo_wallets ADD COLUMN IF NOT EXISTS linked_account_id VARCHAR",
    "ALTER TABLE cb_issued_documents ADD COLUMN IF NOT EXISTS pdf BYTEA",
    "ALTER TABLE cb_qr_codes ADD COLUMN IF NOT EXISTS paid_tx VARCHAR",
    "ALTER TABLE cb_qr_codes ADD COLUMN IF NOT EXISTS paid_amount NUMERIC(18,2)",
    "ALTER TABLE cb_qr_codes ADD COLUMN IF NOT EXISTS paid_by VARCHAR",
    "ALTER TABLE cb_qr_codes ADD COLUMN IF NOT EXISTS paid_at TIMESTAMPTZ",
)


class QrRequestIn(BaseModel):
    account_id: str = Field(..., max_length=64)
    amount: float | None = Field(None, gt=0, le=QR_MAX_PAYMENT)
    note: str | None = Field(None, max_length=60)


def _mask_name(name: str) -> str:
    parts = [p for p in (name or "").split() if p]
    if not parts:
        return "FNB customer"
    return " ".join([parts[0]] + [p[0] + "•" * min(4, len(p) - 1) for p in parts[1:]])


@router.post("/api/qr/request")
async def qr_request(payload: QrRequestIn, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    """A fresh code someone scans to pay you: pays once, expires in 15 minutes, voids older ones."""
    _qr_limit(username, "request", 30)
    acc = await m._owned_account(session, username, payload.account_id)
    if acc.currency != "GHS":
        raise HTTPException(status_code=422, detail="QR payments are in cedis")
    # One live code per customer: an older unused code (a screenshot, a printed copy) stops working.
    olds = (await session.execute(select(QrCode).where(QrCode.username == username, QrCode.status == "ACTIVE",
                                                       QrCode.kind == "REQUEST"))).scalars().all()
    for o in olds:
        o.status = "REPLACED"
    q = QrCode(code_id=secrets.token_hex(12), kind="REQUEST", username=username, account_id=acc.account_id,
               amount=payload.amount, note=(payload.note or "").strip()[:60] or None, single_use=True,
               expires_at=_now() + timedelta(minutes=QR_TTL_MINUTES), status="ACTIVE", reports=0, created_at=_now())
    session.add(q)
    owner = await session.get(m.CBUser, username)
    await session.commit()
    return {"payload": sign_qr(q.code_id), "code_ref": q.code_id[-6:], "expires_at": q.expires_at.isoformat(),
            "amount": payload.amount, "note": q.note, "account_ending": acc.account_id[-4:],
            "shown_as": _mask_name(getattr(owner, "full_name", "") or username)}


async def _resolve(session, payload: str, lock: bool = False):
    text = (payload or "").strip()
    code_id = verify_qr(text)
    if code_id is None:
        looks_link = bool(re.match(r"^(https?://|www\.)", text, re.I)) or "://" in text
        return None, {"verified": False, "kind": "link" if looks_link else "unknown",
                      "warning": ("This QR code opens a web link. First National Bank QR codes never do — this may "
                                  "be a phishing attempt. Don't enter your details anywhere it leads.")
                      if looks_link else "This is not a verified First National Bank QR code. Don't pay it."}
    stmt = select(QrCode).where(QrCode.code_id == code_id)
    if lock:
        stmt = stmt.with_for_update()
    q = (await session.execute(stmt)).scalar_one_or_none()
    if q is None:
        return None, {"verified": False, "kind": "unknown", "warning": "This code isn't recognised. Don't pay it."}
    if q.status == "USED":
        return None, {"verified": False, "kind": "inactive", "warning": "This code has already been paid. Ask for a new one."}
    if q.status in ("REPLACED", "EXPIRED"):
        return None, {"verified": False, "kind": "expired", "warning": "This code is no longer valid. Ask for a new one."}
    if q.status != "ACTIVE":
        return None, {"verified": False, "kind": "inactive", "warning": f"This code is {q.status.lower()} and can't be paid."}
    if q.expires_at and q.expires_at < _now():
        q.status = "EXPIRED"
        await session.commit()
        return None, {"verified": False, "kind": "expired", "warning": "This code has expired. Ask for a new one."}
    return q, None


class QrResolveIn(BaseModel):
    payload: str = Field(..., max_length=2048)


@router.post("/api/qr/resolve")
async def qr_resolve(body: QrResolveIn, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    _qr_limit(username, "resolve", 40)
    q, problem = await _resolve(session, body.payload)
    if problem:
        return problem
    owner = await session.get(m.CBUser, q.username)
    return {"verified": True, "kind": q.kind, "payee": _mask_name(getattr(owner, "full_name", "") or q.username),
            "account_ending": q.account_id[-4:], "bank": "First National Bank", "amount": float(q.amount) if q.amount else None,
            "note": q.note, "expires_at": q.expires_at.isoformat() if q.expires_at else None,
            "own_code": q.username == username, "max_amount": QR_MAX_PAYMENT}


class QrPayIn(BaseModel):
    payload: str = Field(..., max_length=64)
    from_account_id: str = Field(..., max_length=64)
    amount: float | None = Field(None, gt=0)
    device_id: str | None = Field(None, max_length=128)


async def _qr_paid_today(session, account_ids: list[str]) -> float:
    start = _now().replace(hour=0, minute=0, second=0, microsecond=0)
    rows = (await session.execute(select(m.Transaction.amount).where(
        m.Transaction.account_id.in_(account_ids), m.Transaction.at >= start,
        m.Transaction.merchant.like("QR payment to %")))).scalars().all()
    return sum(-float(a) for a in rows if float(a) < 0)


@router.post("/api/qr/pay")
async def qr_pay(body: QrPayIn, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    _qr_limit(username, "pay", 10)
    q, problem = await _resolve(session, body.payload, lock=True)
    if problem:
        raise HTTPException(status_code=422, detail=problem["warning"])
    if q.username == username:
        raise HTTPException(status_code=422, detail="You can't pay into your own account with a QR code. Use Transfer to move money between your accounts.")
    amount = round(float(q.amount) if q.amount else float(body.amount or 0), 2)
    if amount <= 0:
        raise HTTPException(status_code=422, detail="Enter the amount")
    if body.amount and q.amount and abs(float(body.amount) - float(q.amount)) > 0.001:
        raise HTTPException(status_code=422, detail="The amount on this code can't be changed")
    if amount > QR_MAX_PAYMENT:
        raise HTTPException(status_code=422, detail=f"QR payments are up to GHS {QR_MAX_PAYMENT:,.0f}. Use Transfer for more.")

    mine = (await session.execute(select(m.Account.account_id).where(m.Account.username == username))).scalars().all()
    today = await _qr_paid_today(session, list(mine) or [body.from_account_id])
    limit = QR_DAILY_LIMIT
    if body.device_id:
        dev = (await session.execute(select(Device).where(Device.username == username, Device.device_id == body.device_id))).scalar_one_or_none()
        if dev is None or dev.first_seen > _now() - timedelta(hours=24):
            limit = QR_NEW_DEVICE_DAILY
    if today + amount > limit:
        left = max(0.0, limit - today)
        raise HTTPException(status_code=422, detail=(
            f"That would pass your QR limit for today (GHS {limit:,.0f}"
            + (", lower on a phone added in the last 24 hours" if limit == QR_NEW_DEVICE_DAILY else "")
            + f"). You can still send GHS {left:,.2f} by QR today."))

    src = await m._owned_account(session, username, body.from_account_id)
    # Lock both balances for the length of this payment (in a fixed order, so two payments
    # between the same accounts can't deadlock).
    ids = sorted({src.account_id, q.account_id})
    locked = {a.account_id: a for a in (await session.execute(
        select(m.Account).where(m.Account.account_id.in_(ids)).order_by(m.Account.account_id).with_for_update())).scalars().all()}
    src, dst = locked[src.account_id], locked[q.account_id]
    if float(src.balance) < amount:
        raise HTTPException(status_code=409, detail="There is not enough in that account")
    ref = _id("cb-qr")
    try:
        await m.score_for_fraud(transaction_id=ref, account_id=src.account_id, amount=amount, currency=src.currency,
                                merchant_category="QR_PAYMENT", counterparty_ref=dst.account_id, device_id=body.device_id)
    except m.FraudRefused as exc:
        if exc.decision in m.FRAUD_CHALLENGE:
            raise HTTPException(status_code=409, detail="This QR payment needs extra checks, so it wasn't sent. "
                                "Nothing left your account — please call 0800 770 522.") from exc
        raise
    owner = await session.get(m.CBUser, q.username)
    payee = _mask_name(getattr(owner, "full_name", "") or q.username)
    payer = await session.get(m.CBUser, username)
    payer_name = _mask_name(getattr(payer, "full_name", "") or username)
    src.balance = float(src.balance) - amount
    dst.balance = float(dst.balance) + amount
    session.add(m.Transaction(transaction_id=ref, account_id=src.account_id, amount=-amount, currency="GHS",
                              merchant=f"QR payment to {payee}", at=_now(), status="COMPLETED", type="payment_out",
                              counterparty_account_id=dst.account_id))
    session.add(m.Transaction(transaction_id=ref, account_id=dst.account_id, amount=amount, currency="GHS",
                              merchant=f"QR payment from {payer_name}", at=_now(), status="COMPLETED", type="transfer_in"))
    q.status = "USED"
    q.paid_tx, q.paid_amount, q.paid_by, q.paid_at = ref, amount, payer_name, _now()
    await m._notify(session, username, title="QR payment sent", body=f"GHS {amount:,.2f} to {payee}",
                    category="Transactions", amount=amount, currency="GHS")
    await m._notify(session, q.username, title="Money in", body=f"GHS {amount:,.2f} from {payer_name} by QR",
                    category="Transactions", amount=amount, currency="GHS")
    await session.commit()
    return {"status": "COMPLETED", "transaction_id": ref, "payee": payee, "amount": amount,
            "account_ending": dst.account_id[-4:]}


@router.get("/api/qr/status")
async def qr_status(payload: str = Query(..., max_length=64), username: str = Depends(m._get_current_username),
                    session=Depends(m.get_session)):
    """For the person showing the code: has it been paid yet? Only the code's owner can ask."""
    code_id = verify_qr(payload)
    q = await session.get(QrCode, code_id) if code_id else None
    if q is None or q.username != username:
        raise HTTPException(status_code=404, detail="Not found")
    status = q.status
    if status == "ACTIVE" and q.expires_at and q.expires_at < _now():
        status = "EXPIRED"
    return {"status": status, "paid_amount": float(q.paid_amount) if q.paid_amount else None,
            "paid_by": q.paid_by, "transaction_id": q.paid_tx,
            "expires_at": q.expires_at.isoformat() if q.expires_at else None}


class QrReportIn(BaseModel):
    payload: str = Field(..., max_length=2048)
    reason: str | None = Field(None, max_length=200)


@router.post("/api/qr/report")
async def qr_report(body: QrReportIn, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    _qr_limit(username, "report", 10)
    code_id = verify_qr(body.payload)
    if code_id:
        q = await session.get(QrCode, code_id)
        if q is not None and q.username != username:
            q.reports = int(q.reports or 0) + 1
            if q.reports >= 3:
                q.status = "SUSPENDED"
            await session.commit()
    return {"status": "RECEIVED", "message": "Thanks — our fraud team will look at this code."}
