"""RFC 6238 time-based one-time codes (the 6-digit codes from Google Authenticator, Authy, 1Password).

Standard library only. Secrets are stored encrypted (secret_box) and never returned after setup.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

STEP_SECONDS = 30
DIGITS = 6
#: Codes from one step either side are accepted, for phone clock drift.
DRIFT_STEPS = 1


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _code(secret_b32: str, counter: int) -> str:
    key = base64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8), casefold=True)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % (10 ** DIGITS)).zfill(DIGITS)


def verify(secret_b32: str, code: str | None, *, now: float | None = None) -> int | None:
    """The matching time step, or None. Callers store the step to refuse a replayed code."""
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(code) != DIGITS or not secret_b32:
        return None
    step = int((now if now is not None else time.time()) // STEP_SECONDS)
    for s in range(step - DRIFT_STEPS, step + DRIFT_STEPS + 1):
        if hmac.compare_digest(_code(secret_b32, s), code):
            return s
    return None


def provisioning_uri(secret_b32: str, account: str, issuer: str = "BankAI Console") -> str:
    return (f"otpauth://totp/{quote(issuer)}:{quote(account)}?secret={secret_b32}"
            f"&issuer={quote(issuer)}&algorithm=SHA1&digits={DIGITS}&period={STEP_SECONDS}")
