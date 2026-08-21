"""Give existing customers cards, so the care assistant's block/unblock flow has something to act on.

A bank registers its real cards through ``POST /api/v1/admin/tenants/{id}/cards``. This
script is the local equivalent for data that is already in the database from seeding or a
training import, where no card file exists to sync.

Usage (from backend/):
  python scripts/seed_customer_cards.py --tenant <tenant_uuid>
  python scripts/seed_customer_cards.py --tenant <tenant_uuid> --customer CUST00190
  python scripts/seed_customer_cards.py --all-tenants --limit 50 --cards-per-customer 2

Idempotent: card references are derived from the customer id, so re-running tops up
missing cards instead of issuing duplicates.
"""
import argparse
import asyncio
import hashlib
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

# Cross-tenant seeding, same as the training importer: the app role is NOBYPASSRLS and has
# no per-row tenant context here, so RLS (migration 023/033) would reject the writes.
from app.database import AsyncAdminSessionLocal
from app.models import Customer, CustomerCard, TenantBank

BRANDS = ("VISA", "MASTERCARD")
TYPES = ("DEBIT", "CREDIT")
LABELS = ("Everyday debit", "Credit card", "Travel card")


def _deterministic(customer_id: uuid.UUID, slot: int) -> tuple[str, str, str, str, str]:
    """Stable card attributes for a (customer, slot) pair.

    Derived from a hash rather than randomly generated so a second run produces the same
    cards and the idempotency check actually holds.
    """
    h = hashlib.sha256(f"{customer_id}:{slot}".encode()).hexdigest()
    last4 = str(int(h[:8], 16) % 10000).zfill(4)
    brand = BRANDS[int(h[8:10], 16) % len(BRANDS)]
    card_type = TYPES[slot % len(TYPES)]
    label = LABELS[slot % len(LABELS)]
    external_card_id = f"card-{str(customer_id)[:8]}-{slot + 1}"
    return external_card_id, last4, brand, card_type, label


async def seed(
    *,
    tenant_ids: list[uuid.UUID] | None,
    customer_external_id: str | None,
    limit: int,
    cards_per_customer: int,
) -> None:
    async with AsyncAdminSessionLocal() as session:
        if tenant_ids:
            tenants = tenant_ids
        else:
            rows = await session.execute(select(TenantBank.id))
            tenants = [r[0] for r in rows.all()]
        if not tenants:
            print("No tenants found.")
            return

        total_created = 0
        for tenant_id in tenants:
            stmt = select(Customer).where(Customer.tenant_id == tenant_id)
            if customer_external_id:
                stmt = stmt.where(Customer.external_id == customer_external_id)
            stmt = stmt.order_by(Customer.created_at.asc()).limit(limit)
            customers = list((await session.execute(stmt)).scalars().all())
            if not customers:
                print(f"{tenant_id}: no matching customers")
                continue

            existing_refs = set(
                (
                    await session.execute(
                        select(CustomerCard.external_card_id).where(CustomerCard.tenant_id == tenant_id)
                    )
                )
                .scalars()
                .all()
            )

            created = 0
            for customer in customers:
                for slot in range(cards_per_customer):
                    ref, last4, brand, card_type, label = _deterministic(customer.id, slot)
                    if ref in existing_refs:
                        continue
                    session.add(
                        CustomerCard(
                            tenant_id=tenant_id,
                            customer_id=customer.id,
                            external_card_id=ref,
                            last4=last4,
                            brand=brand,
                            card_type=card_type,
                            label=label,
                            status="ACTIVE",
                            status_actor="issuer",
                            status_changed_at=datetime.now(timezone.utc),
                        )
                    )
                    existing_refs.add(ref)
                    created += 1
            await session.commit()
            total_created += created
            print(f"{tenant_id}: {created} card(s) created for {len(customers)} customer(s)")
        print(f"Done. {total_created} card(s) created in total.")


def main() -> None:
    p = argparse.ArgumentParser(description="Seed customer cards for the care assistant")
    p.add_argument("--tenant", action="append", default=[], help="Tenant UUID (repeatable)")
    p.add_argument("--all-tenants", action="store_true", help="Seed every tenant")
    p.add_argument("--customer", default=None, help="Only this customer external_id")
    p.add_argument("--limit", type=int, default=200, help="Max customers per tenant")
    p.add_argument("--cards-per-customer", type=int, default=2, help="Cards to issue per customer")
    args = p.parse_args()

    if not args.tenant and not args.all_tenants:
        p.error("pass --tenant <uuid> (repeatable) or --all-tenants")
    try:
        tenant_ids = [uuid.UUID(t) for t in args.tenant] or None
    except ValueError as exc:
        p.error(f"invalid tenant uuid: {exc}")
        return

    asyncio.run(
        seed(
            tenant_ids=None if args.all_tenants else tenant_ids,
            customer_external_id=args.customer,
            limit=max(1, args.limit),
            cards_per_customer=max(1, min(args.cards_per_customer, 4)),
        )
    )


if __name__ == "__main__":
    main()
