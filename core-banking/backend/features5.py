"""Recipients and payments, local and global.

  GET  /api/recipients/options        countries, bank directory size, fee options, purposes
  GET  /api/banks/search?q=           SWIFT/BIC or bank name lookup for global recipients
  POST /api/recipients/v2             create a LOCAL or GLOBAL recipient, fully validated
  PATCH /api/recipients/{id}          edit name / references / address
"""
from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

import main as m

router = APIRouter()

# name, ISO code, IBAN country?
COUNTRIES = [
    ("United Kingdom", "GB", True), ("United States", "US", False), ("Germany", "DE", True), ("France", "FR", True),
    ("Netherlands", "NL", True), ("Belgium", "BE", True), ("Ireland", "IE", True), ("Italy", "IT", True),
    ("Spain", "ES", True), ("Switzerland", "CH", True), ("Canada", "CA", False), ("China", "CN", False),
    ("United Arab Emirates", "AE", True), ("South Africa", "ZA", False), ("Nigeria", "NG", False),
    ("Kenya", "KE", False), ("Côte d'Ivoire", "CI", False), ("Togo", "TG", False), ("India", "IN", False),
    ("Japan", "JP", False), ("Australia", "AU", False), ("Turkey", "TR", True), ("Saudi Arabia", "SA", True),
]
_CC = {c for _, c, _ in COUNTRIES}
_IBAN = {c for _, c, i in COUNTRIES if i}

# A starter bank directory. In production this is the SWIFTRef feed; any correctly formed BIC
# can also be typed in directly.
BANKS = [
    ("CITIUS33", "Citibank N.A.", "388 Greenwich Street, New York", "US"),
    ("CHASUS33", "JPMorgan Chase Bank N.A.", "383 Madison Avenue, New York", "US"),
    ("BOFAUS3N", "Bank of America N.A.", "222 Broadway, New York", "US"),
    ("BARCGB22", "Barclays Bank PLC", "1 Churchill Place, London", "GB"),
    ("NWBKGB2L", "National Westminster Bank PLC", "250 Bishopsgate, London", "GB"),
    ("LOYDGB2L", "Lloyds Bank PLC", "25 Gresham Street, London", "GB"),
    ("SCBLGB2L", "Standard Chartered Bank", "1 Basinghall Avenue, London", "GB"),
    ("DEUTDEFF", "Deutsche Bank AG", "Taunusanlage 12, Frankfurt am Main", "DE"),
    ("COBADEFF", "Commerzbank AG", "Kaiserplatz, Frankfurt am Main", "DE"),
    ("BNPAFRPP", "BNP Paribas", "16 Boulevard des Italiens, Paris", "FR"),
    ("INGBNL2A", "ING Bank N.V.", "Bijlmerdreef 106, Amsterdam", "NL"),
    ("UBSWCHZH", "UBS Switzerland AG", "Bahnhofstrasse 45, Zurich", "CH"),
    ("SBZAZAJJ", "The Standard Bank of South Africa", "5 Simmonds Street, Johannesburg", "ZA"),
    ("FIRNZAJJ", "FirstRand Bank Limited", "4 Merchant Place, Sandton", "ZA"),
    ("ABSAZAJJ", "Absa Bank Limited", "15 Troye Street, Johannesburg", "ZA"),
    ("ECOCGHAC", "Ecobank Ghana PLC", "2 Morocco Lane, Accra", "GH"),
    ("SCBLGHAC", "Standard Chartered Bank Ghana", "87 Independence Avenue, Accra", "GH"),
]
_BIC = re.compile(r"^[A-Z]{4}[A-Z]{2}[A-Z0-9]{2}([A-Z0-9]{3})?$")
FEE_OPTIONS = [
    {"key": "SHA", "label": "Shared (recommended)", "note": "You pay our fee; their bank's fees come off the amount."},
    {"key": "OUR", "label": "I pay all fees", "note": "They receive the full amount. Costs more."},
    {"key": "BEN", "label": "Recipient pays all fees", "note": "All fees come off the amount they receive."},
]


def _iban_ok(v: str) -> bool:
    v = v.replace(" ", "").upper()
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}", v):
        return False
    n = "".join(str(int(ch, 36)) for ch in v[4:] + v[:4])
    return int(n) % 97 == 1


def _clean(s: str | None, n: int) -> str:
    return " ".join((s or "").split())[:n]


@router.get("/api/recipients/options")
async def options(username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    u = await session.get(m.CBUser, username)
    applicant = {"name": u.full_name if u else username, "country": "Ghana"}
    return {"applicant": applicant, "countries": [{"name": n, "code": c, "iban": i} for n, c, i in COUNTRIES],
            "banks": m.GHANA_BANKS, "purposes": m.TRANSFER_PURPOSES, "fee_options": FEE_OPTIONS}


@router.get("/api/banks/search")
async def bank_search(q: str = Query(..., min_length=2, max_length=40), username: str = Depends(m._get_current_username)):
    t = q.strip().upper()
    hits = [b for b in BANKS if b[0].startswith(t) or t in b[1].upper()]
    out = [{"bic": b, "name": n, "address": a, "country": c} for b, n, a, c in hits[:20]]
    if not out and _BIC.match(t):
        out = [{"bic": t, "name": "Bank from SWIFT code", "address": "Confirmed when the payment is sent", "country": t[4:6]}]
    return {"results": out}


class Address(BaseModel):
    line1: str = Field(..., max_length=70)
    line2: str | None = Field(None, max_length=70)
    line3: str | None = Field(None, max_length=70)
    postal_code: str | None = Field(None, max_length=16)
    city: str = Field(..., max_length=40)
    region: str | None = Field(None, max_length=40)
    country: str = Field(..., max_length=2)


class RecipientV2(BaseModel):
    kind: str = "LOCAL"
    name: str = Field(..., max_length=70)
    account_number: str = Field(..., max_length=40)
    bank_name: str | None = Field(None, max_length=80)
    sort_code: str | None = Field(None, max_length=12)
    branch: str | None = Field(None, max_length=60)
    my_reference: str | None = Field(None, max_length=30)
    their_reference: str | None = Field(None, max_length=30)
    country: str | None = Field(None, max_length=2)
    swift_bic: str | None = Field(None, max_length=11)
    address: Address | None = None
    intermediary_bic: str | None = Field(None, max_length=11)


def _validate(p: RecipientV2) -> dict:
    kind = p.kind.upper()
    name = _clean(p.name, 70)
    if len(name) < 2 or not re.search(r"[A-Za-z]", name):
        raise HTTPException(status_code=422, detail="Enter the recipient's name")
    acct = re.sub(r"\s", "", p.account_number).upper()
    out = {"kind": kind, "name": name, "my_reference": _clean(p.my_reference, 30) or None,
           "their_reference": _clean(p.their_reference, 30) or None}
    if kind == "LOCAL":
        bank = (p.bank_name or "").strip()
        if bank not in m.GHANA_BANKS:
            raise HTTPException(status_code=422, detail="Choose the recipient's bank")
        if bank in ("MTN Mobile Money", "Telecel Cash", "AT Money"):
            if not re.fullmatch(r"0\d{9}", acct):
                raise HTTPException(status_code=422, detail="Enter the 10-digit wallet number, e.g. 0241234567")
        elif not re.fullmatch(r"\d{8,16}", acct):
            raise HTTPException(status_code=422, detail="Account numbers are 8 to 16 digits")
        sc = re.sub(r"\D", "", p.sort_code or "")
        if sc and len(sc) != 6:
            raise HTTPException(status_code=422, detail="A sort code is 6 digits")
        out.update(account_number=acct, bank_name=bank, sort_code=sc or None, branch=_clean(p.branch, 60) or None)
        return out
    if kind != "GLOBAL":
        raise HTTPException(status_code=422, detail="Recipient type must be local or global")
    cc = (p.country or "").upper()
    if cc not in _CC:
        raise HTTPException(status_code=422, detail="Choose the recipient's country")
    if cc in _IBAN:
        if not _iban_ok(acct) or acct[:2] != cc:
            raise HTTPException(status_code=422, detail="Enter a valid IBAN for that country")
    elif not re.fullmatch(r"[A-Z0-9]{5,34}", acct):
        raise HTTPException(status_code=422, detail="Enter the recipient's account number")
    bic = (p.swift_bic or "").upper()
    if not _BIC.match(bic):
        raise HTTPException(status_code=422, detail="Choose the recipient's bank (SWIFT/BIC)")
    inter = (p.intermediary_bic or "").upper() or None
    if inter and not _BIC.match(inter):
        raise HTTPException(status_code=422, detail="The intermediary bank's SWIFT/BIC isn't valid")
    if p.address is None or len(_clean(p.address.line1, 70)) < 3 or len(_clean(p.address.city, 40)) < 2:
        raise HTTPException(status_code=422, detail="Add the recipient's address")
    if p.address.country.upper() not in _CC:
        raise HTTPException(status_code=422, detail="Choose the country in the address")
    known = next((b for b in BANKS if b[0] == bic[:8] or b[0] == bic), None)
    out.update(account_number=acct, bank_name=known[1] if known else (p.bank_name or bic), country=cc, swift_bic=bic,
               intermediary_bic=inter, address={k: _clean(v, 70) if isinstance(v, str) else v
                                                for k, v in p.address.model_dump().items()})
    return out


@router.post("/api/recipients/v2")
async def create(payload: RecipientV2, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    d = _validate(payload)
    dup = (await session.execute(select(m.Recipient).where(
        m.Recipient.username == username, m.Recipient.account_number == d["account_number"],
        m.Recipient.bank_name == d["bank_name"]))).scalar_one_or_none()
    if dup is not None:
        return {"recipient_id": dup.recipient_id, "name": dup.name, "existing": True}
    row = m.Recipient(recipient_id=m._new_id("rcp"), username=username, **d)
    session.add(row)
    await m._notify(session, username, title="Recipient added", body=f"{row.name} was added to your recipients.",
                    category="Security", kind="security")
    await session.commit()
    return {"recipient_id": row.recipient_id, "name": row.name, "existing": False}


class RecipientEdit(BaseModel):
    name: str | None = Field(None, max_length=70)
    my_reference: str | None = Field(None, max_length=30)
    their_reference: str | None = Field(None, max_length=30)


@router.patch("/api/recipients/{recipient_id}")
async def edit(recipient_id: str, payload: RecipientEdit, username: str = Depends(m._get_current_username),
               session=Depends(m.get_session)):
    r = await session.get(m.Recipient, recipient_id)
    if r is None or r.username != username:
        raise HTTPException(status_code=404, detail="Recipient not found")
    # Account details can't be edited: a changed account number is a new recipient, re-checked.
    if payload.name is not None:
        n = _clean(payload.name, 70)
        if len(n) < 2:
            raise HTTPException(status_code=422, detail="Enter the recipient's name")
        r.name = n
    if payload.my_reference is not None:
        r.my_reference = _clean(payload.my_reference, 30) or None
    if payload.their_reference is not None:
        r.their_reference = _clean(payload.their_reference, 30) or None
    await session.commit()
    return {"recipient_id": r.recipient_id, "name": r.name}


# ── Profile and passcode ────────────────────────────────────────────────────────────────────

import hashlib  # noqa: E402
import hmac  # noqa: E402
import os  # noqa: E402

_PC_ITER = 210_000
PASSCODE_TRIES = 5


def _pc_hash(code: str) -> str:
    salt = os.urandom(16)
    return f"{salt.hex()}${hashlib.pbkdf2_hmac('sha256', code.encode(), salt, _PC_ITER).hex()}"


def _pc_ok(code: str, stored: str | None) -> bool:
    if not stored or "$" not in stored:
        return False
    salt, dk = stored.split("$", 1)
    return hmac.compare_digest(hashlib.pbkdf2_hmac("sha256", code.encode(), bytes.fromhex(salt), _PC_ITER).hex(), dk)


def _pc_weak(code: str) -> str:
    if not re.fullmatch(r"\d{5}", code or ""):
        return "Your passcode is 5 digits"
    if len(set(code)) == 1:
        return "Don't use the same digit five times"
    if code in "0123456789" or code in "9876543210":
        return "Don't use digits in a row, like 12345"
    return ""


async def _passcode_failed(session, user) -> None:
    user.passcode_failed = (user.passcode_failed or 0) + 1
    if user.passcode_failed >= PASSCODE_TRIES:
        # Too many wrong tries: the passcode is gone and the phone must sign in with the password.
        user.passcode_hash, user.passcode_failed = None, 0
        await m._notify(session, user.username, title="Passcode switched off",
                        body="Your passcode was entered wrongly 5 times, so we switched it off. Sign in with your password "
                             "and create a new one. If this wasn't you, call 0800 770 522.", category="Security", kind="security")
        await session.commit()
        raise HTTPException(status_code=423, detail="Too many wrong tries. Sign in with your password.")
    await session.commit()
    left = PASSCODE_TRIES - user.passcode_failed
    raise HTTPException(status_code=401, detail=f"That passcode is wrong. {left} {'try' if left == 1 else 'tries'} left.")


@router.get("/api/me/profile")
async def my_profile(username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    import features4 as f4
    u = await session.get(m.CBUser, username)
    address = None
    rows = (await session.execute(select(f4.Onboarding).where(f4.Onboarding.status == "COMPLETED")
                                  .order_by(f4.Onboarding.updated_at.desc()))).scalars().all()
    for o in rows:
        d = o.data or {}
        if u.ghana_card and d.get("ghana_card") == u.ghana_card:
            address = {"line": d.get("residential_address"), "digital": d.get("digital_address"),
                       "city": d.get("city") or d.get("region"), "country": "GH"}
            break
    phone = (u.phone or "").strip()
    intl = f"+233{phone[1:]}" if re.fullmatch(r"0\d{9}", phone) else phone or None
    return {"full_name": u.full_name, "kind": "Personal", "national_id": u.ghana_card, "email": u.email,
            "phone": intl, "address": address, "has_passcode": bool(u.passcode_hash)}


class PasscodeSetIn(BaseModel):
    new_passcode: str = Field(..., max_length=5)
    current_passcode: str | None = Field(None, max_length=5)
    password: str | None = Field(None, max_length=128)


@router.post("/api/me/passcode")
async def set_passcode(payload: PasscodeSetIn, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    """Create or change the 5-digit passcode. Changing needs the current one; creating needs the password."""
    from features4 import _qr_limit
    _qr_limit(username, "passcode_set", 10, 3600)
    u = await session.get(m.CBUser, username)
    if u.passcode_hash:
        if not _pc_ok(payload.current_passcode or "", u.passcode_hash):
            await _passcode_failed(session, u)
    elif not m.verify_password(payload.password or "", u.password):
        raise HTTPException(status_code=401, detail="Enter your password to create a passcode")
    weak = _pc_weak(payload.new_passcode)
    if weak:
        raise HTTPException(status_code=422, detail=weak)
    if u.passcode_hash and _pc_ok(payload.new_passcode, u.passcode_hash):
        raise HTTPException(status_code=422, detail="Choose a passcode different from your current one")
    created = not u.passcode_hash
    u.passcode_hash, u.passcode_failed = _pc_hash(payload.new_passcode), 0
    await m._notify(session, username, title="Passcode created" if created else "Passcode changed",
                    body="You can now sign in with your 5-digit passcode. If this wasn't you, call 0800 770 522.",
                    category="Security", kind="security")
    await session.commit()
    return {"ok": True}


class PasscodeIn(BaseModel):
    passcode: str = Field(..., max_length=5)


@router.post("/api/auth/passcode")
async def check_passcode(payload: PasscodeIn, username: str = Depends(m._get_current_username), session=Depends(m.get_session)):
    """Unlock the app with the passcode. Five wrong tries switch it off and force the password."""
    from features4 import _qr_limit
    _qr_limit(username, "passcode_try", 12, 900)
    u = await session.get(m.CBUser, username)
    if not u.passcode_hash:
        raise HTTPException(status_code=423, detail="Sign in with your password")
    if not _pc_ok(payload.passcode, u.passcode_hash):
        await _passcode_failed(session, u)
    u.passcode_failed = 0
    await session.commit()
    return {"ok": True}
