"""
Core banking ledger + simple auth and account management, now backed by Postgres.

The app does NOT call this directly for payments. Flow: App → Gateway → Fraud → Ledger.
Run ledger:  uvicorn main:app --reload --port 8001
Run gateway: uvicorn gateway:app --reload --port 8002
"""
import asyncio
import logging
import os
import base64
import hashlib
import time as _time
import hmac
import json
from pathlib import Path

import httpx

_env_file = Path(__file__).resolve().parent / ".env"
if _env_file.exists():
    from dotenv import load_dotenv
    load_dotenv(_env_file)
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, HTTPException, Depends, Header, Request

import otp_sms
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel
from sqlalchemy import text as sa_text
from sqlalchemy import (
    JSON,
    Boolean,
    String,
    Float,
    DateTime,
    Integer,
    ForeignKey,
    Numeric,
    select,
    func,
    text,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, selectinload

security = HTTPBasic()


class Base(DeclarativeBase):
    pass


class CBUser(Base):
    __tablename__ = "cb_users"

    username: Mapped[str] = mapped_column(String, primary_key=True)
    password: Mapped[str] = mapped_column(String, nullable=False)
    full_name: Mapped[str] = mapped_column(String, nullable=False)
    email: Mapped[str | None] = mapped_column(String, nullable=True)
    phone: Mapped[str | None] = mapped_column(String, nullable=True)
    country: Mapped[str | None] = mapped_column(String, nullable=True)
    # National ID (Ghana Card) on file: one profile per card, and enrolment must match it.
    ghana_card: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    # Protection mode: while set, no money can leave this customer's accounts (reported fraud,
    # stolen phone, hacked account). Only the bank — not the app — can lift it early.
    protect_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    protect_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    # 5-digit app passcode: PBKDF2 like the password, with its own failure count.
    passcode_hash: Mapped[str | None] = mapped_column(String, nullable=True)
    passcode_failed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # inContact: transaction alerts only at or above this amount (None = every transaction).
    incontact_threshold: Mapped[float | None] = mapped_column(Numeric(18, 2), nullable=True)
    # Which notification categories and channels the customer wants (see features3.prefs_of).
    notification_prefs: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    accounts: Mapped[list["Account"]] = relationship(back_populates="user")


class Account(Base):
    __tablename__ = "cb_accounts"

    account_id: Mapped[str] = mapped_column(String, primary_key=True)
    username: Mapped[str] = mapped_column(String, ForeignKey("cb_users.username"), index=True)
    balance: Mapped[float] = mapped_column(Numeric(18, 2), default=10_000.0)
    currency: Mapped[str] = mapped_column(String, default="USD")
    name: Mapped[str | None] = mapped_column(String, nullable=True)
    daily_limit: Mapped[float | None] = mapped_column(Numeric(18, 2), nullable=True)
    # What the customer sees on the Accounts screen: the product they hold, and which group
    # it is listed under. "name" stays as the free-text nickname it always was.
    product_name: Mapped[str | None] = mapped_column(String, nullable=True)
    account_type: Mapped[str | None] = mapped_column(String, nullable=True)  # cheque | savings
    sort_code: Mapped[str | None] = mapped_column(String, nullable=True)
    # Hidden from the list by "Edit accounts" without deleting anything.
    is_hidden: Mapped[bool] = mapped_column(Boolean, default=False)
    display_order: Mapped[int] = mapped_column(Integer, default=0)

    user: Mapped[CBUser] = relationship(back_populates="accounts")
    transactions: Mapped[list["Transaction"]] = relationship(back_populates="account")


class Transaction(Base):
    __tablename__ = "cb_transactions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    transaction_id: Mapped[str] = mapped_column(String, index=True)
    account_id: Mapped[str] = mapped_column(String, ForeignKey("cb_accounts.account_id"), index=True)
    amount: Mapped[float] = mapped_column(Numeric(18, 2))
    currency: Mapped[str] = mapped_column(String, default="USD")
    merchant: Mapped[str | None] = mapped_column(String, nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    status: Mapped[str | None] = mapped_column(String, nullable=True)
    type: Mapped[str | None] = mapped_column(String, nullable=True)
    fraud_label: Mapped[str | None] = mapped_column(String, nullable=True)
    counterparty_account_id: Mapped[str | None] = mapped_column(String, nullable=True)

    account: Mapped[Account] = relationship(back_populates="transactions")



# ── Retail banking objects the app screens need ────────────────────────────────────────────
#
# These exist so the FNB screens are backed by real records rather than hard-coded arrays: a
# card has a status that survives a restart, a recipient is saved once and reused, and a
# notification is written by the same code that moves the money. Everything here is keyed by
# username, because that is what the session already carries.


class Card(Base):
    __tablename__ = "cb_cards"

    card_id: Mapped[str] = mapped_column(String, primary_key=True)
    username: Mapped[str] = mapped_column(String, ForeignKey("cb_users.username"), index=True)
    account_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # Only ever the last four. A full PAN has no business being in this database.
    last4: Mapped[str] = mapped_column(String)
    brand: Mapped[str] = mapped_column(String, default="VISA")
    card_type: Mapped[str] = mapped_column(String, default="Debit")
    product_name: Mapped[str] = mapped_column(String, default="PLATINUM CARDS")
    expiry: Mapped[str] = mapped_column(String, default="03/28")
    # ACTIVE | BLOCKED | CANCELLED | ORDERED. Blocked is reversible by the customer; cancelled is not.
    status: Mapped[str] = mapped_column(String, default="ACTIVE")
    # Card controls. None means the default (on), except international which defaults off.
    online_enabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    international_enabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    atm_enabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    contactless_enabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    daily_limit: Mapped[float | None] = mapped_column(Numeric(18, 2), nullable=True)
    pin_hash: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


class Recipient(Base):
    __tablename__ = "cb_recipients"

    recipient_id: Mapped[str] = mapped_column(String, primary_key=True)
    username: Mapped[str] = mapped_column(String, ForeignKey("cb_users.username"), index=True)
    name: Mapped[str] = mapped_column(String)
    account_number: Mapped[str] = mapped_column(String)
    bank_name: Mapped[str] = mapped_column(String)
    sort_code: Mapped[str | None] = mapped_column(String, nullable=True)
    last_paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    nickname: Mapped[str | None] = mapped_column(String, nullable=True)
    is_favourite: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # LOCAL (Ghana bank or MoMo wallet) | GLOBAL (SWIFT)
    kind: Mapped[str | None] = mapped_column(String, nullable=True)
    my_reference: Mapped[str | None] = mapped_column(String, nullable=True)
    their_reference: Mapped[str | None] = mapped_column(String, nullable=True)
    branch: Mapped[str | None] = mapped_column(String, nullable=True)
    country: Mapped[str | None] = mapped_column(String, nullable=True)
    swift_bic: Mapped[str | None] = mapped_column(String, nullable=True)
    address: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    intermediary_bic: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


class Notification(Base):
    __tablename__ = "cb_notifications"

    notification_id: Mapped[str] = mapped_column(String, primary_key=True)
    username: Mapped[str] = mapped_column(String, ForeignKey("cb_users.username"), index=True)
    kind: Mapped[str] = mapped_column(String, default="transaction")
    title: Mapped[str] = mapped_column(String)
    body: Mapped[str | None] = mapped_column(String, nullable=True)
    category: Mapped[str | None] = mapped_column(String, nullable=True)
    amount: Mapped[float | None] = mapped_column(Numeric(18, 2), nullable=True)
    currency: Mapped[str | None] = mapped_column(String, nullable=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True
    )


class ScheduledPayment(Base):
    __tablename__ = "cb_scheduled_payments"

    scheduled_id: Mapped[str] = mapped_column(String, primary_key=True)
    username: Mapped[str] = mapped_column(String, ForeignKey("cb_users.username"), index=True)
    from_account_id: Mapped[str] = mapped_column(String)
    # Exactly one of these is set: an own-account transfer or a payment to a saved recipient.
    to_account_id: Mapped[str | None] = mapped_column(String, nullable=True)
    recipient_id: Mapped[str | None] = mapped_column(String, nullable=True)
    amount: Mapped[float] = mapped_column(Numeric(18, 2))
    currency: Mapped[str] = mapped_column(String, default="GHS")
    run_on: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    my_reference: Mapped[str | None] = mapped_column(String, nullable=True)
    their_reference: Mapped[str | None] = mapped_column(String, nullable=True)
    payment_type: Mapped[str | None] = mapped_column(String, nullable=True)
    purpose_category: Mapped[str | None] = mapped_column(String, nullable=True)
    # SCHEDULED | SENT | CANCELLED | FAILED | COMPLETED (standing order finished)
    status: Mapped[str] = mapped_column(String, default="SCHEDULED")
    # Standing orders: WEEKLY | FORTNIGHTLY | MONTHLY; None for a one-off payment.
    frequency: Mapped[str | None] = mapped_column(String, nullable=True)
    occurrences_left: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


class HeldPayment(Base):
    """A payment fraud asked the customer to confirm, kept so confirming can actually send it.

    Before this, a held payment was a refusal with nothing behind it: the app said "confirm it
    was you and it can go through", the customer confirmed, and nothing went through because
    nothing had been kept. The id is the transaction id fraud scored, so the decision, the case
    and the ledger row that is eventually written are all the same payment.
    """

    __tablename__ = "cb_held_payments"

    transaction_id: Mapped[str] = mapped_column(String, primary_key=True)
    username: Mapped[str] = mapped_column(String, ForeignKey("cb_users.username"), index=True)
    from_account_id: Mapped[str] = mapped_column(String)
    # Exactly one of these is set, the same as a scheduled payment.
    to_account_id: Mapped[str | None] = mapped_column(String, nullable=True)
    recipient_id: Mapped[str | None] = mapped_column(String, nullable=True)
    amount: Mapped[float] = mapped_column(Numeric(18, 2))
    currency: Mapped[str] = mapped_column(String, default="GHS")
    decision: Mapped[str] = mapped_column(String)
    # HELD (waiting for the code) | COOLING (approved, scam pause) | SENT | EXPIRED | FAILED | CANCELLED
    status: Mapped[str] = mapped_column(String, default="HELD")
    confirmed_via: Mapped[str | None] = mapped_column(String, nullable=True)
    detail: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    payment_type: Mapped[str | None] = mapped_column(String, nullable=True)
    # One-time code (see otp_sms.py). Only the hash is kept.
    otp_hash: Mapped[str | None] = mapped_column(String, nullable=True)
    otp_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    otp_attempts: Mapped[int] = mapped_column(Integer, default=0)
    otp_sends: Mapped[int] = mapped_column(Integer, default=0)
    # Who the money is going to, as the customer will recognise it in the SMS.
    recipient_label: Mapped[str | None] = mapped_column(String, nullable=True)
    # Scam cooling-off: after the code is accepted the payment waits this long, cancellable.
    cooling_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cooling_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


DATABASE_URL = os.getenv(
    "CORE_BANKING_DATABASE_URL",
    os.getenv(
        "DATABASE_URL",
        "postgresql+asyncpg://bankaiuser:bankaidev@localhost:5432/bankaidb",
    ),
)

engine = create_async_engine(DATABASE_URL, echo=False, future=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def get_session() -> AsyncSession:
    async with SessionLocal() as session:
        yield session


logger = logging.getLogger("core_banking")
# Without a handler this logger is silent, and the one message that must never be missed is the
# warning that the service routes are unauthenticated. Uvicorn configures its own loggers and
# not this one, so it is configured here.
if not logging.getLogger().handlers:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

def _log_service_auth_mode() -> None:
    if SERVICE_API_KEY:
        logger.info("service auth ENABLED: platform calls must present X-API-Key")
    else:
        logger.warning(
            "service auth DISABLED: /api/balance, /api/account-profile, /api/customer-accounts, "
            "/api/transactions and /api/service/cards* are open to anything that can reach this "
            "port. Set CORE_BANKING_SERVICE_KEY before exposing it beyond localhost."
        )

app = FastAPI(title="Core Banking Ledger")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5175",
        "http://127.0.0.1:5175",
        "http://localhost:5176",
        "http://127.0.0.1:5176",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


#: Columns added to cb_accounts after it was first created. create_all() only creates tables
#: it cannot see; it will not add a column to one that already exists, so an existing database
#: silently keeps the old shape and every query for the new fields fails at runtime. Applied
#: with IF NOT EXISTS so it is safe to run on every boot.
_ACCOUNT_BACKFILL = (
    "ALTER TABLE cb_accounts ADD COLUMN IF NOT EXISTS product_name VARCHAR",
    "ALTER TABLE cb_accounts ADD COLUMN IF NOT EXISTS account_type VARCHAR",
    "ALTER TABLE cb_accounts ADD COLUMN IF NOT EXISTS sort_code VARCHAR",
    "ALTER TABLE cb_accounts ADD COLUMN IF NOT EXISTS is_hidden BOOLEAN DEFAULT FALSE",
    "ALTER TABLE cb_accounts ADD COLUMN IF NOT EXISTS display_order INTEGER DEFAULT 0",
)


_HELD_BACKFILL = (
    "ALTER TABLE cb_held_payments ADD COLUMN IF NOT EXISTS otp_hash VARCHAR",
    "ALTER TABLE cb_held_payments ADD COLUMN IF NOT EXISTS otp_expires_at TIMESTAMPTZ",
    "ALTER TABLE cb_held_payments ADD COLUMN IF NOT EXISTS otp_attempts INTEGER DEFAULT 0",
    "ALTER TABLE cb_held_payments ADD COLUMN IF NOT EXISTS otp_sends INTEGER DEFAULT 0",
    "ALTER TABLE cb_held_payments ADD COLUMN IF NOT EXISTS recipient_label VARCHAR",
    "ALTER TABLE cb_held_payments ADD COLUMN IF NOT EXISTS cooling_minutes INTEGER",
    "ALTER TABLE cb_held_payments ADD COLUMN IF NOT EXISTS cooling_until TIMESTAMPTZ",
    "ALTER TABLE cb_held_payments ADD COLUMN IF NOT EXISTS payment_type VARCHAR",
    "ALTER TABLE cb_users ADD COLUMN IF NOT EXISTS incontact_threshold NUMERIC(18,2)",
    "ALTER TABLE cb_users ADD COLUMN IF NOT EXISTS notification_prefs JSON",
    "ALTER TABLE cb_scheduled_payments ADD COLUMN IF NOT EXISTS frequency VARCHAR",
    "ALTER TABLE cb_scheduled_payments ADD COLUMN IF NOT EXISTS occurrences_left INTEGER",
    "ALTER TABLE cb_cards ADD COLUMN IF NOT EXISTS pin_hash VARCHAR",
    "ALTER TABLE cb_users ADD COLUMN IF NOT EXISTS passcode_hash VARCHAR",
    "ALTER TABLE cb_users ADD COLUMN IF NOT EXISTS passcode_failed INTEGER",
    "ALTER TABLE cb_recipients ADD COLUMN IF NOT EXISTS nickname VARCHAR",
    "ALTER TABLE cb_recipients ADD COLUMN IF NOT EXISTS is_favourite BOOLEAN",
    "ALTER TABLE cb_recipients ADD COLUMN IF NOT EXISTS kind VARCHAR",
    "ALTER TABLE cb_recipients ADD COLUMN IF NOT EXISTS my_reference VARCHAR",
    "ALTER TABLE cb_recipients ADD COLUMN IF NOT EXISTS their_reference VARCHAR",
    "ALTER TABLE cb_recipients ADD COLUMN IF NOT EXISTS branch VARCHAR",
    "ALTER TABLE cb_recipients ADD COLUMN IF NOT EXISTS country VARCHAR",
    "ALTER TABLE cb_recipients ADD COLUMN IF NOT EXISTS swift_bic VARCHAR",
    "ALTER TABLE cb_recipients ADD COLUMN IF NOT EXISTS address JSON",
    "ALTER TABLE cb_recipients ADD COLUMN IF NOT EXISTS intermediary_bic VARCHAR",
    "ALTER TABLE cb_cards ADD COLUMN IF NOT EXISTS online_enabled BOOLEAN",
    "ALTER TABLE cb_cards ADD COLUMN IF NOT EXISTS international_enabled BOOLEAN",
    "ALTER TABLE cb_cards ADD COLUMN IF NOT EXISTS atm_enabled BOOLEAN",
    "ALTER TABLE cb_cards ADD COLUMN IF NOT EXISTS contactless_enabled BOOLEAN",
    "ALTER TABLE cb_cards ADD COLUMN IF NOT EXISTS daily_limit NUMERIC(18,2)",
)


@app.on_event("startup")
async def on_startup() -> None:
    _log_service_auth_mode()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        for _stmt in _ACCOUNT_BACKFILL:
            await conn.execute(sa_text(_stmt))
        await conn.execute(text("ALTER TABLE cb_transactions ADD COLUMN IF NOT EXISTS counterparty_account_id VARCHAR(255) NULL"))
        for _stmt in _HELD_BACKFILL:
            await conn.execute(sa_text(_stmt))
        await conn.execute(sa_text("ALTER TABLE cb_users ADD COLUMN IF NOT EXISTS ghana_card VARCHAR"))
        await conn.execute(sa_text("ALTER TABLE cb_users ADD COLUMN IF NOT EXISTS protect_until TIMESTAMPTZ"))
        await conn.execute(sa_text("ALTER TABLE cb_users ADD COLUMN IF NOT EXISTS protect_reason VARCHAR"))
        import features4 as _f4qr
        for _stmt in _f4qr.QR_BACKFILL:
            await conn.execute(sa_text(_stmt))
    # One-time move of any plain-text passwords to hashes.
    async with SessionLocal() as _s:
        _rows = (await _s.execute(select(CBUser).where(~CBUser.password.like("pbkdf2$%"), CBUser.password != ""))).scalars().all()
        for _u in _rows:
            _u.password = hash_password(_u.password)
        if _rows:
            await _s.commit()
            print(f"[security] hashed {len(_rows)} legacy password(s)")
    # Releases approved payments once their scam cooling-off has run out.
    asyncio.get_running_loop().create_task(_cooling_release_loop())
    # Runs due scheduled payments / standing orders and expires cash vouchers, every minute.
    import features4 as _f4

    asyncio.get_running_loop().create_task(_f4.scheduler_loop())


EXTERNAL_USERNAME = "__external__"

def _today_key() -> str:
    return datetime.now(timezone.utc).date().isoformat()


async def _get_account_or_404(session: AsyncSession, account_id: str) -> Account:
    acc = await session.get(Account, account_id)
    if acc is None:
        raise HTTPException(status_code=404, detail="Account not found")
    return acc


async def _ensure_account(session: AsyncSession, account_id: str, currency: str = "USD") -> Account:
    acc = await session.get(Account, account_id)
    if acc is not None:
        return acc
    user = await session.get(CBUser, EXTERNAL_USERNAME)
    if user is None:
        user = CBUser(
            username=EXTERNAL_USERNAME,
            password="",
            full_name="External",
            email="",
            phone="",
            country="",
        )
        session.add(user)
        await session.flush()
    acc = Account(
        account_id=account_id,
        username=EXTERNAL_USERNAME,
        balance=0.0,
        currency=currency,
        name=f"Account {account_id[:8]}",
    )
    session.add(acc)
    await session.flush()
    return acc


# ── Service-to-service authentication ───────────────────────────────────────────────────────
#
# The platform calls this ledger on the customer's behalf: it reads a balance to answer a
# question, lists cards, blocks one when the customer asks. It cannot authenticate as the
# customer — it acts from another service and holds no password — so those routes are keyed by
# account id instead.
#
# Which is exactly why they need a guard of their own. Without one, anything that can reach the
# port can read any customer's balance and block any customer's card by guessing an account id.
# That was survivable while both services sat on one laptop and is not survivable anywhere else.
#
# A shared secret, compared in constant time. Not because a timing attack on a header is likely,
# but because `==` on a secret is the kind of detail a reviewer has to stop and think about, and
# `compare_digest` is the same line of code with nothing to think about.
SERVICE_API_KEY = os.getenv("CORE_BANKING_SERVICE_KEY", "").strip()


def _require_service_key(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> None:
    """Authenticate the platform, not the customer.

    Unset means open, and that is deliberate: a developer running the stack locally should not
    have to configure a secret to see it work, and every deployment script sets it. The startup
    log says loudly which of the two is happening, so "we forgot" and "we meant to" never look
    alike in production.
    """
    if not SERVICE_API_KEY:
        return
    if not x_api_key or not hmac.compare_digest(x_api_key, SERVICE_API_KEY):
        raise HTTPException(status_code=401, detail="Invalid or missing service credentials")


# ── Passwords ────────────────────────────────────────────────────────────────────────────────
# Stored only as salted PBKDF2-SHA256 hashes. Every API call carries Basic credentials, so a
# successful check is remembered in memory for a few minutes (keyed by a hash of the credentials
# and the stored hash — changing the password invalidates it at once).

_PW_ITER = 210_000
_pw_ok_cache: dict[str, float] = {}
_PW_CACHE_SECONDS = 300
# Wrong-password lockout: five failures lock the profile for 15 minutes.
_pw_fail: dict[str, list[float]] = {}
_PW_MAX_FAILS = 5
_PW_LOCK_SECONDS = 900


def hash_password(password: str) -> str:
    import os as _os
    salt = _os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _PW_ITER)
    return f"pbkdf2${_PW_ITER}${salt.hex()}${dk.hex()}"


def _is_hashed(stored: str | None) -> bool:
    return bool(stored) and stored.startswith("pbkdf2$")


def verify_password(password: str, stored: str | None) -> bool:
    if not stored or not password:
        return False
    if not _is_hashed(stored):  # legacy row not yet migrated
        return hmac.compare_digest(stored.encode(), password.encode())
    key = hashlib.sha256(f"{stored}|{password}".encode()).hexdigest()
    now = _time.time()
    if _pw_ok_cache.get(key, 0) > now:
        return True
    _, it, salt, digest = stored.split("$")
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(it))
    ok = hmac.compare_digest(dk.hex(), digest)
    if ok:
        _pw_ok_cache[key] = now + _PW_CACHE_SECONDS
    return ok


def _locked_out(username: str) -> bool:
    now = _time.time()
    fails = [t for t in _pw_fail.get(username, []) if now - t < _PW_LOCK_SECONDS]
    _pw_fail[username] = fails
    return len(fails) >= _PW_MAX_FAILS


async def _get_current_username(
    request: Request,
    session: AsyncSession = Depends(get_session),
    creds: HTTPBasicCredentials = Depends(security),
) -> str:
    if _locked_out(creds.username):
        raise HTTPException(status_code=429, detail="Too many wrong passwords. Try again in 15 minutes, "
                                                    "or call 0800 770 522 if this wasn't you.")
    result = await session.execute(select(CBUser).where(CBUser.username == creds.username))
    user = result.scalar_one_or_none()
    if not user or not verify_password(creds.password, user.password):
        if user is not None:
            _pw_fail.setdefault(creds.username, []).append(_time.time())
            if _locked_out(creds.username):
                await _notify(session, creds.username, title="Sign-in locked",
                              body="Someone entered a wrong password 5 times. Sign-in is locked for 15 minutes. "
                                   "Not you? Call 0800 770 522.", category="Security", kind="security")
                await session.commit()
        else:
            hash_password("timing-equaliser")  # same work for unknown usernames
        raise HTTPException(status_code=401, detail="Invalid credentials")
    _pw_fail.pop(creds.username, None)
    if not _is_hashed(user.password):  # upgrade a legacy plain-text password in place
        user.password = hash_password(creds.password)
        await session.commit()
    # Device management: record the phone, and refuse one the customer has removed.
    import features4 as _f4

    await _f4.touch_device(session, creds.username, request.headers.get("x-device-id"),
                           request.headers.get("x-device-name"),
                           signing_in=request.url.path == "/api/auth/login")
    return creds.username


class CompletePayIn(BaseModel):
    transaction_id: str
    account_id: str
    amount: float
    currency: str = "USD"
    merchant_name: str | None = None
    merchant_category: str | None = None


class TransferIn(BaseModel):
    transaction_id: str
    from_account_id: str
    to_account_id: str
    amount: float
    currency: str = "USD"


class RegisterIn(BaseModel):
    username: str
    password: str
    full_name: str
    email: str
    phone: str
    country: str


class LimitUpdate(BaseModel):
    account_id: str
    daily_transfer_limit: float | None = None


class DepositIn(BaseModel):
    account_id: str
    amount: float
    currency: str = "USD"


class FraudLabelIn(BaseModel):
    fraud_label: str  # "fraud" | "not_fraud"


@app.get("/api/admin/customers")
async def admin_list_customers(session: AsyncSession = Depends(get_session)):
    """Dashboard: list all customers (users) with their accounts summary. No auth for internal dashboard."""
    result = await session.execute(
        select(CBUser).options(selectinload(CBUser.accounts))
    )
    users = result.scalars().all()
    out = []
    for user in users:
        if user.username == EXTERNAL_USERNAME:
            continue
        acc_list = user.accounts
        account_ids = [a.account_id for a in acc_list]
        total_balance = sum(float(a.balance or 0) for a in acc_list)
        last_transfer_to = None
        if account_ids:
            tx_res = await session.execute(
                select(Transaction.counterparty_account_id)
                .where(
                    Transaction.account_id.in_(account_ids),
                    Transaction.type == "transfer_debit",
                    Transaction.counterparty_account_id.isnot(None),
                )
                .order_by(Transaction.at.desc())
                .limit(1)
            )
            row = tx_res.scalars().first()
            if row is not None:
                last_transfer_to = row[0]
        out.append(
            {
                "username": user.username,
                "full_name": user.full_name or user.username,
                "email": user.email or "",
                "phone": user.phone or "",
                "country": user.country or "",
                "accounts": [
                    {
                        "account_id": a.account_id,
                        "balance": float(a.balance),
                        "currency": a.currency,
                        "name": a.name,
                        "daily_limit": float(a.daily_limit) if a.daily_limit is not None else None,
                    }
                    for a in acc_list
                ],
                "account_count": len(acc_list),
                "total_balance": round(total_balance, 2),
                "last_transfer_to": last_transfer_to,
            }
        )
    return {"customers": out}


@app.get("/api/admin/customers/{username}")
async def admin_get_customer(username: str, session: AsyncSession = Depends(get_session)):
    """Customer detail: user info, accounts, and all transactions across their accounts."""
    result = await session.execute(
        select(CBUser)
        .options(selectinload(CBUser.accounts))
        .where(CBUser.username == username)
    )
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="Customer not found")

    account_ids = [a.account_id for a in user.accounts]
    if account_ids:
        tx_result = await session.execute(
            select(Transaction)
            .where(Transaction.account_id.in_(account_ids))
            .order_by(Transaction.at.desc())
        )
        tx_list = tx_result.scalars().all()
    else:
        tx_list = []

    decisions: dict[str, dict] = {}
    if BANKAI_API_KEY and tx_list:
        ext_ids = list({t.transaction_id for t in tx_list})
        async with httpx.AsyncClient(timeout=10.0) as client:
            async def fetch_one(ext_id: str):
                try:
                    r = await client.get(
                        f"{BANKAI_API_URL}/fraud/transactions/detail-by-external-id/{ext_id}",
                        headers={"X-API-Key": BANKAI_API_KEY},
                    )
                    if r.status_code == 200:
                        d = r.json()
                        return ext_id, {"decision": d.get("decision"), "fraud_score": d.get("fraud_score")}
                except Exception:
                    pass
                return ext_id, {}

            results = await asyncio.gather(*[fetch_one(eid) for eid in ext_ids])
            for ext_id, info in results:
                if info:
                    decisions[ext_id] = info

    return {
        "username": user.username,
        "full_name": user.full_name or user.username,
        "email": user.email or "",
        "phone": user.phone or "",
        "country": user.country or "",
        "accounts": [
            {
                "account_id": a.account_id,
                "balance": float(a.balance),
                "currency": a.currency,
                "name": a.name,
                "daily_limit": float(a.daily_limit) if a.daily_limit is not None else None,
            }
            for a in user.accounts
        ],
        "transactions": [
            {
                "transaction_id": t.transaction_id,
                "account_id": t.account_id,
                "amount": float(t.amount),
                "currency": t.currency,
                "merchant": t.merchant,
                "at": t.at.isoformat().replace("+00:00", "Z") if t.at else None,
                "status": t.status,
                "type": t.type,
                "fraud_label": t.fraud_label,
                "decision": decisions.get(t.transaction_id, {}).get("decision"),
                "fraud_score": decisions.get(t.transaction_id, {}).get("fraud_score"),
            }
            for t in tx_list
        ],
    }


@app.patch("/api/admin/transactions/{transaction_id}/fraud-label")
async def admin_set_fraud_label(
    transaction_id: str,
    payload: FraudLabelIn,
    session: AsyncSession = Depends(get_session),
):
    """Mark transaction(s) as fraud or not_fraud; syncs to BankAI fraud/outcome for model retrain."""
    val = payload.fraud_label.strip().lower()
    if val not in ("fraud", "not_fraud"):
        raise HTTPException(status_code=400, detail="fraud_label must be 'fraud' or 'not_fraud'")

    result = await session.execute(
        select(Transaction).where(Transaction.transaction_id == transaction_id)
    )
    txs = result.scalars().all()
    if not txs:
        raise HTTPException(status_code=404, detail="Transaction not found")
    for t in txs:
        t.fraud_label = val
    await session.commit()

    if BANKAI_API_KEY:
        classification = "CONFIRMED_FRAUD" if val == "fraud" else "CONFIRMED_LEGIT"
        async with httpx.AsyncClient(timeout=15.0) as client:
            try:
                r = await client.get(
                    f"{BANKAI_API_URL}/fraud/transactions/detail-by-external-id/{transaction_id}",
                    headers={"X-API-Key": BANKAI_API_KEY},
                )
                if r.status_code == 200:
                    data = r.json()
                    bankai_tx_id = data.get("transaction_id")
                    if bankai_tx_id:
                        await client.post(
                            f"{BANKAI_API_URL}/fraud/outcome",
                            json={
                                "transaction_id": bankai_tx_id,
                                "classification": classification,
                                "source": "CORE_BANKING",
                                "notes": None,
                            },
                            headers={"X-API-Key": BANKAI_API_KEY},
                        )
            except Exception:
                pass

    return {
        "ok": True,
        "transaction_id": transaction_id,
        "fraud_label": val,
        "updated_rows": len(txs),
    }


@app.post("/api/auth/register")
async def register(payload: RegisterIn, session: AsyncSession = Depends(get_session)):
    # Opening a profile without a Ghana Card and identity check is not allowed for a real bank;
    # new customers use /api/onboarding/open. Kept only for the local test harness, behind a flag.
    if os.getenv("ALLOW_SELF_REGISTER", "false").lower() != "true":
        raise HTTPException(status_code=403, detail="Open an account in the app with your Ghana Card.")
    existing = await session.get(CBUser, payload.username)
    if existing is not None:
        raise HTTPException(status_code=400, detail="Username already exists")

    user = CBUser(
        username=payload.username,
        password=hash_password(payload.password),
        full_name=payload.full_name,
        email=payload.email,
        phone=payload.phone,
        country=payload.country,
    )
    session.add(user)

    acc_id = f"acc-{uuid.uuid4().hex[:8]}"
    acc = Account(
        account_id=acc_id,
        username=payload.username,
        balance=10_000.0,
        currency="USD",
        name=f"{payload.full_name}'s account",
    )
    session.add(acc)
    await session.commit()

    return {"username": payload.username, "account_id": acc_id}


@app.post("/api/auth/login")
async def login(
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    # For demo: HTTP Basic auth; client stores username/password.
    # Additionally, mint a signed token for BankAI Care so the care backend can
    # derive the user identity server-side (non-spoofable).
    result = await session.execute(select(Account).where(Account.username == username).order_by(Account.account_id.asc()))
    acc = result.scalars().first()
    account_id = acc.account_id if acc else None

    now = int(datetime.now(timezone.utc).timestamp())
    exp = now + 60 * 60 * 24  # 24h
    bank_key_hash = hashlib.sha256((BANKAI_API_KEY or "").encode("utf-8")).hexdigest()
    token = _jwt_hs256(
        {
            "iss": "core-banking",
            "aud": "bankai-care",
            "sub": username,
            "customer_external_id": account_id,
            "bank_key_hash": bank_key_hash,
            "iat": now,
            "exp": exp,
        },
        CARE_JWT_SECRET,
    )
    _u = await session.get(CBUser, username)
    return {"username": username, "account_id": account_id, "care_token": token,
            "has_passcode": bool(getattr(_u, "passcode_hash", None))}


@app.get("/api/me/accounts")
async def me_accounts(
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    result = await session.execute(select(Account).where(Account.username == username))
    accounts = result.scalars().all()
    return {
        "accounts": [
            {
                "account_id": a.account_id,
                "balance": float(a.balance),
                "currency": a.currency,
                "name": a.name,
                "daily_limit": float(a.daily_limit) if a.daily_limit is not None else None,
            }
            for a in accounts
        ]
    }


@app.get("/api/balance")
async def get_balance(account_id: str, session: AsyncSession = Depends(get_session), _svc: None = Depends(_require_service_key)):
    acc = await _get_account_or_404(session, account_id)
    return {
        "account_id": acc.account_id,
        "balance": float(acc.balance),
        "currency": acc.currency,
    }


@app.get("/api/account-profile")
async def get_account_profile(account_id: str, session: AsyncSession = Depends(get_session), _svc: None = Depends(_require_service_key)):
    """Who an account belongs to, keyed by account id.

    The care platform stores no customer names — deliberately, since the bank's core is the
    system of record for identity and duplicating it would create a second copy to keep in
    sync and to protect. So the assistant reads the name from here when it needs to greet
    someone or confirm whose account it is looking at.

    Balance is included because the caller almost always wants both and this saves a second
    round trip on the chat hot path.
    """
    acc = await _get_account_or_404(session, account_id)
    user = (
        await session.execute(select(CBUser).where(CBUser.username == acc.username))
    ).scalars().first()
    return {
        "account_id": acc.account_id,
        "account_name": acc.name,
        "customer_name": user.full_name if user else None,
        "email": user.email if user else None,
        "phone": user.phone if user else None,
        "country": user.country if user else None,
        "currency": acc.currency,
        "balance": float(acc.balance),
    }


@app.get("/api/customer-accounts")
async def get_customer_accounts(account_id: str, session: AsyncSession = Depends(get_session), _svc: None = Depends(_require_service_key)):
    """Every account held by the person who owns ``account_id``.

    /api/me/accounts already returns this, but only under HTTP Basic with the customer's own
    password, which the care platform does not have and must never hold. This is the same
    answer keyed the way the platform actually identifies people — by an account id it was
    given — so the assistant can answer "how many accounts do I have" from the bank's own
    records instead of inferring it from the one account it happens to be looking at.

    Ordered so the account that was asked about comes first: it is the one the customer is
    currently looking at, and a list that opens on a different account reads as the wrong
    answer even when the set is right.
    """
    acc = await _get_account_or_404(session, account_id)
    rows = (
        await session.execute(select(Account).where(Account.username == acc.username))
    ).scalars().all()
    ordered = sorted(rows, key=lambda a: (a.account_id != acc.account_id, a.account_id))
    return {
        "account_id": acc.account_id,
        "count": len(ordered),
        "accounts": [
            {
                "account_id": a.account_id,
                "name": a.name,
                "currency": a.currency,
                "balance": float(a.balance),
            }
            for a in ordered
        ],
    }


@app.get("/api/transactions")
async def list_transactions(
    account_id: str,
    limit: int = 50,
    session: AsyncSession = Depends(get_session),
    _svc: None = Depends(_require_service_key),
):
    await _get_account_or_404(session, account_id)
    result = await session.execute(
        select(Transaction)
        .where(Transaction.account_id == account_id)
        .order_by(Transaction.at.desc())
        .limit(limit)
    )
    mine = result.scalars().all()
    return {
        "account_id": account_id,
        "transactions": [
            {
                "transaction_id": t.transaction_id,
                "account_id": t.account_id,
                "amount": float(t.amount),
                "currency": t.currency,
                "merchant": t.merchant,
                "at": t.at.isoformat().replace("+00:00", "Z") if t.at else None,
                "status": t.status,
                "type": t.type,
                "fraud_label": t.fraud_label,
            }
            for t in mine
        ],
    }


@app.post("/api/pay/complete")
async def complete_payment(
    payload: CompletePayIn,
    session: AsyncSession = Depends(get_session),
    _svc: None = Depends(_require_service_key),
):
    """Ledger only: debit and record. Called by gateway after fraud approves."""
    acc = await _get_account_or_404(session, payload.account_id)
    await assert_not_protected(acc.account_id, session)
    if payload.amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be positive")
    if float(acc.balance) < payload.amount:
        raise HTTPException(status_code=400, detail="Insufficient balance")

    acc.balance = float(acc.balance) - payload.amount
    ts = datetime.now(timezone.utc)
    tx = Transaction(
        transaction_id=payload.transaction_id,
        account_id=payload.account_id,
        amount=-payload.amount,
        currency=payload.currency,
        merchant=payload.merchant_name or payload.merchant_category or "Merchant",
        at=ts,
        status="completed",
        type="payment",
        fraud_label=None,
    )
    session.add(tx)
    await session.commit()
    return {
        "ok": True,
        "transaction_id": payload.transaction_id,
        "balance_after": float(acc.balance),
    }


@app.post("/api/transfers/complete")
async def complete_transfer(
    payload: TransferIn,
    session: AsyncSession = Depends(get_session),
    _svc: None = Depends(_require_service_key),
):
    """
    Ledger-only transfer: debit from_account, credit to_account (if in DB), else debit-only.
    Called by gateway after fraud approves.
    """
    if payload.amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be positive")

    from_acc = await _get_account_or_404(session, payload.from_account_id)
    await assert_not_protected(from_acc.account_id, session)
    to_acc = await session.get(Account, payload.to_account_id)
    if float(from_acc.balance) < payload.amount:
        raise HTTPException(status_code=400, detail="Insufficient balance")

    ts = datetime.now(timezone.utc)
    tx_id = payload.transaction_id
    from_acc.balance = float(from_acc.balance) - payload.amount

    debit = Transaction(
        transaction_id=tx_id,
        account_id=payload.from_account_id,
        amount=-payload.amount,
        currency=payload.currency,
        merchant=f"Transfer to {payload.to_account_id}",
        at=ts,
        status="completed",
        type="transfer_debit",
        fraud_label=None,
        counterparty_account_id=payload.to_account_id,
    )
    session.add(debit)

    if to_acc is not None:
        to_acc.balance = float(to_acc.balance) + payload.amount
        credit = Transaction(
            transaction_id=tx_id,
            account_id=payload.to_account_id,
            amount=payload.amount,
            currency=payload.currency,
            merchant=f"Transfer from {payload.from_account_id}",
            at=ts,
            status="completed",
            type="transfer_credit",
            fraud_label=None,
            counterparty_account_id=None,
        )
        session.add(credit)
        await session.commit()
        return {
            "ok": True,
            "transaction_id": tx_id,
            "from_balance_after": float(from_acc.balance),
            "to_balance_after": float(to_acc.balance),
        }

    await session.commit()
    return {
        "ok": True,
        "transaction_id": tx_id,
        "from_balance_after": float(from_acc.balance),
        "to_balance_after": None,
    }


@app.patch("/api/account-settings/limits")
async def update_limits(
    payload: LimitUpdate,
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    acc = await session.get(Account, payload.account_id)
    if acc is None:
        raise HTTPException(status_code=404, detail="Account not found")
    if acc.username != username:
        raise HTTPException(status_code=403, detail="Not your account")
    acc.daily_limit = payload.daily_transfer_limit
    await session.commit()
    return {"account_id": acc.account_id, "daily_limit": float(acc.daily_limit) if acc.daily_limit is not None else None}


@app.post("/api/deposit")
async def deposit(
    payload: DepositIn,
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    if payload.amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be positive")
    acc = await session.get(Account, payload.account_id)
    if acc is None:
        raise HTTPException(status_code=404, detail="Account not found")
    if acc.username != username:
        raise HTTPException(status_code=403, detail="Not your account")

    acc.balance = float(acc.balance) + payload.amount
    ts = datetime.now(timezone.utc)
    tx_id = f"dep-{uuid.uuid4().hex[:10]}"
    tx = Transaction(
        transaction_id=tx_id,
        account_id=payload.account_id,
        amount=payload.amount,
        currency=payload.currency,
        merchant="Deposit",
        at=ts,
        status="completed",
        type="deposit",
        fraud_label=None,
    )
    session.add(tx)
    await session.commit()
    return {
        "ok": True,
        "transaction_id": tx_id,
        "balance_after": float(acc.balance),
    }


@app.get("/api/health")
async def health():
    return {"ok": True}


BANKAI_API_URL = os.getenv("BANKAI_API_URL", "http://127.0.0.1:8000/api/v1").rstrip("/")
BANKAI_API_KEY = os.getenv("BANKAI_API_KEY", "")
CARE_JWT_SECRET = os.getenv("CARE_JWT_SECRET", "dev-care-secret-change-me")


# The fraud engine's full decision ladder, split by what the payment path must do with each.
#
#   BLOCK / DECLINE        refuse outright
#   MANUAL_REVIEW          hold for an analyst — the rules fired hard enough that a person is
#                          meant to look, so the money must not move while they do
#   REQUEST_OTP            hold, the customer can confirm it was them
#   SOFT_DECLINE           hold, same
#   LIMITED_APPROVAL       proceed (approved with limits, applied upstream)
#   APPROVE                proceed
#
# Listing all six rather than the two that stop a payment is deliberate. The first version of
# this named only BLOCK/DECLINE and REQUEST_OTP/SOFT_DECLINE, so MANUAL_REVIEW — a decision that
# exists precisely to put a human in the way — fell through the gap and the payment completed.
# A decision nobody enumerated is a decision that silently means "approve".
FRAUD_REFUSE = {"BLOCK", "DECLINE"}
FRAUD_CHALLENGE = {"REQUEST_OTP", "SOFT_DECLINE"}
#: Held for a person, not for the customer: there is nothing they can confirm to release it.
FRAUD_REVIEW = {"MANUAL_REVIEW"}
#: Everything the engine can say. Anything outside this set is unrecognised and fails closed.
FRAUD_KNOWN = FRAUD_REFUSE | FRAUD_CHALLENGE | FRAUD_REVIEW | {"APPROVE", "LIMITED_APPROVAL"}


class FraudRefused(HTTPException):
    """A fraud decision that stopped a payment, carried out to the caller with its reasons."""

    def __init__(self, decision: str, fraud_score, reasons, transaction_id: str,
                 cooling_off_minutes: int | None = None):
        challenged = decision in FRAUD_CHALLENGE
        if challenged:
            detail = "We need to check this one with you before it goes."
        elif decision in FRAUD_REVIEW:
            # Distinct wording on purpose. "Confirm it was me" is the wrong offer here, because
            # the customer's word is not what releases it — a reviewer's is.
            detail = "This payment is being reviewed by our team before it goes."
        else:
            detail = "This payment was stopped by our fraud checks."
        super().__init__(status_code=409, detail=detail)
        self.decision = decision
        self.fraud_score = fraud_score
        self.reasons = list(reasons or [])
        self.transaction_id = transaction_id
        self.cooling_off_minutes = cooling_off_minutes
        # Filled in by _keep_if_held once the code has gone out.
        self.otp_sent_by_sms = False


@app.exception_handler(FraudRefused)
async def _fraud_refused_handler(request: Request, exc: FraudRefused):
    """
    Hand the decision back to the app rather than a bare 409.

    The customer is told the same thing either way, but the app needs `decision` to know
    whether to offer a retry with verification or simply stop, and support needs the
    transaction id to look the case up.
    """
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "detail": exc.detail,
            "decision": exc.decision,
            "fraud_score": exc.fraud_score,
            "reasons": exc.reasons,
            "transaction_id": exc.transaction_id,
            "requires_verification": exc.decision in FRAUD_CHALLENGE,
            # Waiting on a person rather than on the customer, so the app offers no action.
            "under_review": exc.decision in FRAUD_REVIEW,
            # Verification is a one-time code, sent to the phone on file and to notifications.
            "otp_required": exc.decision in FRAUD_CHALLENGE,
            "otp_sent_by_sms": bool(getattr(exc, "otp_sent_by_sms", False)),
            "cooling_off_minutes": getattr(exc, "cooling_off_minutes", None),
        },
    )


PROTECT_MESSAGE = ("Payments out of your account are paused to protect your money after a fraud report. "
                   "Call First National Bank on 0800 770 522 to have them released.")


async def assert_not_protected(account_id: str, session: AsyncSession | None = None) -> None:
    """Refuse any outgoing money while the owner's account is in protection mode."""
    async def _check(s: AsyncSession) -> None:
        row = (await s.execute(
            select(CBUser.protect_until).join(Account, Account.username == CBUser.username)
            .where(Account.account_id == account_id)
        )).first()
        if row and row[0] and row[0] > datetime.now(timezone.utc):
            raise HTTPException(status_code=423, detail=PROTECT_MESSAGE)
    if session is not None:
        await _check(session)
    else:
        async with SessionLocal() as s:
            await _check(s)


async def score_for_fraud(
    *,
    transaction_id: str,
    account_id: str,
    amount: float,
    currency: str,
    merchant_category: str,
    counterparty_ref: str | None = None,
    device_id: str | None = None,
    ip_address: str | None = None,
    location: str | None = None,
    channel: str = "MOBILE_APP",
) -> dict:
    """
    Score a payment before any money moves, and raise if fraud says no.

    Every path that debits an account goes through here. The gateway scores the transfers it
    owns; these endpoints are reached directly by the app, so scoring has to live with the
    debit rather than in front of it, or the app becomes a way to move money without ever
    being looked at.

    Failing closed is deliberate. If the fraud service is unreachable the payment is refused,
    because the alternative is a window where anything is approved precisely when the thing
    that would have caught it is down.
    """
    await assert_not_protected(account_id)
    if not BANKAI_API_KEY:
        raise HTTPException(
            status_code=503,
            detail="Payments are unavailable: fraud checking is not configured.",
        )

    body = {
        "transaction_id": transaction_id,
        "account_id": account_id,
        "amount": float(amount),
        "currency": currency,
        "merchant_category": merchant_category,
        "location": location,
        "device_id": device_id,
        "ip_address": ip_address,
        "channel": channel,
        # This leg is the debit; the credit is written by the ledger and is not scored twice.
        "direction": "debit",
        # Who was paid. On a transfer network the recipient is most of the signal, since the
        # same destination turning up across unrelated senders is what a mule account looks like.
        "counterparty_ref": counterparty_ref,
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }

    # Tried twice. The first scoring call made by a freshly started process was observed timing
    # out while everything behind it was healthy — a cold connection, not a cold model, since a
    # direct call at the same moment answered in 266ms. Failing closed is right when fraud is
    # genuinely unreachable and wrong when the only problem was being first, so a single retry
    # separates the two. Anything past that is a real outage and refuses the payment.
    data = None
    last_exc: Exception | None = None
    for attempt in (1, 2):
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                r = await client.post(
                    f"{BANKAI_API_URL}/fraud/score",
                    json=body,
                    headers={"X-API-Key": BANKAI_API_KEY, "Content-Type": "application/json"},
                )
                r.raise_for_status()
                data = r.json()
            break
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt == 1:
                logger.warning("fraud scoring retry for %s after %s: %s",
                               transaction_id, type(exc).__name__, exc)
                await asyncio.sleep(0.4)

    if data is None:
        exc = last_exc or RuntimeError("fraud scoring failed")
        # Logged with the cause. A fraud check that silently fails closed looks identical to one
        # that was never wired up, and the difference matters at three in the morning.
        logger.error("fraud scoring failed for %s: %s: %s",
                     transaction_id, type(exc).__name__, exc)
        raise HTTPException(
            status_code=503,
            detail="We could not complete the fraud check, so the payment was not sent.",
        ) from exc

    decision = (data.get("decision") or "").upper()
    if decision not in FRAUD_KNOWN:
        # A decision this code has never heard of. Treat it as a stop rather than a pass: a new
        # decision added to the engine will almost always mean "more caution", and guessing the
        # other way lets an unreviewed payment through on the day someone extends the ladder.
        logger.error("fraud_decision_unrecognised for %s: %r", transaction_id, decision)
        raise FraudRefused(decision or "UNKNOWN", data.get("fraud_score"),
                           data.get("reasons"), transaction_id)
    if decision in FRAUD_REFUSE or decision in FRAUD_CHALLENGE or decision in FRAUD_REVIEW:
        raise FraudRefused(decision, data.get("fraud_score"), data.get("reasons"), transaction_id,
                           cooling_off_minutes=data.get("cooling_off_minutes"))
    return data


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("utf-8").rstrip("=")


def _jwt_hs256(payload: dict, secret: str) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    h = _b64url(json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    p = _b64url(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    msg = f"{h}.{p}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).digest()
    s = _b64url(sig)
    return f"{h}.{p}.{s}"


@app.get("/api/admin/fraud/transactions")
async def admin_fraud_transactions(limit: int = 200, account_id: str | None = None):
    """Proxy to BankAI: list scored transactions (transaction_id, account_id, amount, channel, status, created_at, decision)."""
    if not BANKAI_API_KEY:
        raise HTTPException(status_code=503, detail="BANKAI_API_KEY not set. Add it to core-banking/backend/.env or export it.")
    params = {"limit": limit}
    if account_id:
        params["account_id"] = account_id
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            r = await client.get(
                f"{BANKAI_API_URL}/fraud/transactions",
                params=params,
                headers={"X-API-Key": BANKAI_API_KEY},
            )
    except httpx.RequestError:
        raise HTTPException(status_code=503, detail="BankAI backend unreachable. Start backend on port 8000.")
    if r.status_code != 200:
        raise HTTPException(status_code=r.status_code, detail=r.text or "Fraud API error")
    return r.json()


@app.get("/api/admin/fraud/transactions/{transaction_id}/detail")
async def admin_fraud_transaction_detail(transaction_id: str):
    """Proxy to BankAI: full detail for one transaction (decision, reasons, scores)."""
    if not BANKAI_API_KEY:
        raise HTTPException(status_code=503, detail="BANKAI_API_KEY not configured")
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            r = await client.get(
                f"{BANKAI_API_URL}/fraud/transactions/{transaction_id}/detail",
                headers={"X-API-Key": BANKAI_API_KEY},
            )
    except httpx.RequestError:
        raise HTTPException(status_code=503, detail="BankAI backend unreachable. Start backend on port 8000.")
    if r.status_code == 404:
        raise HTTPException(status_code=404, detail="Transaction not found")
    if r.status_code != 200:
        raise HTTPException(status_code=r.status_code, detail=r.text or "Fraud API error")
    return r.json()


# ════════════════════════════════════════════════════════════════════════════════════════════
# Retail banking API for the mobile app
#
# Every screen in the app is backed from here. Two rules throughout:
#   * A notification is written by the same code that moves the money, never separately, so the
#     bell can never disagree with the statement.
#   * A payment is refused on insufficient funds before anything is written, so a failed
#     transfer leaves no half-finished trail.
# ════════════════════════════════════════════════════════════════════════════════════════════

GHANA_BANKS = [
    "First National Bank Ghana", "Absa Bank Ghana", "Access Bank Ghana", "ADB Bank",
    "CalBank", "Consolidated Bank Ghana", "Ecobank Ghana", "Fidelity Bank Ghana",
    "GCB Bank", "Guaranty Trust Bank Ghana", "Prudential Bank", "Republic Bank Ghana",
    "Societe Generale Ghana", "Stanbic Bank Ghana", "Standard Chartered Ghana",
    "UBA Ghana", "Zenith Bank Ghana",
    # Mobile money wallets, paid via Ghana Instant Pay.
    "MTN Mobile Money", "Telecel Cash", "AT Money",
]

# Bank of Ghana's reporting categories for cross-border payments. Shown on a global transfer
# because the bank has to report against them, not because the customer enjoys picking one.
TRANSFER_PURPOSES = [
    "Goods Imported", "Income", "Transfers", "Service Payments", "Remittances",
    "Transactions in claims on non-residents",
    "Transactions in liabilities to non-residents", "Other",
]

PAYMENT_TYPES = ["Instant Pay", "Same day", "Standard (next working day)"]


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


async def _notify(
    session: AsyncSession,
    username: str,
    *,
    title: str,
    body: str | None = None,
    category: str = "Transactions",
    amount: float | None = None,
    currency: str | None = None,
    kind: str = "transaction",
) -> None:
    """Write a notification. Called inside the same transaction as the movement it describes."""
    # inContact: a transaction below the customer's alert amount does not alert. Security and
    # scheduled notices always do — a threshold must never hide a code or a cancellation.
    if kind == "transaction" and amount is not None:
        user = await session.get(CBUser, username)
        limit = getattr(user, "incontact_threshold", None)
        if limit is not None and float(amount) < float(limit):
            return
    # Categories the customer switched off. Security (codes, locks, cancellations) never is.
    if kind != "security" and category and category != "Security":
        import features3 as _f3

        user = await session.get(CBUser, username)
        if not _f3.prefs_of(user)["categories"].get(category, True):
            return
    session.add(
        Notification(
            notification_id=_new_id("ntf"),
            username=username,
            kind=kind,
            title=title,
            body=body,
            category=category,
            amount=amount,
            currency=currency,
        )
    )


def _account_out(a: "Account") -> dict:
    return {
        "account_id": a.account_id,
        "balance": float(a.balance),
        "currency": a.currency,
        "name": a.name,
        "product_name": a.product_name or a.name or "Cheque Account",
        "account_type": a.account_type or "cheque",
        "sort_code": a.sort_code,
        "is_hidden": bool(a.is_hidden),
        "display_order": int(a.display_order or 0),
        "daily_limit": float(a.daily_limit) if a.daily_limit is not None else None,
    }


# ── Accounts ────────────────────────────────────────────────────────────────────────────────

@app.get("/api/accounts")
async def list_accounts(
    include_hidden: bool = False,
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    """Accounts grouped the way the app lists them."""
    rows = (await session.execute(select(Account).where(Account.username == username))).scalars().all()
    rows = sorted(rows, key=lambda a: (int(a.display_order or 0), a.account_id))
    visible = [a for a in rows if include_hidden or not a.is_hidden]
    groups: dict[str, list] = {}
    for a in visible:
        groups.setdefault((a.account_type or "cheque").lower(), []).append(_account_out(a))
    # The holder's name comes back with the accounts rather than from a second call: the app
    # header shows it above the list, so fetching it separately makes the name appear a beat
    # after the balances it belongs to.
    user = (await session.execute(
        select(CBUser).where(CBUser.username == username))).scalar_one_or_none()
    return {
        "holder_name": (user.full_name if user else None) or username,
        "groups": [
            {"key": k, "label": {"cheque": "Cheque accounts", "savings": "Savings accounts"}.get(k, k.title()),
             "accounts": v}
            for k, v in groups.items()
        ],
        "accounts": [_account_out(a) for a in visible],
    }


class AccountPrefsIn(BaseModel):
    account_id: str
    is_hidden: bool | None = None
    display_order: int | None = None
    name: str | None = None


@app.post("/api/accounts/preferences")
async def update_account_prefs(
    payload: AccountPrefsIn,
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    """What "Edit accounts" saves: order, nickname, and whether it is listed."""
    acc = (await session.execute(
        select(Account).where(Account.account_id == payload.account_id,
                              Account.username == username))).scalar_one_or_none()
    if acc is None:
        raise HTTPException(status_code=404, detail="Account not found")
    if payload.is_hidden is not None:
        acc.is_hidden = payload.is_hidden
    if payload.display_order is not None:
        acc.display_order = payload.display_order
    if payload.name is not None:
        acc.name = payload.name.strip() or None
    await session.commit()
    return _account_out(acc)


# ── Cards ───────────────────────────────────────────────────────────────────────────────────

@app.get("/api/cards")
async def list_cards(
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    rows = (await session.execute(select(Card).where(Card.username == username))).scalars().all()
    if not rows:
        # A customer with no card row has never had one issued in this system. Issue one against
        # their first account so the screen has something real to act on rather than a blank.
        acc = (await session.execute(
            select(Account).where(Account.username == username).limit(1))).scalar_one_or_none()
        if acc is not None:
            card = Card(
                card_id=_new_id("card"), username=username, account_id=acc.account_id,
                last4=f"{secrets.randbelow(9000) + 1000}", brand="VISA", card_type="Debit",
                product_name="PLATINUM CARDS", expiry="03/28", status="ACTIVE",
            )
            session.add(card)
            await session.commit()
            rows = [card]
    import features as _features

    return {"cards": [_features.card_out(c) for c in rows]}


class CardActionIn(BaseModel):
    action: str  # block | unblock | cancel


@app.post("/api/cards/{card_id}/action")
async def card_action(
    card_id: str,
    payload: CardActionIn,
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    """Block, unblock or cancel. Cancelling is final and is refused on an already-cancelled card."""
    card = (await session.execute(
        select(Card).where(Card.card_id == card_id, Card.username == username))).scalar_one_or_none()
    if card is None:
        raise HTTPException(status_code=404, detail="Card not found")
    action = (payload.action or "").strip().lower()
    if card.status == "CANCELLED":
        raise HTTPException(status_code=409, detail="This card is cancelled and cannot be changed")
    if action == "block":
        card.status = "BLOCKED"
        title, body = "Card blocked", f"Your {card.brand} {card.card_type.lower()} ending {card.last4} is blocked."
    elif action == "unblock":
        card.status = "ACTIVE"
        title, body = "Card unblocked", f"Your {card.brand} {card.card_type.lower()} ending {card.last4} is active again."
    elif action == "cancel":
        card.status = "CANCELLED"
        title, body = "Card cancelled", f"Your {card.brand} {card.card_type.lower()} ending {card.last4} has been cancelled."
    else:
        raise HTTPException(status_code=400, detail="action must be block, unblock or cancel")
    await _notify(session, username, title=title, body=body, category="Cards", kind="card")
    await session.commit()
    return {"card_id": card.card_id, "status": card.status}


# ── Recipients ──────────────────────────────────────────────────────────────────────────────

class RecipientIn(BaseModel):
    name: str
    account_number: str
    bank_name: str
    sort_code: str | None = None


@app.get("/api/recipients")
async def list_recipients(
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    rows = (await session.execute(
        select(Recipient).where(Recipient.username == username))).scalars().all()
    # Favourites first, then most recently paid, then by name.
    rows = sorted(rows, key=lambda r: (not bool(r.is_favourite), r.last_paid_at is None,
                                       -(r.last_paid_at.timestamp() if r.last_paid_at else 0), r.name.lower()))
    return {"recipients": [
        {"recipient_id": r.recipient_id, "name": r.name, "account_number": r.account_number,
         "bank_name": r.bank_name, "sort_code": r.sort_code, "kind": r.kind or "LOCAL",
         "country": r.country, "swift_bic": r.swift_bic, "my_reference": r.my_reference,
         "their_reference": r.their_reference, "branch": r.branch, "address": r.address,
         "intermediary_bic": r.intermediary_bic,
         "nickname": r.nickname, "is_favourite": bool(r.is_favourite),
         "last_paid_at": r.last_paid_at.isoformat() if r.last_paid_at else None}
        for r in rows
    ]}


@app.post("/api/recipients")
async def create_recipient(
    payload: RecipientIn,
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    name = (payload.name or "").strip()
    acct = (payload.account_number or "").strip()
    bank = (payload.bank_name or "").strip()
    if not name or not acct or not bank:
        raise HTTPException(status_code=400, detail="Name, account number and bank are required")
    existing = (await session.execute(select(Recipient).where(
        Recipient.username == username, Recipient.account_number == acct,
        Recipient.bank_name == bank))).scalar_one_or_none()
    if existing is not None:
        # Saving the same person twice is the commonest way a beneficiary list becomes unusable.
        return {"recipient_id": existing.recipient_id, "name": existing.name, "existing": True}
    row = Recipient(recipient_id=_new_id("rcp"), username=username, name=name,
                    account_number=acct, bank_name=bank,
                    sort_code=(payload.sort_code or "").strip() or None)
    session.add(row)
    await session.commit()
    return {"recipient_id": row.recipient_id, "name": row.name, "existing": False}


@app.delete("/api/recipients/{recipient_id}")
async def delete_recipient(
    recipient_id: str,
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    row = (await session.execute(select(Recipient).where(
        Recipient.recipient_id == recipient_id, Recipient.username == username))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Recipient not found")
    await session.delete(row)
    await session.commit()
    return {"deleted": recipient_id}


@app.get("/api/reference-data")
async def reference_data():
    """Bank list, payment types and Bank of Ghana purpose categories for the payment forms."""
    import features as _features

    return {"banks": GHANA_BANKS, "payment_types": PAYMENT_TYPES, "purposes": TRANSFER_PURPOSES,
            "payment_rails": _features.RAILS}


# ── Notifications ───────────────────────────────────────────────────────────────────────────

@app.get("/api/notifications")
async def list_notifications(
    limit: int = 50,
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    rows = (await session.execute(
        select(Notification).where(Notification.username == username)
        .order_by(Notification.created_at.desc()).limit(max(1, min(limit, 200))))).scalars().all()
    return {
        "unread": sum(1 for n in rows if n.read_at is None),
        "notifications": [
            {"notification_id": n.notification_id, "kind": n.kind, "title": n.title,
             "body": n.body, "category": n.category,
             "amount": float(n.amount) if n.amount is not None else None,
             "currency": n.currency, "read": n.read_at is not None,
             "created_at": n.created_at.isoformat()}
            for n in rows
        ],
    }


@app.post("/api/notifications/read")
async def mark_notifications_read(
    notification_id: str | None = None,
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    """Mark one as read, or all of them when no id is given."""
    q = select(Notification).where(Notification.username == username,
                                   Notification.read_at.is_(None))
    if notification_id:
        q = q.where(Notification.notification_id == notification_id)
    rows = (await session.execute(q)).scalars().all()
    now = datetime.now(timezone.utc)
    for n in rows:
        n.read_at = now
    await session.commit()
    return {"marked": len(rows)}


# ── Moving money ────────────────────────────────────────────────────────────────────────────

class OwnTransferIn(BaseModel):
    from_account_id: str
    to_account_id: str
    amount: float
    my_reference: str | None = None
    when: str | None = None          # "now" (default) or an ISO date for "Later"
    purpose_category: str | None = None  # needed when the two accounts are in different currencies
    # Passed straight to the fraud model. A payment from an unrecognised device is one of the
    # stronger signals it has, so these travel with every request rather than being optional
    # extras the app may or may not bother to send.
    device_id: str | None = None
    location: str | None = None
    ip_address: str | None = None


class LocalPaymentIn(BaseModel):
    from_account_id: str
    recipient_id: str
    amount: float
    fee_option: str | None = None  # global only: OUR | SHA | BEN
    frequency: str | None = None  # recurring: WEEKLY | FORTNIGHTLY | MONTHLY
    end_date: str | None = None   # recurring: last date (YYYY-MM-DD)
    my_reference: str | None = None
    their_reference: str | None = None
    payment_type: str | None = None
    purpose_category: str | None = None
    when: str | None = None
    device_id: str | None = None
    location: str | None = None
    ip_address: str | None = None


def _parse_when(when: str | None) -> datetime | None:
    """None for an immediate payment, or the date it should run on.

    A date in the past is treated as immediate rather than rejected: the customer means "now",
    and refusing the whole payment over a stale date picker helps nobody.
    """
    raw = (when or "").strip()
    if not raw or raw.lower() == "now":
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=400, detail="when must be 'now' or an ISO date")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return None if dt <= datetime.now(timezone.utc) else dt


async def _owned_account(session: AsyncSession, username: str, account_id: str) -> "Account":
    acc = (await session.execute(select(Account).where(
        Account.account_id == account_id, Account.username == username))).scalar_one_or_none()
    if acc is None:
        raise HTTPException(status_code=404, detail=f"Account {account_id} not found")
    return acc


@app.post("/api/transfers/own")
async def transfer_between_own_accounts(
    payload: OwnTransferIn,
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    """Move money between two accounts the same customer holds."""
    amount = round(float(payload.amount or 0), 2)
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be more than zero")
    if payload.from_account_id == payload.to_account_id:
        raise HTTPException(status_code=400, detail="Choose two different accounts")

    src = await _owned_account(session, username, payload.from_account_id)
    dst = await _owned_account(session, username, payload.to_account_id)

    run_on = _parse_when(payload.when)
    await _own_transfer_credit(src, dst, amount)  # refuses FCA top-ups from local money up front
    if run_on is not None:
        row = ScheduledPayment(
            scheduled_id=_new_id("sch"), username=username,
            from_account_id=src.account_id, to_account_id=dst.account_id,
            amount=amount, currency=src.currency, run_on=run_on,
            my_reference=payload.my_reference,
        )
        session.add(row)
        await _notify(session, username, title="Transfer scheduled",
                      body=f"{src.currency} {amount:,.2f} will move on {run_on.date().isoformat()}.",
                      category="Scheduled", amount=amount, currency=src.currency, kind="scheduled")
        await session.commit()
        return {"status": "SCHEDULED", "scheduled_id": row.scheduled_id,
                "run_on": run_on.isoformat()}

    if float(src.balance) < amount:
        raise HTTPException(status_code=409, detail="There is not enough in that account")

    # Scored before anything moves. The transaction id is minted here and handed to the fraud
    # model, so the decision it records and the row in the ledger are the same transaction.
    ref = _new_id("cb-tr")
    try:
        await score_for_fraud(
            transaction_id=ref, account_id=src.account_id, amount=amount, currency=src.currency,
            merchant_category="TRANSFER", counterparty_ref=dst.account_id,
            device_id=payload.device_id, ip_address=payload.ip_address, location=payload.location,
        )
    except FraudRefused as exc:
        await _keep_if_held(session, exc, username=username, src=src, amount=amount,
                            to_account_id=dst.account_id,
                            recipient_label=f"your account ending {str(dst.account_id)[-4:]}")
        raise
    return await _send_own_transfer(session, username, src, dst, amount, ref)


async def _own_transfer_credit(src: "Account", dst: "Account", amount: float) -> tuple[float, float]:
    """What arrives in `dst` for `amount` leaving `src`, and the rate used.

    Same currency: the same amount. Different currencies: converted at the bank's rate, never
    one-for-one, and only where the Bank of Ghana rules allow it — foreign currency bought in
    Ghana (from cedis or out of an FEA) can't be paid into a Foreign Currency Account (FCA).
    """
    if src.currency == dst.currency:
        return amount, 1.0
    import features2 as _f2
    import features4 as _f4

    if _f2.fx_kind(dst) == "fca" and _f2.fx_kind(src) in ("local", "fea"):
        raise HTTPException(status_code=422, detail=(
            "Foreign currency bought in Ghana can't go into a Foreign Currency Account (FCA) — those take "
            "money from abroad only. Choose your Foreign Exchange Account (FEA) instead."))
    for a in (src, dst):
        if a.currency not in ("GHS", *_f2.MID):
            raise HTTPException(status_code=422, detail=f"{a.currency} transfers aren't supported")
    await _f4.refresh_rates()
    return _f2.convert(amount, src.currency, dst.currency)


async def _send_own_transfer(session: AsyncSession, username: str, src: "Account",
                             dst: "Account", amount: float, ref: str) -> dict:
    """Move the money. Only ever called once fraud has said yes or the customer has confirmed."""
    # Balances and both legs of the movement are written together, so a failure cannot leave
    # money debited from one account and never credited to the other.
    credited, rate = await _own_transfer_credit(src, dst, amount)
    fx_note = f" @ {rate:g}" if src.currency != dst.currency else ""
    src.balance = float(src.balance) - amount
    dst.balance = float(dst.balance) + credited
    now = datetime.now(timezone.utc)
    session.add(Transaction(transaction_id=ref, account_id=src.account_id, amount=-amount,
                            currency=src.currency, merchant=f"Transfer to {dst.product_name or dst.account_id}{fx_note}",
                            at=now, status="COMPLETED", type="transfer_out",
                            counterparty_account_id=dst.account_id))
    session.add(Transaction(transaction_id=ref, account_id=dst.account_id, amount=credited,
                            currency=dst.currency, merchant=f"Transfer from {src.product_name or src.account_id}{fx_note}",
                            at=now, status="COMPLETED", type="transfer_in",
                            counterparty_account_id=src.account_id))
    await _notify(session, username, title="New transaction",
                  body=f"Moved {src.currency} {amount:,.2f}", category="Transactions",
                  amount=amount, currency=src.currency)
    await session.commit()
    return {"status": "COMPLETED", "transaction_id": ref, "credited": credited, "credited_currency": dst.currency,
            "rate": rate, "from_balance": float(src.balance), "to_balance": float(dst.balance)}


@app.post("/api/payments/local")
async def local_payment(
    payload: LocalPaymentIn,
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    """Pay a saved recipient at another bank."""
    amount = round(float(payload.amount or 0), 2)
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be more than zero")
    src = await _owned_account(session, username, payload.from_account_id)
    rcp = (await session.execute(select(Recipient).where(
        Recipient.recipient_id == payload.recipient_id,
        Recipient.username == username))).scalar_one_or_none()
    if rcp is None:
        raise HTTPException(status_code=404, detail="Recipient not found")
    if amount > 1_000_000:
        raise HTTPException(status_code=422, detail="For amounts above GHS 1,000,000 please visit a branch")
    if (rcp.kind or "LOCAL") == "GLOBAL":
        if payload.purpose_category not in TRANSFER_PURPOSES:
            raise HTTPException(status_code=422, detail="Choose the purpose of the payment")
        if (payload.fee_option or "").upper() not in ("OUR", "SHA", "BEN"):
            raise HTTPException(status_code=422, detail="Choose how the fees are paid")
    if not payload.payment_type:
        # Picked for the customer: instant for everyday amounts, same-day above the instant limit.
        payload.payment_type = "Instant Pay" if amount <= 20_000 and (rcp.kind or "LOCAL") == "LOCAL" else "Same day"

    run_on = _parse_when(payload.when)
    occurrences = None
    if payload.frequency:
        import features4 as _f4r
        freq = payload.frequency.upper()
        if freq not in _f4r.FREQUENCIES:
            raise HTTPException(status_code=422, detail="Choose weekly, fortnightly or monthly")
        if run_on is None or run_on.date() <= datetime.now(timezone.utc).date():
            raise HTTPException(status_code=422, detail="Recurring payments cannot start today")
        try:
            end = datetime.fromisoformat(payload.end_date or "").replace(tzinfo=timezone.utc)
        except ValueError:
            raise HTTPException(status_code=422, detail="Choose the end date")
        if end.date() < run_on.date() or (end - run_on).days > 366 * 5:
            raise HTTPException(status_code=422, detail="The end date must be after the start, within 5 years")
        occurrences, d = 0, run_on
        while d.date() <= end.date():
            occurrences += 1
            d = _f4r.next_run(d, freq)
    if run_on is not None:
        row = ScheduledPayment(
            frequency=(payload.frequency or "").upper() or None, occurrences_left=occurrences,
            scheduled_id=_new_id("sch"), username=username, from_account_id=src.account_id,
            recipient_id=rcp.recipient_id, amount=amount, currency=src.currency, run_on=run_on,
            my_reference=payload.my_reference, their_reference=payload.their_reference,
            payment_type=payload.payment_type, purpose_category=payload.purpose_category,
        )
        session.add(row)
        await _notify(session, username, title="Payment scheduled",
                      body=f"{src.currency} {amount:,.2f} to {rcp.name} on {run_on.date().isoformat()}.",
                      category="Scheduled", amount=amount, currency=src.currency, kind="scheduled")
        await session.commit()
        return {"status": "SCHEDULED", "scheduled_id": row.scheduled_id,
                "run_on": run_on.isoformat()}

    import features as _features

    _fee = _features.fee_for(_features.rail_for(payload.payment_type, rcp.bank_name), amount)
    if float(src.balance) < amount + _fee:
        raise HTTPException(
            status_code=409,
            detail="There is not enough in that account" + (f" (including the GHS {_fee:,.2f} fee)" if _fee else ""),
        )

    # A payment leaving the bank is the case fraud exists for, so it is scored before the debit
    # and the recipient's account number goes with it.
    ref = _new_id("cb-tr")
    try:
        await score_for_fraud(
            transaction_id=ref, account_id=src.account_id, amount=amount, currency=src.currency,
            merchant_category="TRANSFER", counterparty_ref=rcp.account_number,
            device_id=payload.device_id, ip_address=payload.ip_address, location=payload.location,
        )
    except FraudRefused as exc:
        await _keep_if_held(session, exc, username=username, src=src, amount=amount,
                            recipient_id=rcp.recipient_id,
                            recipient_label=f"{rcp.name} ({rcp.account_number})",
                            payment_type=payload.payment_type)
        raise
    return await _send_local_payment(session, username, src, rcp, amount, ref,
                                     payment_type=payload.payment_type)


async def _send_local_payment(session: AsyncSession, username: str, src: "Account",
                              rcp: "Recipient", amount: float, ref: str,
                              payment_type: str | None = None) -> dict:
    """Move the money. Only ever called once fraud has said yes or the customer has confirmed."""
    import features as _features

    rail = _features.rail_for(payment_type, rcp.bank_name)
    fee = _features.fee_for(rail, amount)
    if fee:
        # The bank's charge for the rail, as its own line so the statement shows it plainly.
        src.balance = float(src.balance) - fee
        session.add(Transaction(transaction_id=ref, account_id=src.account_id, amount=-fee,
                                currency=src.currency, merchant=f"{_features.rail_label(rail)} fee",
                                at=datetime.now(timezone.utc), status="COMPLETED",
                                type="bank_charge"))
    src.balance = float(src.balance) - amount
    rcp.last_paid_at = datetime.now(timezone.utc)
    session.add(Transaction(transaction_id=ref, account_id=src.account_id, amount=-amount,
                            currency=src.currency, merchant=rcp.name,
                            at=datetime.now(timezone.utc), status="COMPLETED",
                            type="payment_out"))
    await _notify(session, username, title="New transaction",
                  body=f"Paid {src.currency} {amount:,.2f} to {rcp.name}",
                  category="Transactions", amount=amount, currency=src.currency)
    await session.commit()
    return {"status": "COMPLETED", "transaction_id": ref, "balance": float(src.balance),
            "recipient": rcp.name, "fee": fee, "rail": rail, "rail_label": _features.rail_label(rail)}


# ── Held payments ──────────────────────────────────────────────────────────────────────────
#
# A hold is fraud asking the one person who knows: "was this you?". Saying yes has to send the
# payment, otherwise the question is theatre. The customer's yes answers the check for this
# exact payment, so it is not scored again — scoring it again would hold it again.

#: How long a held payment waits for its owner. Long enough to find the app and tap a button,
#: short enough that a confirmation cannot send a payment the customer has forgotten about.
HELD_PAYMENT_TTL_MINUTES = 30

#: Also put the code in the customer's in-app notifications. On for testing without SMS; turn it
#: off in production (OTP_IN_NOTIFICATIONS=false), where the code belongs only on the SMS.
OTP_IN_NOTIFICATIONS = os.getenv("OTP_IN_NOTIFICATIONS", "true").strip().lower() in ("1", "true", "yes")


async def _keep_if_held(session: AsyncSession, exc: "FraudRefused", *, username: str,
                        src: "Account", amount: float, to_account_id: str | None = None,
                        recipient_id: str | None = None, recipient_label: str | None = None,
                        payment_type: str | None = None) -> None:
    """Remember a payment the customer can still approve, and send them its code.

    Blocks and reviews are not kept: there is nothing the customer can do to release them.
    """
    if exc.decision not in FRAUD_CHALLENGE:
        return
    held = HeldPayment(
        transaction_id=exc.transaction_id, username=username, from_account_id=src.account_id,
        to_account_id=to_account_id, recipient_id=recipient_id, amount=amount,
        currency=src.currency, decision=exc.decision, recipient_label=recipient_label,
        payment_type=payment_type,
        cooling_minutes=int(exc.cooling_off_minutes) if exc.cooling_off_minutes else None,
    )
    session.add(held)
    exc.otp_sent_by_sms = await _issue_code(session, held)
    # Nothing has been debited yet, so committing here only writes the hold and the code.
    await session.commit()


async def _issue_code(session: AsyncSession, held: "HeldPayment") -> bool:
    """New code for this payment: hash stored, sent by SMS and to in-app notifications.

    Returns whether the SMS was accepted. The notification copy is for testing without a phone
    network; in production the code belongs on the SMS only, since the app is on the same
    device that started the payment.
    """
    code = otp_sms.new_code()
    held.otp_hash = otp_sms.hash_code(held.transaction_id, code)
    held.otp_expires_at = datetime.now(timezone.utc) + timedelta(seconds=otp_sms.OTP_TTL_SECONDS)
    held.otp_attempts = 0
    held.otp_sends = int(held.otp_sends or 0) + 1
    amount_text = f"{held.currency} {float(held.amount):,.2f}"
    to = held.recipient_label or "the recipient"
    message = otp_sms.code_message(code, amount_text, to)
    if OTP_IN_NOTIFICATIONS:
        await _notify(session, held.username, title=f"Your code: {code}", body=message,
                      category="Security", amount=float(held.amount), currency=held.currency,
                      kind="security")
    user = await session.get(CBUser, held.username)
    return await otp_sms.send_sms(getattr(user, "phone", None), message)


async def _report_final(transaction_id: str, status: str, detail: str = "") -> None:
    """Tell the fraud platform how a held payment ended. Best-effort."""
    if not BANKAI_API_KEY:
        return
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            await client.post(
                f"{BANKAI_API_URL}/fraud/transactions/{transaction_id}/final-status",
                json={"status": status, "detail": detail},
                headers={"X-API-Key": BANKAI_API_KEY},
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not report final status of %s: %s", transaction_id, exc)


def _later(coro) -> None:
    asyncio.get_running_loop().create_task(coro)


async def _report_confirmed(transaction_id: str, account_id: str, via: str) -> None:
    """Tell the fraud platform the account holder vouched for this payment. Best-effort.

    It closes the alert and the case, and it is the only label in the system that comes from
    the customer rather than a threshold — worth sending, never worth failing a payment over.
    """
    if not BANKAI_API_KEY:
        return
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            await client.post(
                f"{BANKAI_API_URL}/fraud/outcomes/customer-confirmed",
                json={"transaction_id": transaction_id, "account_id": account_id, "via": via},
                headers={"X-API-Key": BANKAI_API_KEY},
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not report confirmation of %s: %s", transaction_id, exc)


class OtpProblem(HTTPException):
    """A missing or wrong code, with the machine-readable reason the app and chat act on."""

    def __init__(self, status_code: int, code: str, message: str, **extra):
        super().__init__(status_code=status_code, detail={"code": code, "message": message, **extra})


async def _expire_if_stale(session: AsyncSession, held: "HeldPayment") -> None:
    age = datetime.now(timezone.utc) - held.created_at
    if held.status == "HELD" and age.total_seconds() > HELD_PAYMENT_TTL_MINUTES * 60:
        held.status = "EXPIRED"
        await session.commit()
        _later(_report_final(held.transaction_id, "CANCELLED", "hold expired"))
        raise HTTPException(
            status_code=410,
            detail="This payment waited too long for confirmation and was cancelled. "
                   "Nothing left your account. Please make it again.",
        )


async def _check_code(session: AsyncSession, held: "HeldPayment", otp: str | None) -> None:
    """Raise unless `otp` is the live code for this payment. Wrong guesses are counted."""
    if not otp:
        raise OtpProblem(428, "OTP_REQUIRED",
                         "Enter the 6-digit code we sent to your phone to approve this payment.")
    expires = held.otp_expires_at
    if expires is None or expires < datetime.now(timezone.utc):
        raise OtpProblem(400, "OTP_EXPIRED", "That code has expired. Ask for a new one.")
    if not otp_sms.code_matches(held.transaction_id, otp, held.otp_hash):
        held.otp_attempts = int(held.otp_attempts or 0) + 1
        left = otp_sms.OTP_MAX_ATTEMPTS - held.otp_attempts
        if left <= 0:
            held.status = "CANCELLED"
            held.detail = "too many wrong codes"
            await session.commit()
            _later(_report_final(held.transaction_id, "CANCELLED", "too many wrong codes"))
            raise OtpProblem(423, "OTP_LOCKED",
                             "Too many wrong codes, so we cancelled this payment. Nothing left "
                             "your account.")
        await session.commit()
        raise OtpProblem(400, "OTP_INVALID", f"That code is not right. {left} tries left.",
                         attempts_left=left)


async def _release_held(session: AsyncSession, held: "HeldPayment", via: str,
                        otp: str | None = None) -> dict:
    """Approve a held payment with its code. Sends it, or starts the scam cooling-off.

    Idempotent: approving an already sent or cooling payment reports where it is.
    """
    if held.status == "SENT":
        return {"status": "COMPLETED", "transaction_id": held.transaction_id,
                "already_sent": True}
    if held.status == "COOLING":
        return _cooling_out(held)
    if held.status != "HELD":
        raise HTTPException(status_code=409, detail="This payment can no longer be sent.")

    await _expire_if_stale(session, held)
    await _check_code(session, held, otp)
    held.otp_hash = None  # one use only
    held.confirmed_via = via
    # The customer approved it: that is a customer label whatever happens next.
    _later(_report_confirmed(held.transaction_id, held.from_account_id, via))

    if held.cooling_minutes:
        held.status = "COOLING"
        held.cooling_until = datetime.now(timezone.utc) + timedelta(minutes=int(held.cooling_minutes))
        await _notify(
            session, held.username, title="Payment approved — safety pause",
            body=(f"{held.currency} {float(held.amount):,.2f} to {held.recipient_label or 'the recipient'} "
                  f"will be sent at {held.cooling_until.strftime('%H:%M')} UTC. If someone asked you to "
                  "make this payment or to share a code, cancel it now in the app."),
            category="Security", amount=float(held.amount), currency=held.currency, kind="security",
        )
        await session.commit()
        return _cooling_out(held)

    return await _send_held(session, held)


def _cooling_out(held: "HeldPayment") -> dict:
    return {
        "status": "COOLING_OFF",
        "transaction_id": held.transaction_id,
        "send_at": held.cooling_until.isoformat() if held.cooling_until else None,
        "cooling_off_minutes": held.cooling_minutes,
        "message": "Approved. For your safety this payment waits before it is sent, and you can "
                   "cancel it until then. If someone asked you to make it, cancel it now.",
    }


async def _send_held(session: AsyncSession, held: "HeldPayment") -> dict:
    """Move the money for an approved held payment."""
    src = await _owned_account(session, held.username, held.from_account_id)
    amount = float(held.amount)
    if float(src.balance) < amount:
        held.status = "FAILED"
        held.detail = "insufficient funds at confirmation"
        await session.commit()
        _later(_report_final(held.transaction_id, "CANCELLED", held.detail))
        raise HTTPException(status_code=409, detail="There is not enough in that account")

    held.status = "SENT"
    held.sent_at = datetime.now(timezone.utc)
    if held.to_account_id:
        dst = await _owned_account(session, held.username, held.to_account_id)
        result = await _send_own_transfer(session, held.username, src, dst, amount,
                                          held.transaction_id)
    else:
        rcp = (await session.execute(select(Recipient).where(
            Recipient.recipient_id == held.recipient_id,
            Recipient.username == held.username))).scalar_one_or_none()
        if rcp is None:
            held.status = "FAILED"
            held.detail = "recipient removed before confirmation"
            await session.commit()
            _later(_report_final(held.transaction_id, "CANCELLED", held.detail))
            raise HTTPException(status_code=404, detail="That recipient no longer exists")
        result = await _send_local_payment(session, held.username, src, rcp, amount,
                                           held.transaction_id, payment_type=held.payment_type)
    _later(_report_final(held.transaction_id, "COMPLETED"))
    return result


async def _cooling_release_loop() -> None:
    """Send approved payments whose cooling-off has run out. Runs for the life of the process."""
    while True:
        try:
            await asyncio.sleep(20)
            async with SessionLocal() as session:
                due = (await session.execute(select(HeldPayment).where(
                    HeldPayment.status == "COOLING",
                    HeldPayment.cooling_until <= datetime.now(timezone.utc),
                ))).scalars().all()
                for held in due:
                    try:
                        await _send_held(session, held)
                    except HTTPException as exc:
                        logger.warning("cooled payment %s not sent: %s", held.transaction_id, exc.detail)
                    except Exception:  # noqa: BLE001 - one bad row must not stop the rest
                        logger.exception("cooled payment %s failed", held.transaction_id)
                        await session.rollback()
        except asyncio.CancelledError:
            return
        except Exception:  # noqa: BLE001
            logger.exception("cooling release loop error")


class HeldConfirmIn(BaseModel):
    otp: str | None = None


@app.post("/api/payments/held/{transaction_id}/confirm")
async def confirm_held_payment(
    transaction_id: str,
    payload: HeldConfirmIn | None = None,
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    """The customer approves a held payment in the app with the code we sent them."""
    held = await session.get(HeldPayment, transaction_id)
    if held is None or held.username != username:
        raise HTTPException(status_code=404, detail="Held payment not found")
    return await _release_held(session, held, via="app", otp=(payload.otp if payload else None))


@app.post("/api/payments/held/{transaction_id}/otp/resend")
async def resend_held_code(
    transaction_id: str,
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    """A fresh code for a payment still waiting for approval. Limited per payment."""
    held = await session.get(HeldPayment, transaction_id)
    if held is None or held.username != username:
        raise HTTPException(status_code=404, detail="Held payment not found")
    if held.status != "HELD":
        raise HTTPException(status_code=409, detail="This payment is no longer waiting for a code.")
    await _expire_if_stale(session, held)
    if int(held.otp_sends or 0) >= otp_sms.OTP_MAX_SENDS:
        raise HTTPException(status_code=429, detail="We've sent the most codes we can for this "
                                                    "payment. Please make it again.")
    sms = await _issue_code(session, held)
    await session.commit()
    return {"status": "SENT", "sms": sms}


@app.post("/api/payments/held/{transaction_id}/cancel")
async def cancel_held_payment(
    transaction_id: str,
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    """Cancel a payment that is waiting for its code or sitting in the scam cooling-off."""
    held = await session.get(HeldPayment, transaction_id)
    if held is None or held.username != username:
        raise HTTPException(status_code=404, detail="Held payment not found")
    if held.status not in ("HELD", "COOLING"):
        raise HTTPException(status_code=409, detail="This payment can no longer be cancelled.")
    held.status = "CANCELLED"
    held.detail = "cancelled by customer"
    await _notify(session, username, title="Payment cancelled",
                  body=f"{held.currency} {float(held.amount):,.2f} to {held.recipient_label or 'the recipient'} "
                       "was cancelled. Nothing left your account.",
                  category="Security", amount=float(held.amount), currency=held.currency,
                  kind="security")
    await session.commit()
    _later(_report_final(transaction_id, "CANCELLED", "cancelled by customer"))
    return {"status": "CANCELLED", "transaction_id": transaction_id}


@app.get("/api/payments/held/{transaction_id}")
async def get_held_payment(
    transaction_id: str,
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    held = await session.get(HeldPayment, transaction_id)
    if held is None or held.username != username:
        raise HTTPException(status_code=404, detail="Held payment not found")
    return {
        "transaction_id": held.transaction_id, "status": held.status,
        "amount": float(held.amount), "currency": held.currency,
        "recipient": held.recipient_label,
        "send_at": held.cooling_until.isoformat() if held.cooling_until else None,
    }


class ServiceHeldConfirmIn(BaseModel):
    #: Any account of the person confirming. A customer chatting from their current account
    #: can confirm a payment held on their savings account: ownership is the person, not the
    #: account the chat happens to be keyed on.
    account_id: str
    transaction_id: str
    #: The code the customer typed into the chat. Required: the chat must not be a way round it.
    otp: str | None = None


@app.post("/api/service/payments/held/confirm")
async def service_confirm_held_payment(
    payload: ServiceHeldConfirmIn,
    session: AsyncSession = Depends(get_session),
    _svc: None = Depends(_require_service_key),
):
    """The customer confirmed in the care chat. Same release, owner checked by person."""
    _, username = await _account_owner(session, payload.account_id)
    held = await session.get(HeldPayment, payload.transaction_id)
    if held is None or held.username != username:
        raise HTTPException(status_code=404, detail="Held payment not found")
    return await _release_held(session, held, via="chat", otp=payload.otp)


@app.get("/api/payments/scheduled")
async def list_scheduled(
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    rows = (await session.execute(select(ScheduledPayment).where(
        ScheduledPayment.username == username).order_by(ScheduledPayment.run_on.asc()))).scalars().all()
    names = {r.recipient_id: r.name for r in (await session.execute(
        select(Recipient).where(Recipient.username == username))).scalars().all()}
    return {"scheduled": [
        {"scheduled_id": r.scheduled_id, "from_account_id": r.from_account_id,
         "to_account_id": r.to_account_id, "recipient_id": r.recipient_id,
         "to_name": names.get(r.recipient_id) or r.to_account_id,
         "amount": float(r.amount), "currency": r.currency,
         "run_on": r.run_on.isoformat(), "status": r.status,
         "my_reference": r.my_reference, "their_reference": r.their_reference,
         "payment_type": r.payment_type, "purpose_category": r.purpose_category,
         "frequency": r.frequency, "occurrences_left": r.occurrences_left}
        for r in rows
    ]}


@app.delete("/api/payments/scheduled/{scheduled_id}")
async def cancel_scheduled(
    scheduled_id: str,
    username: str = Depends(_get_current_username),
    session: AsyncSession = Depends(get_session),
):
    row = (await session.execute(select(ScheduledPayment).where(
        ScheduledPayment.scheduled_id == scheduled_id,
        ScheduledPayment.username == username))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Scheduled payment not found")
    if row.status != "SCHEDULED":
        raise HTTPException(status_code=409, detail=f"Already {row.status.lower()}")
    row.status = "CANCELLED"
    await _notify(session, username, title="Scheduled payment cancelled",
                  body=f"{row.currency} {float(row.amount):,.2f} will no longer be sent.",
                  category="Scheduled", kind="scheduled")
    await session.commit()
    return {"scheduled_id": scheduled_id, "status": row.status}


@app.post("/api/payments/scheduled/run-due")
async def run_due_scheduled(session: AsyncSession = Depends(get_session),
                            _svc: None = Depends(_require_service_key)):
    """Manual trigger (service key). The same work runs every minute in the background."""
    return await run_due_now(session)


def _advance_standing_order(row: "ScheduledPayment") -> None:
    """Move a standing order to its next date, or finish it after its last payment."""
    import features4 as _f4

    if row.occurrences_left is not None:
        row.occurrences_left -= 1
        if row.occurrences_left <= 0:
            row.status = "COMPLETED"
            return
    row.run_on = _f4.next_run(row.run_on, row.frequency)
    row.status = "SCHEDULED"


async def run_due_now(session: AsyncSession) -> dict:
    """Execute everything that has fallen due. Called by a scheduler or by hand in a demo.

    Each payment is settled independently: one failing for want of funds marks that row FAILED
    and leaves the rest alone, which is the behaviour a customer expects when only one of their
    standing payments bounces.
    """
    now = datetime.now(timezone.utc)
    due = (await session.execute(select(ScheduledPayment).where(
        ScheduledPayment.status == "SCHEDULED", ScheduledPayment.run_on <= now))).scalars().all()
    sent, failed = 0, 0
    for row in due:
        src = (await session.execute(select(Account).where(
            Account.account_id == row.from_account_id))).scalar_one_or_none()
        amount = float(row.amount)
        if src is None or float(src.balance) < amount:
            row.detail = "Not enough in the account on the due date"
            await _notify(session, row.username, title="Scheduled payment failed",
                          body=row.detail, category="Scheduled", kind="scheduled")
            if row.frequency:
                # A standing order skips this payment and carries on, as a bank's would.
                _advance_standing_order(row)
            else:
                row.status = "FAILED"
            failed += 1
            continue
        ref = _new_id("cb-tr")
        label = "Scheduled payment"
        counterparty = None
        dst = rcp = None
        if row.to_account_id:
            dst = (await session.execute(select(Account).where(
                Account.account_id == row.to_account_id))).scalar_one_or_none()
            if dst is not None:
                label = f"Transfer to {dst.product_name or dst.account_id}"
                counterparty = dst.account_id
        elif row.recipient_id:
            rcp = (await session.execute(select(Recipient).where(
                Recipient.recipient_id == row.recipient_id))).scalar_one_or_none()
            if rcp is not None:
                label = rcp.name
                counterparty = rcp.account_number

        # Scored on the due date, not on the day it was booked. A payment set up three weeks
        # ago executes against today's picture of the account, which is the only picture that
        # can know about anything that has happened since.
        try:
            await score_for_fraud(
                transaction_id=ref, account_id=src.account_id, amount=amount,
                currency=src.currency, merchant_category="TRANSFER",
                counterparty_ref=counterparty, channel="SCHEDULED",
            )
        except FraudRefused as stop:
            row.status, row.detail = "HELD", "Held by our fraud checks. Please get in touch."
            await _notify(session, row.username, title="Scheduled payment held",
                          body=f"{src.currency} {amount:,.2f} to {label} was held for review.",
                          category="Scheduled", kind="scheduled")
            failed += 1
            continue
        except HTTPException:
            # Fraud unreachable: leave it SCHEDULED so the next run retries, rather than
            # failing a payment the customer set up correctly.
            failed += 1
            continue

        credited = amount
        if dst is not None:
            try:
                credited, _rate = await _own_transfer_credit(src, dst, amount)
            except HTTPException as bad:
                row.status, row.detail = "FAILED", str(bad.detail)
                failed += 1
                continue
        src.balance = float(src.balance) - amount
        if dst is not None:
            dst.balance = float(dst.balance) + credited
        if rcp is not None:
            rcp.last_paid_at = now
        session.add(Transaction(transaction_id=ref, account_id=src.account_id, amount=-amount,
                                currency=src.currency, merchant=label, at=now,
                                status="COMPLETED", type="scheduled_out"))
        if row.frequency:
            _advance_standing_order(row)
        else:
            row.status = "SENT"
        await _notify(session, row.username, title="New transaction",
                      body=f"Paid {src.currency} {amount:,.2f} to {label}",
                      category="Transactions", amount=amount, currency=src.currency)
        sent += 1
    await session.commit()
    return {"sent": sent, "failed": failed, "considered": len(due)}


# ── Cards, reached by the platform rather than by the customer ──────────────────────────────
#
# The customer-facing card routes above authenticate as the customer. The assistant cannot: it
# acts on the customer's behalf from a different service and has no password. These routes are
# keyed by account id instead, which is what a `cards.*` connector already substitutes.
#
# They live under /api/service/... rather than /api/cards/... on purpose: the customer-facing
# "/api/cards/{card_id}/action" is declared earlier and would match "/api/cards/service/action"
# with card_id="service", handing the call to the customer-auth dependency and answering 401.
# A separate prefix cannot be shadowed by a path parameter no matter what order routes end up in.
#
# They are guarded by CORE_BANKING_SERVICE_KEY, the shared secret the platform sends as
# X-API-Key. The same guard is on /api/balance, /api/account-profile, /api/customer-accounts and
# /api/transactions, which the platform calls the same way and which leak the same data.


async def _account_owner(session: AsyncSession, account_id: str) -> tuple["Account", str]:
    acc = (await session.execute(
        select(Account).where(Account.account_id == account_id))).scalar_one_or_none()
    if acc is None:
        raise HTTPException(status_code=404, detail="Account not found")
    return acc, acc.username


@app.get("/api/service/cards")
async def service_list_cards(account_id: str, session: AsyncSession = Depends(get_session), _svc: None = Depends(_require_service_key)):
    """The customer's cards, in the shape the platform's card sync expects.

    Issues one on first call for the same reason the customer-facing route does: a customer
    with no card row has never had one issued here, and an empty list makes the assistant say
    the customer holds no cards when the screen beside it shows one.
    """
    _, username = await _account_owner(session, account_id)
    rows = (await session.execute(select(Card).where(Card.username == username))).scalars().all()
    if not rows:
        card = Card(
            card_id=_new_id("card"), username=username, account_id=account_id,
            last4=f"{secrets.randbelow(9000) + 1000}", brand="VISA", card_type="Debit",
            product_name="PLATINUM CARDS", expiry="03/28", status="ACTIVE",
        )
        session.add(card)
        await session.commit()
        rows = [card]
    return {
        "cards": [
            {"card_id": c.card_id, "last4": c.last4, "brand": c.brand,
             "card_type": c.card_type, "label": c.product_name, "status": c.status}
            for c in rows
        ]
    }


class ServiceCardActionIn(BaseModel):
    account_id: str
    card_id: str | None = None
    # The platform sends the status it wants, not a verb: BLOCKED | ACTIVE | CANCELLED.
    status: str


@app.post("/api/service/cards/action")
async def service_card_action(
    payload: ServiceCardActionIn,
    session: AsyncSession = Depends(get_session),
    _svc: None = Depends(_require_service_key),
):
    """Set a card's status on the bank's own record. This is the call that actually blocks it."""
    _, username = await _account_owner(session, payload.account_id)
    q = select(Card).where(Card.username == username)
    if payload.card_id:
        q = q.where(Card.card_id == payload.card_id)
    card = (await session.execute(q)).scalars().first()
    if card is None:
        raise HTTPException(status_code=404, detail="Card not found for that account")

    target = (payload.status or "").strip().upper()
    if target not in ("ACTIVE", "BLOCKED", "CANCELLED"):
        raise HTTPException(status_code=400, detail="status must be ACTIVE, BLOCKED or CANCELLED")
    if card.status == "CANCELLED":
        raise HTTPException(status_code=409, detail="This card is cancelled and cannot be changed")

    card.status = target
    verb = {"BLOCKED": "blocked", "ACTIVE": "unblocked", "CANCELLED": "cancelled"}[target]
    await _notify(
        session, username,
        title=f"Card {verb}",
        body=f"Your {card.brand} {card.card_type.lower()} ending {card.last4} was {verb}.",
        category="Cards", kind="card",
    )
    await session.commit()
    # `status` is echoed at the top level so a connector can read it back through
    # response_status_path without a nested lookup.
    return {"card_id": card.card_id, "status": card.status, "last4": card.last4}


# Phase 1 customer features (dashboard, statements, rails and fees, card controls, alerts…).
# ── Protection mode ─────────────────────────────────────────────────────────────────────────


class ProtectIn(BaseModel):
    account_id: str
    hours: int = 24
    reason: str | None = None


async def _protect(session: AsyncSession, user: CBUser, hours: int, reason: str, by: str) -> dict:
    hours = max(1, min(int(hours or 24), 72))
    until = datetime.now(timezone.utc) + timedelta(hours=hours)
    if not user.protect_until or user.protect_until < until:
        user.protect_until = until
    user.protect_reason = (reason or "Fraud reported")[:200]
    await _notify(session, user.username, title="Your account is protected",
                  body=(f"Payments out of your account are paused until {user.protect_until:%d %b %H:%M} UTC ({by}). "
                        "Money can still come in. Call 0800 770 522 if you need them released sooner."),
                  category="Security", kind="security")
    await session.commit()
    return {"status": "PROTECTED", "until": user.protect_until.isoformat(), "hours": hours}


@app.post("/api/service/accounts/protect")
async def service_protect(payload: ProtectIn, session: AsyncSession = Depends(get_session),
                          _svc: None = Depends(_require_service_key)):
    """The care assistant or fraud desk pauses all outgoing money for a customer at once."""
    acc = await session.get(Account, payload.account_id)
    user = await session.get(CBUser, acc.username) if acc else None
    if user is None:
        raise HTTPException(status_code=404, detail="Account not found")
    return await _protect(session, user, payload.hours, payload.reason or "Fraud reported in chat", "fraud report")


@app.post("/api/service/accounts/release")
async def service_release(payload: ProtectIn, session: AsyncSession = Depends(get_session),
                          _svc: None = Depends(_require_service_key)):
    """Bank staff lift protection after speaking to the customer. Never available in the app."""
    acc = await session.get(Account, payload.account_id)
    user = await session.get(CBUser, acc.username) if acc else None
    if user is None:
        raise HTTPException(status_code=404, detail="Account not found")
    user.protect_until = None
    user.protect_reason = None
    await _notify(session, user.username, title="Payments released",
                  body="The bank has lifted the protection on your account. Payments out work normally again.",
                  category="Security", kind="security")
    await session.commit()
    return {"status": "RELEASED"}


@app.get("/api/me/protection")
async def my_protection(username: str = Depends(_get_current_username), session: AsyncSession = Depends(get_session)):
    user = await session.get(CBUser, username)
    on = bool(user.protect_until and user.protect_until > datetime.now(timezone.utc))
    return {"protected": on, "until": user.protect_until.isoformat() if on else None,
            "reason": user.protect_reason if on else None}


@app.post("/api/me/protection")
async def protect_me(username: str = Depends(_get_current_username), session: AsyncSession = Depends(get_session)):
    """"Freeze my account": the customer stops all outgoing money themselves, for 24 hours.

    Deliberately one-way from the app. If a fraudster is holding the phone, they must not be
    able to switch it back off — releasing it early takes a call to the bank.
    """
    user = await session.get(CBUser, username)
    return await _protect(session, user, 24, "Frozen by the customer in the app", "you froze it")


import features  # noqa: E402

app.include_router(features.router)
import features2  # noqa: E402

app.include_router(features2.router)
import features3  # noqa: E402

app.include_router(features3.router)
import features4  # noqa: E402
import features5  # noqa: E402

app.include_router(features4.router)
app.include_router(features5.router)
