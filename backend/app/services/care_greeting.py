"""What the assistant says before the customer has said anything.

A support chat that opens as an empty box makes the customer do the work of starting — and worse,
guess what the thing in front of them can actually do. Opening with a greeting sets the scope in
the customer's first two seconds, which is the difference between "what is my balance" and a
paragraph the assistant cannot act on.

Two messages, deliberately, because they do two different jobs:

1. **The disclosure.** The chat is recorded, read by people, and used to improve the assistant.
   Saying so before the customer types is the point — a notice they meet after disclosing their
   financial affairs is not consent, it is an apology. It carries a link to the full policy rather
   than trying to summarise it in a chat bubble.

2. **The offer.** Greets them by name and names two or three things worth doing. This is where a
   bank's assistant either sounds like a search box or sounds like the bank.

Written into the transcript as ordinary assistant messages, so they arrive on every device the
customer opens the conversation on and survive a reinstall — see the shared-session lookup in
``routers/care.py``. They are seeded once, when the conversation is created, and never repeated:
a greeting re-sent on every app launch stops reading as a welcome and starts reading as a bug.
"""
from __future__ import annotations

from typing import Any, Dict, List

from app.models import TenantBank

# The link target the app recognises and routes to the in-app policy screen. A real https:// URL
# would open a browser and drop the customer out of the conversation mid-support-request; this
# keeps them in the app, and the app is what holds their session.
PRIVACY_LINK = "[Privacy Policy](app://privacy)"

INTENT_GREETING = "GREETING"


def _bank_name(bank: TenantBank) -> str:
    tc = bank.tone_config or {}
    return str(tc.get("bank_name") or bank.name or "your bank").strip()


def _first_name(full_name: str | None) -> str | None:
    """Just the first name — "Hi Kwame" reads like a person, "Hi Kwame Mensah Owusu" reads like a
    form letter. Returns None when there is no name to use, and the greeting drops the address
    entirely rather than falling back to "Hi there, valued customer"."""
    parts = [p for p in str(full_name or "").replace(",", " ").split() if p]
    if not parts:
        return None
    first = parts[0]
    # Titles carry no first name with them; use the next word if there is one.
    if first.lower().strip(".") in {"mr", "mrs", "ms", "miss", "dr", "prof", "rev"} and len(parts) > 1:
        first = parts[1]
    return first[:40] if first.isalpha() or "-" in first or "'" in first else None


def disclosure_text(bank: TenantBank) -> str:
    name = _bank_name(bank)
    return (
        f"Welcome to {name} customer service. By continuing, you acknowledge that this chat may be "
        f"monitored and used as described in our {PRIVACY_LINK}, to improve our virtual assistant "
        "and your experience.\n\n"
        f"I'm {name}'s virtual assistant — here to help."
    )


def offer_text(bank: TenantBank, *, customer_name: str | None = None) -> str:
    """The second message: who they are talking to, and what is worth asking for.

    Only promises what the assistant can actually do. Every line here maps to a real capability —
    naming a service the assistant then cannot deliver is how a demo turns into a complaint.
    """
    first = _first_name(customer_name)
    hello = f"Hi {first} — what can I do for you today?" if first else "What can I do for you today?"
    return (
        f"{hello}\n\n"
        "I can pull up your **recent transactions** and explain any of them, walk you through "
        f"**{_bank_name(bank)}'s accounts, cards and loans** and what they cost, or sort out "
        "something that's gone wrong — a card to block, a payment you don't recognise, a "
        "statement you need.\n\n"
        "Ask me in your own words, or tap one of the options below."
    )


# The opening chips. Ordered by what people actually open a banking chat to do: check something,
# then act on it, then ask about a product. "Talk to a person" is deliberately not here — offering
# it before the assistant has tried anything teaches customers to skip straight past it, and it is
# always one message away.
#
# Every one of these was checked against the live assistant. "Report a problem" used to sit here
# and came back with "that's not something I can help with here" — the assistant offering a button
# and then declining the thing it just offered, which is worse in front of a customer than having
# no button at all. Replaced with the specific request underneath it, which routes cleanly. Anything
# added here must be tested the same way.
OPENING_ACTIONS: List[str] = [
    "Show my recent transactions",
    "What's my balance?",
    "What products do you offer?",
    "Report a payment I don't recognise",
]


def opening_messages(bank: TenantBank, *, customer_name: str | None = None) -> List[Dict[str, Any]]:
    """The messages to write into a brand-new conversation, in order."""
    return [
        {"content": disclosure_text(bank), "intent": INTENT_GREETING},
        {"content": offer_text(bank, customer_name=customer_name), "intent": INTENT_GREETING},
    ]
