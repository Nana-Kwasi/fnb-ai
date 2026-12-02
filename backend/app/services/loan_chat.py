"""Reading a loan question, and carrying an application through the conversation.

The parsing here is deliberately narrow. "Can I get a GHS 20,000 loan?" is a specific enough
question to answer with a specific number, and that is what makes it worth doing at all — a
customer who gets "our personal loan is for customers aged 18 and over" back has learned nothing
they could not read on the website.

Three shapes, and nothing else claims a message:

  * an amount with lending words   → estimate, with a pre-check
  * lending words with no amount   → describe the range and ask for an amount
  * asking after an application    → its status by reference, or the most recent

The confirmation to apply is handled by the caller through session state, the same way the
adviser booking and duplicate dispute flows work — one open yes/no question at a time.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

_LOAN_WORDS = ("loan", "borrow", "lend", "overdraft", "mortgage", "finance", "credit facility")
#: Words that mean the message is about a loan the customer already has, which this platform
#: does not hold — those live in the bank's core system and reach us through a connector.
_EXISTING_LOAN = ("my loan balance", "outstanding loan", "loan balance", "repay my loan",
                  "settle my loan", "pay off my loan", "loan statement", "how much do i owe")
_STATUS_WORDS = ("status", "application", "applied", "progress", "heard back", "decision",
                 "approved yet", "still waiting", "any update")

_AMOUNT_RE = re.compile(
    r"(?:(?:ghs|ghc|gh₵|₵|usd|\$|£|€)\s*)?"
    r"(\d{1,3}(?:[,\s]\d{3})+|\d+(?:\.\d{1,2})?)"
    # The multiplier needs a word boundary after it. Without one, the "m" of "months" was read
    # as "million": "borrow 20,000 over 24 months" produced a request for 24 million.
    r"\s*(k|m|thousand|million)?\b",
    re.I,
)
#: A number the customer immediately qualifies as a duration is a term, never an amount.
_TERM_AFTER_RE = re.compile(r"^\s*(month|months|year|years|yr|yrs|day|days|week|weeks)\b", re.I)
_TERM_RE = re.compile(r"(\d{1,3})\s*(month|months|year|years|yr|yrs)\b", re.I)

#: Below this, a bare number in a loan sentence is far more likely to be a term, an age or a
#: date than an amount somebody wants to borrow.
_MIN_PLAUSIBLE_AMOUNT = Decimal("100")


def mentions_loans(message: str) -> bool:
    t = " ".join(str(message or "").lower().split())
    return bool(t) and any(w in t for w in _LOAN_WORDS)


def asks_about_existing_loan(message: str) -> bool:
    """A loan the customer already holds — not something this platform can answer from."""
    t = " ".join(str(message or "").lower().split())
    return any(w in t for w in _EXISTING_LOAN)


def asks_about_application(message: str) -> bool:
    t = " ".join(str(message or "").lower().split())
    if not t:
        return False
    if re.search(r"\bLN[-\s]?[A-HJ-NP-Z2-9]{6}\b", str(message), re.I):
        return True
    return mentions_loans(t) and any(w in t for w in _STATUS_WORDS)


def find_reference(message: str) -> str | None:
    m = re.search(r"\bLN[-\s]?([A-HJ-NP-Z2-9]{6})\b", str(message or ""), re.I)
    return f"LN-{m.group(1).upper()}" if m else None


def extract_amount(message: str) -> Decimal | None:
    """The amount they want to borrow, or None.

    Takes the largest plausible number in the sentence rather than the first. "I want to borrow
    20,000 over 24 months" puts the term first in some phrasings, and answering a request for
    twenty thousand with an estimate for twenty-four is worse than asking.
    """
    text = str(message or "")
    best: Decimal | None = None
    for m in _AMOUNT_RE.finditer(text):
        raw = m.group(1).replace(",", "").replace(" ", "")
        try:
            value = Decimal(raw)
        except InvalidOperation:
            continue
        if _TERM_AFTER_RE.match(text[m.end():]):
            continue
        suffix = (m.group(2) or "").lower()
        if suffix in ("k", "thousand"):
            value *= 1000
        elif suffix in ("m", "million"):
            value *= 1_000_000
        if value < _MIN_PLAUSIBLE_AMOUNT:
            continue
        if best is None or value > best:
            best = value
    return best


def extract_term_months(message: str) -> int | None:
    m = _TERM_RE.search(str(message or ""))
    if not m:
        return None
    n = int(m.group(1))
    if m.group(2).lower().startswith(("year", "yr")):
        n *= 12
    return n if 1 <= n <= 480 else None


def status_words(status: str) -> str:
    """Plain English for a status, without dressing up a decline."""
    return {
        "submitted": "with the team, waiting to be picked up",
        "under_review": "being reviewed now",
        "approved": "**approved**",
        "declined": "**not approved**",
        "withdrawn": "withdrawn",
    }.get(str(status or "").lower(), str(status or "").replace("_", " "))

# "Am I eligible", "how will I know if I qualify", "what do I need".
#
# These carry no loan word at all, so mentions_loans() declined them and they fell through to
# whatever matched next — in one live conversation, straight into the fraud-case summariser,
# which answered a lending question with "an analyst reviews each open case". A question about
# qualifying, asked while the subject on the table is loans, is a loan question.
_ELIGIBILITY_SHAPES = (
    "eligible", "qualify", "qualifies", "qualified", "am i able to get",
    "requirement", "required", "what do i need", "what do you need", "what will i need",
    "do i need", "criteria", "conditions", "documents", "documentation",
    "how do i know if i can", "can i get approved", "will i be approved", "approved for",
)


def asks_about_eligibility(message: str) -> bool:
    t = " ".join((message or "").lower().split())
    return any(w in t for w in _ELIGIBILITY_SHAPES)


# Short replies that continue a lending conversation without naming it: "over 36 months",
# "what about 20,000", "yes", "the personal one".
def is_loan_follow_up(message: str) -> bool:
    t = " ".join((message or "").lower().split()).strip(" .!?")
    if not t:
        return False
    if asks_about_eligibility(t):
        return True
    if extract_amount(t) is not None or extract_term_months(t) is not None:
        return True
    if len(t.split()) <= 8 and any(
        w in t for w in ("how much", "monthly", "repay", "interest", "rate", "cost",
                         "afford", "instead", "what about", "manager", "adviser", "advisor")
    ):
        return True
    # Naming the purpose is how people answer "what's it for?" — and "for a house" contains no
    # lending word at all, so it used to fall out of the conversation it was part of and be
    # answered from the knowledge base, losing the amount the customer had just given.
    return len(t.split()) <= 8 and any(
        w in t for w in (
            "house", "home", "mortgage", "property", "land", "building",
            "car", "vehicle", "business", "shop", "school", "fees", "wedding",
            "personal", "overdraft", "salary", "medical", "travel", "furniture",
        )
    )

