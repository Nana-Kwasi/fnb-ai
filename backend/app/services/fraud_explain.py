"""Explaining a fraud decision to the person it happened to, and saying what to do next.

Three things were missing, and the first is the one that matters most.

**The assistant offered something it could not do.** It ended a fraud answer with *"Ask me why
it was flagged and I'll show you what our checks saw"* — and then answered that question with a
count of the customer's transactions. A bot that breaks its own promise is worse than one that
never offered: the customer now knows it does not understand its own sentences.

**Filtering by decision was unsupported.** "Which ones only needed an OTP" came back as the same
total. The data is right there on every score row.

**And nothing told them what to do.** A customer reading that their account has ten open fraud
cases wants to know whether they are safe and what to change, not only the count. That is the
half a bank is actually for.

The reasons are quoted from the score row rather than generated. `reason_codes` is what the
model and rules actually produced; rewriting it in friendlier words risks describing a check
that did not happen, which for a fraud decision is the one thing worth being pedantic about.
"""
from __future__ import annotations

import re
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Customer, Transaction
from app.models.fraud import FraudScore

_WHY_SHAPES = (
    "why was it flagged", "why were they flagged", "why was this flagged",
    "why was that flagged", "why did you flag", "why is it flagged", "why flagged",
    "why was it blocked", "why was it stopped", "why did it need an otp",
    "why was i asked", "what did your checks see", "what did the checks see",
    "what triggered", "what made you flag", "reason for the flag", "why held",
)

#: Decision words a customer uses, mapped to what the score row stores.
_DECISION_WORDS = {
    "REQUEST_OTP": ("otp", "one time", "one-time", "code", "verification", "verify", "held for"),
    "BLOCK": ("blocked", "block", "stopped", "declined", "refused"),
    "APPROVE": ("approved", "went through", "allowed", "fine"),
    "SOFT_DECLINE": ("soft decline", "soft declined"),
    "MANUAL_REVIEW": ("manual review", "under review", "being reviewed"),
    "LIMITED_APPROVAL": ("limited", "partial", "part of it"),
}


def _norm(text: str) -> str:
    return " ".join(str(text or "").lower().split())


def wants_flag_reason(message: str) -> bool:
    t = _norm(message)
    return bool(t) and any(shape in t for shape in _WHY_SHAPES)


def wanted_decision(message: str) -> str | None:
    """The decision a customer is filtering on — "which ones only needed an OTP"."""
    t = _norm(message)
    if not any(w in t for w in ("which", "show", "list", "only", "just", "any")):
        return None
    for decision, words in _DECISION_WORDS.items():
        if any(w in t for w in words):
            return decision
    return None


async def scored_transactions(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    customer: Customer,
    decision: str | None = None,
    limit: int = 10,
) -> list[tuple[Transaction, FraudScore]]:
    stmt = (
        select(Transaction, FraudScore)
        .join(FraudScore, FraudScore.transaction_id == Transaction.id)
        .where(Transaction.tenant_id == tenant_id, Transaction.customer_id == customer.id)
    )
    if decision:
        stmt = stmt.where(FraudScore.decision == decision)
    rows = (
        await db.execute(stmt.order_by(Transaction.tx_timestamp.desc()).limit(limit))
    ).all()
    return [(r[0], r[1]) for r in rows]


def _money(tx: Transaction) -> str:
    try:
        return f"{float(tx.amount):,.2f} {tx.currency or ''}".strip()
    except (TypeError, ValueError):
        return "—"


def _decision_words(decision: str | None) -> str:
    return {
        "REQUEST_OTP": "we asked you to confirm it with a code",
        "BLOCK": "we stopped it",
        "SOFT_DECLINE": "it was declined",
        "MANUAL_REVIEW": "it was held for someone to look at",
        "LIMITED_APPROVAL": "part of it went through and the rest was held",
        "APPROVE": "it went through",
    }.get(str(decision or "").upper(), str(decision or "").replace("_", " ").lower())


def explain(tx: Transaction, score: FraudScore) -> str:
    """Why this payment was treated the way it was, in the customer's terms."""
    when = f"{tx.tx_timestamp:%-d %b at %H:%M}" if tx.tx_timestamp else "recently"
    where = tx.merchant_name or tx.merchant_category or "a merchant"
    lines = [
        f"Your **{_money(tx)}** payment at **{where}** on {when} — "
        f"{_decision_words(score.decision)}.",
        "",
    ]

    # Quoted, not paraphrased. These are what the model and rules actually produced; rewriting
    # them risks describing a check that never ran.
    reasons = [str(r) for r in (score.reason_codes or []) if str(r).strip()]
    if reasons:
        lines.append("Here's what our checks noticed:")
        lines += [f"• {r}" for r in reasons[:6]]
    else:
        lines.append(
            "Our checks didn't record a specific reason for this one — an agent can look at "
            "the detail behind it."
        )

    if score.ensemble_score is not None:
        band = (
            "well above" if score.block_threshold is not None
            and float(score.ensemble_score) >= float(score.block_threshold)
            else "above" if score.otp_threshold is not None
            and float(score.ensemble_score) >= float(score.otp_threshold)
            else "below"
        )
        lines += [
            "",
            f"It scored **{float(score.ensemble_score):.2f}** — {band} the level where we step "
            f"in. That score is a judgement about the pattern, not an accusation about you.",
        ]

    lines += [
        "",
        "**If this was you**, there's nothing to do — it helps our checks learn your normal "
        "spending, and you should see fewer of these.",
        "**If it wasn't**, tell me and I'll freeze your card and open a case straight away.",
    ]
    return "\n".join(lines)


def protection_advice(open_cases: int, blocked: int, otp: int) -> str:
    """What a customer can actually do, after being told how much was flagged.

    Written as the answer to "am I safe and what do I change", because that is the question
    behind "why so many". A count on its own leaves somebody alarmed and with nothing to act on,
    which is the opposite of what a fraud alert is for.
    """
    lines = ["", "**Keeping your account safe**", ""]
    if blocked or open_cases:
        lines.append(
            "• Go through anything above you don't recognise and tell me — each one you "
            "confirm helps us stop the next."
        )
    if otp:
        lines.append(
            "• Never share a one-time code. We will ask you to enter one in the app; we will "
            "never phone or message you asking you to read one out."
        )
    lines += [
        "• We will never ask for your PIN, password or full card number — not by phone, "
        "message or in this chat.",
        "• If your card is lost or you think someone has your details, say **block my card** "
        "and I'll do it immediately.",
        "• Turning off online payments or use abroad when you don't need them removes most of "
        "the ways a stolen card gets used. Ask me and I'll show you your card settings.",
    ]
    return "\n".join(lines)
