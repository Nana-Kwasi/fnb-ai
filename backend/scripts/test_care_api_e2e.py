"""Real end-to-end test of /api/v1/care/chat with the Mistral LLM live in the path.

Mints a valid end-user JWT (aud=bankai-care, iss=core-banking, bound to the tenant
via bank_key_hash) and drives a short customer conversation through the running API.
This exercises resolve_tenant -> resolve_end_user -> care_engine -> Mistral router +
grounded rephrase, end to end.

Usage: BANKAI_API_KEY=<raw key> PYTHONPATH=. .venv/bin/python scripts/test_care_api_e2e.py
"""
import hashlib
import json
import os
import time
import urllib.request
from datetime import datetime, timezone, timedelta

from jose import jwt

from app.config import settings

BASE = os.getenv("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")
API_KEY = os.getenv("BANKAI_API_KEY", "").strip()
CID = "cust-test-001"


def mint_end_user_token() -> str:
    key_hash = hashlib.sha256(API_KEY.encode()).hexdigest()
    now = datetime.now(timezone.utc)
    payload = {
        "customer_external_id": CID,
        "bank_key_hash": key_hash,
        "aud": "bankai-care",
        "iss": "core-banking",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
    }
    return jwt.encode(payload, settings.care_jwt_secret, algorithm="HS256")


def chat(token: str, sid: str, message: str):
    body = json.dumps({
        "session_id": sid, "customer_id": CID,
        "message": message, "channel": "mobile_app",
    }).encode()
    req = urllib.request.Request(
        f"{BASE}/api/v1/care/chat", data=body, method="POST",
        headers={
            "Content-Type": "application/json",
            settings.api_key_header: API_KEY,
            "Authorization": f"Bearer {token}",
        },
    )
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=60) as res:
        return res.getcode(), json.loads(res.read().decode()), time.time() - t0


def main() -> int:
    if not API_KEY:
        print("Set BANKAI_API_KEY to the raw tenant key.")
        return 1
    token = mint_end_user_token()
    sid = "sess-e2e-" + datetime.now(timezone.utc).strftime("%H%M%S")
    print("Real API care test — Mistral live in the request path")
    print("=" * 66)
    messages = [
        "hello",
        "what can you do",
        "show me my transactions today",
        "how many transactions did I make this month",
        "were any of my transactions flagged as fraud",
        "can I download a pdf statement",
        "what is the capital of france",
        "thank you",
    ]
    ok = 0
    for msg in messages:
        try:
            code, data, dt = chat(token, sid, msg)
        except Exception as e:
            print(f"  ERR  {msg!r}: {e}")
            continue
        if code != 200:
            print(f"  HTTP {code} for {msg!r}")
            continue
        ok += 1
        resp = (data.get("response") or "").replace("\n", " ")
        print(f"\nUser : {msg}")
        print(f"Bot  : {resp[:200]}{'...' if len(resp) > 200 else ''}")
        print(f"       intent={data.get('intent')}  escalate={data.get('escalate')}  {dt:.1f}s")
    print("\n" + "=" * 66)
    print(f"RESULT: {ok}/{len(messages)} turns answered (HTTP 200)")
    return 0 if ok == len(messages) else 1


if __name__ == "__main__":
    raise SystemExit(main())
