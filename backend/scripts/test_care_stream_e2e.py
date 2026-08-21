"""Drive POST /api/v1/care/chat/stream against a running backend and check the framing.

Verifies the properties a chat UI depends on: text arrives in more than one piece, the
concatenated deltas equal the final reply, and the `done` frame carries the same metadata
the buffered endpoint returns.

Usage (backend must be running on :8000):
  python scripts/test_care_stream_e2e.py --api-key <tenant key> --customer <account id>

With no arguments it picks a tenant and a customer that has transactions out of the local
database and mints its own end-user token, the same way test_care_api_e2e.py does.
"""
import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
import uuid
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

import httpx  # noqa: E402
from jose import jwt  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app.config import settings  # noqa: E402
from app.database import AsyncAdminSessionLocal  # noqa: E402
from app.models import Customer, TenantBank, Transaction  # noqa: E402

PASS, FAIL = "\033[92mPASS\033[0m", "\033[91mFAIL\033[0m"
_results: list[tuple[bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append((ok, name))
    print(f"  [{PASS if ok else FAIL}] {name}" + (f"\n        {detail}" if detail and not ok else ""))


async def resolve_subject() -> tuple[str, str, str]:
    """(api_key_hash-bearing tenant id, raw api key is not recoverable) -> pick via hash."""
    async with AsyncAdminSessionLocal() as s:
        row = (
            await s.execute(
                select(Transaction.tenant_id, Customer.external_id, func.count(Transaction.id))
                .join(Customer, Customer.id == Transaction.customer_id)
                .group_by(Transaction.tenant_id, Customer.external_id)
                .order_by(func.count(Transaction.id).desc())
                .limit(1)
            )
        ).first()
        if row is None:
            raise SystemExit("No transactions in the database to test against.")
        tenant_id, customer_ext, _ = row
        bank = (await s.execute(select(TenantBank).where(TenantBank.id == tenant_id))).scalar_one()
        return str(tenant_id), str(customer_ext), bank.api_key_hash


def mint_token(customer_external_id: str, api_key_hash: str) -> str:
    now = int(time.time())
    return jwt.encode(
        {
            "iss": "core-banking",
            "aud": "bankai-care",
            "customer_external_id": customer_external_id,
            "bank_key_hash": api_key_hash,
            "iat": now,
            "exp": now + 900,
        },
        settings.care_jwt_secret,
        algorithm="HS256",
    )


async def stream_turn(base: str, api_key: str, token: str, customer_id: str, session_id: str, message: str):
    """Consume the SSE stream, returning (events, deltas, final, first_delta_latency_s)."""
    events: list[str] = []
    deltas: list[str] = []
    final: dict | None = None
    t0 = time.perf_counter()
    first_delta_at: float | None = None

    async with httpx.AsyncClient(timeout=120) as client:
        async with client.stream(
            "POST",
            f"{base}/api/v1/care/chat/stream",
            headers={"X-API-Key": api_key, "Authorization": f"Bearer {token}"},
            json={
                "session_id": session_id,
                "customer_id": customer_id,
                "message": message,
                "channel": "test",
            },
        ) as resp:
            if resp.status_code != 200:
                body = (await resp.aread()).decode("utf-8", "replace")
                raise SystemExit(f"stream endpoint returned {resp.status_code}: {body[:400]}")
            check("response is an event stream", "text/event-stream" in resp.headers.get("content-type", ""))
            event = None
            async for line in resp.aiter_lines():
                if line.startswith("event:"):
                    event = line.split(":", 1)[1].strip()
                    events.append(event)
                elif line.startswith("data:"):
                    data = json.loads(line.split(":", 1)[1].strip())
                    if event == "delta":
                        if first_delta_at is None:
                            first_delta_at = time.perf_counter() - t0
                        deltas.append(data.get("text") or "")
                    elif event == "done":
                        final = data
                    elif event == "reset":
                        deltas.clear()
                    elif event == "error":
                        raise SystemExit(f"stream error: {data}")
    return events, deltas, final, (first_delta_at or 0.0)


async def main(base: str, api_key: str | None, customer: str | None) -> int:
    tenant_id, resolved_customer, api_key_hash = await resolve_subject()
    customer_id = customer or resolved_customer
    if not api_key:
        raise SystemExit(
            "Pass --api-key <tenant api key>. The key hash is stored, not the key, so it "
            f"cannot be recovered. The tenant with the most data is {tenant_id}."
        )
    if hashlib.sha256(api_key.encode()).hexdigest() != api_key_hash:
        print(
            f"  note: --api-key does not match the busiest tenant ({tenant_id}); "
            "using it anyway against whichever tenant it belongs to."
        )
    token = mint_token(customer_id, hashlib.sha256(api_key.encode()).hexdigest())

    print(f"\nBackend: {base}\nCustomer: {customer_id}")

    print("\n--- Deterministic reply streams in pieces ---")
    sid = f"stream-{uuid.uuid4().hex[:8]}"
    events, deltas, final, first_at = await stream_turn(
        base, api_key, token, customer_id, sid, "what do you know about me?"
    )
    text = "".join(deltas)
    print(f"  events: {[e for i, e in enumerate(events) if e != 'delta' or events[i-1] != 'delta'][:6]} "
          f"({events.count('delta')} deltas)\n  first delta after {first_at * 1000:.0f}ms")
    print("  reassembled: " + text[:200].replace("\n", " | "))
    check("stream opens with a status event", events and events[0] == "status", str(events[:3]))
    check("reply arrives in multiple deltas", events.count("delta") > 1, f"{events.count('delta')} deltas")
    check("a done event terminates the stream", final is not None)
    check("deltas reassemble to the final reply", final is not None and text == final.get("response"),
          f"len(deltas)={len(text)} len(final)={len(final.get('response', '')) if final else 0}")
    check("done carries the intent", bool(final and final.get("intent")), str(final and final.get("intent")))
    check("done carries suggested actions", isinstance(final and final.get("suggested_actions"), list))

    print("\n--- Card action streams the consent question, does not act ---")
    sid = f"stream-card-{uuid.uuid4().hex[:8]}"
    _e, deltas, final, _f = await stream_turn(
        base, api_key, token, customer_id, sid, "I need to block my card"
    )
    text = "".join(deltas)
    print("  reassembled: " + text[:260].replace("\n", " | "))
    check("card turn streams too", len(text) > 0)
    check("card turn is the action intent", bool(final and final.get("intent") == "CARE_ACTION"),
          str(final and final.get("intent")))
    check("consent is requested in the streamed text", "?" in text)

    print("\n--- Transaction lookup asks for a period ---")
    sid = f"stream-tx-{uuid.uuid4().hex[:8]}"
    _e, deltas, final, _f = await stream_turn(
        base, api_key, token, customer_id, sid, "I don't recognise a payment on my account"
    )
    text = "".join(deltas)
    print("  reassembled: " + text[:260].replace("\n", " | "))
    check("assistant asks when, over the stream", "when" in text.lower())
    _e, deltas, final, _f = await stream_turn(base, api_key, token, customer_id, sid, "everything")
    text = "".join(deltas)
    print("  reassembled: " + text[:260].replace("\n", " | "))
    check("naming a period returns rows over the stream", "1." in text or "don't see any" in text)

    failed = [n for ok, n in _results if not ok]
    print(f"\n{len(_results) - len(failed)}/{len(_results)} checks passed")
    if failed:
        print("Failed:\n  - " + "\n  - ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--base", default="http://localhost:8000")
    p.add_argument("--api-key")
    p.add_argument("--customer")
    a = p.parse_args()
    sys.exit(asyncio.run(main(a.base, a.api_key, a.customer)))
