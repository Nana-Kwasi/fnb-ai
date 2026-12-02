"""What a card is allowed to do, and changing it.

This is the other half of card management. The platform could already freeze and unfreeze a
card, which is the emergency; the everyday questions — "is my card active", "can I use it
abroad", "raise my limit", "why was it declined" — had no data behind them at all.

The mirror rule
---------------
The bank's system is the authority on what a card may do. These columns record what the platform
last knew, and a change is a *request* pushed through the tenant's connector. Two consequences
the wording has to respect:

* Nothing is reported as changed until the bank accepts it. A customer told their limit is now
  20,000 who then gets declined at 15,000 has been lied to by their bank.
* A NULL is "we don't hold that", never "off". A bank that does not expose card controls must
  produce "I can't see that from here" — reporting `online_enabled = false` because nobody ever
  populated it would tell a customer their card is restricted when it is not.

Declines
--------
"Why was my card declined?" is answered from the controls where they explain it — a blocked
card, online payments off, a limit below the amount. Where they do not, the honest answer names
what was checked rather than guessing at an issuer response code the platform never received.
"""
from __future__ import annotations

import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Customer, TenantBank
from app.models.card import CARD_STATUS_ACTIVE, CustomerCard

TOGGLES = {
    "online": ("online_enabled", "online and app payments"),
    "international": ("international_enabled", "use outside the country"),
    "contactless": ("contactless_enabled", "contactless payments"),
}

_ASK_WORDS = ("limit", "limits", "spending cap", "daily limit", "online payment",
              "internet payment", "abroad", "overseas", "international", "contactless",
              "tap to pay", "card active", "is my card", "card settings", "card controls")


#: Words that name a control on their own — "turn on contactless" never says "card", and
#: requiring the noun made the shortest, most natural phrasing the one that failed.
_STANDALONE = ("contactless", "tap to pay", "daily limit", "spending cap", "online payment",
               "internet payment")


#: "Is my card blocked?" — a yes/no question about one thing, not a request for the settings.
#:
#: It was being answered by the general controls handler, which replied with a block of card
#: settings, four lines of "not shown here", and an offer to pass the request to an agent. Every
#: word of that was beside the point: the customer asked whether their card works.
_STATUS_QUESTION = (
    "is my card blocked", "is my card block", "is my card active", "is my card frozen",
    "is my card locked", "is my card working", "is the card blocked", "is the card active",
    "card blocked", "card is blocked", "my card blocked", "card status", "status of my card",
    "did you block my card", "have you blocked my card", "was my card blocked",
    "is my card still blocked", "is my card unblocked", "check my card",
)

#: Asking to change something, which is a different answer even in the same sentence.
_CHANGE_WORDS = ("change", "set ", "turn on", "turn off", "increase", "decrease", "raise",
                 "lower", "enable", "disable", "update")


def asks_card_status(message: str) -> bool:
    """Whether this is the yes/no question about whether the card works.

    Narrow on purpose. "Is my card blocked and can you raise my limit" is a settings
    conversation and belongs to the handler that can talk about settings.
    """
    t = " ".join(str(message or "").lower().replace("?", " ").split())
    if not t:
        return False
    if any(w in t for w in _CHANGE_WORDS):
        return False
    return any(p in t for p in _STATUS_QUESTION)


def mentions_card_controls(message: str) -> bool:
    t = " ".join(str(message or "").lower().split())
    if not t:
        return False
    if any(w in t for w in _STANDALONE):
        return True
    if "card" not in t and "limit" not in t:
        return False
    return any(w in t for w in _ASK_WORDS)


async def cards_for(db: AsyncSession, tenant_id: uuid.UUID, customer: Customer) -> list[CustomerCard]:
    return list(
        (
            await db.execute(
                select(CustomerCard)
                .where(CustomerCard.tenant_id == tenant_id, CustomerCard.customer_id == customer.id)
                .order_by(CustomerCard.created_at.asc())
            )
        ).scalars().all()
    )


def _yes_no_unknown(value: bool | None, on: str, off: str) -> str:
    if value is None:
        # Deliberately not "off". See the mirror rule above.
        return "not shown here"
    return on if value else off


def short_name(card: CustomerCard) -> str:
    """The card named the way it reads mid-sentence: "your VISA debit card ending 9823".

    ``describe_card`` builds a settings heading with its status attached, which is right in a
    list and wrong inside a sentence that is about to state the status itself.
    """
    brand = (card.brand or "").strip()
    kind = (card.card_type or "card").strip().lower()
    label = f"your {brand} {kind}".strip() if brand else f"your {kind}"
    if card.last4:
        label += f" card ending {card.last4}"
    elif "card" not in label:
        label += " card"
    return label


def describe_card(card: CustomerCard) -> str:
    """A card's state in the terms a customer asks about it."""
    label = card.label or f"{card.brand or 'Your'} {card.card_type.lower()} card"
    if card.last4:
        label += f" ending {card.last4}"
    active = str(card.status or "").upper() == CARD_STATUS_ACTIVE
    lines = [f"**{label}** — {'active' if active else str(card.status or '').lower()}"]
    if not active and card.status_reason:
        lines.append(f"  {card.status_reason}")
    if card.daily_limit is not None:
        lines.append(
            f"  Daily limit {float(card.daily_limit):,.2f} {card.limit_currency or ''}".rstrip()
        )
    else:
        lines.append("  Daily limit not shown here")
    lines.append(
        "  Online payments "
        + _yes_no_unknown(card.online_enabled, "on", "**off**")
        + " · Abroad "
        + _yes_no_unknown(card.international_enabled, "on", "**off**")
        + " · Contactless "
        + _yes_no_unknown(card.contactless_enabled, "on", "**off**")
    )
    return "\n".join(lines)


def explain_decline(card: CustomerCard, amount: Decimal | float | None = None,
                    channel: str | None = None) -> str | None:
    """Why a payment on this card would have been refused, when the controls say so.

    Returns None when nothing in the controls explains it — the caller must then say what was
    checked rather than invent a reason. The platform never receives the issuer's own response
    code, and guessing at one is how a customer is sent to argue with a merchant about a limit
    that was never the problem.
    """
    if str(card.status or "").upper() != CARD_STATUS_ACTIVE:
        return f"your card is currently {str(card.status or '').lower()}, so nothing will go through on it"
    ch = (channel or "").lower()
    if card.online_enabled is False and ch in ("web", "online", "ecom", "app"):
        return "online payments are switched off on this card"
    if card.international_enabled is False:
        return "using the card outside the country is switched off"
    if amount is not None and card.daily_limit is not None:
        try:
            if Decimal(str(amount)) > card.daily_limit:
                return (
                    f"it was above your daily limit of "
                    f"{float(card.daily_limit):,.2f} {card.limit_currency or ''}".rstrip()
                )
        except (TypeError, ValueError):
            pass
    return None
