"""Conversation regression suite for the care assistant: every area, as customers actually talk.

Each scenario is a fresh conversation. Each turn is checked for:
  - the intent it should land on (when there is one right answer),
  - words that must / must not appear in the reply,
  - phrases that are always a failure ("I don't have an ATM in Stop", "Did you mean", errors).

Turns are written the way they arrive in practice — typed, and spoken (lower case, no
punctuation, "um", the transcriber's full stops and mishearings) — because most of the bugs
found on the device were the assistant handling a perfectly clear request as something else.

Needs a running backend. Side effects: run with the tenant's `notifications.email` connector in
mirror mode (the script refuses otherwise) — bookings, fraud reports and escalations email
people.

    set -a && . ../core-banking/backend/.env && set +a
    PYTHONPATH=. .venv/bin/python scripts/care_conversation_suite.py [--only NAME] [--json OUT]
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.database import AsyncAdminSessionLocal  # noqa: E402
from scripts.test_care_stream_e2e import mint_token  # noqa: E402

CUSTOMER = "CUST00002"
GPS = {"latitude": 5.7380, "longitude": -0.3014}  # Amasaman / Pokuase

# Replies that are wrong whatever the question was.
ALWAYS_BAD = [
    "I don't have an ATM in", "I don't have a branch in", "on my list of areas, so I can't",
    "Traceback", "Internal Server Error", "Something went wrong handling",
    "Did you mean one of these", "I didn't catch a period",
]


def T(msg, intent=None, has=None, not_=None, **kw):
    return {"msg": msg, "intent": intent, "has": has or [], "not": not_ or [], "kw": kw}


A = lambda *names: set(names)  # noqa: E731

SCENARIOS = {
    # ── Greetings, small talk, closing ──────────────────────────────────────────────────────
    "greetings": [
        T("Hi", A("GENERAL_SUPPORT")),
        T("Hello?", A("GENERAL_SUPPORT")),
        T("good morning", A("GENERAL_SUPPORT")),
        T("How are you?", None, not_=["can't assist"]),
        T("Are you there?", None, has=[], not_=["can't assist", "I don't have"]),
    ],
    "thanks_and_close": [
        T("What is my balance?", A("BALANCE_INQUIRY")),
        T("Okay, thank you.", None, not_=["balance"]),
        T("No.", A("FAREWELL")),
    ],
    "closing_variants": [
        T("thanks", None),
        T("no thanks", None, not_=["fraud", "transaction"]),
        T("bye", A("FAREWELL")),
    ],
    "stop_never_mind": [
        T("show my transactions", None),
        T("never mind", A("ACKNOWLEDGEMENT", "FAREWELL", "GENERAL_SUPPORT"), not_=["can't assist"]),
        T("stop", A("ACKNOWLEDGEMENT", "FAREWELL"), not_=["can't assist"]),
    ],
    "capabilities": [
        T("what can you do", A("CAPABILITY_INFO")),
        T("are you a robot", A("CAPABILITY_INFO", "GENERAL_SUPPORT")),
    ],
    "off_topic": [
        T("what's the weather like today", None, not_=["Here are your", "I found"]),
        T("tell me a joke", None, not_=["Here are your", "I found"]),
    ],

    # ── Money ───────────────────────────────────────────────────────────────────────────────
    "balance_typed": [T("What is my account balance?", A("BALANCE_INQUIRY"))],
    "balance_spoken": [
        T("um whats my balance", A("BALANCE_INQUIRY")),
        T("how much money do i have", A("BALANCE_INQUIRY", "ACCOUNT_OVERVIEW")),
    ],
    "transactions_range": [
        T("show me my transactions from last week", A("TRANSACTION_HISTORY", "TRANSACTION_SEARCH", "TRANSACTION_ANALYTICS", "TRANSACTION_LOOKUP")),
        T("what about in june", A("TRANSACTION_HISTORY", "TRANSACTION_SEARCH", "TRANSACTION_ANALYTICS", "TRANSACTION_LOOKUP")),
    ],
    "transactions_spoken": [
        T("uh can you check my last transaction", A("TRANSACTION_HISTORY", "TRANSACTION_SEARCH", "TRANSACTION_ANALYTICS", "TRANSACTION_LOOKUP", "TRANSACTION_DETAIL_LOOKUP")),
    ],
    "spending": [
        T("how much did I spend in July", A("SPEND_SUMMARY", "TRANSACTION_ANALYTICS")),
        T("what do I spend the most on", None, has=["spen"]),
    ],
    "statement": [
        T("send me my statement for July", A("STATEMENT_REQUEST", "TRANSACTION_HISTORY")),
    ],
    "transaction_followup": [
        T("show my transactions in July", A("TRANSACTION_HISTORY", "TRANSACTION_SEARCH", "TRANSACTION_ANALYTICS", "TRANSACTION_LOOKUP")),
        T("which one was the biggest?", None, not_=["can't assist", "I don't have that"]),
    ],

    # ── Fraud ───────────────────────────────────────────────────────────────────────────────
    "fraud_history": [
        T("how many fraud cases do I have", A("FRAUD_HISTORY", "FRAUD_CASE_STATUS", "FOLLOW_UP")),
        T("has there been any fraud on my account", A("FRAUD_HISTORY", "FRAUD_CASE_STATUS")),
    ],
    "fraud_report": [
        T("someone took money from my account", None, has=[], not_=["statement"]),
    ],
    "scam_advice": [
        T("how do I avoid scams", A("SECURITY_GUIDANCE", "KB_ANSWER")),
    ],

    # ── Cards ───────────────────────────────────────────────────────────────────────────────
    "card_status": [T("is my card blocked", A("CARD_STATUS", "CARE_ACTION"))],
    "card_block_voice_consent": [
        T("block my card", A("CARE_ACTION")),
        T("2739", A("CARE_ACTION")),
        T("Yes.", A("VOICE_CONFIRM_BLOCKED")),
        T("No", None, not_=["blocked your"]),
    ],
    "pin_reset": [T("I forgot my PIN", None, not_=["can't assist"])],
    "locked_account": [T("my account is locked", None, not_=["can't assist"])],

    # ── Branches and ATMs ───────────────────────────────────────────────────────────────────
    "atm_gps_followups": [
        T("What is the closest ATM?", A("BRANCH_ATM"), has=["Amasaman"], **GPS),
        T("Which one is the closest?", A("REPLY_FOLLOWUP"), has=["Achimota"],
          not_=["1.", "Accra Main"]),
        T("How far is it?", A("REPLY_FOLLOWUP"), has=["15"]),
        T("Is it open 24 hours?", A("REPLY_FOLLOWUP"), not_=["I don't"]),
        T("Say that again", A("REPLY_FOLLOWUP")),
        T("thank you", None),
        T("No.", A("FAREWELL")),
    ],
    "atm_interrupted": [
        T("What is the closest ATM?", A("BRANCH_ATM"), **GPS),
        T("Wait, which one is the closest?", A("REPLY_FOLLOWUP"), has=["Achimota"],
          heard_before_interrupt="Let me work out which ATM is closest to you."),
        T("What's my balance?", A("BALANCE_INQUIRY"), heard_before_interrupt=""),
    ],
    "atm_by_area": [
        T("nearest ATM in Osu", A("BRANCH_ATM"), has=["Osu"]),
        T("anything closer?", A("BRANCH_ATM")),
    ],
    "atm_area_misheard": [
        T("What is the closest ATM?", A("BRANCH_ATM")),
        T("I am in Pocoase", A("BRANCH_ATM"), has=["Pokuase"]),
    ],
    "atm_then_other_topics": [
        T("closest ATM", A("BRANCH_ATM"), **GPS),
        T("I said okay.", None, not_=["Which area"]),
        T("Stop", A("ACKNOWLEDGEMENT")),
        T("Hi", A("GENERAL_SUPPORT")),
        T("how many fraud cases do I have", None, not_=["ATM"]),
    ],
    "branch_hours": [
        T("what time does Accra Main branch close", A("BRANCH_ATM"), has=["Accra Main"]),
    ],
    "branch_kumasi": [T("is there a branch in Kumasi", A("BRANCH_ATM"), has=["Kumasi"])],

    # ── Loans and bookings ──────────────────────────────────────────────────────────────────
    "loan_estimate": [
        T("I want a home loan", A("LOAN")),
        T("maybe 100,000", A("LOAN"), has=["100,000"]),
    ],
    "loan_too_small": [
        T("I want a home loan", A("LOAN")),
        T("20,000", A("LOAN"), has=["50,000"]),
    ],
    "booking_full": [
        T("Can you book a meeting with the mortgage adviser?", A("ADVISOR_BOOKING")),
        T("Home loans", A("ADVISOR_BOOKING")),
        T("Hi.", A("GENERAL_SUPPORT")),
        T("Thursday morning", A("ADVISOR_BOOKING"), has=["Thursday"]),
        T("What's my balance?", A("BALANCE_INQUIRY")),
        T("Online.", A("ADVISOR_BOOKING")),
    ],
    "booking_change_day": [
        T("book a meeting about home loans", A("ADVISOR_BOOKING")),
        T("next Monday at 2pm", A("ADVISOR_BOOKING")),
        T("can I change the day", A("ADVISOR_BOOKING"), has=["instead"]),
        T("Wednesday afternoon", A("ADVISOR_BOOKING"), has=["Wednesday"]),
    ],

    # ── People ──────────────────────────────────────────────────────────────────────────────
    "complaint": [T("I want to make a complaint about the long queues at the branch",
                    A("COMPLAINT", "HUMAN_ESCALATION"))],
    "profile": [T("what do you know about me", A("PROFILE_SUMMARY", "ACCOUNT_OVERVIEW"))],

    # ── Languages ───────────────────────────────────────────────────────────────────────────
    "french": [T("Bonjour, quel est mon solde ?", A("BALANCE_INQUIRY"), not_=["balance is"])],
    "portuguese": [T("Olá, qual é o meu saldo?", A("BALANCE_INQUIRY"), not_=["balance is"])],

    # ── Voice-specific ──────────────────────────────────────────────────────────────────────
    "voice_hesitation_and_repeat": [
        T("i said what is the closest atm", A("BRANCH_ATM")),
        T("um", A("ACKNOWLEDGEMENT"), not_=["can't assist", "human agent"]),
    ],
    "voice_misheard_closest": [
        T("Can you show me the closest ATM around?", A("BRANCH_ATM")),
    ],
    # ── More areas ──────────────────────────────────────────────────────────────────────────
    "statement_yes": [
        T("can I get a statement for June", A("STATEMENT_REQUEST", "TRANSACTION_HISTORY")),
        T("yes please", None, not_=["can't assist", "Did you mean"]),
    ],
    "duplicate_charge": [T("I was charged twice for the same thing", None,
                           not_=["can't assist", "balance is"])],
    "card_limits": [T("can you raise my card limit", A("CARD_CONTROLS", "CARE_ACTION", "CARD_STATUS"),
                      not_=["blocked your"])],
    "agent_with_open_cases": [
        T("I want to talk to an agent", A("HUMAN_ESCALATION", "HUMAN_HANDOFF")),
    ],
    "case_followup": [T("any update on my fraud case", A("FRAUD_CASE_STATUS", "CASE_FOLLOW_UP",
                                                          "FRAUD_HISTORY", "FOLLOW_UP"))],
    "booking_status": [T("do I have any bookings", A("BOOKING_STATUS"))],
    "account_details": [
        T("what is my account number", None, not_=["can't assist"]),
        T("what name is on my account", None, not_=["can't assist"]),
    ],
    "contact_details": [T("what is the customer care phone number", None, not_=["can't assist"])],
    "date_time": [T("what's the date today", A("DATE_TIME", "GENERAL_CHAT", "GENERAL_SUPPORT"))],
    "interrupt_balance_then_followup": [
        T("show my transactions in July", None),
        T("wait which one was the biggest", A("REPLY_FOLLOWUP"),
          heard_before_interrupt="Here are your matching transactions"),
        T("when was that", A("REPLY_FOLLOWUP"), not_=["can't assist"]),
    ],
    "location_area_answer": [
        T("What is the closest ATM?", A("BRANCH_ATM")),
        T("I am in Pokuase", A("BRANCH_ATM"), has=["Pokuase"]),
        T("thanks", None),
    ],
    "location_decline": [
        T("where is the nearest branch", A("BRANCH_ATM")),
        T("no", A("BRANCH_ATM")),
        T("Tesano", A("BRANCH_ATM")),
    ],
    "fraud_then_stop": [
        T("has there been any fraud on my account", A("FRAUD_HISTORY")),
        T("it's okay stop", A("ACKNOWLEDGEMENT")),
    ],
    "loan_then_booking": [
        T("tell me about personal loans", A("LOAN", "KB_ANSWER", "ADVISOR_BOOKING")),
        T("can I speak to someone about it", A("ADVISOR_BOOKING", "HUMAN_ESCALATION")),
    ],
    "booking_dates": [
        T("Can you schedule a meeting for me?", A("ADVISOR_BOOKING")),
        T("Investments", A("ADVISOR_BOOKING"), not_=["September", "Saturday", "Sunday"]),
        T("14 September, 2pm", A("ADVISOR_BOOKING"), has=["already passed"]),
        T("Saturday", A("ADVISOR_BOOKING"), has=["Monday to Friday"]),
        T("Friday at 7pm", A("ADVISOR_BOOKING"), has=["8:30am and 4pm"]),
        T("Tuesday.", A("ADVISOR_BOOKING"), has=["Tuesday", "October"], not_=[".."]),
        T("Online", A("ADVISOR_BOOKING")),
        T("franciskontoh4@gmail.com", A("ADVISOR_BOOKING"), not_=["Feito", "Enviamos", "Fait"]),
    ],
    "real_recordings": [
        T("No, wait I didn't say fraud cases. I said, how many fraud cases?", None,
          has=["fraud"], not_=["ATM"]),
        T("Let me speak to loan manager, okay?", A("ADVISOR_BOOKING", "HUMAN_ESCALATION")),
    ],
    "real_recordings_loan": [T("I said I need personal loan.", A("LOAN"))],
}


async def close_suite_cases() -> None:
    """Complaints and "talk to an agent" open real cases; close the ones this run opened."""
    async with AsyncAdminSessionLocal() as s:
        res = await s.execute(text(
            "update care_escalations set status='RESOLVED', resolved_at=now(), "
            "resolution_note='Automated conversation-suite test — closed by the suite.' "
            "where session_id like 'suite-%' and status <> 'RESOLVED' returning reference_code"))
        closed = [r[0] for r in res.all()]
        await s.commit()
    if closed:
        print(f"\nclosed {len(closed)} test case(s): {', '.join(closed)}")


async def refuse_live_email(tenant_hash: str) -> None:
    async with AsyncAdminSessionLocal() as s:
        mode = (await s.execute(text(
            "select c.mode from tenant_action_connectors c join tenant_banks b on b.id=c.tenant_id "
            "where b.api_key_hash=:h and c.capability='notifications.email'"), {"h": tenant_hash})).scalar()
    if mode == "live":
        raise SystemExit("notifications.email is LIVE for this tenant — set it to mirror first.")


async def run(only: str | None, out: str | None) -> int:
    key = os.environ["BANKAI_API_KEY"]
    h = hashlib.sha256(key.encode()).hexdigest()
    await refuse_live_email(h)
    token = mint_token(CUSTOMER, h)
    headers = {"X-API-Key": key, "Authorization": f"Bearer {token}"}
    results, fails = [], 0
    async with httpx.AsyncClient(base_url=os.environ.get("CARE_BASE", "http://localhost:8000"),
                                 timeout=120) as c:
        for name, turns in SCENARIOS.items():
            if only and only not in name:
                continue
            sid = f"suite-{name}-{uuid.uuid4().hex[:6]}"
            print(f"\n■ {name}")
            for turn in turns:
                t0 = time.perf_counter()
                body = {"session_id": sid, "customer_id": CUSTOMER, "message": turn["msg"],
                        "channel": "voice", **turn["kw"]}
                # The streaming endpoint, as the app uses it (translation and voice hooks live there).
                d, status, event = {}, None, None
                async with c.stream("POST", "/api/v1/care/chat/stream", headers=headers,
                                    json=body) as r:
                    status = r.status_code
                    async for line in r.aiter_lines():
                        if line.startswith("event:"):
                            event = line[6:].strip()
                        elif line.startswith("data:") and event in ("done", "error"):
                            d = json.loads(line[5:])
                            if event == "error":
                                d = {"response": "Something went wrong handling", "intent": None}
                dt = time.perf_counter() - t0
                reply, intent = d.get("response", ""), d.get("intent")
                problems = []
                if status != 200:
                    problems.append(f"HTTP {status}")
                if turn["intent"] and intent not in turn["intent"]:
                    problems.append(f"intent {intent} not in {sorted(turn['intent'])}")
                low = (reply or "").lower()
                problems += [f"missing {w!r}" for w in turn["has"] if w.lower() not in low]
                problems += [f"contains {w!r}" for w in turn["not"] + ALWAYS_BAD if w.lower() in low]
                ok = not problems
                fails += 0 if ok else 1
                mark = "  ✓" if ok else "  ✗"
                print(f"{mark} {turn['msg']!r:52} → {intent} ({dt:.1f}s)")
                if not ok:
                    print(f"      {'; '.join(problems)}")
                    print(f"      reply: {(reply or '')[:220]!r}")
                results.append({"scenario": name, "msg": turn["msg"], "intent": intent, "ok": ok,
                                "problems": problems, "reply": reply, "seconds": round(dt, 2)})
    await close_suite_cases()
    total = len(results)
    print(f"\n{total - fails}/{total} turns passed")
    if out:
        Path(out).write_text(json.dumps(results, indent=1, ensure_ascii=False))
    return 1 if fails else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--only")
    ap.add_argument("--json")
    a = ap.parse_args()
    sys.exit(asyncio.run(run(a.only, a.json)))
