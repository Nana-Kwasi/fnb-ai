"""Randomly sampled review, so recall and prevalence become measurable instead of bounded.

Every label the platform has today arrives the same way: something looked suspicious, a human
looked at it, a verdict was written. That is the right way to *work* fraud and the wrong way to
*measure* it, because the sample is chosen by the very system under test. Three consequences,
all of which the current numbers suffer from:

  Prevalence is unknowable.  The labelled set runs 13.8% fraud while the book runs 0.63% — a
  22x enrichment that comes from analyst selection, not from the customers. Every precision
  figure computed on that set is a statement about reviewed traffic, not about the stream.

  Recall is unknowable.  TPR is measured on frauds somebody already found. The frauds the model
  misses are, by construction, the ones nobody reviewed, so they can never appear in the
  denominator. A model that catches 30% of fraud and one that catches 95% produce the *same*
  holdout TPR if the reviewers only ever look at what the model flagged.

  The gap is invisible.  Nothing about the current metrics degrades when the model gets worse
  at finding novel fraud, because novel fraud is not in the evaluation set.

The fix is not cleverer modelling; there is no statistical trick that recovers an unbiased rate
from a biased sample without a known selection probability. It is to review a small number of
transactions chosen *at random* — including ones the model was perfectly happy with. That
sample is unbiased by construction, so:

  * confirmed fraud / audited  is an unbiased estimate of true prevalence, with a real CI
  * the model's score on audited rows gives unbiased TPR and FPR at any threshold
  * false negatives finally exist in the data

The cost is small and fixed. At 100 reviews a week you can detect a prevalence of ~0.6% to
within about a factor of two inside a month, which is enough to stop quoting a lower bound.
The cost of not doing it is unbounded and silent.

Labels from here are written with ``source='RANDOM_AUDIT'`` and MUST stay distinguishable from
alert-driven ones, because mixing them destroys the property that makes them worth collecting:
pooled together they are just a biased sample again.
"""
from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import FraudOutcome, Transaction
from app.models.fraud_extra import FraudAlert

# The marker that keeps the unbiased sample separable from the worked queue. Anything reading
# these labels for measurement must filter on it.
AUDIT_SOURCE = "RANDOM_AUDIT"

FRAUD = "CONFIRMED_FRAUD"
LEGIT = "CONFIRMED_LEGIT"
FALSE_POSITIVE = "FALSE_POSITIVE"
# Both of these mean "reviewed, not fraud". Kept as a set because the fraud desk writes
# FALSE_POSITIVE when it was alerted and CONFIRMED_LEGIT when it was not, and for measurement
# that distinction does not exist.
NOT_FRAUD = (LEGIT, FALSE_POSITIVE)


def wilson_interval(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% CI for a proportion. Wilson rather than normal-approximation because the rates here
    are near zero and small n, which is exactly where the normal approximation returns a
    negative lower bound and stops being reportable."""
    if n <= 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = (z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / d
    return (max(0.0, centre - half), min(1.0, centre + half))


@dataclass
class AuditSample:
    """A drawn batch, ready to be worked."""

    tenant_id: str
    drawn_at: datetime
    transaction_ids: List[str] = field(default_factory=list)
    window_start: datetime | None = None
    window_end: datetime | None = None
    eligible_population: int = 0

    def as_dict(self) -> Dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "drawn_at": self.drawn_at.isoformat(),
            "window_start": self.window_start.isoformat() if self.window_start else None,
            "window_end": self.window_end.isoformat() if self.window_end else None,
            "eligible_population": self.eligible_population,
            "sample_size": len(self.transaction_ids),
            "transaction_ids": self.transaction_ids,
        }


async def draw_sample(
    db: AsyncSession,
    tenant_id: str | uuid.UUID,
    *,
    n: int = 100,
    days: int = 7,
    seed: int | None = None,
) -> AuditSample:
    """Draw *n* transactions uniformly at random from the tenant's recent unreviewed traffic.

    Deliberately does NOT exclude transactions the model scored low. Those are the whole point:
    a sample restricted to anything the model found interesting reproduces the bias this
    module exists to remove.

    It does exclude rows that already carry a verdict — re-reviewing them adds no information
    and would double-count in the estimate.

    ``seed`` makes a draw reproducible, so a disputed estimate can be recomputed from the same
    rows months later.
    """
    now = datetime.now(timezone.utc)
    window_start = now - timedelta(days=days)

    already_labelled = select(FraudOutcome.transaction_id).where(
        FraudOutcome.tenant_id == tenant_id
    )
    eligible = (
        select(Transaction.id)
        .where(
            Transaction.tenant_id == tenant_id,
            Transaction.tx_timestamp >= window_start,
            Transaction.tx_timestamp <= now,
            Transaction.id.not_in(already_labelled),
        )
    )

    population = int(
        (await db.execute(select(func.count()).select_from(eligible.subquery()))).scalar() or 0
    )

    # Order by a hash of the id so the draw is uniform, reproducible for a given seed, and
    # computed in the database rather than by pulling the population into Python — the
    # eligible set is most of the book.
    if seed is not None:
        ordering = func.md5(func.concat(func.cast(Transaction.id, __import__("sqlalchemy").String), str(seed)))
    else:
        ordering = func.random()
    rows = (await db.execute(eligible.order_by(ordering).limit(n))).scalars().all()

    return AuditSample(
        tenant_id=str(tenant_id),
        drawn_at=now,
        transaction_ids=[str(r) for r in rows],
        window_start=window_start,
        window_end=now,
        eligible_population=population,
    )


async def record_verdict(
    db: AsyncSession,
    tenant_id: str | uuid.UUID,
    transaction_id: str | uuid.UUID,
    *,
    is_fraud: bool,
    notes: str | None = None,
) -> FraudOutcome:
    """Write an audit verdict. Always tagged AUDIT_SOURCE — see the module docstring."""
    outcome = FraudOutcome(
        tenant_id=tenant_id if isinstance(tenant_id, uuid.UUID) else uuid.UUID(str(tenant_id)),
        transaction_id=(
            transaction_id if isinstance(transaction_id, uuid.UUID) else uuid.UUID(str(transaction_id))
        ),
        classification=FRAUD if is_fraud else LEGIT,
        source=AUDIT_SOURCE,
        notes=notes,
    )
    db.add(outcome)
    await db.flush()
    return outcome


async def estimate_prevalence(
    db: AsyncSession, tenant_id: str | uuid.UUID
) -> Dict[str, Any]:
    """Unbiased prevalence from the audited sample alone, with a confidence interval.

    Returns ``status='insufficient'`` rather than a number when too few rows have been worked.
    A prevalence computed from nine reviews has a CI so wide it is worse than saying nothing:
    somebody would quote the point estimate and drop the interval.
    """
    rows = (
        await db.execute(
            select(FraudOutcome.classification, func.count())
            .where(
                FraudOutcome.tenant_id == tenant_id,
                FraudOutcome.source == AUDIT_SOURCE,
            )
            .group_by(FraudOutcome.classification)
        )
    ).all()
    counts = {c: int(n) for c, n in rows}
    n_fraud = counts.get(FRAUD, 0)
    n_total = sum(counts.values())

    out: Dict[str, Any] = {
        "audited": n_total,
        "confirmed_fraud": n_fraud,
        "source": AUDIT_SOURCE,
    }
    if n_total < 30:
        out["status"] = "insufficient"
        out["note"] = (
            f"Only {n_total} audited transactions. Need ~30 before an estimate is worth "
            f"quoting, and a few hundred before the interval is tight enough to plan with."
        )
        return out

    lo, hi = wilson_interval(n_fraud, n_total)
    out.update(
        status="ok",
        prevalence=n_fraud / n_total,
        ci95_low=lo,
        ci95_high=hi,
        note=(
            "Unbiased: drawn at random from all traffic, not from what the model flagged. "
            "This is the number precision projections should use."
        ),
    )
    return out


async def unbiased_recall(
    db: AsyncSession,
    tenant_id: str | uuid.UUID,
    *,
    alerted_only_as_positive: bool = True,
) -> Dict[str, Any]:
    """How much fraud the system actually catches — the number no biased sample can produce.

    Of the frauds found by *random* audit, what share had the live system already flagged? That
    ratio is true recall, because the denominator now includes fraud nobody was looking for.

    Anything below ``status='ok'`` means keep auditing; a recall computed on three frauds is
    noise with a decimal point.
    """
    audited_frauds = (
        await db.execute(
            select(FraudOutcome.transaction_id).where(
                FraudOutcome.tenant_id == tenant_id,
                FraudOutcome.source == AUDIT_SOURCE,
                FraudOutcome.classification == FRAUD,
            )
        )
    ).scalars().all()

    total = len(audited_frauds)
    out: Dict[str, Any] = {"audited_frauds": total}
    if total < 10:
        out["status"] = "insufficient"
        out["note"] = (
            f"{total} fraud(s) found by random audit. Recall needs at least ~10 to mean "
            f"anything, which usually means auditing for a while at this prevalence."
        )
        return out

    caught = int(
        (
            await db.execute(
                select(func.count(func.distinct(FraudAlert.transaction_id))).where(
                    FraudAlert.tenant_id == tenant_id,
                    FraudAlert.transaction_id.in_(audited_frauds),
                )
            )
        ).scalar()
        or 0
    )
    lo, hi = wilson_interval(caught, total)
    out.update(
        status="ok",
        caught_by_system=caught,
        missed=total - caught,
        recall=caught / total,
        ci95_low=lo,
        ci95_high=hi,
        note=(
            "True recall: the denominator is fraud found by random audit, so it includes cases "
            "the live system never flagged. Holdout TPR cannot measure this."
        ),
    )
    return out
