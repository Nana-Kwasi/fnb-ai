"""Finding the charge a customer says they paid twice.

"I was charged twice for the same transaction" was answered by listing every transaction on the
account, which leaves the customer doing the work they came here to avoid — scrolling a list
looking for a pair. The pair is findable: two charges of the same amount, at the same merchant,
close together in time, is not a coincidence anybody has to guess at.

What counts as a duplicate
--------------------------
Same customer, same amount, same merchant, within a short window. All three, because each alone
is ordinary: people buy the same coffee twice, and two charges of GHS 40 on one day mean
nothing if one is fuel and the other is lunch.

The window is the judgement call. A true double-charge is usually a card retried inside a
minute; a pre-authorisation and its settlement can be a day apart and are *not* duplicates. The
default here is generous enough to catch the retry and the same-day repeat, and it reports how
far apart the pair actually is so the customer can say "no, I bought two" and be right.

What this deliberately does not do
----------------------------------
It does not decide the money is owed back. Nothing here reverses a charge or promises a refund
— a merchant charging twice legitimately (two identical items) looks exactly the same in this
data. It presents the pair, says plainly that it looks like a duplicate rather than that it is
one, and opens a dispute only when the customer confirms.
"""
from __future__ import annotations

import re
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Customer, Transaction

#: How far apart two identical charges can be and still be worth showing as a possible pair.
DEFAULT_WINDOW_HOURS = 48
#: How far back to look when the customer names no period.
LOOKBACK_DAYS = 120
#: More than this and the reply becomes a list again, which is the thing being fixed.
MAX_PAIRS = 5

_SHAPES = (
    "charged twice", "charged me twice", "debited twice", "paid twice", "billed twice",
    "double charge", "double charged", "double debit", "double payment", "duplicate charge",
    "duplicate transaction", "duplicate payment", "same transaction twice", "twice for the same",
    "two times for the same", "deducted twice", "taken twice", "charged two times",
    "same amount twice", "charged 2 times",
)


def looks_like_duplicate_claim(message: str) -> bool:
    """True when the customer is reporting the same charge landing more than once."""
    t = " ".join(str(message or "").lower().split())
    if not t:
        return False
    if any(shape in t for shape in _SHAPES):
        return True
    # The verb and "twice" with words in between, which is how most people actually say it:
    # "you debited me twice", "they took it off me two times".
    return bool(
        re.search(
            r"\b(charg|debit|deduct|bill|took|take|taken|paid|pay)\w*\b.{0,40}"
            r"\b(twice|two times|2 times)\b",
            t,
        )
    )


def _key(tx: Transaction) -> tuple:
    """What makes two rows 'the same charge'.

    Merchant identity falls back through id, then name, then category: a bank that sends no
    merchant id still gets duplicate detection, one step less precisely.
    """
    merchant = (
        (tx.merchant_id or "").strip().lower()
        or (tx.merchant_name or "").strip().lower()
        or (tx.merchant_category or "").strip().lower()
    )
    return (round(float(tx.amount or 0), 2), (tx.currency or "").upper(), merchant)


async def find_pairs(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    customer: Customer,
    window_hours: int = DEFAULT_WINDOW_HOURS,
    lookback_days: int = LOOKBACK_DAYS,
) -> list[dict[str, Any]]:
    """Candidate duplicate charges, most recent first.

    Grouped in Python rather than by a SQL self-join: the merchant key falls back through three
    columns, and expressing that as a join condition makes a query nobody can read for a table
    this size. One indexed scan of the customer's own recent rows is cheap.
    """
    from datetime import datetime, timezone

    since = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    rows = list(
        (
            await db.execute(
                select(Transaction)
                .where(
                    Transaction.tenant_id == tenant_id,
                    Transaction.customer_id == customer.id,
                    Transaction.tx_timestamp >= since,
                )
                .order_by(Transaction.tx_timestamp.desc())
            )
        ).scalars().all()
    )

    buckets: dict[tuple, list[Transaction]] = {}
    for tx in rows:
        if not tx.amount:
            continue
        buckets.setdefault(_key(tx), []).append(tx)

    window = timedelta(hours=window_hours)
    pairs: list[dict[str, Any]] = []
    for group in buckets.values():
        if len(group) < 2:
            continue
        group.sort(key=lambda t: t.tx_timestamp, reverse=True)
        # Only adjacent rows: three charges in a row produce two pairs, which is the honest
        # description, rather than one claim of a triple.
        for newer, older in zip(group, group[1:]):
            gap = newer.tx_timestamp - older.tx_timestamp
            if gap <= window:
                pairs.append({"newer": newer, "older": older, "gap": gap})

    pairs.sort(key=lambda p: p["newer"].tx_timestamp, reverse=True)
    return pairs[:MAX_PAIRS]


def _gap_words(gap: timedelta) -> str:
    seconds = int(gap.total_seconds())
    if seconds < 90:
        return f"{seconds} seconds apart"
    if seconds < 3600:
        return f"{seconds // 60} minutes apart"
    if seconds < 86400:
        hours = seconds / 3600
        return f"{hours:.0f} hours apart" if hours >= 2 else "about an hour apart"
    return f"{seconds // 86400} days apart"


def describe(pairs: list[dict[str, Any]], currency_hint: str | None = None) -> str:
    """The reply. States what was found and what it means, without deciding the outcome."""
    if not pairs:
        return (
            "I've looked through your recent payments and I can't find two matching charges — "
            "nothing with the same amount at the same place close together.\n\n"
            "If you can tell me the amount and roughly when, I'll look again. Or I can pass "
            "this to an agent who can check it against the merchant's own records."
        )

    lines = []
    if len(pairs) == 1:
        lines.append("I think I've found it. Two charges that look like the same payment:")
    else:
        lines.append(f"I've found {len(pairs)} sets of charges that look like duplicates:")
    lines.append("")

    for p in pairs:
        newer, older = p["newer"], p["older"]
        amount = f"{float(newer.amount):,.2f} {newer.currency or currency_hint or ''}".strip()
        # A merchant name takes "at"; a category does not. "500.00 USD at transfer" reads as a
        # shop called Transfer, and the feed sends categories in mixed case, so "at TRANSFER"
        # was reaching the customer as shouting.
        if newer.merchant_name:
            what = f"at {newer.merchant_name}"
        elif newer.merchant_category:
            what = f"({newer.merchant_category.strip().lower()})"
        else:
            what = "at the same place"
        lines.append(f"**{amount}** {what} — {_gap_words(p['gap'])}")
        lines.append(f"  • {older.tx_timestamp:%-d %b %Y, %H:%M} · {older.external_tx_id}")
        lines.append(f"  • {newer.tx_timestamp:%-d %b %Y, %H:%M} · {newer.external_tx_id}")
        lines.append("")

    lines.append(
        "Two identical charges close together usually mean the payment was retried, but not "
        "always — buying the same thing twice looks exactly the same from here, so I won't "
        "assume."
    )
    lines.append("")
    lines.append("Shall I raise a dispute on this for you?")
    return "\n".join(lines)
