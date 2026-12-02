"""Actions the care assistant can *perform*, not just describe.

Answering "block my card" with "please call the branch" is a support script, not a
product. This module lets the assistant carry out a small, closed set of account
actions — currently blocking and unblocking a card — under a consent gate.

The consent gate is the point of this file, so its rules are explicit:

1. **Nothing executes on the turn it is requested.** A recognised request only *proposes*
   an action and stores the proposal on the chat session. Execution needs a second,
   affirmative turn from the customer.
2. **Consent is bound to one specific action on one specific card.** The proposal records
   the card id, so a later "yes" cannot be replayed against a different card, and an
   agreement to unblock can never be spent as an agreement to block.
3. **Consent expires** (``PENDING_ACTION_TTL_SECONDS``). A "yes" typed twenty minutes after
   the question is far more likely to be answering something else.
4. **A proposal clears every other pending yes/no** in the session (the PDF-statement
   offer, in particular). Two questions outstanding at once means an ambiguous "yes",
   and an ambiguous "yes" must never be resolved in favour of the destructive branch.
5. **Anything not clearly affirmative is treated as refusal.** "maybe", "why", a new
   question — none of these execute; the proposal is dropped or the question re-asked.
6. **Every attempt is audited**, proposed and executed alike, with the actor recorded as
   the customer and the channel recorded as the chat assistant.

In a live deployment ``_apply_card_status`` is where the bank's own card-management API
is called; the row update here becomes the local mirror of that call. Keeping the whole
decision path on this side of that boundary means the consent rules above hold no matter
which issuer sits behind it.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog, ChatSession, Customer, CustomerCard, TenantBank
from app.models.action_connector import CAPABILITY_CARD_BLOCK, CAPABILITY_CARD_UNBLOCK
from app.models.card import (
    CARD_STATUS_ACTIVE,
    CARD_STATUS_BLOCKED,
    CUSTOMER_ACTIONABLE_STATUSES,
)
from app.services import card_service
from app.services.care_profile import list_customer_cards

ActionKind = Literal["CARD_BLOCK", "CARD_UNBLOCK"]

# The assistant's action names map onto platform capabilities, which is what a bank's
# connector is configured against (app/models/action_connector.py).
_CAPABILITY_FOR_KIND: dict[str, str] = {
    "CARD_BLOCK": CAPABILITY_CARD_BLOCK,
    "CARD_UNBLOCK": CAPABILITY_CARD_UNBLOCK,
}

CARE_ACTION_INTENT = "CARE_ACTION"

# A consent that has been sitting unanswered for this long is stale: the customer has
# almost certainly moved on, and a bare "yes" now belongs to whatever they asked last.
PENDING_ACTION_TTL_SECONDS = 10 * 60

# Blocking is the safe direction (it only ever restricts spend), so its trigger list is
# broad — a distressed customer typing "someone stole my card" should be understood.
# Unblocking *restores* spend, so its triggers are deliberately narrow and explicit;
# we would rather ask again than lift a block the customer did not clearly ask to lift.
_BLOCK_PHRASES = (
    "block my card",
    "block card",
    "block the card",
    "block my debit card",
    "block my credit card",
    "freeze my card",
    "freeze card",
    "freeze the card",
    "lock my card",
    "lock card",
    "stop my card",
    "disable my card",
    "deactivate my card",
    "cancel my card",
    "suspend my card",
    "card was stolen",
    "card is stolen",
    "card got stolen",
    "stolen card",
    "card was lost",
    "card is lost",
    "lost my card",
    "i lost my card",
    "misplaced my card",
    "someone has my card",
    "someone stole my card",
    "someone is using my card",
)

_UNBLOCK_PHRASES = (
    "unblock my card",
    "unblock card",
    "unblock the card",
    "unfreeze my card",
    "unfreeze card",
    "unlock my card",
    "unlock card",
    "reactivate my card",
    "re-activate my card",
    "activate my card",
    "enable my card",
    "turn my card back on",
    "restore my card",
    "found my card",
    "i found my card",
    "use my card again",
)

# Affirmatives only. Note what is absent: "maybe", "i think so", "ok?" and anything
# interrogative. An action that moves money or spend must clear a higher bar than the
# PDF-statement offer does.
_AFFIRMATIVE = {
    "yes",
    "y",
    "yes please",
    "yes pls",
    "yeah",
    "yep",
    "yup",
    "sure",
    "ok",
    "okay",
    "confirm",
    "confirmed",
    "i confirm",
    "go ahead",
    "go on",
    "do it",
    "please do",
    "please do it",
    "block it",
    "unblock it",
    "proceed",
    "agreed",
    "correct",
    "thats right",
    "that's right",
}

_NEGATIVE = {
    "no",
    "nope",
    "nah",
    "cancel",
    "stop",
    "dont",
    "don't",
    "do not",
    "dont do it",
    "don't do it",
    "not now",
    "never mind",
    "nevermind",
    "leave it",
    "forget it",
    "wait",
    "no thanks",
    "no thank you",
}


def _norm(text: str) -> str:
    t = (text or "").lower().strip()
    t = re.sub(r"[^a-z0-9\s]", " ", t)
    return " ".join(t.split())


def _now() -> datetime:
    return datetime.now(timezone.utc)


# Words a customer puts between the verb and "card". Literal phrase lists could not cope with
# these: "lock my card" was listed but "lock my DEBIT card" was not, and "lost my card" but not
# "lost my ATM card" — so a customer reporting a lost ATM card was handed a canned "you can
# block it in the app" instead of the assistant actually blocking it. A qualifier slot fixes
# the whole family at once rather than one spelling at a time.
_CARD_QUALIFIER = r"(?:my|the|this|a|an|his|her)?\s*(?:debit|credit|atm|bank|visa|mastercard|master|virtual|new|old|lost|stolen)*\s*"

_BLOCK_VERB_RE = re.compile(
    r"\b(?:block|lock|freeze|stop|disable|deactivate|suspend|cancel|kill|terminate)\s+"
    + _CARD_QUALIFIER
    + r"card\b"
)
_UNBLOCK_VERB_RE = re.compile(
    r"\b(?:unblock|unfreeze|unlock|reactivate|reenable|activate|enable|restore|resume)\s+"
    + _CARD_QUALIFIER
    + r"card\b"
)
# "unblock it" — the object as a pronoun, which is how anyone refers to a card they and the
# assistant were just discussing. Every pattern above demands the literal word "card", so the
# commonest follow-up in the whole flow matched nothing and fell through to a handler that saw
# "block" inside "unblock" and answered with a transaction histogram.
#
# Only the verbs with one meaning in a banking chat. "stop it", "cancel it" and "lock it" are
# deliberately excluded: those are things people say about a conversation, a payment or a phone,
# and reading them as a card instruction is the kind of guess a consent gate exists to avoid.
_PRONOUN_OBJ = r"(?:it|this|that|them|the card|my card|the cards|my cards)"
_UNBLOCK_PRONOUN_RE = re.compile(
    r"\b(?:unblock|unfreeze|reactivate|re activate|reenable|re enable)\s+" + _PRONOUN_OBJ + r"\b"
)
_BLOCK_PRONOUN_RE = re.compile(r"\b(?:block|freeze)\s+" + _PRONOUN_OBJ + r"\b")
#: The whole message is the verb. Unambiguous, and common as a reply to "shall I unblock it?".
_BARE_UNBLOCK = {"unblock", "unfreeze", "reactivate", "unblock please", "unfreeze please"}
#: Chip labels offered by the card-status answer. They are the customer's own words coming
#: back, so they have to resolve to the same intent the chip promised.
_LEAVE_ALONE = {"leave it blocked", "leave it", "no leave it blocked", "leave my card blocked",
                "no, leave it blocked", "keep it blocked"}
_BARE_BLOCK = {"block it", "block", "freeze", "freeze it"}

# Loss and theft, in any order: "lost my ATM card", "my card was stolen", "card is missing".
_LOST_CARD_RE = re.compile(
    r"\b(?:lost|stolen|misplaced|missing|took|taken|snatched)\b[^.]{0,30}?\bcard\b"
    r"|\bcard\b[^.]{0,30}?\b(?:lost|stolen|misplaced|missing|was taken|got taken)\b"
)


def detect_card_action(message: str) -> ActionKind | None:
    """Which card action, if any, this message is asking for.

    Unblock is tested first throughout: "unblock my card" contains "block my card" as a
    substring, so checking block first would read every unblock request as a block — the exact
    inversion a consent gate exists to prevent.
    """
    t = _norm(message)
    if not t:
        return None
    if (
        any(p in t for p in _UNBLOCK_PHRASES)
        or _UNBLOCK_VERB_RE.search(t)
        or _UNBLOCK_PRONOUN_RE.search(t)
        or t in _BARE_UNBLOCK
    ):
        return "CARD_UNBLOCK"
    if (
        any(p in t for p in _BLOCK_PHRASES)
        or _BLOCK_VERB_RE.search(t)
        or _BLOCK_PRONOUN_RE.search(t)
        or t in _BARE_BLOCK
        or _LOST_CARD_RE.search(t)
    ):
        return "CARD_BLOCK"
    return None


def _is_affirmative(message: str) -> bool:
    t = _norm(message)
    if not t:
        return False
    if t in _AFFIRMATIVE:
        return True
    # Allow a confirmation that repeats the action ("yes block it", "yes, go ahead").
    return bool(re.fullmatch(r"(yes|yeah|yep|sure|ok|okay)([ ,]+(please|block it|unblock it|go ahead|do it|confirm))?", t))


def _is_negative(message: str) -> bool:
    t = _norm(message)
    if t in _LEAVE_ALONE:
        return True
    return bool(t) and (t in _NEGATIVE or t.startswith("no ") or t.startswith("dont ") or t.startswith("do not "))


def _extract_last4(message: str) -> str | None:
    """A 4-digit group the customer used to pick a card ("the one ending 4821")."""
    m = re.search(r"(?:ending|end|last|number|card)\D{0,12}(\d{4})\b", (message or "").lower())
    if m:
        return m.group(1)
    # A bare 4-digit token, but only when it is the whole message — otherwise a date or
    # an amount would be read as a card choice.
    t = _norm(message)
    return t if re.fullmatch(r"\d{4}", t) else None


def _action_verb(kind: ActionKind) -> str:
    return "block" if kind == "CARD_BLOCK" else "unblock"


def _target_status(kind: ActionKind) -> str:
    return CARD_STATUS_BLOCKED if kind == "CARD_BLOCK" else CARD_STATUS_ACTIVE


def _eligible_cards(cards: list[CustomerCard], kind: ActionKind) -> list[CustomerCard]:
    """Cards this action can actually move.

    A block only makes sense on an active card and an unblock only on a blocked one, so
    filtering here means the assistant never asks a customer to confirm a no-op.
    """
    want_from = CARD_STATUS_ACTIVE if kind == "CARD_BLOCK" else CARD_STATUS_BLOCKED
    return [c for c in cards if c.status == want_from]


async def _audit(
    db: AsyncSession,
    *,
    bank: TenantBank,
    customer: Customer,
    event_type: str,
    card: CustomerCard | None,
    data: dict[str, Any],
) -> None:
    db.add(
        AuditLog(
            tenant_id=bank.id,
            event_type=event_type,
            entity_type="customer_card",
            entity_id=card.id if card is not None else None,
            actor_type="customer",
            actor_id=customer.external_id,
            event_data={"channel": "care_chat", **data},
        )
    )


def _set_pending(session: ChatSession, payload: dict[str, Any] | None) -> None:
    """Store (or clear) the outstanding proposal, and clear competing yes/no offers.

    Rule 4 from the module docstring lives here: whenever an action proposal goes out,
    the PDF-statement offer is withdrawn so a following "yes" has exactly one meaning.
    """
    meta = dict(session.metadata_ or {})
    if payload is None:
        meta.pop("pending_action", None)
    else:
        meta["pending_action"] = payload
        meta["pdf_offer_pending"] = False
    session.metadata_ = meta


def _pending(session: ChatSession) -> dict[str, Any] | None:
    pending = (session.metadata_ or {}).get("pending_action")
    if not isinstance(pending, dict):
        return None
    asked_at = pending.get("asked_at")
    try:
        asked = datetime.fromisoformat(str(asked_at))
        if asked.tzinfo is None:
            asked = asked.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    if _now() - asked > timedelta(seconds=PENDING_ACTION_TTL_SECONDS):
        return None
    return pending


def has_pending_action(session: ChatSession) -> bool:
    """True while a proposal is live, so other yes/no handlers stand down."""
    return _pending(session) is not None


async def _apply_card_status(
    db: AsyncSession,
    *,
    bank: TenantBank,
    customer: Customer,
    card: CustomerCard,
    kind: ActionKind,
    reason: str | None,
) -> card_service.CardActionOutcome:
    """Hand the action to whoever is authorised to perform it.

    ``card_service`` routes to the bank's own card API when that tenant has a live connector
    configured, and to the local card table otherwise. It returns an outcome rather than
    None because the reply below has to depend on whether the card actually changed — the
    one thing the assistant must never get wrong is telling a customer a card is blocked
    when the issuer is still authorising payments on it.
    """
    return await card_service.set_card_status(
        db,
        bank=bank,
        customer=customer,
        card=card,
        capability=_CAPABILITY_FOR_KIND[kind],
        reason=reason,
    )


def _describe_choices(cards: list[CustomerCard]) -> str:
    return "\n".join(f"• {c.masked}" for c in cards)


async def maybe_card_action_reply(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer | None,
    session: ChatSession,
    message: str,
) -> tuple[str, str, bool] | None:
    """Drive the propose → confirm → execute flow.

    Returns ``(reply, intent)`` when this module owns the turn, else ``None`` so the rest
    of the care engine handles it. Called before every other handler, because a live
    consent question must capture the customer's answer before a generic yes/no path
    (or the LLM) can misread it.
    """
    if customer is None:
        return None

    pending = _pending(session)

    # ---- Turn 2+: an answer to a question we already asked -----------------------
    if pending is not None:
        kind: ActionKind = pending.get("kind")  # type: ignore[assignment]
        verb = _action_verb(kind)

        # Awaiting "which card?" rather than yes/no.
        if pending.get("stage") == "choose_card":
            cards = await list_customer_cards(db, bank, customer)
            eligible = _eligible_cards(cards, kind)
            last4 = _extract_last4(message)
            chosen = next((c for c in eligible if last4 and c.last4 == last4), None)
            if chosen is None:
                if _is_negative(message):
                    _set_pending(session, None)
                    await db.flush()
                    return "No problem — I haven't touched any of your cards.", CARE_ACTION_INTENT, False
                # Not a card choice at all: drop the proposal rather than badger the
                # customer, and let the engine answer whatever they actually asked.
                if not last4:
                    _set_pending(session, None)
                    await db.flush()
                    return None
                return (
                    f"I couldn't match a card ending {last4}. These are the ones I can {verb}:\n"
                    + _describe_choices(eligible)
                    + "\n\nTell me the last four digits of the one you want.",
                    CARE_ACTION_INTENT,
                    False,
                )
            _set_pending(
                session,
                {
                    "kind": kind,
                    "stage": "confirm",
                    "card_id": str(chosen.id),
                    "card_masked": chosen.masked,
                    "reason": pending.get("reason"),
                    "asked_at": _now().isoformat(),
                },
            )
            await db.flush()
            return _confirmation_question(kind, chosen), CARE_ACTION_INTENT, False

        # Stage: confirm.
        if _is_negative(message):
            _set_pending(session, None)
            await db.flush()
            await _audit(
                db,
                bank=bank,
                customer=customer,
                event_type="CARE_CARD_ACTION_DECLINED",
                card=None,
                data={"action": kind, "card_masked": pending.get("card_masked")},
            )
            return (
                f"Understood — I have not {verb}ed anything. Your {pending.get('card_masked')} is unchanged. "
                "Tell me if you change your mind.",
                CARE_ACTION_INTENT,
                False,
            )

        if not _is_affirmative(message):
            # Neither yes nor no. If they've asked something else entirely, let that
            # through; only re-ask when the message looks like a hesitant answer.
            if len(_norm(message).split()) <= 3:
                return (
                    f"Just to be sure before I act — reply “yes” to {verb} your "
                    f"{pending.get('card_masked')}, or “no” to leave it as it is.",
                    CARE_ACTION_INTENT,
                    False,
                )
            _set_pending(session, None)
            await db.flush()
            return None

        # Affirmative: execute. Re-read the card under the tenant/customer filter rather
        # than trusting the stored id — the proposal is customer-supplied state once it
        # has been round-tripped through the session.
        card = (
            await db.execute(
                select(CustomerCard).where(
                    CustomerCard.id == pending.get("card_id"),
                    CustomerCard.tenant_id == bank.id,
                    CustomerCard.customer_id == customer.id,
                )
            )
        ).scalar_one_or_none()
        _set_pending(session, None)
        if card is None:
            await db.flush()
            return (
                "I couldn't find that card on your profile any more, so I haven't changed anything. "
                "Let me connect you to an agent to check it.",
                CARE_ACTION_INTENT,
                True,
            )
        if card.status == _target_status(kind):
            await db.flush()
            return (
                f"Your {card.masked} is already {card.status.lower()}, so there was nothing to change.",
                CARE_ACTION_INTENT,
                False,
            )

        masked = card.masked
        outcome = await _apply_card_status(
            db, bank=bank, customer=customer, card=card, kind=kind, reason=pending.get("reason")
        )
        await _audit(
            db,
            bank=bank,
            customer=customer,
            event_type="CARE_CARD_BLOCKED" if kind == "CARD_BLOCK" else "CARE_CARD_UNBLOCKED",
            card=card,
            data={
                "action": kind,
                "card_masked": masked,
                "outcome": outcome.outcome,
                "performed_by": outcome.performed_by,
                "new_status": outcome.status,
                "consent": "explicit_chat_confirmation",
                "reason": pending.get("reason"),
                "detail": outcome.detail,
            },
        )
        await db.flush()
        return _outcome_reply(kind, masked, outcome), CARE_ACTION_INTENT, not outcome.succeeded

    # ---- Turn 1: a fresh request ------------------------------------------------
    kind = detect_card_action(message)
    if kind is None:
        return None

    verb = _action_verb(kind)

    # Refuse before asking, not after. A bank that has switched this capability off must not
    # be put through the consent flow: getting a customer to confirm an action and only then
    # telling them it cannot be done is worse than saying so immediately.
    if not await card_service.capability_available(db, bank.id, _CAPABILITY_FOR_KIND[kind]):
        return (
            f"I'm not able to {verb} cards from chat for your bank — that has to be done by an "
            "agent. I can put you through to someone who can do it now.",
            CARE_ACTION_INTENT,
            True,
        )

    cards = await list_customer_cards(db, bank, customer)
    if not cards:
        return (
            "I don't have any cards registered against your profile, so there's nothing for me to "
            f"{verb} from here. I can put you through to an agent who can check the card records "
            "directly — reply “yes” if you'd like that.",
            CARE_ACTION_INTENT,
            False,
        )

    eligible = _eligible_cards(cards, kind)
    if not eligible:
        # Everything is already in the state they're asking for. Say so plainly rather
        # than proposing an action that would do nothing.
        current = ", ".join(f"{c.masked} ({c.status.lower()})" for c in cards)
        if kind == "CARD_BLOCK":
            return (
                f"Your cards are already blocked — {current}. Nothing more to do on my side. "
                "Ask me to unblock one when you're ready to use it again.",
                CARE_ACTION_INTENT,
                False,
            )
        blocked_note = (
            "None of your cards are blocked right now, so there's nothing to unblock — "
            f"{current}."
        )
        if any(c.status not in CUSTOMER_ACTIONABLE_STATUSES for c in cards):
            blocked_note += (
                " A card showing expired or closed can't be reopened from chat; an agent has to "
                "arrange a replacement."
            )
        return blocked_note, CARE_ACTION_INTENT, False

    reason = message.strip()[:255]
    if len(eligible) > 1:
        _set_pending(
            session,
            {"kind": kind, "stage": "choose_card", "reason": reason, "asked_at": _now().isoformat()},
        )
        await db.flush()
        return (
            f"I can {verb} it for you. You have more than one card I can {verb}:\n"
            + _describe_choices(eligible)
            + "\n\nWhich one? Tell me the last four digits.",
            CARE_ACTION_INTENT,
            False,
        )

    card = eligible[0]
    _set_pending(
        session,
        {
            "kind": kind,
            "stage": "confirm",
            "card_id": str(card.id),
            "card_masked": card.masked,
            "reason": reason,
            "asked_at": _now().isoformat(),
        },
    )
    await _audit(
        db,
        bank=bank,
        customer=customer,
        event_type="CARE_CARD_ACTION_PROPOSED",
        card=card,
        data={"action": kind, "card_masked": card.masked, "customer_message": reason},
    )
    await db.flush()
    return _confirmation_question(kind, card), CARE_ACTION_INTENT, False


def _outcome_reply(kind: ActionKind, masked: str, outcome: card_service.CardActionOutcome) -> str:
    """What to tell the customer, given what actually happened at the bank.

    Every branch here exists because it is a distinct thing to say. The temptation with a
    remote call is to collapse them — treat anything non-2xx as "sorry, that failed" — but a
    refusal, an outage and a timeout call for three different next steps, and a timeout in
    particular must not be reported as a failure: the instruction may well have been applied.
    """
    verb = _action_verb(kind)

    if outcome.outcome == card_service.OUTCOME_ALREADY:
        return (
            f"Your {masked} is already {(outcome.status or '').lower() or 'in that state'}, "
            "so there was nothing for me to change."
        )

    if outcome.outcome == card_service.OUTCOME_APPLIED:
        if kind == "CARD_BLOCK":
            return (
                f"Done — your {masked} is now blocked, so it can't be used for new payments or "
                "withdrawals. Any standing orders or direct debits on the account are not affected.\n\n"
                "If you believe someone used it, say “show my flagged transactions” and I'll pull what "
                "our fraud engine picked up. When your card is safely back with you, just ask me to "
                "unblock it."
            )
        return (
            f"Done — your {masked} is active again and ready to use. If anything looks wrong on it, "
            "ask me to block it again and I'll do it straight away."
        )

    if outcome.outcome == card_service.OUTCOME_UNKNOWN:
        # The request timed out. We genuinely do not know, and saying so is the only honest
        # option — with the safe next step, which for a block is to treat it as not yet done.
        tail = (
            " Until you get that confirmation, please assume the card is still usable and keep it secure."
            if kind == "CARD_BLOCK"
            else " Please don't rely on the card until you get that confirmation."
        )
        return (
            f"I sent the request to {verb} your {masked}, but I didn't get a confirmation back "
            "from the card system, so I can't tell you for certain whether it went through."
            + tail
            + "\n\nI'm passing this to a human agent now so someone can confirm it properly."
        )

    if outcome.outcome == card_service.OUTCOME_REFUSED:
        return (
            f"I wasn't able to {verb} your {masked} — the card system declined the request, so "
            f"nothing has changed and it is still {(outcome.status or 'as it was').lower()}. "
            "There's usually an account-level reason for that which I can't see from here.\n\n"
            "Let me get you to a human agent who can look at the card record directly."
        )

    if outcome.outcome == card_service.OUTCOME_DISABLED:
        return (
            f"I'm not able to {verb} cards from chat for your bank — that has to go through an "
            f"agent. Your {masked} is unchanged.\n\n"
            "I can put you through to someone who can do it now."
        )

    # OUTCOME_UNAVAILABLE: the bank's system is down or erroring.
    return (
        f"I couldn't reach the card system just now, so your {masked} has not been changed. "
        "I'd rather tell you that than leave you thinking it's done.\n\n"
        f"If you need this urgently, I can connect you to a human agent who can {verb} it another "
        "way — otherwise try me again in a few minutes."
    )


def _confirmation_question(kind: ActionKind, card: CustomerCard) -> str:
    """The consent question itself: name the card, name the effect, ask permission.

    Stating the consequence matters as much as asking. A customer who says yes to
    "block my card" without being told their subscriptions will start failing has not
    really consented to what happens next.
    """
    if kind == "CARD_BLOCK":
        return (
            f"I can block that for you right now — {card.masked}.\n\n"
            "Once it's blocked, no new payments, online purchases or ATM withdrawals will go "
            "through on it, and any subscriptions billed to that card will start declining. "
            "You'll need a replacement or an unblock to use it again. Your account and balance "
            "aren't touched.\n\n"
            "Do you want me to go ahead and block it? Reply “yes” to confirm, or “no” to leave it active."
        )
    return (
        f"I can unblock {card.masked} for you.\n\n"
        "Once it's active again, payments, online purchases and ATM withdrawals will work as "
        "normal — so only do this if the card is physically in your possession and you're "
        "confident nobody else has the details.\n\n"
        "Shall I unblock it? Reply “yes” to confirm, or “no” to leave it blocked."
    )
