"""What happens around a held payment: the customer confirms it, gets told about it, or can't be.

Three jobs, all about one moment — fraud has stopped a payment and only the account holder knows
whether it was them:

1. **Confirmation.** When the customer says "it was me" (a button in the app, or in the chat), the
   bank sends the payment and tells us. We close the alert, record the customer's word as a label,
   and resolve the case on the fraud desk so an analyst does not pick up work that is finished.

2. **Telling them by email.** A held payment is a security event. The customer is emailed at the
   address the bank holds for them, the same as any bank would.

3. **When there is no email.** The notice cannot be sent, and the customer does not know they are
   missing security alerts. The assistant says so in their chat, explains why an email matters,
   and offers to ask customer care to add one.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.models import ChatMessage, ChatSession, Customer, TenantBank
from app.models.care_escalation import QUEUE_CARE, CareEscalation

logger = logging.getLogger(__name__)

#: The intent on the "you have no email" question. The app shows the two buttons for it, the
#: same way it does for the fraud question, because it arrives by poll rather than as a reply.
INTENT_MISSING_EMAIL = "MISSING_EMAIL_NOTICE"
MISSING_EMAIL_ACTIONS = ["Yes, let them know", "Not now"]
#: The pending state the next customer turn is read against.
PENDING_MISSING_EMAIL = "pending_missing_email"
#: Told once a week at most. A customer making five payments in an afternoon is told once.
_MISSING_EMAIL_QUIET_DAYS = 7

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _money(amount: Any, currency: str | None) -> str:
    try:
        return f"{currency or ''} {float(amount):,.2f}".strip()
    except (TypeError, ValueError):
        return "a payment"


# ── Finding the customer's conversation ─────────────────────────────────────────────────────


async def _active_session_for(db: AsyncSession, bank: TenantBank, customer_id) -> ChatSession | None:
    return (
        await db.execute(
            select(ChatSession)
            .where(
                ChatSession.tenant_id == bank.id,
                ChatSession.customer_id == customer_id,
                ChatSession.status == "ACTIVE",
                ChatSession.ended_at.is_(None),
            )
            .order_by(ChatSession.started_at.desc())
            .limit(1)
        )
    ).scalars().first()


async def customer_chat_session(
    db: AsyncSession, bank: TenantBank, customer: Customer
) -> ChatSession | None:
    """The conversation this person is actually in, even if it is keyed on another account.

    The platform knows customers by account. A person with a current and a savings account is two
    customers here, and their chat is keyed on whichever one the app opened it with. A payment
    held on the savings account used to write its notice into a conversation that did not exist,
    so the customer never saw it. Their other accounts are read from the bank and the first one
    with a conversation is used.
    """
    session = await _active_session_for(db, bank, customer.id)
    if session is not None:
        return session
    try:
        from app.services.account_service import fetch_accounts

        listed = await fetch_accounts(db, bank=bank, customer=customer)
    except Exception:  # noqa: BLE001 — a bank outage just means we use what we have
        return None
    if not listed.ok:
        return None
    siblings = [a["account_id"] for a in listed.accounts or [] if a.get("account_id") != customer.external_id]
    if not siblings:
        return None
    others = (
        await db.execute(
            select(Customer).where(Customer.tenant_id == bank.id, Customer.external_id.in_(siblings))
        )
    ).scalars().all()
    for other in others:
        session = await _active_session_for(db, bank, other.id)
        if session is not None:
            return session
    return None


# ── 1. Confirmation ─────────────────────────────────────────────────────────────────────────


async def record_customer_confirmation(
    db: AsyncSession, bank: TenantBank, *, external_tx_id: str, via: str
) -> dict:
    """The bank sent a held payment because its owner vouched for it. Close everything around it."""
    from app.models.fraud_extra import FraudAlert
    from app.models.transaction import Transaction
    from app.services import fraud_confirm

    out: dict = {"transaction_id": external_tx_id, "alert_closed": False, "cases_resolved": []}

    tx = (
        await db.execute(
            select(Transaction).where(
                Transaction.tenant_id == bank.id, Transaction.external_tx_id == external_tx_id
            )
        )
    ).scalars().first()
    if tx is not None:
        alert = (
            await db.execute(
                select(FraudAlert)
                .where(
                    FraudAlert.tenant_id == bank.id,
                    FraudAlert.transaction_id == tx.id,
                    FraudAlert.disposition.is_(None),
                )
                .order_by(FraudAlert.created_at.desc())
                .limit(1)
                # The chat may be closing this same alert right now (the customer tapped "Yes,
                # it was me"); waiting on its lock and re-checking stops a second label.
                .with_for_update()
            )
        ).scalars().first()
        if alert is not None:
            await fraud_confirm.confirm_legitimate(db, tenant_id=bank.id, alert=alert, tx=tx)
            out["alert_closed"] = True

    # The case the engine opened when it held the payment. Resolved, not deleted: the desk should
    # see that it was closed and why.
    cases = (
        await db.execute(
            select(CareEscalation).where(
                CareEscalation.tenant_id == bank.id,
                CareEscalation.status.in_(("OPEN", "ASSIGNED")),
                CareEscalation.context["transaction"]["id"].as_string() == external_tx_id,
            )
        )
    ).scalars().all()
    for case in cases:
        case.status = "RESOLVED"
        case.resolution_note = (
            f"Customer confirmed the payment was theirs ({'in the app' if via == 'app' else 'in chat'}) "
            "and it was sent. No action needed."
        )
        out["cases_resolved"].append(case.reference_code)

    # Clear any "was this you?" still waiting on this payment in their chat, so they are not asked
    # about something they have just answered.
    if tx is not None and tx.customer_id is not None:
        customer = await db.get(Customer, tx.customer_id)
        if customer is not None:
            session = await customer_chat_session(db, bank, customer)
            if session is not None:
                meta = dict(session.metadata_ or {})
                pending = meta.get("pending_fraud_confirm")
                if isinstance(pending, dict) and str(pending.get("transaction_id") or "") in (
                    external_tx_id, str(tx.id)
                ):
                    meta.pop("pending_fraud_confirm", None)
                    session.metadata_ = meta
                    flag_modified(session, "metadata_")
    await db.flush()
    return out


# ── 2 & 3. Telling the customer ─────────────────────────────────────────────────────────────


def _hold_email(bank: TenantBank, name: str | None, *, amount, currency, decision: str,
                transaction_id: str | None) -> tuple[str, str]:
    held = decision in ("REQUEST_OTP", "SOFT_DECLINE")
    review = decision == "MANUAL_REVIEW"
    money = _money(amount, currency)
    greeting = f"Dear {name}," if name else "Dear customer,"
    if held:
        subject = f"{bank.name}: please confirm a payment of {money}"
        what = (
            f"We held a payment of {money} from your account because it looked unusual for you. "
            "Nothing has left your account.\n\n"
            "If this was you, open the app and tap \"Yes, it was me\" and it will be sent straight "
            "away. If it was not you, tell us in the app or call us, and do not share any codes "
            "with anyone."
        )
    elif review:
        subject = f"{bank.name}: a payment of {money} is being reviewed"
        what = (
            f"A payment of {money} from your account is being checked by our team before it goes. "
            "Nothing has left your account. We will be in touch."
        )
    else:
        subject = f"{bank.name}: we stopped a payment of {money}"
        what = (
            f"We stopped a payment of {money} from your account because our fraud checks flagged "
            "it. Nothing has left your account. Our fraud team is looking at it."
        )
    ref = f"\n\nReference: {transaction_id}" if transaction_id else ""
    body = (
        f"{greeting}\n\n{what}{ref}\n\n"
        f"We will never ask for your PIN, password or a one-time code by email or phone.\n\n"
        f"{bank.name}"
    )
    return subject, body


def missing_email_message(bank: TenantBank, *, amount, currency) -> str:
    """Plain words: what we tried, why email matters, and what we can do about it."""
    return (
        f"I tried to email you about your payment of {_money(amount, currency)}, but there is no "
        "email address on your account.\n\n"
        "An email address matters because it's how we reach you with security alerts like this "
        "one, plus receipts and statements — even when the app is closed.\n\n"
        "Would you like me to let our customer care team know, so they can help you add one?"
    )


def notify_customer_of_hold(
    bank: TenantBank,
    *,
    customer_external_id: str | None,
    decision: str | None,
    amount: Any = None,
    currency: str | None = None,
    transaction_id: str | None = None,
) -> None:
    """Email the customer about a stopped payment, or tell them in chat they have no email.

    Runs in the background. Reading their email means a call to the bank, and this is fired from
    inside fraud scoring — which the bank itself is waiting on — so it must not hold that up.
    """
    if not customer_external_id:
        return
    payload = {
        "tenant_id": str(bank.id),
        "customer_external_id": customer_external_id,
        "decision": str(decision or "").upper(),
        "amount": amount,
        "currency": currency,
        "transaction_id": transaction_id,
    }
    try:
        asyncio.get_running_loop().create_task(_notify_customer(payload))
    except RuntimeError:
        pass


async def _notify_customer(p: dict) -> None:
    from sqlalchemy import text as sa_text

    from app.database import AsyncSessionLocal
    from app.models.action_connector import CAPABILITY_EMAIL_SEND, MODE_LIVE
    from app.services import bank_connector, card_service
    from app.services.account_service import fetch_account_profile

    # Let the scoring request commit first, so the case and its chat notice exist and this one
    # lands after them rather than before.
    await asyncio.sleep(2.0)
    try:
        async with AsyncSessionLocal() as db:
            await db.execute(
                sa_text("SELECT set_config('app.tenant_id', :t, true)"), {"t": p["tenant_id"]}
            )
            bank = await db.get(TenantBank, p["tenant_id"])
            customer = (
                await db.execute(
                    select(Customer).where(
                        Customer.tenant_id == bank.id,
                        Customer.external_id == p["customer_external_id"],
                    )
                )
            ).scalars().first()
            if bank is None or customer is None:
                return

            profile = await fetch_account_profile(db, bank=bank, customer=customer)
            if not profile.ok:
                # Unknown is not "missing". Telling someone they have no email because the bank
                # was slow to answer would be a false statement about their account.
                logger.info("customer_hold_email_skipped: profile unavailable (%s)", profile.detail)
                return

            email = (profile.email or "").strip()
            refused = False
            if email and _EMAIL_RE.match(email):
                connector = await card_service.get_connector(db, bank.id, CAPABILITY_EMAIL_SEND)
                if connector is None or connector.mode != MODE_LIVE:
                    logger.info("customer_hold_email_not_sent: email connector not live")
                    return
                subject, body = _hold_email(
                    bank, profile.first_name, amount=p["amount"], currency=p["currency"],
                    decision=p["decision"], transaction_id=p["transaction_id"],
                )
                call = await bank_connector.execute(
                    connector,
                    {
                        "to_email": email, "to_name": profile.customer_name or "", "cc": "",
                        "subject": subject, "body": body, "html": "",
                        "reference": p["transaction_id"] or "", "bank_name": bank.name,
                    },
                    idempotency_key=f"hold-{p['transaction_id']}",
                )
                if call.ok:
                    logger.info("customer_hold_email_sent tx=%s", p["transaction_id"])
                    return
                # Only a refused address means the customer has a problem to fix. An SMTP outage
                # is ours, and telling them their email is wrong would be untrue.
                refused = "recipients refused" in (call.detail or "")
                logger.warning("customer_hold_email_failed tx=%s: %s", p["transaction_id"], call.detail)
                if not refused:
                    return

            await _tell_customer_no_email(db, bank, customer, p, refused=refused)
            await db.commit()
    except Exception:  # noqa: BLE001 — a notice must never surface as an error anywhere
        logger.warning("customer_hold_notice_failed", exc_info=True)


async def _tell_customer_no_email(
    db: AsyncSession, bank: TenantBank, customer: Customer, p: dict, *, refused: bool
) -> None:
    session = await customer_chat_session(db, bank, customer)
    if session is None:
        return
    meta = dict(session.metadata_ or {})
    last = meta.get("missing_email_notice_at")
    if last:
        try:
            if datetime.now(timezone.utc) - datetime.fromisoformat(last) < timedelta(days=_MISSING_EMAIL_QUIET_DAYS):
                return
        except ValueError:
            pass
    # Already asked customer care about it: nothing new to offer.
    if await _open_missing_email_case(db, bank, session):
        return

    text = missing_email_message(bank, amount=p["amount"], currency=p["currency"])
    if refused:
        text = text.replace(
            "there is no email address on your account",
            "the email address on your account could not receive it",
        )
    if meta.get("pending_fraud_confirm"):
        # "Did you make this payment?" is waiting with its two buttons. Posting this now would
        # bury that question and swap its buttons for ours, so it waits and is said straight
        # after they answer (see take_due_missing_email).
        meta["missing_email_due"] = {"text": text, "refused": refused}
        session.metadata_ = meta
        flag_modified(session, "metadata_")
        await db.flush()
        return
    db.add(ChatMessage(session_id=session.id, role="assistant", content=text,
                       intent=INTENT_MISSING_EMAIL))
    _mark_missing_email_asked(meta, refused)
    session.metadata_ = meta
    flag_modified(session, "metadata_")
    await db.flush()


def _mark_missing_email_asked(meta: dict, refused: bool) -> None:
    meta["missing_email_notice_at"] = datetime.now(timezone.utc).isoformat()
    meta[PENDING_MISSING_EMAIL] = {"refused": refused, "at": meta["missing_email_notice_at"]}


def take_due_missing_email(session: ChatSession) -> str | None:
    """The missing-email question held back while a fraud question was open, now it isn't.

    Returned for the caller to append to its reply, with the question marked as asked, so the
    customer's next "yes" is read as an answer to it.
    """
    meta = dict(session.metadata_ or {})
    due = meta.pop("missing_email_due", None)
    if not isinstance(due, dict) or not due.get("text"):
        return None
    _mark_missing_email_asked(meta, bool(due.get("refused")))
    session.metadata_ = meta
    flag_modified(session, "metadata_")
    return str(due["text"])


async def _open_missing_email_case(db: AsyncSession, bank: TenantBank, session: ChatSession) -> bool:
    row = (
        await db.execute(
            select(CareEscalation.id).where(
                CareEscalation.tenant_id == bank.id,
                CareEscalation.chat_session_id == session.id,
                CareEscalation.reason_intent == "MISSING_EMAIL",
                CareEscalation.status.in_(("OPEN", "ASSIGNED")),
            ).limit(1)
        )
    ).first()
    return row is not None


async def flag_missing_email(
    db: AsyncSession, bank: TenantBank, *, session: ChatSession, customer: Customer,
    session_id: str, channel: str, refused: bool,
) -> str:
    """The customer said yes: put it in front of customer care, and say so plainly."""
    from app.services.care_escalation import create_escalation

    problem = (
        "The email address on this customer's account bounces"
        if refused else "This customer has no email address on their account"
    )
    case = await create_escalation(
        db, bank,
        session_id=session_id, chat_session_id=session.id,
        customer=customer, customer_external_id=customer.external_id,
        reason_intent="MISSING_EMAIL",
        trigger_message=(
            f"{problem}, so security alerts cannot reach them. "
            "They asked for help adding one."
        ),
        channel=channel, history=None, profile=None, queue=QUEUE_CARE,
    )
    if case is None:
        return (
            "I couldn't pass that on just now. Please try again in a moment, or ask at any "
            "branch and they can add your email for you."
        )
    return (
        f"Done — I've let our customer care team know (reference **{case.reference_code}**). "
        "Someone will contact you to add your email address. Until then, I'll keep telling you "
        "about anything important here in the chat."
    )


# ── Confirming from the chat ────────────────────────────────────────────────────────────────

#: The pending state on a conversation that has been told about a held payment, so a plain
#: "yes it was me" afterwards knows which payment it is about.
PENDING_HELD_PAYMENT = "pending_held_payment"

#: Set once the customer has said "it was me" and been asked for the code; the next 6-digit
#: number they type is that code.
PENDING_HELD_OTP = "pending_held_otp"

_CODE_RE = re.compile(r"(?<!\d)(\d{3})[\s-]?(\d{3})(?!\d)")

#: Outcomes that mean "ask for (or again for) the code".
NEEDS_CODE = ("otp_required", "otp_invalid", "otp_expired")


def code_in(message: str) -> str | None:
    """A 6-digit code typed into the chat ("123456", "123 456", "123-456")."""
    m = _CODE_RE.search(str(message or ""))
    return (m.group(1) + m.group(2)) if m else None

#: A payment reference as banks print them: letters, digits and hyphens, with at least one digit
#: and one hyphen. Only ever looked up, never trusted: the bank checks it belongs to this person.
_REFERENCE_RE = re.compile(r"\b[a-z0-9]+(?:-[a-z0-9]+){1,3}\b", re.IGNORECASE)

_CONFIRM_WORDS = ("it was me", "it's me", "its me", "was me", "i made", "i did", "confirm",
                  "yes", "send it", "go ahead")


def reads_as_confirmation(message: str) -> bool:
    t = " ".join(str(message or "").lower().split())
    if any(w in t for w in ("not me", "wasn't me", "wasnt me", "was not me", "fraud", "didn't", "did not")):
        return False
    return any(w in t for w in _CONFIRM_WORDS)


def references_in(message: str) -> list[str]:
    return [m for m in _REFERENCE_RE.findall(message or "")
            if any(c.isdigit() for c in m) and len(m) >= 10]


class HeldRelease:
    """What the bank said when asked to send a held payment."""

    def __init__(self, status: str, detail: str = "", body: dict | None = None):
        # sent | cooling | otp_required | otp_invalid | otp_expired | otp_locked | not_found |
        # expired | refused | unavailable | not_configured
        self.status = status
        self.detail = detail
        self.body = body or {}


async def release_held_payment(
    db: AsyncSession, bank: TenantBank, *, customer: Customer, transaction_id: str,
    otp: str | None = None,
) -> HeldRelease:
    """Ask the bank to send a held payment on this customer's word. Never raises."""
    from app.models.action_connector import CAPABILITY_PAYMENT_CONFIRM_HELD, MODE_LIVE
    from app.services import bank_connector, card_service

    connector = await card_service.get_connector(db, bank.id, CAPABILITY_PAYMENT_CONFIRM_HELD)
    if connector is None or connector.mode != MODE_LIVE:
        return HeldRelease("not_configured")
    call = await bank_connector.execute(
        connector,
        {
            "customer_external_id": customer.external_id,
            "account_external_id": customer.external_id,
            "transaction_id": transaction_id,
            "tenant_id": str(bank.id),
            "otp": otp or "",
            "idempotency_key": f"held-{transaction_id}-{'code' if otp else 'ask'}",
        },
        # A retry with a code is a different request from the one that asked for it.
        idempotency_key=f"held-{transaction_id}-{otp or 'ask'}",
    )
    body = call.body if isinstance(call.body, dict) else {}
    if call.ok:
        if str(body.get("status") or "").upper() == "COOLING_OFF":
            return HeldRelease("cooling", body=body)
        return HeldRelease("sent", body=body)
    raw_detail = body.get("detail")
    if isinstance(raw_detail, dict) and raw_detail.get("code"):
        code = str(raw_detail["code"]).lower()
        if code in ("otp_required", "otp_invalid", "otp_expired", "otp_locked"):
            return HeldRelease(code, str(raw_detail.get("message") or ""), body=raw_detail)
    detail = str(raw_detail or call.detail or "")
    if call.http_status == 404:
        return HeldRelease("not_found", detail)
    if call.http_status == 410:
        return HeldRelease("expired", detail)
    if call.http_status and 400 <= call.http_status < 500:
        return HeldRelease("refused", detail)
    return HeldRelease("unavailable", detail)


_NEVER_SHARE = ("Never share this code with anyone — not even someone who says they are from "
                "First National Bank. We will never ask you for it.")


def release_reply(outcome: HeldRelease, *, amount_text: str | None = None) -> str:
    """What the customer reads after confirming in chat. Plain and certain about what happened."""
    if outcome.status == "otp_required":
        return ("To approve it, type the 6-digit code we just sent to your phone (it's also in "
                f"your app notifications). {_NEVER_SHARE}")
    if outcome.status in ("otp_invalid", "otp_expired"):
        return f"{outcome.detail or 'That code did not work.'} Type the code again, or ask me to send a new one."
    if outcome.status == "otp_locked":
        return outcome.detail or "Too many wrong codes, so the payment was cancelled. Nothing left your account."
    if outcome.status == "cooling":
        send_at = str(outcome.body.get("send_at") or "")[11:16]
        when = f" at {send_at} UTC" if send_at else " shortly"
        return (f"Approved. For your safety I'm holding it for a few minutes — it will be sent{when}. "
                "If anyone asked you to make this payment, or to share a code, say \"cancel\" "
                "or cancel it in the app now. Nothing has left your account yet.")
    if outcome.status == "sent":
        to = outcome.body.get("recipient")
        what = amount_text or "your payment"
        dest = f" to {to}" if to else ""
        if outcome.body.get("already_sent"):
            return f"That payment{dest} has already been sent — nothing more to do."
        return (
            f"Thanks for confirming. I've sent {what}{dest}, and I've told our fraud team it was "
            "you, so you should see fewer checks like this."
        )
    if outcome.status == "expired":
        return ("That payment waited too long for confirmation, so it was cancelled. Nothing left "
                "your account — please make the payment again and it should go through.")
    if outcome.status == "refused":
        return f"I couldn't send it: {outcome.detail or 'the bank declined it'}. Nothing left your account."
    if outcome.status == "not_found":
        return ("I can't find a payment waiting for confirmation with that reference on your "
                "accounts. If you made it just now, tap \"Yes, it was me\" on the payment screen.")
    return ("I couldn't reach the payment system just now, so it hasn't been sent. Nothing left "
            "your account. Please try again in a minute.")
