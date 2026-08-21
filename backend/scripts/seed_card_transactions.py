"""Seed card-rail transactions so merchant and category search can be demonstrated.

Why this exists, and what it is honest about:

The platform's own demo app only does account-to-account transfers, which have no merchant and
no category — no bank in the world can tell you a transfer was "for fuel". Category data
arrives on the **card rails**: the merchant's acquiring bank assigns an MCC (ISO 18245) and the
card network passes it in every authorisation. So to demonstrate "how much did I spend on
fuel", there has to be card data.

This writes exactly what a real card feed would deliver — merchant name, merchant id, MCC and
the category derived from it — through the same `resolve_category` path the live ingest uses.
Nothing here is a shortcut the real integration would not take: when a bank connects, the same
rows arrive from `POST /fraud/score` with `mcc` and `merchant_name`, and the assistant queries
them identically.

Usage (from backend/):
  python scripts/seed_card_transactions.py --tenant <uuid> --customer acc-06704577
  python scripts/seed_card_transactions.py --tenant <uuid> --all-customers --limit 20
  python scripts/seed_card_transactions.py --tenant <uuid> --customer acc-06704577 --clear
"""
import argparse
import asyncio
import hashlib
import os
import random
import sys
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from sqlalchemy import delete, select

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

from app.database import AsyncAdminSessionLocal  # noqa: E402
from app.models import Customer, TenantBank, Transaction  # noqa: E402
from app.services.mcc import resolve_category  # noqa: E402

# Merchants a Ghanaian retail customer would actually see, with the MCC their acquirer would
# assign. (name, merchant_id, mcc, typical_min, typical_max, weight)
MERCHANTS = [
    ("MTN GHANA",             "MTN-MOMO-0244",  "4814", 5, 120, 14),
    ("VODAFONE GHANA",        "VODA-GH-0201",   "4814", 5, 100, 5),
    ("SHELL GHANA",           "SHELL-ACC-11",   "5541", 80, 600, 10),
    ("GOIL FILLING STATION",  "GOIL-SPIN-04",   "5541", 60, 500, 8),
    ("TOTAL ENERGIES",        "TOTAL-GH-22",    "5541", 90, 550, 6),
    ("SHOPRITE ACCRA MALL",   "SHOPRITE-AM",    "5411", 40, 900, 12),
    ("MELCOM PLUS",           "MELCOM-017",     "5311", 30, 700, 7),
    ("MAXMART",               "MAXMART-EL",     "5411", 25, 450, 6),
    ("KFC OSU",               "KFC-OSU-02",     "5814", 30, 220, 8),
    ("PAPAYE FAST FOODS",     "PAPAYE-OSU",     "5814", 25, 180, 6),
    ("ECG PREPAID",           "ECG-PREPAID",    "4900", 50, 400, 9),
    ("GHANA WATER",           "GWCL-BILL",      "4900", 30, 250, 4),
    ("UBER TRIP",             "UBER-GH",        "4121", 15, 150, 9),
    ("BOLT GHANA",            "BOLT-GH",        "4121", 12, 130, 7),
    ("NETFLIX",               "NETFLIX-COM",    "7841", 60, 90, 4),
    ("SPOTIFY",               "SPOTIFY-AB",     "7841", 25, 40, 3),
    ("ACCRA MALL PHARMACY",   "PHARM-AM-3",     "5912", 20, 300, 5),
    ("UNIVERSITY OF GHANA",   "UG-FEES",        "8220", 500, 3000, 2),
    ("ATM WITHDRAWAL",        "ATM-GCB-014",    "6011", 50, 800, 10),
    ("JUMIA GHANA",           "JUMIA-GH",       "5311", 40, 1200, 6),
    ("COMPU GHANA",           "COMPU-ACC",      "5732", 200, 4000, 3),
    ("WOODIN",                "WOODIN-AM",      "5651", 80, 900, 4),
]

CHANNELS = ["POS", "WEB", "MOBILE_APP", "ATM"]


def _rng_for(customer_id: uuid.UUID, salt: str = "") -> random.Random:
    """Deterministic per-customer randomness, so re-running produces the same history."""
    seed = int(hashlib.sha256(f"{customer_id}:{salt}".encode()).hexdigest()[:12], 16)
    return random.Random(seed)


async def seed_for_customer(
    session, bank: TenantBank, customer: Customer, *, days: int, per_day: float, currency: str
) -> int:
    rng = _rng_for(customer.id)
    now = datetime.now(timezone.utc)
    weights = [m[5] for m in MERCHANTS]
    created = 0

    for day_offset in range(days):
        # Poisson-ish daily count so the history has quiet and busy days rather than a flat rate.
        n = rng.choices([0, 1, 2, 3, 4], weights=[18, 34, 26, 15, 7])[0]
        n = max(0, round(n * per_day))
        for _ in range(n):
            name, mid, mcc, lo, hi, _w = rng.choices(MERCHANTS, weights=weights)[0]
            amount = round(rng.uniform(lo, hi), 2)
            ts = now - timedelta(
                days=day_offset, hours=rng.randint(6, 22), minutes=rng.randint(0, 59)
            )
            channel = "ATM" if mcc == "6011" else rng.choice(CHANNELS)
            ext = f"card-{customer.external_id[-6:]}-{day_offset:03d}-{created:04d}"
            session.add(
                Transaction(
                    tenant_id=bank.id,
                    customer_id=customer.id,
                    external_tx_id=ext,
                    amount=Decimal(str(amount)),
                    currency=currency,
                    # Exactly what the live ingest does with a real card feed.
                    merchant_category=resolve_category(mcc=mcc),
                    merchant_name=name,
                    merchant_id=mid,
                    channel=channel,
                    location_country="GH",
                    tx_timestamp=ts,
                    status="COMPLETED",
                )
            )
            created += 1
    await session.flush()
    return created


async def main(tenant: str, customer_ext: str | None, all_customers: bool,
               limit: int, days: int, per_day: float, currency: str, clear: bool) -> None:
    tid = uuid.UUID(tenant)
    async with AsyncAdminSessionLocal() as session:
        bank = (await session.execute(select(TenantBank).where(TenantBank.id == tid))).scalar_one_or_none()
        if bank is None:
            raise SystemExit(f"tenant {tenant} not found")

        stmt = select(Customer).where(Customer.tenant_id == tid)
        if customer_ext:
            stmt = stmt.where(Customer.external_id == customer_ext)
        stmt = stmt.order_by(Customer.created_at.asc()).limit(limit if all_customers else 1)
        customers = list((await session.execute(stmt)).scalars().all())
        if not customers:
            raise SystemExit("no matching customers")

        if clear:
            n = await session.execute(
                delete(Transaction).where(
                    Transaction.tenant_id == tid,
                    Transaction.customer_id.in_([c.id for c in customers]),
                    Transaction.external_tx_id.like("card-%"),
                )
            )
            print(f"cleared {n.rowcount} previously seeded card transactions")

        total = 0
        for c in customers:
            made = await seed_for_customer(
                session, bank, c, days=days, per_day=per_day, currency=currency
            )
            total += made
            print(f"  {c.external_id}: {made} card transactions")
        await session.commit()
        print(f"\nDone. {total} card transactions across {len(customers)} customer(s).")
        print("Categories derived from MCC exactly as a live card feed would deliver them.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Seed card-rail transactions with MCC categories")
    p.add_argument("--tenant", required=True)
    p.add_argument("--customer")
    p.add_argument("--all-customers", action="store_true")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--days", type=int, default=180, help="how far back to generate")
    p.add_argument("--per-day", type=float, default=1.0, help="multiplier on daily volume")
    p.add_argument("--currency", default="GHS")
    p.add_argument("--clear", action="store_true", help="remove previously seeded card-* rows first")
    a = p.parse_args()
    if not a.customer and not a.all_customers:
        p.error("pass --customer <external_id> or --all-customers")
    asyncio.run(main(a.tenant, a.customer, a.all_customers, a.limit, a.days,
                     a.per_day, a.currency, a.clear))
