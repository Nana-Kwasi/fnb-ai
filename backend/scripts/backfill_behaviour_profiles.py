"""Build each customer's behaviour profile from their own transactions.

``customer_behaviour_profile`` holds what "normal" looks like for a customer: their average and
largest payment, where and on what device they usually transact, and how often. The care
assistant reads it to answer comparison questions — "was that a big payment for me?" — and it is
also the natural home for the per-customer baselines the fraud side compares against.

Nothing was writing it. Every row was absent, so the assistant could only answer "I can't say if
that was a big payment for you", which is honest and useless when the figures are sitting in the
transactions table one aggregate away.

These are therefore COMPUTED, never invented. A fabricated average would make the assistant
compare a real payment against a made-up baseline and state the conclusion as fact — worse than
declining. Every value here is an aggregate over rows that already exist, so it can be recomputed
and checked at any time.

Usage (from backend/):
  python scripts/backfill_behaviour_profiles.py --all-tenants
  python scripts/backfill_behaviour_profiles.py --tenant <tenant_uuid>
  python scripts/backfill_behaviour_profiles.py --tenant <uuid> --customer acc-06704577
  python scripts/backfill_behaviour_profiles.py --all-tenants --dry-run

Idempotent: an existing row is updated in place, so re-running after new transactions land
refreshes the baseline rather than duplicating it.
"""
import argparse
import asyncio
import os
import sys
from pathlib import Path

from sqlalchemy import func, select

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

# Cross-tenant backfill, same reasoning as seed_customer_cards: the app role is NOBYPASSRLS and
# has no per-row tenant context here, so RLS would reject these writes.
from app.database import AsyncAdminSessionLocal  # noqa: E402
from app.models import Customer, CustomerBehaviourProfile, TenantBank, Transaction  # noqa: E402

# A baseline computed from one or two payments is not a baseline — it is that payment. Below this
# the row is left absent so the assistant keeps saying it cannot compare, which is true.
MIN_TRANSACTIONS = 5


async def _mode(db, tenant_id, customer_id, column):
    """The most frequent non-null value of ``column`` for this customer, or None.

    "Usual" means most common, not most recent: one trip abroad should not redefine where a
    customer normally transacts, which is exactly the mistake that would make a genuine foreign
    payment look normal and a normal domestic one look odd.
    """
    row = (
        await db.execute(
            select(column, func.count().label("n"))  # pylint: disable=not-callable
            .where(
                Transaction.tenant_id == tenant_id,
                Transaction.customer_id == customer_id,
                column.isnot(None),
            )
            .group_by(column)
            .order_by(func.count().desc())  # pylint: disable=not-callable
            .limit(1)
        )
    ).first()
    return row[0] if row else None


async def _profile_for(db, tenant_id, customer) -> dict | None:
    agg = (
        await db.execute(
            select(
                func.count(Transaction.id),  # pylint: disable=not-callable
                func.avg(Transaction.amount),
                func.max(Transaction.amount),
                func.min(Transaction.tx_timestamp),
                func.max(Transaction.tx_timestamp),
            ).where(
                Transaction.tenant_id == tenant_id,
                Transaction.customer_id == customer.id,
            )
        )
    ).first()
    count, avg_amount, max_amount, first_ts, last_ts = agg
    count = int(count or 0)
    if count < MIN_TRANSACTIONS:
        return None

    # Frequency over the period the customer has actually been transacting, not over their tenure:
    # an account dormant for a year and busy for a week is a busy account, and dividing by the
    # tenure would describe it as almost inactive.
    #
    # Left NULL when the history is shorter than a week. Extrapolating a weekly rate from a
    # narrower window multiplies up: seeded data landing inside one day produced "12,761
    # transactions per week", and a baseline like that is not merely wrong, it is a number the
    # fraud side would compare real velocity against.
    per_7d = None
    if first_ts and last_ts:
        span_days = (last_ts - first_ts).total_seconds() / 86400.0
        if span_days >= 7.0:
            per_7d = round(count / span_days * 7.0, 2)

    # Median and inter-quartile range, computed in the database. These are the figures a
    # comparison should actually use: a customer with one 20,000 outlier has an average and a max
    # that describe the outlier rather than their habits, and the outlier is exactly the row a
    # fraud question is about. The median says what a typical payment is; the IQR says how much
    # variation is normal, so "unusual" can mean something other than "above average".
    quartiles = (
        await db.execute(
            select(
                func.percentile_cont(0.5).within_group(Transaction.amount),
                func.percentile_cont(0.25).within_group(Transaction.amount),
                func.percentile_cont(0.75).within_group(Transaction.amount),
            ).where(
                Transaction.tenant_id == tenant_id,
                Transaction.customer_id == customer.id,
            )
        )
    ).first()
    median_amount = iqr = None
    if quartiles and quartiles[0] is not None:
        median_amount = round(float(quartiles[0]), 2)
        if quartiles[1] is not None and quartiles[2] is not None:
            iqr = round(float(quartiles[2]) - float(quartiles[1]), 2)

    return {
        "avg_transaction": round(float(avg_amount), 2) if avg_amount is not None else None,
        "max_transaction": round(float(max_amount), 2) if max_amount is not None else None,
        "median_transaction": median_amount,
        "iqr_transaction": iqr,
        "usual_location_country": await _mode(db, tenant_id, customer.id, Transaction.location_country),
        "usual_device_id": await _mode(db, tenant_id, customer.id, Transaction.device_id),
        "transaction_frequency_7d": per_7d,
        "_count": count,
    }


async def run(tenant_ids: list[str] | None, customer_ext: str | None, limit: int | None, dry_run: bool):
    written = skipped = thin = 0
    async with AsyncAdminSessionLocal() as db:
        banks = list((await db.execute(select(TenantBank))).scalars().all())
        if tenant_ids:
            wanted = {t.lower() for t in tenant_ids}
            banks = [b for b in banks if str(b.id).lower() in wanted]
        if not banks:
            print("No matching tenants.")
            return

        for bank in banks:
            q = select(Customer).where(Customer.tenant_id == bank.id)
            if customer_ext:
                q = q.where(Customer.external_id == customer_ext)
            if limit:
                q = q.limit(limit)
            customers = list((await db.execute(q)).scalars().all())
            print(f"\n{bank.name} ({bank.id}) — {len(customers)} customer(s)")

            for customer in customers:
                stats = await _profile_for(db, bank.id, customer)
                if stats is None:
                    thin += 1
                    continue
                count = stats.pop("_count")
                existing = (
                    await db.execute(
                        select(CustomerBehaviourProfile).where(
                            CustomerBehaviourProfile.tenant_id == bank.id,
                            CustomerBehaviourProfile.customer_id == customer.id,
                        )
                    )
                ).scalars().first()

                if dry_run:
                    print(
                        f"  [dry-run] {customer.external_id}: n={count} "
                        f"avg={stats['avg_transaction']} median={stats['median_transaction']} "
                        f"max={stats['max_transaction']} iqr={stats['iqr_transaction']} "
                        f"country={stats['usual_location_country']} per7d={stats['transaction_frequency_7d']}"
                    )
                    skipped += 1
                    continue

                if existing is None:
                    db.add(
                        CustomerBehaviourProfile(
                            tenant_id=bank.id, customer_id=customer.id, **stats
                        )
                    )
                else:
                    for key, value in stats.items():
                        setattr(existing, key, value)
                written += 1
                print(
                    f"  {customer.external_id}: n={count} avg={stats['avg_transaction']} "
                    f"median={stats['median_transaction']} max={stats['max_transaction']} "
                    f"iqr={stats['iqr_transaction']} country={stats['usual_location_country']} "
                    f"per7d={stats['transaction_frequency_7d']}"
                )

        if not dry_run:
            await db.commit()

    print(
        f"\nDone. {written} profile(s) written, {skipped} previewed, "
        f"{thin} skipped for fewer than {MIN_TRANSACTIONS} transactions."
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--tenant", action="append", help="Tenant UUID (repeatable)")
    g.add_argument("--all-tenants", action="store_true")
    ap.add_argument("--customer", help="Only this customer's external id")
    ap.add_argument("--limit", type=int, help="Max customers per tenant")
    ap.add_argument("--dry-run", action="store_true", help="Print what would be written")
    args = ap.parse_args()
    asyncio.run(
        run(
            None if args.all_tenants else args.tenant,
            args.customer,
            args.limit,
            args.dry_run,
        )
    )


if __name__ == "__main__":
    main()
