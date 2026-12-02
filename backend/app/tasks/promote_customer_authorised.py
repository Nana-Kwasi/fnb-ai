"""Turn aged customer confirmations into training labels, and only those nobody disputed.

A customer tapping "yes, it was me" is recorded as CUSTOMER_AUTHORISED, which no trainer reads.
Scam victims confirm their own payments and only realise later, often days or weeks after, so
the confirmation is held back until the dispute window has passed. Then:

* someone has since reported the transaction (a CUSTOMER_REPORTED alert), or another label
  already exists for it: left alone. The analyst's or chargeback's word is the label.
* nothing has happened: a CONFIRMED_LEGIT outcome is added, sourced
  CUSTOMER_AUTHORISED_AGED, so training can still weight or exclude it separately.

The window is FRAUD_CUSTOMER_AUTHORISED_HOLD_DAYS (default 45).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, exists, select

TRAINABLE = ("CONFIRMED_FRAUD", "CONFIRMED_LEGIT", "FALSE_POSITIVE")


async def promote_aged_customer_authorisations(
    db, *, hold_days: int | None = None, now: datetime | None = None, limit: int = 5000
) -> dict[str, Any]:
    from app.config import settings
    from app.models import FraudAlert, FraudOutcome
    from app.services.fraud_confirm import CUSTOMER_AUTHORISED

    days = int(hold_days if hold_days is not None else getattr(settings, "fraud_customer_authorised_hold_days", 45))
    cutoff = (now or datetime.now(timezone.utc)).replace(tzinfo=None) - timedelta(days=days)

    labelled = FraudOutcome.__table__.alias("labelled")
    already_labelled = exists().where(
        and_(
            labelled.c.transaction_id == FraudOutcome.transaction_id,
            labelled.c.classification.in_(TRAINABLE),
        )
    )
    # Reported since confirming: the customer changed their story, which is what a scam victim
    # who has just realised looks like. Left for an analyst or chargeback to label.
    disputed = exists().where(
        and_(
            FraudAlert.transaction_id == FraudOutcome.transaction_id,
            FraudAlert.alert_type == "CUSTOMER_REPORTED",
        )
    )
    base = select(FraudOutcome).where(
        FraudOutcome.classification == CUSTOMER_AUTHORISED,
        FraudOutcome.created_at < cutoff,
        ~already_labelled,
    )
    skipped_disputed = len((await db.execute(base.where(disputed).limit(limit))).scalars().all())
    rows = (await db.execute(base.where(~disputed).limit(limit))).scalars().all()

    promoted = 0
    seen: set = set()
    for row in rows:
        if row.transaction_id in seen:
            continue
        seen.add(row.transaction_id)
        db.add(
            FraudOutcome(
                tenant_id=row.tenant_id,
                transaction_id=row.transaction_id,
                alert_id=row.alert_id,
                classification="CONFIRMED_LEGIT",
                source="CUSTOMER_AUTHORISED_AGED",
                notes=f"Customer confirmed; no dispute within {days} days.",
            )
        )
        promoted += 1
    await db.commit()
    return {"ok": True, "promoted": promoted, "skipped_disputed": skipped_disputed, "hold_days": days}


async def run_promote_customer_authorised() -> dict[str, Any]:
    from app.database import AsyncAdminSessionLocal

    async with AsyncAdminSessionLocal() as db:
        return await promote_aged_customer_authorisations(db)
