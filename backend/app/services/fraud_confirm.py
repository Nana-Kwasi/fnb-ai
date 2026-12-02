"""Asking the account holder whether a flagged payment was theirs.

The bank's model can say a payment looks wrong. Only one person can say whether it *was* wrong,
and until now nobody asked them: alerts sat in a queue waiting for an analyst who had no more
information than the model did. The customer has all of it, instantly, for free.

Two things come out of asking.

**The customer is served.** A blocked payment they made gets unblocked by them saying so, and a
payment they did not make gets their card frozen and a case opened in the same breath, instead
of after they notice a statement three weeks later.

**The model finally gets a real label.** Every fraud label in this system came from a seed
script — that is the ceiling on the fraud model, not the modelling. A customer saying "no, that
wasn't me" is ground truth from the only person who can supply it, and it is written as a
`FraudOutcome` with source `CUSTOMER` so training can weigh it accordingly.

What this refuses to do
-----------------------
It never asks about a payment twice, and never about one somebody has already dispositioned.
A bank that asks a customer the same question every time they open the chat has turned a safety
feature into nagging, and a customer who has already said "yes, that was me" and is asked again
learns that the answer went nowhere.

It also does not treat silence as consent. An unanswered question leaves the alert exactly as it
was, for a human.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Customer, TenantBank, Transaction
from app.models.fraud_extra import FraudAlert, FraudOutcome

#: Written on the alert so it is obvious in the console who said so.
DISPOSITION_CUSTOMER_LEGIT = "CUSTOMER_CONFIRMED_LEGIT"
#: The customer said the payment was theirs. Not a training label until the dispute window ends.
CUSTOMER_AUTHORISED = "CUSTOMER_AUTHORISED"
DISPOSITION_CUSTOMER_FRAUD = "CUSTOMER_CONFIRMED_FRAUD"

#: Beyond this an alert is stale: asking somebody about a payment from two months ago invites a
#: guess, and a guess is a training label that is worse than none.
MAX_ALERT_AGE_DAYS = 21

_YES = {"yes", "y", "yeah", "yep", "it was me", "yes it was me", "that was me", "i did",
        "i made it", "that's mine", "thats mine", "yes that was me", "mine", "correct"}
_NO = {"no", "nope", "not me", "it wasnt me", "it wasn't me", "that wasnt me", "that wasn't me",
       "i didnt", "i didn't", "not mine", "report fraud", "no report fraud", "fraud",
       "i did not make this", "someone else"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def pending_alert(
    db: AsyncSession, *, tenant_id: uuid.UUID, customer: Customer
) -> tuple[FraudAlert, Transaction] | None:
    """The newest flagged payment this customer has not been asked about, with its transaction.

    "Not been asked about" is read off the alert's own disposition rather than a flag of our
    own, so an analyst who dispositions it first removes the question automatically. Two sources
    of truth about whether a case is settled is how a customer ends up asked about something the
    bank already closed.
    """
    cutoff = _now() - timedelta(days=MAX_ALERT_AGE_DAYS)

    # A customer with an open fraud report is not asked about anything else.
    #
    # There are over a thousand undispositioned alerts on this tenant alone, so without a stop
    # the assistant raises a new one every single turn. Worse, they look alike: two 4,000 USD
    # payments twenty minutes apart were reported separately, and to the customer that reads as
    # the bank asking about the same payment twice while doing nothing about the first.
    #
    # While a case they raised is still open, the team already has the thread. Anything else
    # they spot belongs on that case — which is what the confirmation reply tells them to do —
    # rather than as a second case competing with it.
    if await has_open_customer_case(db, tenant_id=tenant_id, customer=customer):
        return None

    rows = (
        await db.execute(
            select(FraudAlert, Transaction)
            .join(Transaction, Transaction.id == FraudAlert.transaction_id)
            .where(
                FraudAlert.tenant_id == tenant_id,
                FraudAlert.customer_id == customer.id,
                FraudAlert.disposition.is_(None),
                FraudAlert.status == "OPEN",
                FraudAlert.created_at >= cutoff,
            )
            .order_by(FraudAlert.created_at.desc())
            .limit(10)
        )
    ).all()
    if not rows:
        return None

    # Skip anything the customer has effectively already answered. A near-identical payment —
    # same amount, same merchant, same day as one they reported — is not a new question to
    # them, whatever the transaction ids say.
    judged = await _already_judged(db, tenant_id=tenant_id, customer=customer)
    for alert, tx in rows:
        if not _looks_already_answered(tx, judged):
            return alert, tx
    return None


async def alert_for_transaction(
    db: AsyncSession, *, tenant_id: uuid.UUID, customer: Customer, external_tx_id: str
) -> tuple[FraudAlert, Transaction] | None:
    """The unanswered alert on one specific payment, or None.

    Separate from `pending_alert` on purpose, and it skips the open-case guard that one applies.
    That guard stops the assistant piling questions onto somebody who already has a case being
    worked — right for a question raised out of nowhere, wrong for a payment that has just this
    second been stopped. A customer with an open case whose card is used again needs asking
    about the new one most of all, and the first version of this refused exactly that: an
    89,000 USD payment was stopped, the customer was told "I'll ask you about it in a moment",
    and the question never came.
    """
    row = (
        await db.execute(
            select(FraudAlert, Transaction)
            .join(Transaction, Transaction.id == FraudAlert.transaction_id)
            .where(
                FraudAlert.tenant_id == tenant_id,
                FraudAlert.customer_id == customer.id,
                FraudAlert.disposition.is_(None),
                Transaction.external_tx_id == external_tx_id,
            )
            .order_by(FraudAlert.created_at.desc())
            .limit(1)
        )
    ).first()
    if row is None:
        return None
    alert, tx = row[0], row[1]
    # Still never ask about something they have effectively already answered.
    judged = await _already_judged(db, tenant_id=tenant_id, customer=customer)
    if _looks_already_answered(tx, judged):
        return None
    return alert, tx


async def load_pending(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    customer: Customer,
    pending: dict[str, Any] | None,
) -> tuple[FraudAlert, Transaction] | None:
    """The alert and transaction a pending question refers to.

    Answering is not the same operation as choosing what to ask, and conflating them is what
    made a "no, report fraud" come back as "that one has already been dealt with". The question
    already named its alert; resolving it is a lookup by id, with no judgement about whether
    this would be a good moment to raise something.

    Returns None only when the row has genuinely gone or somebody else has since dispositioned
    it — in which case "already dealt with" is the truth rather than a mistake.
    """
    if not isinstance(pending, dict):
        return None
    raw = pending.get("alert_id")
    if not raw:
        return None
    try:
        alert_id = uuid.UUID(str(raw))
    except (TypeError, ValueError):
        return None
    row = (
        await db.execute(
            select(FraudAlert, Transaction)
            .join(Transaction, Transaction.id == FraudAlert.transaction_id)
            .where(
                FraudAlert.tenant_id == tenant_id,
                FraudAlert.id == alert_id,
                FraudAlert.customer_id == customer.id,
                FraudAlert.disposition.is_(None),
            )
            .limit(1)
        )
    ).first()
    return (row[0], row[1]) if row else None


async def has_open_customer_case(
    db: AsyncSession, *, tenant_id: uuid.UUID, customer: Customer
) -> bool:
    """True while a fraud report this customer made is still being worked."""
    from app.models.care_escalation import CareEscalation

    row = (
        await db.execute(
            select(CareEscalation.id).where(
                CareEscalation.tenant_id == tenant_id,
                CareEscalation.customer_id == customer.id,
                CareEscalation.reason_intent == "FRAUD_CONFIRMED",
                CareEscalation.status.in_(("OPEN", "ASSIGNED", "IN_PROGRESS")),
            ).limit(1)
        )
    ).first()
    return row is not None


async def _already_judged(
    db: AsyncSession, *, tenant_id: uuid.UUID, customer: Customer
) -> list[Transaction]:
    """Transactions this customer has already ruled on, either way."""
    return list(
        (
            await db.execute(
                select(Transaction)
                .join(FraudOutcome, FraudOutcome.transaction_id == Transaction.id)
                .where(
                    FraudOutcome.tenant_id == tenant_id,
                    FraudOutcome.source == "CUSTOMER",
                    Transaction.customer_id == customer.id,
                )
                .order_by(Transaction.tx_timestamp.desc())
                .limit(25)
            )
        ).scalars().all()
    )


#: How close two payments have to be in time to read as the same one to a customer.
_SAME_PAYMENT_WINDOW = timedelta(hours=24)


def _looks_already_answered(tx: Transaction, judged: list[Transaction]) -> bool:
    for other in judged:
        if other.id == tx.id:
            return True
        same_money = (
            tx.amount is not None
            and other.amount is not None
            and round(float(tx.amount), 2) == round(float(other.amount), 2)
            and (tx.currency or "") == (other.currency or "")
        )
        same_place = (tx.merchant_name or tx.merchant_category or "") == (
            other.merchant_name or other.merchant_category or ""
        )
        if not (same_money and same_place):
            continue
        if tx.tx_timestamp and other.tx_timestamp:
            if abs(tx.tx_timestamp - other.tx_timestamp) <= _SAME_PAYMENT_WINDOW:
                return True
    return False


def question_for(tx: Transaction, bank: TenantBank, *, standalone: bool = False) -> str:
    """The question, with enough detail that the customer can actually recognise the payment.

    ``standalone`` is whether this arrives on its own — pushed the moment a payment was
    challenged — or tacked onto an answer the customer was already getting. "Before that —"
    is right in the second case and nonsense in the first, where there is no "that".
    """
    where = tx.merchant_name or tx.merchant_category or "a merchant"
    amount = f"{float(tx.amount):,.2f} {tx.currency or ''}".strip()
    when = f"{tx.tx_timestamp:%-d %b at %H:%M}" if tx.tx_timestamp else "recently"
    channel = (tx.channel or "").lower()
    kind = "card payment" if channel in ("pos", "card", "web") else "payment"
    opening = (
        "We've just seen a" if standalone else "Before that — we spotted a"
    )
    return (
        f"{opening} **{amount}** {kind} at **{where}** on {when} that didn't look like your "
        f"usual activity.\n\n**Did you make this payment?**"
    )


def reads_as_yes(message: str) -> bool:
    t = " ".join(str(message or "").lower().split()).rstrip(" .!")
    return t in _YES or "it was me" in t or "that was me" in t


def reads_as_fraud(message: str) -> bool:
    t = " ".join(str(message or "").lower().split()).rstrip(" .!")
    return t in _NO or "wasnt me" in t or "wasn't me" in t or "report fraud" in t


async def _record(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    alert: FraudAlert,
    tx: Transaction,
    classification: str,
    disposition: str,
    note: str,
) -> None:
    alert.disposition = disposition
    alert.disposed_by = "customer"
    alert.disposed_at = _now()
    alert.disposition_notes = note
    # A label from the account holder. Source matters: training must be able to tell it apart
    # from an analyst's judgement and from a seeded row.
    db.add(
        FraudOutcome(
            tenant_id=tenant_id,
            transaction_id=tx.id,
            alert_id=alert.id,
            classification=classification,
            source="CUSTOMER",
            notes=note,
        )
    )
    await db.flush()


async def confirm_legitimate(
    db: AsyncSession, *, tenant_id: uuid.UUID, alert: FraudAlert, tx: Transaction
) -> str:
    """They made it. Close the question and say what happens to the payment."""
    # Not CONFIRMED_LEGIT. In an authorised-push-payment scam the victim is coached to say
    # "yes, it was me", so the account holder's word is exactly what the fraudster controls.
    # Training on it as a legitimate label teaches the model that the scam pattern is normal.
    # CUSTOMER_AUTHORISED is outside the trainable label set; promote_aged_customer_authorisations
    # turns it into CONFIRMED_LEGIT only after the dispute window passes without a fraud report.
    await _record(
        db,
        tenant_id=tenant_id,
        alert=alert,
        tx=tx,
        classification=CUSTOMER_AUTHORISED,
        disposition=DISPOSITION_CUSTOMER_LEGIT,
        note="Customer confirmed the payment was theirs, in chat.",
    )
    alert.status = "CLOSED"
    return (
        "Thanks — that's noted, and I've cleared the flag on it. It also helps our checks "
        "recognise your normal spending, so you should see fewer of these."
    )


async def report_fraud(
    db: AsyncSession,
    *,
    bank: TenantBank,
    customer: Customer,
    alert: FraudAlert,
    tx: Transaction,
    card_action: dict[str, Any] | None = None,
    case_reference: str | None = None,
) -> str:
    """They did not make it. Say exactly what has been done, and nothing that hasn't."""
    await _record(
        db,
        tenant_id=bank.id,
        alert=alert,
        tx=tx,
        classification="CONFIRMED_FRAUD",
        disposition=DISPOSITION_CUSTOMER_FRAUD,
        note="Customer reported the payment as fraud, in chat.",
    )
    alert.severity = "CRITICAL"
    # Someone else moved money from this account. Lock it until the bank re-verifies the owner.
    account_locked = False
    if tx.customer_id is not None:
        from app.services import crisis_controls

        _state = await crisis_controls.current_state(db, bank.id)
        await crisis_controls.lock_account(
            db, tenant_id=bank.id, customer_id=tx.customer_id,
            reason="Customer reported a payment as fraud in chat",
            source="auto:customer_report", actor="auto:crisis_controls",
            mode="observe" if _state["auto_mode"] == "observe" else "enforce",
            evidence={"transaction_id": str(tx.id)},
        )
        account_locked = _state["auto_mode"] != "observe"

    amount = f"{float(tx.amount):,.2f} {tx.currency or ''}".strip()
    where = tx.merchant_name or tx.merchant_category or "that merchant"

    steps = []
    if card_action and card_action.get("blocked"):
        last4 = card_action.get("last4")
        steps.append(f"Frozen your card{f' ending {last4}' if last4 else ''} so nothing else can go through")
    elif card_action and card_action.get("already_blocked"):
        last4 = card_action.get("last4")
        steps.append(
            f"Checked your card{f' ending {last4}' if last4 else ''} — it's already blocked, "
            f"so nothing can go through on it"
        )
    elif card_action and card_action.get("attempted"):
        # Say so rather than let them believe the card is safe. This is the one thing they will
        # act on — someone who thinks the card is frozen will not phone to freeze it.
        steps.append(
            "I could **not** freeze your card automatically — please call us to have it stopped"
        )
    if account_locked:
        steps.append("Locked payments from your account so nothing else can leave it")
    steps.append("Reported it to our fraud team as confirmed by you")
    if case_reference:
        steps.append(f"Opened case **{case_reference}**")

    lines = [
        f"Understood — I've treated the {amount} at {where} as fraud.",
        "",
        "Here's what I've done:",
    ]
    lines += [f"• {s}" for s in steps]
    lines += [
        "",
        "The team will investigate and contact you. If you spot anything else you don't "
        "recognise, tell me and I'll add it to the case.",
    ]
    return "\n".join(lines)


async def case_context(
    db: AsyncSession, *, tenant_id: uuid.UUID, alert: FraudAlert, tx: Transaction
) -> dict[str, Any]:
    """Everything an analyst needs to work the case, captured at the moment it is raised.

    The case used to arrive carrying the conversation and nothing else — an analyst opened
    "customer reported fraud" and had no amount, no merchant, no device, no score, and no
    transaction id to look any of it up with. Their first action was to go and ask, which is
    the work this system exists to remove.

    Frozen onto the row rather than joined at read time, deliberately. A disputed payment gets
    reversed, re-scored and re-categorised while the case is open; the analyst needs to see what
    was true when the customer said it was fraud, not what the ledger looks like this morning.
    """
    from app.models.fraud import FraudScore

    score = (
        await db.execute(
            select(FraudScore)
            .where(FraudScore.tenant_id == tenant_id, FraudScore.transaction_id == tx.id)
            .order_by(FraudScore.created_at.desc())
            .limit(1)
        )
    ).scalars().first()

    return {
        "trigger": "customer_reported_fraud",
        "transaction": {
            "id": tx.external_tx_id,
            "internal_id": str(tx.id),
            "amount": str(tx.amount) if tx.amount is not None else None,
            "currency": tx.currency,
            "merchant": tx.merchant_name,
            "merchant_category": tx.merchant_category,
            "merchant_id": tx.merchant_id,
            "channel": tx.channel,
            "direction": tx.direction,
            "status": tx.status,
            "at": tx.tx_timestamp.isoformat() if tx.tx_timestamp else None,
            "country": tx.location_country,
            "city": tx.location_city,
            "device_id": tx.device_id,
            # Hashed upstream — the analyst can match it against other transactions without the
            # platform ever holding a customer's raw IP.
            "ip_hash": tx.ip_address_hash,
            "counterparty_ref": tx.counterparty_ref,
        },
        "fraud_check": {
            "decision": score.decision if score else None,
            "score": float(score.ensemble_score) if score and score.ensemble_score is not None else None,
            "confidence": score.confidence if score else None,
            "reasons": list(score.reason_codes or []) if score else [],
            "model_version": score.model_version if score else None,
            "block_threshold": float(score.block_threshold) if score and score.block_threshold is not None else None,
            "otp_threshold": float(score.otp_threshold) if score and score.otp_threshold is not None else None,
            "scored_at": score.created_at.isoformat() if score and score.created_at else None,
        },
        "alert": {
            "id": str(alert.id),
            "type": alert.alert_type,
            "severity": alert.severity,
            "raised_at": alert.created_at.isoformat() if alert.created_at else None,
        },
    }
