"""When the fraud engine stops a payment, tell somebody. Both somebodies.

A decline that nobody is told about is the worst outcome the platform can produce. The customer
learns their card was refused from the merchant, in front of a queue, with no idea why; and the
fraud team learns about it when the customer eventually calls, angry, hours later. The model was
right and the experience was still a failure.

So a blocked payment does three things here, in one place:

1. **Opens a case on the fraud desk**, with the transaction attached, so an analyst sees it without
   the customer having to report it.
2. **Writes a message into the customer's conversation**, so when they open the app — which is the
   first thing anyone does after a card is declined — the explanation is already waiting.
3. **Sends a push notification**, because the app being closed is the normal case.

Every step is best-effort and independent. A push that fails must not lose the case; a case that
cannot be written must not stop the customer being told. What must never happen is a silent stop.

Deliberately not automatic for every held payment. A one-time passcode challenge is the system
working as designed — the customer completes it and the payment goes through — and raising a case
for each one would bury the fraud desk in cases that resolved themselves. Only a hard block, where
the customer's money did not move and nobody has told them why, comes here.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ChatMessage, ChatSession, Customer, TenantBank
from app.models.care_escalation import PRIORITY_HIGH, QUEUE_FRAUD, CareEscalation
from app.services import push_notifications
from app.services.care_escalation import create_escalation

logger = logging.getLogger(__name__)

# The decisions that mean "the payment did not happen and the customer has not been told why".
#: Decisions where the customer's money did not move. All of them need telling and a case —
#: from the customer's side "declined", "held for review" and "blocked" are the same event: the
#: payment did not happen and nobody said why. SOFT_DECLINE and MANUAL_REVIEW were missing, and
#: they are real: 15 and 1 in this tenant's own history respectively.
BLOCKING_DECISIONS = {
    "BLOCK", "DECLINE", "DECLINED", "BLOCKED", "SOFT_DECLINE", "MANUAL_REVIEW",
}

#: A payment that was not stopped but was challenged — the customer had to prove it was them,
#: or only part of it went through. These told the customer nothing at all, which is the gap
#: this closes: in testing every transaction came back REQUEST_OTP and the chat stayed silent,
#: so the one thing the fraud engine actually did was invisible to the person it happened to.
#:
#: Deliberately a *different* message and deliberately no case. "We stopped your payment" and
#: "we needed to check it was you" are not the same event, and opening a fraud case for every
#: step-up would bury the analysts in routine authentications. If the customer says it wasn't
#: them, the confirmation flow opens the case then — on evidence rather than on a threshold.
CHALLENGE_DECISIONS = {"REQUEST_OTP", "OTP", "STEP_UP", "CHALLENGE", "LIMITED_APPROVAL"}

INTENT_FRAUD_ALERT = "FRAUD_ALERT"


def _money(amount: Any, currency: str | None) -> str:
    try:
        return f"{float(amount):,.2f} {currency or ''}".strip()
    except (TypeError, ValueError):
        return str(amount or "the payment")


#: Held until the customer confirms it was them. Not a block: the customer can release it.
HELD_DECISIONS = {"REQUEST_OTP", "SOFT_DECLINE"}


def _what_happened(decision: Any) -> str:
    """The decision in words. "Blocked" for a payment the customer can release is untrue."""
    d = str(decision or "").upper()
    if d in HELD_DECISIONS:
        return " was held by fraud checks until the customer confirms it was them."
    if d == "MANUAL_REVIEW":
        return " was held for a fraud analyst to review."
    return " was blocked by fraud checks."


def held_message(bank: TenantBank, *, amount: Any, currency: str | None, merchant: str | None,
                 asks_next: bool = False) -> str:
    """What the customer reads when a payment is waiting for them, not for the fraud team.

    ``asks_next``: the "did you make this payment?" question with its buttons follows straight
    after, so this only explains and does not ask the same thing a second time.
    """
    where = f" to {merchant}" if merchant else ""
    head = (
        f"I've held your payment of **{_money(amount, currency)}**{where} because it looked "
        "unusual for your account. Nothing has left your account."
    )
    if asks_next:
        return head + " If it was you, confirm below and I'll send it straight away."
    return head + (
        "\n\nIf it was you, just say \"it was me\" and I'll send it straight away. "
        "If it wasn't, tell me and I'll freeze your card."
    )


def customer_message(
    bank: TenantBank,
    *,
    amount: Any,
    currency: str | None,
    merchant: str | None,
    reference_code: str | None,
) -> str:
    """What the customer reads when they open the app.

    States what happened, that their money is safe, and what to do next — in that order, because
    that is the order the questions arrive in. It does not accuse the customer of anything and it
    does not claim the payment was definitely fraudulent: the check is a probability, and telling
    someone their own legitimate purchase was fraud is its own kind of harm.
    """
    where = f" to {merchant}" if merchant else ""
    contact = (bank.tone_config or {}).get("support_phone_24h") or (
        bank.tone_config or {}
    ).get("support_phone")
    call_line = f" You can also call us on {contact}." if contact else ""
    ref_line = (
        f"\n\nYour reference is **{reference_code}**." if reference_code else ""
    )
    return (
        f"I've stopped a payment of **{_money(amount, currency)}**{where} on your account, because "
        "our fraud checks flagged it as unusual for you. The money has not left your account.\n\n"
        "Our fraud team has been notified and is reviewing it now."
        f"{ref_line}\n\n"
        # Deliberately does not ask "was this you?" any more. That question is now sent as its
        # own message with the two buttons under it, and a customer facing the same question
        # twice with one pair of buttons answers the wrong one.
        f"I'll ask you about it in a moment so we know whether to keep it stopped.{call_line}"
    )


async def escalate_blocked_transaction(
    db: AsyncSession,
    bank: TenantBank,
    *,
    customer_external_id: str | None,
    decision: str | None,
    amount: Any = None,
    currency: str | None = None,
    merchant: str | None = None,
    transaction_id: str | None = None,
    risk_score: float | None = None,
    reasons: list[str] | None = None,
    #: How sure the model was. Carried alongside the score because 0.428 at LOW confidence and
    #: 0.428 at HIGH are different findings, and an analyst reading only the number treats a
    #: shaky signal as settled.
    confidence: str | None = None,
) -> CareEscalation | None:
    """Raise a fraud case for a stopped payment and tell the customer. Never raises."""
    if str(decision or "").upper() not in BLOCKING_DECISIONS:
        return None
    if not customer_external_id:
        # Nothing to notify and nobody to attach the case to.
        return None

    try:
        customer = (
            await db.execute(
                select(Customer).where(
                    Customer.tenant_id == bank.id,
                    Customer.external_id == customer_external_id,
                )
            )
        ).scalars().first()

        # The conversation the customer is already in, so the alert lands in their chat history
        # rather than starting a thread they have never seen. Created if they have never chatted.
        session = None
        if customer is not None:
            session = (
                await db.execute(
                    select(ChatSession)
                    .where(
                        ChatSession.tenant_id == bank.id,
                        ChatSession.customer_id == customer.id,
                        ChatSession.status == "ACTIVE",
                        ChatSession.ended_at.is_(None),
                    )
                    .order_by(ChatSession.started_at.desc())
                    .limit(1)
                )
            ).scalars().first()

        session_external = (
            (session.metadata_ or {}).get("external_session_id") if session is not None else None
        )

        context: Dict[str, Any] = {
            "trigger": "automatic_fraud_block",
            "transaction": {
                "id": transaction_id,
                "amount": str(amount) if amount is not None else None,
                "currency": currency,
                "merchant": merchant,
                "decision": str(decision).upper(),
                "risk_score": risk_score,
                "confidence": confidence,
                "reasons": reasons or [],
            },
            # The engine raised this one itself; saying so in the same shape the customer-
            # reported cases use means the console reads one field rather than guessing which
            # kind of case it has.
            "alert": {"type": "AUTOMATIC_FRAUD_BLOCK", "severity": "HIGH"},
        }

        row = await create_escalation(
            db,
            bank,
            session_id=str(session_external or f"fraud-{transaction_id or customer_external_id}"),
            chat_session_id=session.id if session is not None else None,
            customer=customer,
            customer_external_id=customer_external_id,
            reason_intent="FRAUD_BLOCK",
            trigger_message=(
                f"Automatic: payment of {_money(amount, currency)}"
                + (f" to {merchant}" if merchant else "")
                + _what_happened(decision)
            ),
            channel="fraud_engine",
            history=None,
            profile=None,
            queue=QUEUE_FRAUD,
            priority=PRIORITY_HIGH,
            extra_context=context,
        )
        # The snapshot is what the analyst opens the case on, so the transaction goes on the row
        # rather than being looked up later from an id that may have been reversed by then.
        if row is not None:
            merged = dict(row.context or {})
            merged.update(context)
            row.context = merged
            await db.flush()

        # The customer's copy. Written even when the case could not be raised — being told your
        # payment was stopped matters more than the bank's internal bookkeeping succeeding.
        held = str(decision or "").upper() in HELD_DECISIONS
        # In the customer's own conversation the confirmation question follows this notice.
        own_session = session is not None
        if session is None and customer is not None and held:
            # Held on an account the customer is not chatting from (their savings, say). The
            # held payment needs their answer, so find the conversation they are actually in.
            from app.services.fraud_hold import customer_chat_session

            session = await customer_chat_session(db, bank, customer)
        if session is not None:
            if held:
                content = held_message(bank, amount=amount, currency=currency, merchant=merchant,
                                       asks_next=own_session)
                from sqlalchemy.orm.attributes import flag_modified

                from app.services.fraud_hold import PENDING_HELD_PAYMENT

                meta = dict(session.metadata_ or {})
                meta[PENDING_HELD_PAYMENT] = {
                    "transaction_id": transaction_id,
                    "amount_text": _money(amount, currency),
                    "at": datetime.now(timezone.utc).isoformat(),
                }
                session.metadata_ = meta
                flag_modified(session, "metadata_")
            else:
                content = customer_message(
                    bank,
                    amount=amount,
                    currency=currency,
                    merchant=merchant,
                    reference_code=row.reference_code if row is not None else None,
                )
            db.add(
                ChatMessage(
                    session_id=session.id,
                    role="assistant",
                    content=content,
                    intent=INTENT_FRAUD_ALERT,
                )
            )
            await db.flush()

        return row
    except SQLAlchemyError:
        logger.warning("fraud_escalation_failed", exc_info=True)
        return None
    except Exception:  # noqa: BLE001 - a notification must never fail a payment decision
        logger.warning("fraud_escalation_unexpected", exc_info=True)
        return None


def challenge_message(
    bank: TenantBank,
    *,
    amount: Any,
    currency: str | None,
    merchant: str | None,
    decision: str | None,
) -> str:
    """What the customer reads when a payment was challenged rather than stopped.

    The distinction matters to them more than to us. A blocked payment did not happen; a
    challenged one usually did, once they confirmed. Telling somebody their payment was
    "stopped" when it went through is exactly the sort of alarming, wrong message that has
    people cancelling cards they did not need to cancel.
    """
    where = f" at {merchant}" if merchant else ""
    partial = str(decision or "").upper() == "LIMITED_APPROVAL"
    what = (
        "we let part of it through and held the rest for a check"
        if partial
        else "we asked you to confirm it was you before it went through"
    )
    return (
        f"Just so you know — your payment of {_money(amount, currency)}{where} looked unusual "
        f"for your account, so {what}.\n\n"
        f"Nothing is wrong if that was you; there's nothing to do. If it wasn't, tell me and "
        f"I'll freeze your card and open a case straight away."
    )


async def notify_challenged(
    db: AsyncSession,
    bank: TenantBank,
    *,
    customer_external_id: str | None,
    decision: str | None,
    amount: Any = None,
    currency: str | None = None,
    merchant: str | None = None,
    transaction_id: str | None = None,
) -> bool:
    """Write the challenge notice into the customer's chat. No case, never raises."""
    if str(decision or "").upper() not in CHALLENGE_DECISIONS:
        return False
    if not customer_external_id:
        return False
    try:
        customer = (
            await db.execute(
                select(Customer).where(
                    Customer.tenant_id == bank.id,
                    Customer.external_id == customer_external_id,
                )
            )
        ).scalars().first()
        if customer is None:
            return False
        session = (
            await db.execute(
                select(ChatSession)
                .where(
                    ChatSession.tenant_id == bank.id,
                    ChatSession.customer_id == customer.id,
                    ChatSession.status == "ACTIVE",
                    ChatSession.ended_at.is_(None),
                )
                .order_by(ChatSession.started_at.desc())
                .limit(1)
            )
        ).scalars().first()
        if session is None:
            # No conversation to write into. The push below still reaches them, and the alert
            # is on the transaction either way — inventing a chat nobody opened is worse.
            return False
        if str(decision or "").upper() in HELD_DECISIONS:
            # The bank is holding this one until the customer confirms — "nothing to do" would
            # leave their money sitting there. Same notice and pending state as a held payment;
            # the "did you make this payment?" question with its buttons follows.
            from sqlalchemy.orm.attributes import flag_modified

            from app.services.fraud_hold import PENDING_HELD_PAYMENT

            content = held_message(bank, amount=amount, currency=currency, merchant=merchant,
                                   asks_next=True)
            meta = dict(session.metadata_ or {})
            meta[PENDING_HELD_PAYMENT] = {
                "transaction_id": transaction_id,
                "amount_text": _money(amount, currency),
                "at": datetime.now(timezone.utc).isoformat(),
            }
            session.metadata_ = meta
            flag_modified(session, "metadata_")
        else:
            content = challenge_message(
                bank, amount=amount, currency=currency, merchant=merchant, decision=decision,
            )
        db.add(
            ChatMessage(
                session_id=session.id,
                role="assistant",
                content=content,
                intent=INTENT_FRAUD_ALERT,
            )
        )
        await db.flush()
        return True
    except SQLAlchemyError:
        logger.warning("fraud_challenge_notice_failed", exc_info=True)
        return False
    except Exception:  # noqa: BLE001 — a notice must never fail a payment decision
        logger.warning("fraud_challenge_notice_unexpected", exc_info=True)
        return False


#: The intent on a question the customer is expected to answer with a button. The app watches
#: for it so the two options appear under a message that arrived while nobody was looking.
INTENT_FRAUD_CONFIRM_REQUEST = "FRAUD_CONFIRM_REQUEST"


async def ask_customer_about_transaction(
    db: AsyncSession,
    bank: TenantBank,
    *,
    customer_external_id: str | None,
    decision: str | None,
    amount: Any = None,
    currency: str | None = None,
    merchant: str | None = None,
    transaction_id: str | None = None,
) -> bool:
    """Ask, at the moment of the decision, whether the customer made this payment.

    The confirmation flow already existed but only spoke when spoken to: the question was
    appended to a reply the next time the customer happened to open the chat. For a payment
    being challenged right now that is hours too late — the whole value of asking is that the
    account holder can answer in seconds, before a second attempt goes through.

    So the question is written into their conversation as it happens, with the pending state
    set, and pushed to their device. When they open the app it is already there with the two
    buttons under it, and either answer resolves it through the same path as before.

    Writes nothing if there is no conversation to write into, or if a question is already
    waiting: two unanswered "did you make this?" messages is not twice as safe, it is noise
    that teaches people to ignore the first one.
    """
    from sqlalchemy.orm.attributes import flag_modified

    from app.models.fraud_extra import FraudAlert
    from app.models.transaction import Transaction
    from app.services import fraud_confirm

    decision_up = str(decision or "").upper()
    if decision_up not in BLOCKING_DECISIONS and decision_up not in CHALLENGE_DECISIONS:
        return False
    if not customer_external_id:
        return False
    try:
        customer = (
            await db.execute(
                select(Customer).where(
                    Customer.tenant_id == bank.id,
                    Customer.external_id == customer_external_id,
                )
            )
        ).scalars().first()
        if customer is None:
            return False

        session = (
            await db.execute(
                select(ChatSession)
                .where(
                    ChatSession.tenant_id == bank.id,
                    ChatSession.customer_id == customer.id,
                    ChatSession.status == "ACTIVE",
                    ChatSession.ended_at.is_(None),
                )
                .order_by(ChatSession.started_at.desc())
                .limit(1)
            )
        ).scalars().first()
        if session is None:
            return False
        if (session.metadata_ or {}).get("pending_fraud_confirm"):
            return False

        # Look the alert up by *this* payment rather than taking the newest unanswered one.
        # Two reasons: the question and the push must be about the same transaction, and a
        # customer who already has a case open still needs asking about a payment stopped
        # seconds ago — which the general "don't pile on" guard would otherwise refuse.
        if not transaction_id:
            return False
        found = await fraud_confirm.alert_for_transaction(
            db, tenant_id=bank.id, customer=customer, external_tx_id=transaction_id
        )
        if found is None:
            return False
        alert, tx = found

        db.add(
            ChatMessage(
                session_id=session.id,
                role="assistant",
                content=fraud_confirm.question_for(tx, bank, standalone=True),
                intent=INTENT_FRAUD_CONFIRM_REQUEST,
            )
        )
        meta = dict(session.metadata_ or {})
        meta["pending_fraud_confirm"] = {
            "alert_id": str(alert.id),
            "transaction_id": str(tx.id),
            "asked_at": datetime.now(timezone.utc).isoformat(),
        }
        session.metadata_ = meta
        flag_modified(session, "metadata_")
        await db.flush()
        return True
    except SQLAlchemyError:
        logger.warning("fraud_confirm_request_failed", exc_info=True)
        return False
    except Exception:  # noqa: BLE001 — asking must never fail a payment decision
        logger.warning("fraud_confirm_request_unexpected", exc_info=True)
        return False


async def notify_confirm_request_push(
    db: AsyncSession,
    bank: TenantBank,
    *,
    customer_external_id: str,
    amount: Any = None,
    currency: str | None = None,
) -> None:
    """Wake the customer for a question only they can answer.

    Louder than the informational notice, because this one needs a reply: the card is still
    live until they say otherwise, and every minute of silence is a minute an attacker has.
    """
    from app.services import push_notifications

    try:
        await push_notifications.notify_customer(
            db,
            bank,
            customer_external_id,
            title="Did you make this payment?",
            body=f"We're checking a {_money(amount, currency)} payment. Tap to confirm it was you.",
            data={"type": "fraud_confirm_request"},
        )
    except Exception:  # noqa: BLE001 — a push must never fail a payment decision
        logger.warning("fraud_confirm_push_failed", exc_info=True)


async def notify_challenged_push(
    db: AsyncSession,
    bank: TenantBank,
    *,
    customer_external_id: str,
    amount: Any = None,
    currency: str | None = None,
) -> None:
    """Nudge the device about a challenged payment. Quieter than a block, on purpose.

    A stopped payment is urgent; a step-up the customer just completed is information. Same
    channel, different words — a notification that shouts about a payment that went through
    fine is how customers turn notifications off.
    """
    from app.services import push_notifications

    try:
        await push_notifications.notify_customer(
            db,
            bank,
            customer_external_id,
            title="We checked a payment",
            body=f"Your {_money(amount, currency)} payment looked unusual — tap if it wasn't you.",
            data={"type": "fraud_challenge"},
        )
    except Exception:  # noqa: BLE001 — a push must never fail a payment decision
        logger.warning("fraud_challenge_push_failed", exc_info=True)


async def notify_blocked(
    db: AsyncSession,
    bank: TenantBank,
    *,
    customer_external_id: str,
    amount: Any = None,
    currency: str | None = None,
) -> None:
    """Push the alert to the customer's device. Separate from the write so a dead push service
    cannot roll back the case or the message."""
    try:
        await push_notifications.notify_customer(
            db,
            bank,
            customer_external_id,
            title="Payment stopped",
            # No merchant and no full amount in the notification body: it appears on a lock screen
            # that anyone nearby can read.
            body="We stopped a payment on your account for a security check. Tap to review.",
            data={"type": "fraud_alert"},
        )
    except Exception:  # noqa: BLE001
        logger.warning("fraud_push_failed", exc_info=True)
