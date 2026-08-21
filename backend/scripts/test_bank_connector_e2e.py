"""Exercise the bank-API card connector against a stub issuer.

Runs a small local HTTP server that impersonates a bank's card API and can be told to
succeed, refuse, fail or hang. Then drives the real care conversation through
``handle_chat`` and asserts the property that matters most: **what the assistant tells the
customer matches what actually happened to the card.**

The failure cases are the point. A block that the bank refused, or that timed out, must
never be reported as done, and must never leave the platform's own record saying "blocked"
when the issuer is still authorising payments.

Usage (from backend/):
  python scripts/test_bank_connector_e2e.py
"""
import argparse
import asyncio
import json
import os
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

os.environ["CARE_LLM_ENABLED"] = "false"
os.environ["CARE_USE_LLM_ROUTER"] = "0"
# The connector reads its credential from an environment variable by name, never from the
# database. This is the variable the test connector points at.
os.environ["STUB_BANK_TOKEN"] = "stub-secret-token"

from sqlalchemy import delete, func, select  # noqa: E402

from app.database import AsyncAdminSessionLocal  # noqa: E402
from app.models import Customer, CustomerCard, TenantActionConnector, TenantBank, Transaction  # noqa: E402
from app.models.action_connector import (  # noqa: E402
    CAPABILITY_CARD_BLOCK,
    CAPABILITY_CARD_UNBLOCK,
)
from app.services.care_engine import handle_chat  # noqa: E402

PASS, FAIL = "\033[92mPASS\033[0m", "\033[91mFAIL\033[0m"
_results: list[tuple[bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append((ok, name))
    print(f"  [{PASS if ok else FAIL}] {name}" + (f"\n        {detail}" if detail and not ok else ""))


# ---------------------------------------------------------------------------
# Stub issuer
# ---------------------------------------------------------------------------
class StubBank:
    """A bank card API whose behaviour the test controls."""

    def __init__(self) -> None:
        self.behaviour = "ok"          # ok | refuse | server_error | hang | wrong_status
        self.requests: list[dict] = []
        self.server: HTTPServer | None = None
        self.port = 0

    def start(self) -> None:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a):  # silence per-request logging
                pass

            def _read(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    return json.loads(raw) if raw else {}
                except ValueError:
                    return {"_unparsed": raw.decode("utf-8", "replace")}

            def do_POST(self):  # noqa: N802
                body = self._read()
                outer.requests.append(
                    {
                        "path": self.path,
                        "body": body,
                        "auth": self.headers.get("Authorization"),
                        "idempotency": self.headers.get("Idempotency-Key"),
                    }
                )
                b = outer.behaviour
                if b == "hang":
                    time.sleep(3)  # longer than the connector timeout
                    return
                if b == "refuse":
                    self._respond(422, {"error": "card is in a closed state"})
                    return
                if b == "server_error":
                    self._respond(503, {"error": "issuer unavailable"})
                    return
                if b == "wrong_status":
                    self._respond(200, {"data": {"card": {"status": "ACTIVE"}}})
                    return
                target = (body or {}).get("action") or ""
                status = "FROZEN" if target == "FREEZE" else "OPEN"
                self._respond(200, {"data": {"card": {"status": status}}})

            def _respond(self, code: int, payload: dict):
                raw = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()


async def pick_subject(session):
    row = (
        await session.execute(
            select(Transaction.tenant_id, Transaction.customer_id, func.count(Transaction.id))
            .join(CustomerCard, CustomerCard.customer_id == Transaction.customer_id)
            .group_by(Transaction.tenant_id, Transaction.customer_id)
            .order_by(func.count(Transaction.id).desc())
            .limit(1)
        )
    ).first()
    if row is None:
        raise SystemExit("Run scripts/seed_customer_cards.py --all-tenants first.")
    bank = (await session.execute(select(TenantBank).where(TenantBank.id == row[0]))).scalar_one()
    customer = (await session.execute(select(Customer).where(Customer.id == row[1]))).scalar_one()
    return bank, customer


async def upsert_connector(session, tenant_id, capability, port, *, mode="live"):
    await session.execute(
        delete(TenantActionConnector).where(
            TenantActionConnector.tenant_id == tenant_id,
            TenantActionConnector.capability == capability,
        )
    )
    action = "FREEZE" if capability == CAPABILITY_CARD_BLOCK else "UNFREEZE"
    session.add(
        TenantActionConnector(
            tenant_id=tenant_id,
            capability=capability,
            mode=mode,
            method="POST",
            url_template=f"http://localhost:{port}/v1/cards/{{card_external_id}}/status",
            request_template={
                "action": action,
                "reference": "{idempotency_key}",
                "reason": "{reason}",
                "customer": "{customer_external_id}",
            },
            auth_type="bearer",
            secret_env="STUB_BANK_TOKEN",
            response_status_path="data.card.status",
            # The bank speaks FROZEN/OPEN; the platform speaks BLOCKED/ACTIVE.
            status_value_map={"FROZEN": "BLOCKED", "OPEN": "ACTIVE"},
            timeout_ms=1500,
            max_retries=1,
            verify_tls=False,
            is_active=True,
        )
    )
    await session.flush()


async def say(session, bank, customer, sid, msg):
    r = await handle_chat(
        db=session, bank=bank, session_id=sid, customer_id=customer.external_id,
        message=msg, channel="test",
    )
    print(f"\n  > {msg}")
    print(f"    [{r.get('intent')} escalate={r.get('escalate_to_human')}] "
          + (r.get("response") or "")[:400].replace("\n", "\n    "))
    return r


async def card_states(session, bank, customer):
    rows = (
        await session.execute(
            select(CustomerCard.external_card_id, CustomerCard.status, CustomerCard.status_actor)
            .where(CustomerCard.tenant_id == bank.id, CustomerCard.customer_id == customer.id)
        )
    ).all()
    return {r[0]: (r[1], r[2]) for r in rows}


async def run_block(session, bank, customer, active_ref, last4):
    """Drive a full consented block; returns the final assistant result."""
    sid = f"conn-{uuid.uuid4().hex[:8]}"
    r = await say(session, bank, customer, sid, "block my card")
    if "last four digits" in r["response"]:
        r = await say(session, bank, customer, sid, last4)
    return await say(session, bank, customer, sid, "yes")


async def main() -> int:
    stub = StubBank()
    stub.start()
    print(f"stub issuer listening on 127.0.0.1:{stub.port}")
    try:
        async with AsyncAdminSessionLocal() as session:
            bank, customer = await pick_subject(session)
            print(f"Bank: {bank.name}\nCustomer: {customer.external_id}")

            # Work from a known baseline: one active card, so no disambiguation noise.
            cards = (
                await session.execute(
                    select(CustomerCard).where(
                        CustomerCard.tenant_id == bank.id, CustomerCard.customer_id == customer.id
                    ).order_by(CustomerCard.created_at.asc())
                )
            ).scalars().all()
            for c in cards[1:]:
                c.status = "CLOSED"      # terminal, so the assistant will not offer it
            target_card = cards[0]
            target_card.status = "ACTIVE"
            await session.flush()
            ref, last4 = target_card.external_card_id, target_card.last4

            await upsert_connector(session, bank.id, CAPABILITY_CARD_BLOCK, stub.port)
            await upsert_connector(session, bank.id, CAPABILITY_CARD_UNBLOCK, stub.port)

            # ---------------- happy path: the bank performs the block ----------------
            print("\n--- live mode: bank confirms the block ---")
            stub.behaviour = "ok"
            stub.requests.clear()
            r = await run_block(session, bank, customer, ref, last4)
            states = await card_states(session, bank, customer)
            check("bank API was actually called", len(stub.requests) == 1, f"{len(stub.requests)} calls")
            if stub.requests:
                req = stub.requests[0]
                check("credential was read from the env var, not the DB",
                      req["auth"] == "Bearer stub-secret-token", str(req["auth"]))
                check("card reference was substituted into the URL", ref in req["path"], req["path"])
                check("idempotency key was sent", bool(req["idempotency"]), str(req["idempotency"]))
                check("request body used the bank's own vocabulary",
                      req["body"].get("action") == "FREEZE", json.dumps(req["body"]))
            check("assistant reports it as done", "done" in r["response"].lower(), r["response"][:160])
            check("local record now BLOCKED, attributed to the issuer",
                  states[ref] == ("BLOCKED", "issuer"), str(states[ref]))
            check("no escalation on success", r["escalate_to_human"] is False)

            # ---------------- the bank refuses ----------------
            print("\n--- live mode: bank REFUSES (HTTP 422) ---")
            target_card.status = "ACTIVE"
            await session.flush()
            stub.behaviour = "refuse"
            stub.requests.clear()
            r = await run_block(session, bank, customer, ref, last4)
            states = await card_states(session, bank, customer)
            check("a 4xx is not retried", len(stub.requests) == 1, f"{len(stub.requests)} calls")
            check("assistant does NOT claim success", "done —" not in r["response"].lower(), r["response"][:200])
            check("assistant says the request was declined",
                  "declined" in r["response"].lower(), r["response"][:200])
            check("card is left ACTIVE — no phantom block",
                  states[ref][0] == "ACTIVE", str(states[ref]))
            check("refusal escalates to a human", r["escalate_to_human"] is True)

            # ---------------- the bank is down ----------------
            print("\n--- live mode: bank UNAVAILABLE (HTTP 503) ---")
            stub.behaviour = "server_error"
            stub.requests.clear()
            r = await run_block(session, bank, customer, ref, last4)
            states = await card_states(session, bank, customer)
            check("a 5xx IS retried, reusing one idempotency key",
                  len(stub.requests) == 2
                  and stub.requests[0]["idempotency"] == stub.requests[1]["idempotency"],
                  f"{len(stub.requests)} calls, keys="
                  f"{[r['idempotency'] for r in stub.requests]}")
            check("assistant says it could not reach the card system",
                  "couldn't reach" in r["response"].lower(), r["response"][:200])
            check("card is left ACTIVE on an outage", states[ref][0] == "ACTIVE", str(states[ref]))
            check("outage escalates to a human", r["escalate_to_human"] is True)

            # ---------------- the request times out ----------------
            print("\n--- live mode: bank HANGS (timeout — outcome genuinely unknown) ---")
            stub.behaviour = "hang"
            stub.requests.clear()
            r = await run_block(session, bank, customer, ref, last4)
            states = await card_states(session, bank, customer)
            low = r["response"].lower()
            check("assistant admits it does not know the outcome",
                  "can't tell you for certain" in low or "didn't get a confirmation" in low,
                  r["response"][:240])
            check("assistant tells the customer to treat the card as still usable",
                  "still usable" in low, r["response"][:240])
            check("card is left ACTIVE when the outcome is unknown",
                  states[ref][0] == "ACTIVE", str(states[ref]))
            check("unknown outcome escalates to a human", r["escalate_to_human"] is True)

            # ---------------- the bank reports a status we did not ask for ----------------
            print("\n--- live mode: bank returns 200 but reports the WRONG status ---")
            stub.behaviour = "wrong_status"
            stub.requests.clear()
            r = await run_block(session, bank, customer, ref, last4)
            states = await card_states(session, bank, customer)
            check("a 200 with the wrong status is not treated as success",
                  "done —" not in r["response"].lower(), r["response"][:200])
            check("the issuer's reported status wins over our request",
                  states[ref][0] == "ACTIVE", str(states[ref]))

            # ---------------- capability switched off ----------------
            print("\n--- disabled mode: assistant must refuse BEFORE asking for consent ---")
            target_card.status = "ACTIVE"
            await session.flush()
            await upsert_connector(session, bank.id, CAPABILITY_CARD_BLOCK, stub.port, mode="disabled")
            stub.requests.clear()
            sid = f"conn-{uuid.uuid4().hex[:8]}"
            r = await say(session, bank, customer, sid, "block my card")
            check("no consent is requested when the capability is off",
                  "reply “yes” to confirm" not in r["response"], r["response"][:200])
            check("assistant says an agent has to do it",
                  "agent" in r["response"].lower(), r["response"][:200])
            check("no outbound call is made", len(stub.requests) == 0)
            check("disabled capability escalates", r["escalate_to_human"] is True)

            # ---------------- mirror mode still works ----------------
            print("\n--- mirror mode: no bank API yet, platform is the record ---")
            await upsert_connector(session, bank.id, CAPABILITY_CARD_BLOCK, stub.port, mode="mirror")
            stub.requests.clear()
            r = await run_block(session, bank, customer, ref, last4)
            states = await card_states(session, bank, customer)
            check("mirror mode makes no outbound call", len(stub.requests) == 0)
            check("mirror mode applies the block locally",
                  states[ref] == ("BLOCKED", "customer"), str(states[ref]))
            check("mirror mode reports success", "done" in r["response"].lower(), r["response"][:160])

            # Nothing is committed: this test mutates real rows and rolls them all back.
            await session.rollback()
    finally:
        stub.stop()

    failed = [n for ok, n in _results if not ok]
    print(f"\n{len(_results) - len(failed)}/{len(_results)} checks passed")
    if failed:
        print("Failed:\n  - " + "\n  - ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    argparse.ArgumentParser().parse_args()
    sys.exit(asyncio.run(main()))
