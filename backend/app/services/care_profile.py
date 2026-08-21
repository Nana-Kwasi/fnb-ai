"""One read of everything the care assistant is allowed to know about a customer.

Before this, the assistant saw a customer as ten recent transactions plus a risk score,
so "what do you know about me", "how long have I banked here", "which cards do I hold"
and "am I flagged" all fell through to the generic fallback. It could not answer
questions about the person it was talking to.

Two rules shape what is in here:

* **Scoped, never parameterised by identity.** Every query is filtered by the resolved
  ``Customer`` row (itself resolved from the end-user token, not from request input) *and*
  the tenant. There is no argument that can point this at another customer, and the
  RLS policies from 023 are a second line under it.
* **Facts only, no derived advice.** This returns numbers and states. The LLM layer may
  reword them (see ``care_grounding``) but never authors them, so the assistant cannot
  invent a balance, a card or a fraud case that does not exist in the database.

The snapshot is deliberately one function with one set of round-trips: it runs on every
chat turn, so it is a fixed handful of aggregate queries rather than per-question lookups.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Customer,
    CustomerBehaviourProfile,
    CustomerCard,
    FraudAlert,
    FraudOutcome,
    FraudScore,
    TenantBank,
    Transaction,
)
from app.models.card import CARD_STATUS_ACTIVE, CARD_STATUS_BLOCKED
from app.services.care_transactions import normalize_decision

# How far back the "recent activity" block looks. 30 days matches the statement period
# customers think in, and keeps the aggregate scans bounded.
RECENT_WINDOW_DAYS = 30

# Risk score is a model output on a 0–1 scale. Customers get a word, not the number:
# quoting "0.43" invites them to treat it as a credit score, and the bands are what
# actually drive policy anyway.
def risk_band(score: float | None) -> str:
    s = float(score or 0.0)
    if s >= 0.75:
        return "elevated"
    if s >= 0.4:
        return "moderate"
    return "normal"


def _tenure_phrase(created_at: datetime | None, now: datetime) -> str | None:
    if created_at is None:
        return None
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    days = max(0, (now - created_at).days)
    if days < 1:
        return "today"
    if days < 60:
        return f"{days} day{'s' if days != 1 else ''}"
    months = days // 30
    if months < 24:
        return f"{months} month{'s' if months != 1 else ''}"
    years = days // 365
    return f"{years} year{'s' if years != 1 else ''}"


async def list_customer_cards(
    db: AsyncSession, bank: TenantBank, customer: Customer
) -> list[CustomerCard]:
    rows = await db.execute(
        select(CustomerCard)
        .where(
            CustomerCard.tenant_id == bank.id,
            CustomerCard.customer_id == customer.id,
        )
        .order_by(CustomerCard.created_at.asc())
    )
    return list(rows.scalars().all())


async def build_customer_profile(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer | None,
) -> dict[str, Any]:
    """Everything the assistant may say about this customer, as plain data."""
    if customer is None:
        return {"has_customer": False}

    now = datetime.now(timezone.utc)
    since = now - timedelta(days=RECENT_WINDOW_DAYS)

    # --- Lifetime + recent transaction aggregates (one row each) -------------------
    lifetime = (
        await db.execute(
            select(
                func.count(Transaction.id),  # pylint: disable=not-callable
                func.min(Transaction.tx_timestamp),
                func.max(Transaction.tx_timestamp),
            ).where(
                Transaction.tenant_id == bank.id,
                Transaction.customer_id == customer.id,
            )
        )
    ).one()
    lifetime_count, first_tx_at, last_tx_at = int(lifetime[0] or 0), lifetime[1], lifetime[2]

    recent = (
        await db.execute(
            select(
                func.count(Transaction.id),  # pylint: disable=not-callable
                func.coalesce(func.sum(Transaction.amount), 0),
                func.coalesce(func.avg(Transaction.amount), 0),
                func.max(Transaction.amount),
            ).where(
                Transaction.tenant_id == bank.id,
                Transaction.customer_id == customer.id,
                Transaction.tx_timestamp >= since,
            )
        )
    ).one()

    # --- Habits: where and how this customer transacts ----------------------------
    # Capped at the most recent 400 rows: enough to characterise behaviour, small
    # enough that a heavy account does not slow every chat turn.
    habit_rows = (
        await db.execute(
            select(
                Transaction.merchant_category,
                Transaction.channel,
                Transaction.location_country,
                Transaction.currency,
                Transaction.device_id,
            )
            .where(
                Transaction.tenant_id == bank.id,
                Transaction.customer_id == customer.id,
            )
            .order_by(Transaction.tx_timestamp.desc())
            .limit(400)
        )
    ).all()
    categories: Counter = Counter()
    channels: Counter = Counter()
    countries: Counter = Counter()
    currencies: Counter = Counter()
    devices: set[str] = set()
    for cat, chan, country, currency, device in habit_rows:
        if cat:
            categories[str(cat)] += 1
        if chan:
            channels[str(chan)] += 1
        if country:
            countries[str(country)] += 1
        if currency:
            currencies[str(currency)] += 1
        if device:
            devices.add(str(device))

    # --- Fraud posture ------------------------------------------------------------
    decision_rows = (
        await db.execute(
            select(FraudScore.decision, func.count(FraudScore.id))  # pylint: disable=not-callable
            .select_from(Transaction)
            .join(FraudScore, FraudScore.transaction_id == Transaction.id)
            .where(
                Transaction.tenant_id == bank.id,
                Transaction.customer_id == customer.id,
            )
            .group_by(FraudScore.decision)
        )
    ).all()
    by_decision: dict[str, int] = {}
    for decision, count in decision_rows:
        key = normalize_decision(decision) or "UNKNOWN"
        by_decision[str(key)] = by_decision.get(str(key), 0) + int(count or 0)

    outcome_rows = (
        await db.execute(
            select(FraudOutcome.classification, func.count(FraudOutcome.id))  # pylint: disable=not-callable
            .select_from(Transaction)
            .join(FraudOutcome, FraudOutcome.transaction_id == Transaction.id)
            .where(
                Transaction.tenant_id == bank.id,
                Transaction.customer_id == customer.id,
            )
            .group_by(FraudOutcome.classification)
        )
    ).all()
    by_outcome = {str(k): int(v or 0) for k, v in outcome_rows if k}

    open_alerts = int(
        (
            await db.execute(
                select(func.count(FraudAlert.id))  # pylint: disable=not-callable
                .where(
                    FraudAlert.tenant_id == bank.id,
                    FraudAlert.customer_id == customer.id,
                    FraudAlert.status.in_(("OPEN", "IN_REVIEW", "PENDING")),
                )
            )
        ).scalar()
        or 0
    )

    # --- Cards --------------------------------------------------------------------
    cards = await list_customer_cards(db, bank, customer)

    # Four named columns rather than the whole entity. The behaviour-profile table has
    # drifted from its ORM model in some environments (the histogram/percentile columns
    # exist in app.models but not in every database), and selecting the entity fails there
    # with UndefinedColumn. A chat turn must not break because a nice-to-have enrichment
    # table is a migration behind, so this asks only for the columns it uses and treats the
    # whole block as optional.
    behaviour = None
    try:
        behaviour = (
            await db.execute(
                select(
                    CustomerBehaviourProfile.avg_transaction,
                    CustomerBehaviourProfile.max_transaction,
                    CustomerBehaviourProfile.usual_location_country,
                    CustomerBehaviourProfile.transaction_frequency_7d,
                    # Added by migration 037, which closed the drift this block guards against.
                    # The median is what a "was that big for me?" comparison should use: the
                    # average on this table is pulled up by the outliers such a question is
                    # usually about (one customer here: average 386, median 47, max 24,441).
                    CustomerBehaviourProfile.median_transaction,
                ).where(
                    CustomerBehaviourProfile.tenant_id == bank.id,
                    CustomerBehaviourProfile.customer_id == customer.id,
                )
            )
        ).first()
    except SQLAlchemyError:
        behaviour = None

    return {
        "has_customer": True,
        "customer_external_id": customer.external_id,
        "customer_since": customer.created_at.isoformat() if customer.created_at else None,
        "tenure": _tenure_phrase(customer.created_at, now),
        "account_count": customer.account_count,
        "is_flagged": bool(customer.is_flagged),
        "risk_score": float(customer.risk_score or 0.0),
        "risk_band": risk_band(customer.risk_score),
        "cards": [
            {
                "external_card_id": c.external_card_id,
                "masked": c.masked,
                "last4": c.last4,
                "brand": c.brand,
                "card_type": c.card_type,
                "label": c.label,
                "status": c.status,
                "status_reason": c.status_reason,
                "status_changed_at": c.status_changed_at.isoformat() if c.status_changed_at else None,
            }
            for c in cards
        ],
        "cards_active": sum(1 for c in cards if c.status == CARD_STATUS_ACTIVE),
        "cards_blocked": sum(1 for c in cards if c.status == CARD_STATUS_BLOCKED),
        "activity": {
            "lifetime_transactions": lifetime_count,
            "first_transaction_at": first_tx_at.isoformat() if first_tx_at else None,
            "last_transaction_at": last_tx_at.isoformat() if last_tx_at else None,
            "window_days": RECENT_WINDOW_DAYS,
            "recent_transactions": int(recent[0] or 0),
            "recent_total_amount": float(recent[1] or 0),
            "recent_avg_amount": float(recent[2] or 0),
            "recent_max_amount": float(recent[3] or 0) if recent[3] is not None else 0.0,
            "top_categories": [c for c, _ in categories.most_common(3)],
            "top_channels": [c for c, _ in channels.most_common(3)],
            "countries": [c for c, _ in countries.most_common(3)],
            "currencies": [c for c, _ in currencies.most_common(2)],
            "distinct_devices": len(devices),
        },
        "fraud": {
            "by_decision": by_decision,
            "scored_transactions": sum(by_decision.values()),
            "blocked": by_decision.get("BLOCK", 0),
            "otp_challenged": by_decision.get("REQUEST_OTP", 0),
            "fraud_like": by_decision.get("BLOCK", 0) + by_decision.get("REQUEST_OTP", 0),
            "confirmed_fraud": by_outcome.get("CONFIRMED_FRAUD", 0),
            "false_positives": by_outcome.get("FALSE_POSITIVE", 0),
            "open_alerts": open_alerts,
        },
        "behaviour": (
            {
                "avg_transaction": float(behaviour[0]) if behaviour[0] is not None else None,
                "max_transaction": float(behaviour[1]) if behaviour[1] is not None else None,
                "usual_country": behaviour[2],
                "transactions_per_7d": behaviour[3],
                "median_transaction": float(behaviour[4]) if behaviour[4] is not None else None,
            }
            if behaviour is not None
            else None
        ),
    }


def _money(amount: float, currency: str) -> str:
    return f"{amount:,.2f} {currency}".strip()


def format_profile_reply(profile: dict[str, Any], bank: TenantBank) -> str:
    """Render the snapshot as the answer to "what do you know about me?".

    Deliberately a fixed template rather than a generated paragraph: this text states
    facts about a named person's bank account, which is exactly the content an LLM must
    not be trusted to compose.
    """
    if not profile.get("has_customer"):
        return (
            "I can't see your profile on this session yet. Sign in from the app and I'll be "
            "able to pull your details."
        )

    bank_name = (bank.tone_config or {}).get("bank_name") or "your bank"
    act = profile.get("activity") or {}
    fraud = profile.get("fraud") or {}
    currency = (act.get("currencies") or ["GHS"])[0]

    lines: list[str] = [f"Here's what I have on your profile with {bank_name}:"]
    # Identity is read live from the bank's records (see account_service); it is not stored
    # here. Present when that connector is configured, absent otherwise — never invented.
    if profile.get("account_holder"):
        lines.append(f"• Name: {profile['account_holder']}")
    lines.append(f"• Customer ID: {profile.get('customer_external_id')}")
    contact = [
        f"{label} {value}"
        for label, value in (
            ("email", profile.get("contact_email")),
            ("phone", profile.get("contact_phone")),
            ("country", profile.get("contact_country")),
        )
        if value
    ]
    if contact:
        # Shortened, for the same reason as the contact-details reply: this text is persisted
        # to the chat transcript.
        lines.append("• Contact on file: " + ", ".join(contact) + " (shortened for safety)")
    if profile.get("tenure"):
        lines.append(f"• With us: {profile['tenure']}")
    lines.append(
        f"• Accounts on file: {profile.get('account_count')} · Security review status: "
        f"{'flagged for review' if profile.get('is_flagged') else 'no restrictions'}"
    )

    cards = profile.get("cards") or []
    if cards:
        card_bits = [f"{c['masked']} ({c['status'].lower()})" for c in cards]
        lines.append("• Cards: " + ", ".join(card_bits))
    else:
        lines.append("• Cards: none registered on this profile")

    if act.get("lifetime_transactions"):
        lines.append(
            f"• Transactions: {act['lifetime_transactions']} in total, "
            f"{act.get('recent_transactions', 0)} in the last {act.get('window_days', 30)} days "
            f"({_money(act.get('recent_total_amount', 0.0), currency)})"
        )
        if act.get("top_categories"):
            lines.append("• You mostly spend on: " + ", ".join(act["top_categories"]))
        if act.get("top_channels"):
            lines.append("• Usual channels: " + ", ".join(act["top_channels"]))
    else:
        lines.append("• Transactions: nothing recorded yet")

    if fraud.get("scored_transactions"):
        lines.append(
            f"• Fraud checks: {fraud['scored_transactions']} transactions screened, "
            f"{fraud.get('blocked', 0)} blocked, {fraud.get('otp_challenged', 0)} sent for OTP"
        )
    if fraud.get("open_alerts"):
        lines.append(f"• Open fraud cases: {fraud['open_alerts']} — an analyst is reviewing these")

    lines.append("")
    lines.append(
        "I can pull your transactions for any period, show anything our fraud engine flagged, "
        "block or unblock a card, or hand you to a human agent. What would you like?"
    )
    return "\n".join(lines)
