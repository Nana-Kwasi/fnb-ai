"""Recognising that a message continues the last answer rather than starting a new request.

Why this is a module and not more keywords
------------------------------------------
Every handler in the care engine matches words in one message. That is right for "what's my
balance" and useless for the sentence after it: shown a list of ATMs, a customer who replies
"kumasi is far from me" has said something obvious to any person and invisible to a keyword
matcher. Nothing claimed it, so it reached the knowledge-base fallback and came back as an
article about Savings Accounts.

No list fixes that. There are unlimited ways to say "that one's too far", "what about 50,000
instead", "show me the month before". What is missing is the *subject* — and the subject is
something the previous turn already knows.

The shape of it
---------------
Each handler records what it just answered about. On the next message, if that subject is still
fresh, this module decides whether the message continues it. Two rules keep that safe:

  * **A clear new request always wins.** "What's my balance" after a loan quote is a new
    question, not a follow-up. The caller checks the strong detectors first and only consults
    this when none of them claimed the turn.
  * **Continuations are short and referential.** A follow-up says "what about 50k", not "can I
    get a fifty thousand cedi personal loan over three years". Anything long and self-contained
    is treated as a new request even inside a live topic, because capturing a real question into
    the wrong subject is worse than the failure this fixes.

Topics deliberately expire (see TOPIC_TTL_SECONDS in care_engine): a subject from twenty
minutes ago is not what "that one" refers to any more.
"""
from __future__ import annotations

import re

#: Words that mean "the thing you just showed me" rather than naming a new thing.
_REFERENTIAL = (
    "that one", "this one", "the first", "the second", "the third", "the last one",
    "the top one", "that", "those", "it", "them", "the other", "the same",
)

#: Openers that continue rather than start. "What about…" is the canonical one.
_CONTINUATIONS = (
    "what about", "how about", "and ", "what if", "instead", "rather", "make it",
    "change it to", "try", "what of", "how come", "why", "also", "too", "as well",
    "show more", "more", "any more", "anything else", "the rest", "go on",
)


def _norm(message: str) -> str:
    return " ".join(str(message or "").lower().split()).rstrip(" .!?")


def is_continuation(message: str, *, max_words: int = 8) -> bool:
    """True when the message reads as continuing whatever was just said.

    The word limit is doing real work. "What about 50,000" continues; "what about the process
    for opening a business account in Kumasi" is a new question that happens to start the same
    way, and answering it inside the previous subject would be its own kind of wrong.
    """
    t = _norm(message)
    if not t:
        return False
    if len(t.split()) > max_words:
        return False
    return any(t.startswith(c) or f" {c}" in f" {t}" for c in _CONTINUATIONS) or any(
        r in t for r in _REFERENTIAL
    )


# ── Transactions ────────────────────────────────────────────────────────────────────────────

_TX_MORE = ("more", "show more", "any more", "the rest", "others", "rest of them", "full list")


def tx_wants_more(message: str) -> bool:
    t = _norm(message)
    return any(w == t or t.startswith(w) for w in _TX_MORE)


# ── Loans ───────────────────────────────────────────────────────────────────────────────────

def loan_revision(message: str) -> dict | None:
    """A new amount or term for the quote already on screen, or None.

    Returns only what changed. "Over 36 months instead" keeps the amount that was already
    agreed — re-asking for it would make the assistant look like it had forgotten the
    conversation it is in the middle of.
    """
    from app.services import loan_chat

    amount = loan_chat.extract_amount(message)
    term = loan_chat.extract_term_months(message)
    if amount is None and term is None:
        return None
    out: dict = {}
    if amount is not None:
        out["amount"] = amount
    if term is not None:
        out["term_months"] = term
    return out


# ── Bookings ────────────────────────────────────────────────────────────────────────────────

#: Checked in order, and "from the end" comes first on purpose: "the last one" contains the
#: word "one", so a plain dictionary lookup matched *first* and returned the top of the list —
#: the opposite of what was asked for.
_FROM_END = ("most recent", "latest", "last", "newest", "bottom")
_FROM_START = (
    ("first", 0), ("1st", 0),
    ("second", 1), ("2nd", 1),
    ("third", 2), ("3rd", 2),
    ("fourth", 3), ("4th", 3),
    ("one", 0), ("two", 1), ("three", 2),
)


def picked_index(message: str, count: int) -> int | None:
    """Which item of a list they mean — "the second one", "number 3", "the last one"."""
    if count <= 0:
        return None
    t = _norm(message)
    m = re.search(r"\b(?:number|no|#)\s*(\d{1,2})\b", t) or re.fullmatch(r"(\d{1,2})", t)
    if m:
        idx = int(m.group(1)) - 1
        return idx if 0 <= idx < count else None
    if any(re.search(rf"\b{re.escape(w)}\b", t) for w in _FROM_END):
        return count - 1
    for word, idx in _FROM_START:
        if re.search(rf"\b{re.escape(word)}\b", t):
            return idx if idx < count else None
    return None
