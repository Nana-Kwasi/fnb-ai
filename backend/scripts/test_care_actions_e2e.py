"""End-to-end exercise of the new care capabilities, straight against the database.

Drives ``handle_chat`` the way the API does — same session, same customer resolution — but
without a running server or an LLM, so it is fast and deterministic. Covers:

  * profile questions answered from the customer snapshot;
  * fraud-history questions answered from the fraud tables;
  * transaction lookup by *date frame* rather than by transaction id, including the
    numbered pick;
  * card block and unblock, and specifically that nothing happens without consent.

Usage (from backend/):
  python scripts/test_care_actions_e2e.py
  python scripts/test_care_actions_e2e.py --tenant <uuid> --customer CUST00190
"""
import argparse
import asyncio
import os
import sys
import uuid
from pathlib import Path

from sqlalchemy import func, select, text

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

# The care engine consults the LLM for routing and general chat. Both are off here so the
# assertions below test the deterministic engine, which is the layer that must be correct.
os.environ["CARE_LLM_ENABLED"] = "false"
os.environ["CARE_USE_LLM_ROUTER"] = "0"

from app.database import AsyncAdminSessionLocal  # noqa: E402
from app.models import Customer, CustomerCard, TenantBank, Transaction  # noqa: E402
from app.services.care_engine import handle_chat  # noqa: E402

PASS, FAIL = "\033[92mPASS\033[0m", "\033[91mFAIL\033[0m"
_results: list[tuple[bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append((ok, name))
    print(f"  [{PASS if ok else FAIL}] {name}" + (f"\n        {detail}" if detail and not ok else ""))


async def pick_subject(session) -> tuple[TenantBank, Customer]:
    """A tenant/customer pair with transactions and at least one active card."""
    row = (
        await session.execute(
            select(Transaction.tenant_id, Transaction.customer_id, func.count(Transaction.id))
            .join(CustomerCard, CustomerCard.customer_id == Transaction.customer_id)
            .where(CustomerCard.status == "ACTIVE")
            .group_by(Transaction.tenant_id, Transaction.customer_id)
            .order_by(func.count(Transaction.id).desc())
            .limit(1)
        )
    ).first()
    if row is None:
        raise SystemExit(
            "No customer has both transactions and an active card.\n"
            "Run: python scripts/seed_customer_cards.py --all-tenants"
        )
    tenant_id, customer_id, _ = row
    bank = (await session.execute(select(TenantBank).where(TenantBank.id == tenant_id))).scalar_one()
    customer = (await session.execute(select(Customer).where(Customer.id == customer_id))).scalar_one()
    return bank, customer


async def say(session, bank, customer, session_id: str, message: str) -> dict:
    result = await handle_chat(
        db=session,
        bank=bank,
        session_id=session_id,
        customer_id=customer.external_id,
        message=message,
        channel="test",
    )
    print(f"\n  > {message}")
    body = (result.get("response") or "").replace("\n", "\n    ")
    print(f"    [{result.get('intent')}] {body[:700]}")
    return result


async def card_status(session, bank, customer) -> dict[str, str]:
    rows = (
        await session.execute(
            select(CustomerCard.external_card_id, CustomerCard.status).where(
                CustomerCard.tenant_id == bank.id, CustomerCard.customer_id == customer.id
            )
        )
    ).all()
    return {r[0]: r[1] for r in rows}


async def main(tenant: str | None, customer_ext: str | None) -> int:
    async with AsyncAdminSessionLocal() as session:
        if tenant and customer_ext:
            bank = (
                await session.execute(select(TenantBank).where(TenantBank.id == uuid.UUID(tenant)))
            ).scalar_one()
            cust = (
                await session.execute(
                    select(Customer).where(
                        Customer.tenant_id == bank.id, Customer.external_id == customer_ext
                    )
                )
            ).scalar_one()
        else:
            bank, cust = await pick_subject(session)

        # handle_chat runs as the app role in production, where RLS binds on app.tenant_id.
        # This script uses the admin session, so set the GUC anyway to keep the queries on
        # the same path the API takes.
        await session.execute(
            text("SELECT set_config('app.tenant_id', :tid, true)"), {"tid": str(bank.id)}
        )
        print(f"\nBank: {bank.name} ({bank.id})\nCustomer: {cust.external_id}")

        # ---------------- Profile -------------------------------------------------
        print("\n--- Profile access ---")
        sid = f"test-profile-{uuid.uuid4().hex[:8]}"
        r = await say(session, bank, cust, sid, "what do you know about me?")
        check("profile question routes to PROFILE_SUMMARY", r["intent"] == "PROFILE_SUMMARY", r["intent"])
        check("profile reply names the customer id", cust.external_id in r["response"])
        check("profile reply lists cards", "Cards:" in r["response"])
        check("profile reply reports transaction counts", "Transactions:" in r["response"])

        r = await say(session, bank, cust, sid, "which cards do I have?")
        check("card question routes to profile", r["intent"] == "PROFILE_SUMMARY", r["intent"])

        # ---------------- Fraud history from the DB -------------------------------
        print("\n--- Fraud history from real data ---")
        sid = f"test-fraud-{uuid.uuid4().hex[:8]}"
        r = await say(session, bank, cust, sid, "has anything on my account been flagged as fraud?")
        check("fraud question routes to FRAUD_HISTORY", r["intent"] == "FRAUD_HISTORY", r["intent"])
        grounded = ("fraud engine" in r["response"]) and (
            "Transaction ID:" in r["response"] or "hasn't flagged" in r["response"]
        )
        check("fraud answer is grounded in rows, not a canned paragraph", grounded, r["response"][:200])

        r = await say(session, bank, cust, sid, "any suspicious transactions last month?")
        check("fraud question honours a named period", r["intent"] == "FRAUD_HISTORY", r["intent"])

        # ---------------- Transaction lookup with no id ---------------------------
        print("\n--- Transaction lookup by date frame (no transaction id) ---")
        sid = f"test-range-{uuid.uuid4().hex[:8]}"
        r = await say(session, bank, cust, sid, "I don't recognise a payment on my account")
        asked_when = "when" in r["response"].lower() and "today" in r["response"].lower()
        check("assistant asks WHEN, not for a transaction id", asked_when, r["response"][:200])
        check("assistant does not demand a transaction id", "send your **transaction ID**" not in r["response"])

        r = await say(session, bank, cust, sid, "everything")
        listed = "1." in r["response"] or "don't see any transactions" in r["response"]
        check("naming a period produces a numbered list", listed, r["response"][:200])

        if "1." in r["response"]:
            r = await say(session, bank, cust, sid, "2")
            check(
                "picking a row by number opens that transaction",
                r["intent"] == "TRANSACTION_DETAIL_LOOKUP" or "Transaction" in r["response"],
                f"{r['intent']}: {r['response'][:200]}",
            )

        sid = f"test-latest-{uuid.uuid4().hex[:8]}"
        r = await say(session, bank, cust, sid, "show me my latest transaction")
        check(
            "'my latest transaction' skips the question entirely",
            "when" not in r["response"].lower()[:120] and r["intent"] in ("TRANSACTION_LOOKUP", "TRANSACTION_DETAIL_LOOKUP"),
            f"{r['intent']}: {r['response'][:200]}",
        )

        # ---------------- Card block, with consent --------------------------------
        print("\n--- Card block requires consent ---")
        before = await card_status(session, bank, cust)
        active_refs = [ref for ref, st in before.items() if st == "ACTIVE"]

        async def last4_of(external_card_id: str) -> str:
            row = (
                await session.execute(
                    select(CustomerCard.last4).where(
                        CustomerCard.tenant_id == bank.id,
                        CustomerCard.customer_id == cust.id,
                        CustomerCard.external_card_id == external_card_id,
                    )
                )
            ).first()
            return str(row[0])

        sid = f"test-card-{uuid.uuid4().hex[:8]}"
        r = await say(session, bank, cust, sid, "I need to block my card")
        check("block request is understood", r["intent"] == "CARE_ACTION", r["intent"])
        # With more than one eligible card the assistant asks which one first, so walk that
        # step before asserting on the consent question itself.
        if "last four digits" in r["response"]:
            check("multi-card request asks which card, without acting", "?" in r["response"])
            check("card choice is offered before consent", await card_status(session, bank, cust) == before)
            r = await say(session, bank, cust, sid, await last4_of(active_refs[0]))
        asks_permission = "?" in r["response"] and "yes" in r["response"].lower() and (
            "go ahead" in r["response"].lower() or "confirm" in r["response"].lower()
        )
        check("assistant ASKS before acting", asks_permission, r["response"][:300])
        check(
            "assistant states the consequences",
            "declining" in r["response"].lower() or "won't go through" in r["response"].lower()
            or "will go through" in r["response"].lower(),
            r["response"][:300],
        )

        mid = await card_status(session, bank, cust)
        check("NOTHING blocked before consent is given", mid == before, f"{before} -> {mid}")

        # Refusal must be honoured.
        r = await say(session, bank, cust, sid, "no")
        after_no = await card_status(session, bank, cust)
        check("saying no leaves every card untouched", after_no == before, f"{before} -> {after_no}")

        # Now consent for real.
        r = await say(session, bank, cust, sid, "block my card")
        if "last four digits" in r["response"]:
            r = await say(session, bank, cust, sid, await last4_of(active_refs[0]))
        r = await say(session, bank, cust, sid, "yes")
        after_yes = await card_status(session, bank, cust)
        newly_blocked = [k for k, v in after_yes.items() if v == "BLOCKED" and before.get(k) != "BLOCKED"]
        check("consent executes the block", len(newly_blocked) == 1, f"{before} -> {after_yes}")
        check("confirmation message says it is done", "blocked" in r["response"].lower(), r["response"][:200])

        # ---------------- Unblock -------------------------------------------------
        print("\n--- Card unblock requires consent too ---")
        sid = f"test-unblock-{uuid.uuid4().hex[:8]}"
        r = await say(session, bank, cust, sid, "unblock my card")
        check("unblock is not misread as a block", "unblock" in r["response"].lower(), r["response"][:200])
        during = await card_status(session, bank, cust)
        check("unblock does not act before consent", during == after_yes, f"{after_yes} -> {during}")

        if "last four digits" in r["response"]:
            r = await say(session, bank, cust, sid, await last4_of(newly_blocked[0]))
        r = await say(session, bank, cust, sid, "yes")
        after_unblock = await card_status(session, bank, cust)
        check(
            "consent executes the unblock and restores the card",
            after_unblock.get(newly_blocked[0]) == "ACTIVE" if newly_blocked else False,
            f"{after_yes} -> {after_unblock}",
        )

        # ---------------- Stale-consent safety -----------------------------------
        print("\n--- A bare 'yes' with nothing pending must not act ---")
        sid = f"test-bareyes-{uuid.uuid4().hex[:8]}"
        baseline = await card_status(session, bank, cust)
        await say(session, bank, cust, sid, "hello")
        await say(session, bank, cust, sid, "yes")
        check("an unprompted yes changes no card", await card_status(session, bank, cust) == baseline)

        await session.rollback()

    failed = [n for ok, n in _results if not ok]
    print(f"\n{len(_results) - len(failed)}/{len(_results)} checks passed")
    if failed:
        print("Failed:\n  - " + "\n  - ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--tenant")
    p.add_argument("--customer")
    a = p.parse_args()
    sys.exit(asyncio.run(main(a.tenant, a.customer)))
