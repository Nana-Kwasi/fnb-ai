"""What the assistant does when a customer says something has gone wrong with their money.

The old behaviour was the problem this replaces. "I am defrauded" matched a pattern about
fraud-like transactions and the customer received a breakdown of their decision counts and an
offer of a PDF statement. Everything in that reply was accurate and none of it was a response
to what had happened: nobody blocked the card, nobody was told, and the person on the other end
was left reading statistics about their own robbery.

So this module treats an emergency as an emergency, in the order the bank would act in:

  1. **Contain.** Check whether the card is already blocked. If it is not, offer to block it,
     and block it before anything else is discussed. Containment cannot wait behind questions.
  2. **Establish.** Ask when it happened, and look at the account for that period. The customer
     is not asked to produce evidence; the account is read on their behalf.
  3. **Escalate.** Write a real case on the fraud queue and email the people whose role is to
     work it, with enough in the message to act on without opening anything else.
  4. **Reassure, then advise.** Only now — because reassurance offered before containment is
     just a nicer way of doing nothing, and advice offered first reads as being fobbed off.

Advice comes last on purpose. A customer who has just lost money does not want to be told to
change their PIN before they have been told their card is safe.

The stages are held on the chat session the same way the booking flow holds its own, so a
customer answering "yes" is answering *this* question and not some other handler's.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.models import ChatSession, Customer, TenantBank
from app.models.action_connector import CAPABILITY_CARD_BLOCK
from app.models.card import CARD_STATUS_ACTIVE, CARD_STATUS_BLOCKED
from app.observability import get_logger
from app.services import card_service, incident_routing
from app.services.incident_routing import (
    KIND_ACCOUNT_TAKEOVER,
    KIND_CARD_LOST_STOLEN,
    KIND_CREDENTIALS_DISCLOSED,
    KIND_FRAUD_UNAUTHORISED,
    KIND_SIM_SWAP,
)

logger = get_logger(__name__)

INTENT = "FRAUD_INCIDENT"

#: A half-answered emergency should still be live when someone comes back from finding the
#: date on their phone. Longer than the booking TTL for that reason.
PENDING_TTL_SECONDS = 45 * 60

STAGE_ASK_BLOCK = "ask_block"      # "shall I block it now?"
STAGE_ASK_WHEN = "ask_when"        # "when did this happen?"


# ── Recognising an emergency ────────────────────────────────────────────────────────────────
#
# Phrases, not a classifier, and deliberately so. This decides whether to block somebody's card
# and page a fraud manager, so it has to be inspectable and it has to be quiet unless it is
# sure. A model that fires on one in fifty ordinary questions would have staff ignoring the
# alerts inside a week, and the whole point is that these alerts get read.
#
# Ordered most specific first: "my card was stolen" is a lost-card case, not a generic one.

_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (KIND_SIM_SWAP, (
        "sim swap", "sim swapped", "sim card swap", "my line was ported", "line was ported",
        "my number was ported", "someone ported my number", "lost my network",
        "my sim stopped working", "sim no longer works",
    )),
    (KIND_CREDENTIALS_DISCLOSED, (
        "i gave my pin", "gave out my pin", "gave someone my pin", "shared my pin",
        "i gave my otp", "gave out my otp", "gave someone my otp", "shared my otp",
        "i gave my password", "gave my password", "shared my password",
        "i gave them my code", "gave out the code", "i was scammed into",
        "fell for a scam", "scam call", "scammed me", "phishing", "fake bank call",
        "someone pretending to be the bank", "pretended to be the bank",
    )),
    (KIND_ACCOUNT_TAKEOVER, (
        "someone has access to my account", "someone is in my account",
        "someone logged into my account", "someone logged in as me",
        "my account was hacked", "account has been hacked", "i was hacked",
        "someone took over my account", "cannot log in anymore someone",
        "someone changed my password", "my password was changed",
    )),
    (KIND_CARD_LOST_STOLEN, (
        "my card was stolen", "card has been stolen", "someone stole my card",
        "my card is stolen", "i lost my card", "lost my card", "my card is missing",
        "card has been taken", "my wallet was stolen", "wallet was stolen",
        "my purse was stolen", "someone took my card",
    )),
    (KIND_FRAUD_UNAUTHORISED, (
        "i am defrauded", "i have been defrauded", "i was defrauded", "i've been defrauded",
        "i am a victim of fraud", "victim of fraud", "i have been scammed", "i was scammed",
        "i've been scammed", "i am being scammed",
        "someone stole my money", "stole money from my account", "money was stolen",
        "money has been stolen", "someone took my money", "someone took money from my account",
        "money is missing from my account", "money missing from my account",
        "unauthorised transaction", "unauthorized transaction",
        "unauthorised payment", "unauthorized payment",
        "i did not make this payment", "i didnt make this payment", "i didn't make this payment",
        "i did not make that transaction", "i didnt make that transaction",
        "i did not authorise", "i did not authorize", "i didnt authorise", "i didn't authorise",
        "payment i did not make", "transaction i did not make",
        "someone is using my card", "someone used my card", "my card is being used",
        "fraudulent transaction on my account", "there is fraud on my account",
        "i have been robbed", "i was robbed",
    )),
)


def detect_emergency(message: str) -> str | None:
    """Which emergency this is, or None when it is an ordinary question.

    Substring matching on a normalised message. "Closest" taught us that near-misses matter, but
    the fix there was slack; here the right bias is the opposite one. A false positive blocks a
    working card and wakes a fraud manager, so a phrase has to be present, not merely close.
    """
    if not message:
        return None
    t = " ".join(str(message).lower().replace("'", "'").split())
    if not t:
        return None
    for kind, phrases in _PATTERNS:
        if any(p in t for p in phrases):
            return kind
    return _detect_by_meaning(t)


# Customers rarely use our exact phrases. "My money is stolen", "dem chop my money", "my account
# is empty and I didn't do it" all mean the same thing. A message counts when it says *their*
# money (or account) AND something taking it — and is not a how-to question about fraud.
_MONEY = ("money", "cash", "funds", "fund", "savings", "balance", "account", "momo", "salary", "wallet", "cedis", "ghs")
_TAKEN = ("stolen", "stole", "steal", "stealing", "robbed", "rob", "took", "taken", "missing", "gone",
          "disappeared", "vanished", "drained", "wiped", "emptied", "empty", "chop", "chopped", "comot",
          "withdrawn without", "debited without", "deducted without", "sent without", "transferred without")
_SELF = ("my", "me", "i", "mine", "our", "we")
_HOWTO = ("how do i", "how can i", "how to", "what happens if", "what should i do if", "what do i do if",
          "can someone", "is it possible", "how does", "tips", "avoid", "prevent", "protect myself")
_HACK = ("hacked", "hack my", "hacking my", "compromised", "someone accessed", "someone is using my",
         "logged in without", "i didnt send", "i did not send", "i didn't send", "i never sent", "i didnt do it",
         "i did not do it", "wasnt me", "was not me", "wasn't me", "not me")


def _detect_by_meaning(t: str) -> str | None:
    words = set(t.replace("?", " ").replace(".", " ").replace(",", " ").replace("!", " ").split())
    if any(h in t for h in _HOWTO):
        return None
    mine = bool(words & set(_SELF))
    if not mine:
        return None
    if any(h in t for h in _HACK):
        return KIND_ACCOUNT_TAKEOVER if ("hack" in t or "logged in" in t or "accessed" in t) else KIND_FRAUD_UNAUTHORISED
    has_money = any(m in words for m in _MONEY)
    taken = any((w in words) if " " not in w else (w in t) for w in _TAKEN)
    if has_money and taken:
        return KIND_FRAUD_UNAUTHORISED
    return None


def is_emergency(message: str) -> bool:
    return detect_emergency(message) is not None


# ── Session state ───────────────────────────────────────────────────────────────────────────


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _state(session: ChatSession) -> dict[str, Any] | None:
    p = (session.metadata_ or {}).get("pending_incident")
    if not isinstance(p, dict):
        return None
    try:
        asked = datetime.fromisoformat(str(p.get("asked_at")))
        if asked.tzinfo is None:
            asked = asked.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    if _now() - asked > timedelta(seconds=PENDING_TTL_SECONDS):
        return None
    return p


def has_pending_incident(session: ChatSession) -> bool:
    """True while an emergency question is open, so other yes/no handlers stand down."""
    return _state(session) is not None


def _set(session: ChatSession, payload: dict[str, Any] | None) -> None:
    meta = dict(session.metadata_ or {})
    if payload is None:
        meta.pop("pending_incident", None)
    else:
        payload["asked_at"] = _now().isoformat()
        meta["pending_incident"] = payload
        # One open question at a time, the same rule the card actions and booking flow follow.
        meta["pdf_offer_pending"] = False
        meta.pop("pending_action", None)
        meta.pop("pending_booking", None)
    session.metadata_ = meta
    flag_modified(session, "metadata_")


_YES = {"yes", "y", "yeah", "yep", "yes please", "please do", "please", "go ahead", "do it",
        "block it", "block it now", "block my card", "sure", "ok", "okay", "alright",
        "yes block it", "yes block it now", "block", "immediately", "now", "right away",
        "yes block my card now", "yes block my card", "block my card now"}
_NO = {"no", "nope", "not yet", "dont", "do not", "no thanks", "leave it", "no leave my card",
       "not now", "hold on", "wait", "no dont", "leave my card", "no leave it for now",
       "leave it for now", "no leave it"}


def _depunct(text: str) -> str:
    """Normalise an answer for matching.

    Punctuation is removed everywhere, not just at the ends. The chips send their own labels
    back verbatim — "Yes, block it now" — and an end-only strip left the comma sitting in the
    middle, so the customer's most likely answer, the one this flow put in front of them, was
    the one it failed to recognise.
    """
    t = str(text or "").lower().replace("\u2019", "'")
    t = "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in t)
    return " ".join(t.split())


def _affirmative(text: str) -> bool:
    t = _depunct(text)
    return t in _YES or any(t.startswith(p + " ") for p in ("yes", "please", "go ahead"))


def _negative(text: str) -> bool:
    return _depunct(text) in _NO


# ── Containment ─────────────────────────────────────────────────────────────────────────────

#: Reports that put money at risk beyond the card: the whole account is paused straight away.
_PROTECT_KINDS = (KIND_FRAUD_UNAUTHORISED, KIND_ACCOUNT_TAKEOVER, KIND_SIM_SWAP, KIND_CREDENTIALS_DISCLOSED)


async def _protect_account(db: AsyncSession, bank: TenantBank, customer: Customer, kind: str) -> bool:
    """Pause every outgoing payment for this customer for 24 hours. True only when the bank confirms."""
    from app.models.action_connector import CAPABILITY_ACCOUNT_PROTECT, MODE_LIVE
    from app.services import bank_connector

    try:
        connector = await card_service.get_connector(db, bank.id, CAPABILITY_ACCOUNT_PROTECT)
        if connector is None or connector.mode != MODE_LIVE:
            return False
        call = await bank_connector.execute(
            connector,
            {"customer_external_id": customer.external_id, "account_external_id": customer.external_id,
             "hours": "24", "reason": f"Customer reported {kind.replace('_', ' ').lower()} in chat",
             "tenant_id": str(bank.id)},
            idempotency_key=f"protect-{customer.external_id}-{_now():%Y%m%d%H}",
        )
        return bool(call.ok)
    except Exception as exc:  # noqa: BLE001 - never let protection failing break the emergency reply
        logger.warning("incident_protect_failed", error=str(exc)[:200])
        return False


def _protect_line(protected: bool) -> str:
    if protected:
        return ("I have paused all payments out of your account for the next 24 hours, so no more money "
                "can leave while we deal with this. Money can still come in.\n\n")
    return ("Please also call us on 0800 770 522 now so we can stop any more money leaving your account.\n\n")


_REPORT = ("report", "fraud team", "report to the fraud team", "report it", "report this")


@dataclass
class _CardState:
    card: Any | None
    already_blocked: bool
    has_card: bool


async def _card_state(db: AsyncSession, bank: TenantBank, customer: Customer) -> _CardState:
    """The card most worth securing, and whether it is already secured.

    "Already blocked" is answered before offering to block, because telling a customer their
    card is now safe when it was safe an hour ago is a small lie that costs trust at exactly
    the moment they need to believe what they are being told.
    """
    from app.services.care_profile import list_customer_cards

    try:
        cards = await list_customer_cards(db, bank, customer)
    except Exception:  # noqa: BLE001 - a card lookup must never stop an emergency
        logger.warning("incident_card_lookup_failed", exc_info=True)
        return _CardState(card=None, already_blocked=False, has_card=False)

    if not cards:
        return _CardState(card=None, already_blocked=False, has_card=False)

    active = [c for c in cards if c.status == CARD_STATUS_ACTIVE]
    if active:
        return _CardState(card=active[0], already_blocked=False, has_card=True)
    blocked = [c for c in cards if c.status == CARD_STATUS_BLOCKED]
    return _CardState(
        card=blocked[0] if blocked else cards[0],
        already_blocked=bool(blocked),
        has_card=True,
    )


def _card_phrase(card: Any | None) -> str:
    if card is None:
        return "your card"
    last4 = getattr(card, "last4", None)
    return f"your card ending {last4}" if last4 else "your card"


def _card_line(card: Any | None, blocked: bool) -> str:
    """How the card reads in the report to staff."""
    if card is None:
        return "No card on file for this customer"
    bits = [str(getattr(card, "brand", "") or "").title() or "Card"]
    if getattr(card, "last4", None):
        bits.append(f"ending {card.last4}")
    bits.append("— BLOCKED" if blocked else "— still active")
    return " ".join(bits)


async def _block_card(
    db: AsyncSession, bank: TenantBank, customer: Customer, card: Any, reference: str | None
) -> tuple[bool, str | None]:
    """Block the card, returning whether we may honestly say it is blocked.

    ``set_card_status`` is reused rather than reimplemented so an emergency block goes through
    exactly the same bank connector, audit trail and honesty rules as a block the customer asks
    for in the ordinary way. An emergency is the worst possible reason to take a shortcut around
    the code that decides whether a claim about a card is true.
    """
    try:
        outcome = await card_service.set_card_status(
            db,
            bank=bank,
            customer=customer,
            card=card,
            capability=CAPABILITY_CARD_BLOCK,
            reason=f"Customer reported fraud in chat{f' ({reference})' if reference else ''}",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("incident_card_block_failed", error=str(exc)[:200], exc_info=True)
        return False, "the block could not be completed"

    if outcome.succeeded:
        return True, None
    if outcome.is_uncertain:
        # Never claim a block we cannot confirm. The customer is told to call, and the fraud
        # desk is told the card is not secured, which is the fact that changes what they do.
        return False, "we could not confirm the block took effect"
    return False, outcome.detail or "the bank declined the block"


# ── Establishing what happened ──────────────────────────────────────────────────────────────


def _money(amount: Any, currency: str | None) -> str:
    try:
        return f"{currency or 'GHS'} {float(amount):,.2f}"
    except (TypeError, ValueError):
        return f"{currency or 'GHS'} {amount}"


async def _transactions_for(
    db: AsyncSession, bank: TenantBank, customer: Customer, when_text: str
) -> tuple[list[dict], str | None]:
    """What the account shows for the period the customer described.

    Returns the rows and the label for the window, or an empty label when the message named no
    period at all — which is the signal to ask again rather than quietly searching this week.
    Defaulting here would be worse than asking: a customer who said "last month" and was shown
    seven days of nothing would reasonably conclude the bank had lost the payment.
    """
    from app.services import care_transactions

    parsed = care_transactions.parse_natural_range(
        when_text, tz_name=getattr(bank, "timezone", None) or "Africa/Accra"
    )
    if parsed is None:
        return [], None

    try:
        rows = await care_transactions.list_customer_transactions(
            db=db, bank=bank, customer=customer, time_range=parsed.range, limit=25
        )
    except Exception:  # noqa: BLE001
        logger.warning("incident_transaction_lookup_failed", exc_info=True)
        return [], parsed.label

    out: list[dict] = []
    for r in rows:
        out.append({
            "when": _when_label(r.get("timestamp")),
            "merchant": r.get("merchant") or r.get("merchant_category") or "—",
            "amount": _money(r.get("amount"), r.get("currency")),
            "decision": r.get("model_decision") or "—",
            "reference": r.get("transaction_id") or "",
            "raw_amount": r.get("amount"),
            "currency": r.get("currency"),
        })
    return out, parsed.label


def _when_label(ts: Any) -> str:
    """A timestamp a person can read.

    ``list_customer_transactions`` hands back an ISO string, not a datetime. Printing it raw put
    "2026-09-14T13:39:15.156538+00:00" in an email a fraud manager reads on a phone at night.
    """
    if isinstance(ts, datetime):
        return ts.strftime("%d %b %Y, %H:%M")
    try:
        return datetime.fromisoformat(str(ts)).strftime("%d %b %Y, %H:%M")
    except (TypeError, ValueError):
        return str(ts or "")


def _total_at_risk(transactions: list[dict]) -> str | None:
    """The money in question, across the payments the customer is disputing.

    Summed on magnitude rather than on sign. The platform stores a payment's amount as a
    positive number and carries direction elsewhere, so an earlier version that only added
    negatives totalled nothing at all and the fraud manager's email said the value in question
    was unknown while listing half a million dollars underneath it.
    """
    total = 0.0
    currency = None
    for t in transactions:
        try:
            amt = abs(float(t.get("raw_amount")))
        except (TypeError, ValueError):
            continue
        total += amt
        currency = currency or t.get("currency")
    return _money(total, currency) if total > 0 else None


# ── Escalation and notification ─────────────────────────────────────────────────────────────


async def _raise_case(
    db: AsyncSession,
    bank: TenantBank,
    *,
    session: ChatSession,
    session_id: str,
    customer: Customer,
    customer_external_id: str | None,
    kind: str,
    trigger_message: str,
    channel: str | None,
    history: list[dict] | None,
    profile: dict | None,
) -> Any | None:
    """Write the case on the queue whose staff can actually work it."""
    from app.services import care_escalation

    pol = incident_routing.policy_for(kind)
    return await care_escalation.create_escalation(
        db,
        bank,
        # The client's own session string, not the row id. `open_escalations_for_session`
        # looks cases up by it, so storing the row id here would make a customer's own case
        # invisible to "any news on my case?" one turn later.
        session_id=str(session_id),
        chat_session_id=session.id,
        customer=customer,
        customer_external_id=customer_external_id,
        reason_intent=INTENT,
        trigger_message=trigger_message,
        channel=channel,
        history=history,
        profile=profile,
        queue=pol.queue,
        priority=incident_routing.priority_for(kind),
    )


async def _notify_staff(
    db: AsyncSession,
    bank: TenantBank,
    *,
    kind: str,
    reference: str,
    customer_name: str,
    customer_ref: str,
    customer_email: str | None,
    customer_phone: str | None,
    card_line: str,
    containment_done: bool,
    window_label: str,
    transactions: list[dict],
    customer_words: str,
) -> tuple[bool, str | None, list[str]]:
    """Email the people whose role owns this incident.

    Returns (sent, detail, addresses). Failures are reported, not raised: the case is already on
    the queue by the time this runs, so a mail problem must not undo an escalation that exists.
    What it must not do is leave the customer told an email went out when it did not — which is
    why the caller reads the flag rather than assuming.
    """
    from app.models.action_connector import CAPABILITY_EMAIL_SEND, MODE_DISABLED, MODE_MIRROR
    from app.services import bank_connector, email_templates

    people = await incident_routing.recipients_for(db, bank.id, kind)
    if not people:
        return False, "nobody at the bank holds a role this should be sent to", []

    pol = incident_routing.policy_for(kind)
    reported_at = _now().strftime("%d %B %Y at %H:%M UTC")
    console_url = None
    base = (getattr(bank, "console_base_url", None) or "").rstrip("/")
    if base:
        console_url = f"{base}/fraud/cases?ref={reference}"

    common = dict(
        bank_name=bank.name,
        reference=reference,
        incident_label=pol.label,
        reported_at=reported_at,
        customer_name=customer_name,
        customer_ref=customer_ref,
        customer_email=customer_email,
        customer_phone=customer_phone,
        card_line=card_line,
        containment_done=containment_done,
        window_label=window_label,
        transactions=transactions,
        total_at_risk=_total_at_risk(transactions),
        customer_words=customer_words,
        console_url=console_url,
    )
    html = email_templates.fraud_incident_email_html(
        logo_url=getattr(bank, "logo_url", None), **common
    )
    text = email_templates.fraud_incident_email_text(**common)
    subject = f"[{'URGENT' if not containment_done else 'Fraud'}] {reference} — customer reported {pol.label}"

    connector = await card_service.get_connector(db, bank.id, CAPABILITY_EMAIL_SEND)
    addresses = [p.email for p in people]

    if connector is None or connector.mode == MODE_MIRROR:
        # Logged in full so a bank can see exactly what would have gone out before connecting
        # a provider. The case still exists on the queue either way.
        logger.info(
            "incident_email_mirrored",
            to=addresses, subject=subject, reference=reference, body_chars=len(text),
        )
        return False, "recorded only — no email provider connected yet", addresses
    if connector.mode == MODE_DISABLED:
        return False, "email sending is switched off for this bank", addresses

    primary, *copies = people
    call = await bank_connector.execute(
        connector,
        {
            "to_email": primary.email,
            "to_name": primary.name,
            "cc": ", ".join(p.email for p in copies),
            "subject": subject,
            "body": text,
            "html": html,
            "reference": reference,
            "bank_name": bank.name,
        },
        idempotency_key=f"incident-{reference}",
    )
    if getattr(call, "ok", False):
        logger.info("incident_email_sent", reference=reference, to=addresses, kind=kind)
        return True, None, addresses
    detail = getattr(call, "detail", None) or "the bank's email service rejected the message"
    logger.warning("incident_email_failed", reference=reference, detail=detail[:200])
    return False, detail, addresses


# ── The conversation ────────────────────────────────────────────────────────────────────────


@dataclass
class Turn:
    """One reply from this flow, plus the chips that answer the question it just asked."""
    reply: str
    actions: list[str]
    intent: str = INTENT
    #: Set once the case exists, so the engine can record it against the turn.
    reference: str | None = None


async def start(
    db: AsyncSession,
    bank: TenantBank,
    *,
    session: ChatSession,
    customer: Customer | None,
    message: str,
    kind: str,
) -> Turn:
    """First turn of an emergency: secure the card, or say it is already secure.

    No sympathy paragraph before the action. The customer is told what is being done to their
    card in the first sentence, because that is the only sentence they are certain to read.
    """
    if customer is None:
        # Nothing can be checked or blocked for someone we cannot identify. Say so plainly
        # rather than pretending to act.
        return Turn(
            reply=(
                "I am sorry this has happened. I cannot see your account from here, so please "
                "call the bank straight away so they can secure it for you."
            ),
            actions=["Talk to an agent"],
        )

    protected = await _protect_account(db, bank, customer, kind) if kind in _PROTECT_KINDS else False
    lead = "I am sorry this has happened — let's protect your money right now.\n\n" + (
        _protect_line(protected) if kind in _PROTECT_KINDS else "")
    state = await _card_state(db, bank, customer)

    if not state.has_card:
        _set(session, {"stage": STAGE_ASK_WHEN, "kind": kind, "words": message,
                       "card_blocked": False, "card_line": _card_line(None, False)})
        await db.flush()
        return Turn(
            reply=(
                lead + "I am taking this to our fraud team now as urgent.\n\n"
                "When did this happen? Today, yesterday, or a date if you know it."
            ),
            actions=["Today", "Yesterday", "This week"],
        )

    if state.already_blocked:
        _set(session, {"stage": STAGE_ASK_WHEN, "kind": kind, "words": message,
                       "card_blocked": True,
                       "card_line": _card_line(state.card, True)})
        await db.flush()
        return Turn(
            reply=(
                lead + f"I have checked, and {_card_phrase(state.card)} is already blocked, so nothing "
                "more can be spent on it.\n\n"
                "When did this happen? Today, yesterday, or a date if you know it."
            ),
            actions=["Today", "Yesterday", "This week"],
        )

    _set(session, {"stage": STAGE_ASK_BLOCK, "kind": kind, "words": message,
                   "card_id": str(state.card.id)})
    await db.flush()
    return Turn(
        reply=(
            lead + f"{_card_phrase(state.card).capitalize()} is still active, which means it can still be used.\n\n"
            "Shall I block your card now, or report this straight to our fraud team?"
        ),
        actions=["Yes, block my card now", "Report to the fraud team", "No, leave my card"],
    )


async def handle(
    db: AsyncSession,
    bank: TenantBank,
    *,
    session: ChatSession,
    session_id: str,
    customer: Customer | None,
    message: str,
    channel: str | None = None,
    history: list[dict] | None = None,
    profile: dict | None = None,
    customer_name: str | None = None,
    customer_email: str | None = None,
    customer_phone: str | None = None,
    customer_external_id: str | None = None,
) -> Turn | None:
    """Continue an emergency already under way. None when this flow does not own the turn."""
    state = _state(session)
    if state is None or customer is None:
        return None

    stage = state.get("stage")
    kind = state.get("kind") or KIND_FRAUD_UNAUTHORISED

    # ---- "Shall I block it?" -----------------------------------------------------------
    if stage == STAGE_ASK_BLOCK:
        _t = _depunct(message)
        if any(r in _t for r in _REPORT) and not _affirmative(message):
            state["stage"] = STAGE_ASK_WHEN
            state["card_blocked"] = False
            cs = await _card_state(db, bank, customer)
            state["card_line"] = _card_line(cs.card, False)
            _set(session, state)
            await db.flush()
            return Turn(
                reply=(
                    "I am reporting this to our fraud team now as urgent. Your card is still active — "
                    "say \"block my card\" at any time and I will block it at once.\n\n"
                    "When did this happen? Today, yesterday, or a date if you know it."
                ),
                actions=["Today", "Yesterday", "Block my card"],
            )
        if _negative(message):
            state["stage"] = STAGE_ASK_WHEN
            state["card_blocked"] = False
            cs = await _card_state(db, bank, customer)
            state["card_line"] = _card_line(cs.card, False)
            _set(session, state)
            await db.flush()
            return Turn(
                reply=(
                    "Understood, I have left your card as it is. Tell me the moment you want it "
                    "blocked and I will do it straight away.\n\n"
                    "When did this happen? Today, yesterday, or a date if you know it."
                ),
                actions=["Block it after all", "Today", "Yesterday"],
            )

        if not _affirmative(message):
            # Not an answer to the question. Ask once more rather than guessing — guessing wrong
            # here either blocks a working card or leaves a compromised one open.
            return Turn(
                reply=(
                    "Sorry, I need a clear answer on this one. Shall I block your card now?"
                ),
                actions=["Yes, block it now", "No, leave it for now"],
            )

        cs = await _card_state(db, bank, customer)
        blocked, why = (False, "no card found")
        if cs.card is not None:
            blocked, why = await _block_card(db, bank, customer, cs.card, None)

        state["stage"] = STAGE_ASK_WHEN
        state["card_blocked"] = blocked
        state["card_line"] = _card_line(cs.card, blocked)
        _set(session, state)
        await db.flush()

        if blocked:
            head = (
                f"Done. {_card_phrase(cs.card).capitalize()} is blocked and nothing further can "
                "be spent on it."
            )
        else:
            head = (
                f"I could not complete the block from here ({why}). Please call the bank now so "
                "they can do it, and I will still take this to our fraud team."
            )
        return Turn(
            reply=f"{head}\n\nWhen did this happen? Today, yesterday, or a date if you know it.",
            actions=["Today", "Yesterday", "This week"],
        )

    # ---- "When did it happen?" ---------------------------------------------------------
    if stage == STAGE_ASK_WHEN:
        # A customer who changes their mind about the card mid-flow gets that honoured first.
        if _depunct(message) in {"block it after all", "block it", "block my card",
                                 "block it now", "yes block it", "yes block it now",
                                 "block my card now", "please block it"}:
            cs = await _card_state(db, bank, customer)
            blocked, why = (False, "no card found")
            if cs.card is not None and not cs.already_blocked:
                blocked, why = await _block_card(db, bank, customer, cs.card, None)
            elif cs.already_blocked:
                blocked = True
            state["card_blocked"] = blocked
            state["card_line"] = _card_line(cs.card, blocked)
            _set(session, state)
            await db.flush()
            head = ("Blocked. Nothing further can be spent on that card."
                    if blocked else f"I could not complete the block from here ({why}). "
                                    "Please call the bank now.")
            return Turn(
                reply=f"{head}\n\nWhen did this happen? Today, yesterday, or a date if you know it.",
                actions=["Today", "Yesterday", "This week"],
            )

        transactions, window_label = await _transactions_for(db, bank, customer, message)
        if window_label is None:
            return Turn(
                reply=(
                    "I need to know roughly when, so I can pull the right payments. Today, "
                    "yesterday, this week, or a date such as 12 September."
                ),
                actions=["Today", "Yesterday", "This week"],
            )

        return await _close_case(
            db, bank,
            session=session, session_id=session_id, customer=customer, state=state, kind=kind,
            transactions=transactions, window_label=window_label,
            channel=channel, history=history, profile=profile,
            customer_name=customer_name, customer_email=customer_email,
            customer_phone=customer_phone, customer_external_id=customer_external_id,
        )

    return None


async def _close_case(
    db: AsyncSession,
    bank: TenantBank,
    *,
    session: ChatSession,
    session_id: str,
    customer: Customer,
    state: dict,
    kind: str,
    transactions: list[dict],
    window_label: str,
    channel: str | None,
    history: list[dict] | None,
    profile: dict | None,
    customer_name: str | None,
    customer_email: str | None,
    customer_phone: str | None,
    customer_external_id: str | None,
) -> Turn:
    """Raise the case, tell the right people, then tell the customer — in that order.

    The order is the point. Everything the customer is promised in the closing message has
    already happened by the time they read it, so the assurance is a report rather than an
    intention. If the case could not be written, they are told that instead of being reassured
    about something that does not exist.
    """
    words = str(state.get("words") or "")
    card_blocked = bool(state.get("card_blocked"))
    card_line = str(state.get("card_line") or _card_line(None, False))

    row = await _raise_case(
        db, bank,
        session=session, session_id=session_id, customer=customer,
        customer_external_id=customer_external_id,
        kind=kind, trigger_message=words, channel=channel, history=history, profile=profile,
    )

    if row is None:
        _set(session, None)
        await db.flush()
        return Turn(
            reply=(
                "I could not open a case from here, and I will not tell you it is handled when "
                "it is not. Please call the bank now and tell them you are reporting fraud so "
                "somebody picks this up straight away."
            ),
            actions=["Talk to an agent"],
        )

    reference = row.reference_code

    # What the fraud team was actually shown, stored on the case so the transactions an analyst
    # opens are the ones that were emailed, not a fresh query that may since have changed.
    try:
        ctx = dict(row.context or {})
        ctx["incident"] = {
            "kind": kind,
            "window": window_label,
            "card": card_line,
            "card_blocked": card_blocked,
            "customer_words": words,
            "transactions": [
                {k: v for k, v in t.items() if k != "raw_amount"} for t in transactions
            ],
            "total_at_risk": _total_at_risk(transactions),
        }
        row.context = ctx
        flag_modified(row, "context")
    except Exception:  # noqa: BLE001 - context is evidence, never the reason a case fails
        logger.warning("incident_context_write_failed", exc_info=True)

    sent, detail, addresses = await _notify_staff(
        db, bank,
        kind=kind,
        reference=reference,
        customer_name=customer_name or (customer_external_id or "Customer"),
        customer_ref=customer_external_id or str(customer.external_id),
        customer_email=customer_email,
        customer_phone=customer_phone,
        card_line=card_line,
        containment_done=card_blocked,
        window_label=window_label,
        transactions=transactions,
        customer_words=words,
    )

    _set(session, None)
    await db.flush()

    pol = incident_routing.policy_for(kind)

    # ---- What the customer reads -------------------------------------------------------
    parts: list[str] = []

    # 1. What was found. Concrete, because "we are looking into it" is what people are used to
    #    hearing and is exactly what makes them not believe it.
    if transactions:
        total = _total_at_risk(transactions)
        parts.append(
            f"I have checked your account for {window_label} and found "
            f"{len(transactions)} payment{'s' if len(transactions) != 1 else ''}"
            + (f", {total} in total going out" if total else "")
            + ". I have attached them to your case so the team can see exactly what you are "
            "describing."
        )
    else:
        parts.append(
            f"I have checked your account for {window_label} and could not find payments "
            "matching that period. I have raised the case anyway with what you have told me, "
            "because the timing may be different from what either of us expects."
        )

    # 2. Where it has gone, and to whom.
    if sent:
        parts.append(
            f"Your case is open with our fraud team under reference {reference}, and I have "
            "emailed the fraud manager directly with the details."
        )
    else:
        parts.append(
            f"Your case is open with our fraud team under reference {reference} and is "
            "on their queue now."
        )

    # 3. Assurance. Only now, and only about things that have actually happened.
    parts.append(
        "They will contact you about this. Please keep reference "
        f"{reference} to hand when they do."
    )

    # 4. Advice, last.
    if pol.advice:
        parts.append("In the meantime:\n" + "\n".join(f"• {a}" for a in pol.advice))

    if not card_blocked:
        parts.append(
            "One thing still outstanding: your card is not blocked. Please call the bank to "
            "have that done as soon as you can."
        )

    return Turn(
        reply="\n\n".join(parts),
        actions=["Check my case", "Talk to an agent"],
        reference=reference,
    )
