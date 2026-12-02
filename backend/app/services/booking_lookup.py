"""Answering the customer's questions about bookings the assistant itself made.

An assistant that can take an action and then cannot say what became of it is not acting like
a person at a counter. It is acting like a form. The moment after "Done, I've sent your details
to Nana Kwasi" is exactly when a customer asks "did that actually go?" — and the honest answer
already exists in the database: the booking row records whether the officer was emailed, when,
and what went wrong if it failed.

Before this, "check if the email is sent" fell through to the transaction date-range handler and
the customer was asked which month their *payment* was in. The answer was one table away.

Three questions are covered, because they are the three people actually ask:

  * **Did it go through?** — the most recent booking, or the one whose reference they quote.
  * **Show me my bookings** — everything, newest first, so they can see the old ones too.
  * **The one about mortgages** — search by product when they remember the subject, not the code.

Nothing here invents a status. `notified` means an email provider accepted the message;
`failed` means it did not and the customer was told so at the time. Neither is a promise that
the officer has read it, and the wording keeps that line.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.product_specialist import AdvisorBooking

#: A reference as the customer will type it back: BK- and five characters from the
#: no-O/0/I/1 alphabet. Matched case-insensitively and with the hyphen optional, because a
#: reference read off a screen is retyped, not pasted.
_REFERENCE_RE = re.compile(r"\bBK[-\s]?([A-HJ-NP-Z2-9]{5})\b", re.IGNORECASE)

_LIST_WORDS = (
    "my bookings", "all my bookings", "list my bookings", "show my bookings",
    "bookings i", "bookings have i", "appointments i", "appointments have i",
    "my appointments", "all bookings", "previous bookings", "past bookings",
    "earlier bookings", "old bookings", "recent bookings", "what have i booked",
    "what did i book", "any bookings", "have i booked", "bookings do i",
)
_STATUS_WORDS = (
    "email sent", "email is sent", "was the email", "did the email", "did you send",
    "have you sent", "was it sent", "did it send", "did it go", "did that go",
    "go through", "went through", "is it booked", "was it booked", "did you book",
    "confirm the booking", "booking confirmed", "status of my booking",
    "check the booking", "check my booking", "check if", "did you email",
)
_BOOKING_NOUNS = ("booking", "appointment", "adviser", "advisor", "specialist", "meeting")
#: Words that name something other than a booking. `just_booked` widens what counts as a
#: booking question, and without this it widened it over the transaction handler's own
#: territory: "did my payment go through", asked a turn after booking an adviser, is still a
#: question about a payment. An explicit subject always beats the surrounding context.
_NOT_A_BOOKING = (
    "payment", "transaction", "transfer", "charge", "debit", "credit", "deposit",
    "withdraw", "money", "balance", "statement", "card", "refund", "standing order",
    "direct debit", "bill",
)


def _norm(text: str) -> str:
    return " ".join(str(text or "").lower().split())


def find_reference(message: str) -> str | None:
    m = _REFERENCE_RE.search(str(message or ""))
    return f"BK-{m.group(1).upper()}" if m else None


def wants_booking_status(message: str, *, just_booked: bool = False) -> str | None:
    """``"one"``, ``"list"``, ``"search"`` or None — which booking question this is.

    Deliberately conservative about the bare phrasings. "Did it go through?" on its own far
    more often means a payment, and stealing that from the transaction handler would trade one
    wrong answer for another.

    ``just_booked`` is what makes the natural phrasing work. A customer who has this second
    been told "I've sent your details to Nana Kwasi" and replies "check if the email is sent"
    is not asking about a payment, and requiring them to say the word "booking" is requiring
    them to talk like a database. It was exactly that phrasing — no booking noun, no reference,
    said one turn after a booking — that got answered with a menu of transaction date ranges.
    The flag is set only when this conversation has a booking behind it, so nothing is taken
    from the transaction handler for a customer who has never booked anything.
    """
    t = _norm(message)
    if not t:
        return None
    if find_reference(message):
        return "one"
    names_something_else = any(w in t for w in _NOT_A_BOOKING)
    if names_something_else and not any(n in t for n in _BOOKING_NOUNS):
        return None
    has_noun = any(n in t for n in _BOOKING_NOUNS) or just_booked
    if any(w in t for w in _LIST_WORDS):
        return "list"
    if has_noun and any(w in t for w in ("all", "every", "list", "history", "previous", "past", "old")):
        return "list"
    if has_noun and any(w in t for w in _STATUS_WORDS):
        return "one"
    if any(n in t for n in _BOOKING_NOUNS) and any(
        w in t for w in ("about", "regarding", "for my", "on my")
    ):
        return "search"
    return None


async def _rows(
    db: AsyncSession, tenant_id: uuid.UUID, customer_external_id: str, limit: int = 25
) -> list[AdvisorBooking]:
    return list(
        (
            await db.execute(
                select(AdvisorBooking)
                .where(
                    AdvisorBooking.tenant_id == tenant_id,
                    AdvisorBooking.customer_external_id == customer_external_id,
                )
                .order_by(AdvisorBooking.created_at.desc())
                .limit(limit)
            )
        ).scalars().all()
    )


def _when(row: AdvisorBooking) -> str:
    created = row.created_at
    if created is None:
        return "recently"
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    days = (datetime.now(timezone.utc) - created).days
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 7:
        return f"{days} days ago"
    return created.strftime("%-d %B")


def _outcome_line(row: AdvisorBooking) -> str:
    """What actually happened, in the customer's terms.

    "notified" is not "they have read it", and saying so would be the same overclaim the
    booking flow refuses to make about calendar slots.
    """
    who = row.specialist_name or "the adviser"
    if row.status == "failed":
        return (
            f"the message to {who} did **not** go through, so nobody has been told yet — "
            f"I can put you through to an agent who will arrange it directly"
        )
    if row.status == "notified":
        sent = row.notified_at or row.created_at
        stamp = f" on {sent:%-d %B at %H:%M}" if sent else ""
        return f"sent to {who}{stamp}. They have your details and will come back to you"
    return f"recorded for {who}, but not sent yet"


def _one(row: AdvisorBooking, label: str) -> str:
    mode = "online" if row.meeting_mode == "online" else "in person"
    when = f" for **{row.preferred_at_text}**" if row.preferred_at_text else ""
    return (
        f"Your **{label.lower()}** booking "
        f"(**{row.reference_code}**, made {_when(row)}){when}, {mode} — "
        f"{_outcome_line(row)}."
    )


async def answer(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    customer_external_id: str,
    message: str,
    kind: str,
) -> tuple[str, list[str]] | None:
    """The reply and its chips, or None to let the normal router have the message."""
    from app.services import product_catalogue

    reference = find_reference(message)
    rows = await _rows(db, tenant_id, customer_external_id)

    # The row stores the product key; the catalogue owns the name customers were shown. Looking
    # it up here rather than freezing a label on the booking means a bank that renames a product
    # sees the new name on old bookings too — which is what a customer quoting an old reference
    # will be told by the person they speak to.
    async def label_of(row: AdvisorBooking) -> str:
        try:
            return await product_catalogue.label_for(db, tenant_id, row.product_key or "")
        except Exception:  # noqa: BLE001 — a naming lookup must not lose the answer
            return (row.product_key or "adviser").replace("_", " ").capitalize()

    if not rows:
        return (
            "I can't find any adviser bookings on your account. If you'd like to speak to "
            "someone about a product, tell me which one and I'll set it up.",
            ["Talk to an agent", "What do you offer?"],
        )

    if reference:
        match = next((r for r in rows if r.reference_code.upper() == reference), None)
        if match is None:
            return (
                f"I can't find a booking with the reference {reference} on your account. "
                f"Your most recent one is {rows[0].reference_code} — shall I check that instead?",
                ["Show my bookings", "Talk to an agent"],
            )
        return _one(match, await label_of(match)), _chips(match)

    if kind == "search":
        # Match on the words they used against the product, so "the one about mortgages" finds
        # the booking whether the bank calls that product Mortgage or Home loans.
        t = _norm(message)
        hits = []
        for r in rows:
            words = _norm(f"{await label_of(r)} {r.product_key or ''}").replace("_", " ").split()
            if any(w in t for w in words if len(w) > 3):
                hits.append(r)
        if len(hits) == 1:
            return _one(hits[0], await label_of(hits[0])), _chips(hits[0])
        if hits:
            rows = hits
        kind = "list"

    if kind == "list":
        lines = [
            f"Here {'is the booking' if len(rows) == 1 else f'are the {len(rows)} bookings'} "
            f"on your account, newest first:",
            "",
        ]
        for r in rows:
            flag = "not sent" if r.status == "failed" else "sent"
            product = (await label_of(r)).lower()
            lines.append(
                f"• **{r.reference_code}** — {product}, {_when(r)}"
                f"{f', {r.preferred_at_text}' if r.preferred_at_text else ''} ({flag})"
            )
        lines += ["", "Quote any reference and I'll tell you exactly where it stands."]
        return "\n".join(lines), ["Talk to an agent", "Book another adviser"]

    # kind == "one": the most recent, which is what "did that go through?" means.
    return _one(rows[0], await label_of(rows[0])), _chips(rows[0])


def _chips(row: AdvisorBooking) -> list[str]:
    if row.status == "failed":
        return ["Talk to an agent", "Try booking again", "Show my bookings"]
    return ["Show my bookings", "Talk to an agent"]
