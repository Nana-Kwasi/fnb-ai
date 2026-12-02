"""End-to-end check of a spoken care turn, exactly as the app performs it.

    audio -> POST /care/voice/transcribe -> POST /care/chat/stream -> POST /care/voice/speak

Needs a running backend and DeepInfra reachable. The question is synthesised with macOS
`say`, or pass --audio with any m4a/wav/mp3.

    set -a && . ../core-banking/backend/.env && set +a
    PYTHONPATH=. .venv/bin/python scripts/test_care_voice_e2e.py
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402

from sqlalchemy import func, select  # noqa: E402

from app.database import AsyncAdminSessionLocal  # noqa: E402
from app.models import Customer, TenantBank, Transaction  # noqa: E402
from scripts.test_care_stream_e2e import check, mint_token, _results  # noqa: E402

QUESTION = "What is my account balance?"


async def resolve_subject(api_key: str) -> tuple[str, str]:
    """The busiest customer of the tenant this API key belongs to, and that tenant's key hash."""
    key_hash = hashlib.sha256(api_key.encode()).hexdigest()
    async with AsyncAdminSessionLocal() as s:
        bank = (await s.execute(select(TenantBank).where(TenantBank.api_key_hash == key_hash))).scalar_one_or_none()
        if bank is None:
            raise SystemExit("BANKAI_API_KEY does not belong to any tenant")
        row = (
            await s.execute(
                select(Customer.external_id, func.count(Transaction.id))
                .join(Transaction, Transaction.customer_id == Customer.id, isouter=True)
                .where(Customer.tenant_id == bank.id)
                .group_by(Customer.external_id)
                .order_by(func.count(Transaction.id).desc())
                .limit(1)
            )
        ).first()
        if row is None:
            raise SystemExit("That tenant has no customers to test with")
        return str(row[0]), key_hash


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--audio", help="a recording to send instead of a synthesised question")
    args = ap.parse_args()

    api_key = os.environ.get("BANKAI_API_KEY")
    if not api_key:
        raise SystemExit("BANKAI_API_KEY not set (source core-banking/backend/.env)")

    customer, key_hash = await resolve_subject(api_key)
    token = mint_token(customer, key_hash)
    headers = {"X-API-Key": api_key, "Authorization": f"Bearer {token}"}

    audio_path = args.audio
    if not audio_path:
        audio_path = os.path.join(tempfile.mkdtemp(), "q.m4a")
        subprocess.run(["say", "-o", audio_path, "--file-format=m4af", QUESTION], check=True)

    async with httpx.AsyncClient(base_url=args.base, timeout=60) as c:
        print("1. transcribe")
        t0 = time.perf_counter()
        with open(audio_path, "rb") as fh:
            r = await c.post(
                "/api/v1/care/voice/transcribe",
                headers=headers,
                files={"audio": ("speech.m4a", fh, "audio/mp4")},
                data={"language": "en"},
            )
        stt_s = time.perf_counter() - t0
        check("transcribe returns 200", r.status_code == 200, r.text[:300])
        heard = r.json().get("text", "") if r.status_code == 200 else ""
        print(f"     heard {heard!r} in {stt_s:.2f}s")
        if not args.audio:
            check("transcript matches the question", "balance" in heard.lower(), heard)

        r = await c.post("/api/v1/care/voice/transcribe", headers={"X-API-Key": api_key},
                         files={"audio": ("x.m4a", b"123", "audio/mp4")})
        check("transcribe refuses a request without the customer token", r.status_code in (401, 403))

        print("2. chat stream")
        reply, final = "", None
        t0 = time.perf_counter()
        async with c.stream(
            "POST", "/api/v1/care/chat/stream", headers=headers,
            json={"session_id": f"voice-e2e-{uuid.uuid4().hex[:8]}", "customer_id": customer,
                  "message": heard or QUESTION, "channel": "voice"},
        ) as resp:
            event = None
            async for line in resp.aiter_lines():
                if line.startswith("event:"):
                    event = line.split(":", 1)[1].strip()
                elif line.startswith("data:"):
                    data = json.loads(line.split(":", 1)[1])
                    if event == "delta":
                        reply += data.get("text", "")
                    elif event == "done":
                        final = data
        chat_s = time.perf_counter() - t0
        check("reply streamed and finished", bool(reply) and final is not None)
        print(f"     intent {final and final.get('intent')} in {chat_s:.2f}s: {reply[:120]!r}")

        print("3. speak, sentence by sentence")
        sentences = [s for s in re.split(r"(?<=[.!?])\s+|\n+", reply) if s.strip()][:3]
        first_audio_s = None
        for i, sentence in enumerate(sentences):
            t0 = time.perf_counter()
            r = await c.post("/api/v1/care/voice/speak", headers=headers, json={"text": sentence})
            dt = time.perf_counter() - t0
            if first_audio_s is None:
                first_audio_s = dt
            ok = r.status_code == 200
            audio = base64.b64decode(r.json()["audio_base64"]) if ok else b""
            is_mp3 = len(audio) > 1000 and (audio[:3] == b"ID3" or audio[0] == 0xFF)
            check(f"sentence {i + 1} synthesised as mp3", ok and is_mp3, r.text[:200])
            print(f"     {len(audio):>6} bytes in {dt:.2f}s  spoken={r.json().get('spoken_text', '')[:70]!r}"
                  if ok else "")

        r = await c.post("/api/v1/care/voice/speak", headers=headers, json={"text": "**"})
        check("speak rejects text with nothing to say", r.status_code == 422)

    print(f"\n   customer stops talking -> first audio ≈ "
          f"{stt_s:.1f}s transcribe + {chat_s:.1f}s reply + {first_audio_s or 0:.1f}s speech")
    failed = [n for ok, n in _results if not ok]
    print(f"\n{len(_results) - len(failed)}/{len(_results)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    asyncio.run(main())
