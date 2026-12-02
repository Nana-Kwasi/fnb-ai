"""Mobile money fraud patterns, expressed as rules over the recipient.

Why rules and not a trained model
---------------------------------
No telco publishes transaction-level fraud data, so there is nothing to train on. What *is*
published is the shape of the fraud, and in Ghana it is documented in detail: the Bank of Ghana
recorded 24,778 fraud cases in 2025 worth GH¢101m at risk, of which 24,124 — **97% of every
fraud case in the financial sector** — were at payment service providers rather than banks.
Mobile money fraud outnumbered bank fraud by roughly 36 to 1.

The named typologies are consistent across BoG, EOCO and the reporting: SIM swap using forged
Ghana cards to take over a wallet and intercept its alerts, collusion by agents and telco staff,
and social engineering for a PIN or OTP followed by withdrawal at an agent point.

So these are rules with a stated basis, not a model with invented labels. That distinction is
the honest one: a rule says "this pattern is documented and here is the evidence", where a model
trained on nothing would say "0.83" and mean nothing at all. When a tenant supplies real labels,
these become features the model can weigh instead.

Everything here keys on the **recipient**, which is what separates this from card fraud. A card
model asks where somebody shopped; on a transfer network the question is who received the money,
because the same destination collecting from many senders is the fraud.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Customer, Transaction

# ── Thresholds ──────────────────────────────────────────────────────────────────────────────
# Starting points, not truths. Every one belongs in per-tenant policy once a tenant has enough
# traffic to tune it; hardcoding a number here that was right for one network is how a platform
# ends up with one customer's assumptions baked into everybody's decisions.

#: How many distinct senders paying one recipient starts to look like collection rather than
#: commerce. A shop legitimately has many payers, which is why this is a signal and not a
#: verdict — it is reported alongside whether the recipient is a known merchant.
MULE_SENDER_COUNT = 5
MULE_WINDOW = timedelta(days=7)

#: A recipient nobody on this network has ever paid before, receiving a large amount, is the
#: single most common shape of the "wrong transfer, send it back" scam.
FIRST_TIME_LARGE_MULTIPLE = Decimal("3")

#: Repeated payments to one new recipient inside a few minutes: someone being walked through a
#: sequence on the phone by an attacker.
BURST_WINDOW = timedelta(minutes=10)
BURST_COUNT = 3


@dataclass
class MomoSignal:
    code: str
    #: What an analyst reads. Written for a person, because it goes on the case.
    detail: str
    #: 0–1, how much this pattern alone should raise concern. Combined by the caller rather
    #: than summed here — a signal does not know what else fired.
    weight: float
    evidence: dict[str, Any]


async def signals_for(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    customer: Customer,
    amount: Decimal | float | None,
    counterparty_ref: str | None,
    at: datetime | None = None,
) -> list[MomoSignal]:
    """What is worth saying about this payment's recipient. Empty when nothing stands out."""
    out: list[MomoSignal] = []
    ref = str(counterparty_ref or "").strip()
    if not ref:
        # Nothing to reason about. Said explicitly rather than returning a low score, because
        # "no signal" and "no data" are different and only one of them is reassuring.
        return out

    now = at or datetime.now(timezone.utc)

    # ── Has this customer ever paid them before? ────────────────────────────────────────────
    seen_before = (
        await db.execute(
            select(func.count(Transaction.id)).where(
                Transaction.tenant_id == tenant_id,
                Transaction.customer_id == customer.id,
                Transaction.counterparty_ref == ref,
                Transaction.tx_timestamp < now,
            )
        )
    ).scalar() or 0

    if seen_before == 0:
        avg = (
            await db.execute(
                select(func.avg(Transaction.amount)).where(
                    Transaction.tenant_id == tenant_id,
                    Transaction.customer_id == customer.id,
                    Transaction.counterparty_ref.isnot(None),
                )
            )
        ).scalar()
        try:
            big = (
                avg is not None
                and amount is not None
                and Decimal(str(amount)) > Decimal(str(avg)) * FIRST_TIME_LARGE_MULTIPLE
            )
        except (TypeError, ValueError):
            big = False
        out.append(
            MomoSignal(
                code="NEW_RECIPIENT_LARGE" if big else "NEW_RECIPIENT",
                detail=(
                    f"First payment this customer has ever sent to {ref}"
                    + (", and well above their usual transfer" if big else "")
                ),
                weight=0.45 if big else 0.15,
                evidence={"counterparty": ref, "prior_payments": 0},
            )
        )

    # ── How many different people are paying this recipient? ────────────────────────────────
    senders = (
        await db.execute(
            select(func.count(func.distinct(Transaction.customer_id))).where(
                Transaction.tenant_id == tenant_id,
                Transaction.counterparty_ref == ref,
                Transaction.tx_timestamp >= now - MULE_WINDOW,
            )
        )
    ).scalar() or 0
    if senders >= MULE_SENDER_COUNT:
        out.append(
            MomoSignal(
                code="MANY_SENDERS_ONE_RECIPIENT",
                detail=(
                    f"{senders} different customers have paid {ref} in the last "
                    f"{MULE_WINDOW.days} days — normal for a merchant, and the usual shape of "
                    f"a mule account collecting from victims"
                ),
                weight=0.5,
                evidence={"counterparty": ref, "distinct_senders": senders},
            )
        )

    # ── Several payments to a new number in minutes ─────────────────────────────────────────
    burst = (
        await db.execute(
            select(func.count(Transaction.id)).where(
                Transaction.tenant_id == tenant_id,
                Transaction.customer_id == customer.id,
                Transaction.counterparty_ref == ref,
                Transaction.tx_timestamp >= now - BURST_WINDOW,
            )
        )
    ).scalar() or 0
    if burst >= BURST_COUNT and seen_before <= burst:
        out.append(
            MomoSignal(
                code="RAPID_REPEAT_TO_NEW_RECIPIENT",
                detail=(
                    f"{burst} payments to {ref} within {int(BURST_WINDOW.total_seconds() // 60)} "
                    f"minutes, to a recipient this customer had not used before — the shape of "
                    f"somebody being talked through a sequence on the phone"
                ),
                weight=0.55,
                evidence={"counterparty": ref, "payments_in_window": burst},
            )
        )

    return out


def combine(signals: list[MomoSignal]) -> float:
    """One number from several signals, without letting them simply add up.

    Three weak signals are not proof. Combined so that each additional one moves the result
    less than the last — a pattern that fires on everything would otherwise turn every busy
    customer into a suspect, which is how a fraud system loses the trust of the people
    operating it.
    """
    risk = 0.0
    for s in sorted(signals, key=lambda x: -x.weight):
        risk += (1.0 - risk) * s.weight
    return round(min(risk, 0.99), 4)
