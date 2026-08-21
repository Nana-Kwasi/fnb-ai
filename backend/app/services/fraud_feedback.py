"""Turn human and network verdicts into training labels.

The loop this closes
--------------------
Before this module, every label in the system came from a seed script: `fraud_outcomes`
held 10,295 rows sourced 'seed', 5,860 with no source at all, and 298 from a ring generator
— and none from a person. An analyst could work an alert queue for a week and the model
would learn nothing, because closing an alert wrote no outcome. A fraud model without a
feedback loop degrades silently against an adversary who is actively adapting; it is the
first thing a fraud manager asks about and the hardest gap to argue around.

Three sources feed it, in ascending order of authority:

  customer_report   the account holder says they do not recognise a transaction. Fast and
                    plentiful, but not proof — people forget subscriptions and family use.
                    Recorded as SUSPECTED, never as a confirmed label.
  analyst_review    a reviewer's verdict on an alert. The working label for most cases.
  chargeback        the card network or dispute process has ruled. Authoritative, and it
                    supersedes an analyst who called the same transaction the other way.

Label timing is as important as the label
-----------------------------------------
Point-in-time features gate on ``FraudOutcome.created_at``. A label carries the moment the
verdict became *known*, not the moment the transaction happened — a chargeback landing 45
days later must not appear to have been available at authorisation, or the model trains on
its own future. Every writer here sets created_at explicitly for that reason.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable

from sqlalchemy import select, text

from app.models import FraudAlert, FraudOutcome, Transaction

# Verdicts an analyst may record, mapped to the label vocabulary the trainer consumes.
# SUSPECTED_FRAUD deliberately maps to nothing: an unproven suspicion is a case to work,
# not a label to train on, and letting it through would teach the model the customer's
# hunches rather than the truth.
DISPOSITION_TO_LABEL: Dict[str, str | None] = {
    "CONFIRMED_FRAUD": "CONFIRMED_FRAUD",
    "FALSE_POSITIVE": "FALSE_POSITIVE",
    "CONFIRMED_LEGIT": "CONFIRMED_LEGIT",
    "SUSPECTED_FRAUD": None,
    "INCONCLUSIVE": None,
}

# Which source may overwrite which. A network ruling outranks an analyst; an analyst
# outranks a customer report.
SOURCE_AUTHORITY = {"customer_report": 1, "analyst_review": 2, "chargeback": 3, "seed": 0}


async def _upsert_outcome(
    db,
    *,
    tenant_id,
    transaction_id,
    classification: str,
    source: str,
    known_at: datetime,
    alert_id=None,
    notes: str | None = None,
) -> str:
    """Write a label, letting a more authoritative source correct a less authoritative one."""
    existing = (await db.execute(
        select(FraudOutcome).where(
            FraudOutcome.tenant_id == tenant_id,
            FraudOutcome.transaction_id == transaction_id,
        )
    )).scalars().first()

    if existing is not None:
        old_rank = SOURCE_AUTHORITY.get(str(existing.source or ""), 0)
        new_rank = SOURCE_AUTHORITY.get(source, 0)
        if new_rank < old_rank:
            return "kept_existing"
        if existing.classification == classification and existing.source == source:
            return "unchanged"
        existing.classification = classification
        existing.source = source
        existing.notes = notes
        # created_at is NOT advanced on correction: it records when this transaction first
        # became known-labelled, which is what point-in-time features must respect.
        await db.flush()
        return "corrected"

    db.add(FraudOutcome(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        transaction_id=transaction_id,
        alert_id=alert_id,
        classification=classification,
        source=source,
        notes=notes,
        created_at=known_at,
    ))
    await db.flush()
    return "created"


async def record_alert_disposition(
    db,
    *,
    tenant_id,
    alert_id,
    disposition: str,
    disposed_by: str,
    notes: str | None = None,
) -> Dict[str, Any]:
    """An analyst's verdict on an alert, and the label that follows from it."""
    disposition = str(disposition or "").upper()
    if disposition not in DISPOSITION_TO_LABEL:
        raise ValueError(f"disposition must be one of {sorted(DISPOSITION_TO_LABEL)}")

    alert = (await db.execute(
        select(FraudAlert).where(FraudAlert.tenant_id == tenant_id, FraudAlert.id == alert_id)
    )).scalars().first()
    if alert is None:
        raise LookupError("alert not found")

    now = datetime.now(timezone.utc)
    alert.disposition = disposition
    alert.disposed_by = disposed_by
    alert.disposed_at = now
    alert.disposition_notes = notes
    alert.status = "CLOSED" if DISPOSITION_TO_LABEL[disposition] else "OPEN"
    await db.flush()

    label = DISPOSITION_TO_LABEL[disposition]
    outcome = "no_label"
    if label:
        outcome = await _upsert_outcome(
            db, tenant_id=tenant_id, transaction_id=alert.transaction_id,
            classification=label, source="analyst_review", known_at=now,
            alert_id=alert.id, notes=notes,
        )
    return {"alert_id": str(alert.id), "disposition": disposition,
            "label": label, "outcome": outcome, "status": alert.status}


async def ingest_chargebacks(
    db, *, tenant_id, records: Iterable[Dict[str, Any]]
) -> Dict[str, Any]:
    """Ingest dispute/chargeback rulings — the authoritative label source.

    Each record needs the bank's own transaction reference, the ruling, and the date the
    ruling was received. That date becomes the label's known-at: a chargeback that lands 45
    days after the transaction must not look like it was available at authorisation.
    """
    created = corrected = unchanged = kept = skipped = 0
    unmatched: list[str] = []

    for rec in records:
        ext = str(rec.get("external_tx_id") or "").strip()
        if not ext:
            skipped += 1
            continue
        ruling = str(rec.get("ruling") or "CONFIRMED_FRAUD").upper()
        if ruling not in ("CONFIRMED_FRAUD", "CONFIRMED_LEGIT", "FALSE_POSITIVE"):
            skipped += 1
            continue
        received = rec.get("received_at")
        if isinstance(received, str):
            received = datetime.fromisoformat(received.replace("Z", "+00:00"))
        known_at = received or datetime.now(timezone.utc)

        tx = (await db.execute(
            select(Transaction).where(
                Transaction.tenant_id == tenant_id, Transaction.external_tx_id == ext
            )
        )).scalars().first()
        if tx is None:
            unmatched.append(ext)
            continue

        r = await _upsert_outcome(
            db, tenant_id=tenant_id, transaction_id=tx.id, classification=ruling,
            source="chargeback", known_at=known_at,
            notes=str(rec.get("reason") or "")[:500] or None,
        )
        created += r == "created"
        corrected += r == "corrected"
        unchanged += r == "unchanged"
        kept += r == "kept_existing"

    return {"created": created, "corrected": corrected, "unchanged": unchanged,
            "kept_existing": kept, "skipped": skipped,
            "unmatched": len(unmatched), "unmatched_refs": unmatched[:20]}


async def record_customer_report(
    db, *, tenant_id, transaction_id, reported_by: str | None = None, notes: str | None = None
) -> Dict[str, Any]:
    """A customer says they do not recognise a transaction.

    Opens a case rather than writing a label. Customers misremember subscriptions and family
    spending, so training on unverified reports would teach the model to predict complaints
    rather than fraud. It becomes a label only when an analyst or a chargeback confirms it.
    """
    alert = FraudAlert(
        id=uuid.uuid4(), tenant_id=tenant_id, transaction_id=transaction_id,
        alert_type="CUSTOMER_REPORTED", severity="HIGH", status="OPEN",
        disposition="SUSPECTED_FRAUD", disposed_by=reported_by or "customer",
        disposed_at=datetime.now(timezone.utc), disposition_notes=notes,
    )
    db.add(alert)
    await db.flush()
    return {"alert_id": str(alert.id), "status": "OPEN", "label": None}


async def label_health(db, *, tenant_id=None) -> Dict[str, Any]:
    """Is the loop actually turning? The numbers a fraud manager checks weekly.

    Label latency is the one that bites: if verdicts arrive 60 days late, a model retrained
    today is learning from a fraud pattern two months stale, and no amount of model quality
    compensates.
    """
    where = "where o.tenant_id = :tid" if tenant_id else ""
    params = {"tid": tenant_id} if tenant_id else {}

    by_source = (await db.execute(text(f"""
        select coalesce(o.source, '(none)') as source, count(*) as n,
               percentile_cont(0.5) within group (
                   order by extract(epoch from (o.created_at - t.tx_timestamp)) / 86400) as median_lag_days
        from fraud_outcomes o join transactions t on t.id = o.transaction_id
        {where}
        group by 1 order by 2 desc"""), params)).all()

    alerts = (await db.execute(text(f"""
        select count(*) as total,
               count(*) filter (where disposition is not null) as dispositioned,
               count(*) filter (where status = 'OPEN') as open
        from fraud_alerts {'where tenant_id = :tid' if tenant_id else ''}"""), params)).first()

    human = sum(n for s, n, _ in by_source if s in ("analyst_review", "chargeback"))
    total = sum(n for _, n, _ in by_source)
    return {
        "by_source": [{"source": s, "n": int(n),
                       "median_lag_days": round(float(l), 1) if l is not None else None}
                      for s, n, l in by_source],
        "labels_total": int(total),
        "labels_from_humans_or_network": int(human),
        "human_label_share": round(human / total, 4) if total else 0.0,
        "alerts_total": int(alerts[0] or 0),
        "alerts_dispositioned": int(alerts[1] or 0),
        "alerts_open": int(alerts[2] or 0),
        "disposition_rate": round((alerts[1] or 0) / alerts[0], 4) if alerts[0] else 0.0,
    }
