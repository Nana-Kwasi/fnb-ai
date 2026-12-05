"""One-time codes for held payments, and the SMS that carries them.

A held payment is released only with a 6-digit code sent to the phone number on file. Tapping
"yes, it was me" in the app proves nothing — it happens on the same device that started the
payment — whereas a code sent to the registered number proves the account holder's phone saw
this exact payment.

The SMS names the amount and the recipient and says the bank will never ask for the code. That
sentence is the point: in a scam call the fraudster's next move is "read me the code you just
got", and the message has to have already warned against it.

Codes are stored only as a hash, expire after OTP_TTL_SECONDS, and allow OTP_MAX_ATTEMPTS
wrong guesses before the payment is cancelled.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets

import httpx

logger = logging.getLogger("core_banking.otp")
# httpx logs every request URL at INFO. Hubtel takes its credentials and the message (codes,
# voucher numbers) in the query string, so those lines must never be written.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

OTP_TTL_SECONDS = 5 * 60
OTP_MAX_ATTEMPTS = 5
OTP_MAX_SENDS = 4

_HUBTEL_URL = "https://smsc.hubtel.com/v1/messages/send"


def new_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def _pepper() -> bytes:
    # Ties the hash to this deployment so a leaked table of hashes cannot be brute-forced offline
    # against the 1,000,000 possible codes without also having the server secret.
    return (os.getenv("CORE_BANKING_SERVICE_KEY") or os.getenv("CARE_JWT_SECRET") or "otp").encode()


def hash_code(transaction_id: str, code: str) -> str:
    return hmac.new(_pepper(), f"{transaction_id}:{code}".encode(), hashlib.sha256).hexdigest()


def code_matches(transaction_id: str, code: str | None, stored_hash: str | None) -> bool:
    digits = re.sub(r"\D", "", str(code or ""))
    if len(digits) != 6 or not stored_hash:
        return False
    return hmac.compare_digest(hash_code(transaction_id, digits), stored_hash)


def ghana_msisdn(phone: str | None) -> str | None:
    """0592486117 / +233 59 248 6117 / 233592486117 -> 233592486117. None when unusable."""
    digits = re.sub(r"\D", "", str(phone or ""))
    if not digits:
        return None
    if digits.startswith("233") and len(digits) == 12:
        return digits
    if digits.startswith("0") and len(digits) == 10:
        return "233" + digits[1:]
    if len(digits) == 9:
        return "233" + digits
    return digits if len(digits) >= 10 else None


def code_message(code: str, amount_text: str, recipient: str) -> str:
    return (
        f"First National Bank: your code is {code} to approve {amount_text} to {recipient}. "
        "It expires in 5 minutes. We will NEVER call or message you to ask for this code. "
        "If you did not make this payment, do not share it."
    )


def sms_configured() -> bool:
    return bool(os.getenv("HUBTEL_CLIENT_ID") and os.getenv("HUBTEL_CLIENT_SECRET"))


async def send_sms(phone: str | None, message: str) -> bool:
    """Best effort. Returns whether Hubtel accepted it. Never raises, never logs the message."""
    to = ghana_msisdn(phone)
    if not to or not sms_configured():
        return False
    params = {
        "clientid": os.getenv("HUBTEL_CLIENT_ID", ""),
        "clientsecret": os.getenv("HUBTEL_CLIENT_SECRET", ""),
        "from": os.getenv("HUBTEL_SENDER_ID", "FNB"),
        "to": to,
        "content": message,
    }
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.get(_HUBTEL_URL, params=params)
        ok = 200 <= r.status_code < 300
        if not ok:
            logger.warning("hubtel sms not accepted: http %s", r.status_code)
        return ok
    except Exception as exc:  # noqa: BLE001
        logger.warning("hubtel sms failed: %s", type(exc).__name__)
        return False
