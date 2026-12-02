"""
Import fraud training CSV(s) into the database (transactions + fraud_outcomes, ensure tenant + customers exist).
Then you can run the fraud trainer (FRAUD_TRAIN_MODE=real).

Usage (from repo root or backend):
  cd backend && python scripts/import_fraud_training_csv.py
  cd backend && python scripts/import_fraud_training_csv.py --files app/ml/data/fraud_training_transactions_20k.csv

Reads CSVs from backend/app/ml/data/ by default: fraud_training_transactions.csv,
fraud_training_transactions_20000.csv, fraud_training_transactions_20k.csv.
"""
import asyncio
import csv
import hashlib
import os
import sys
import uuid
from datetime import datetime
from pathlib import Path

from decimal import Decimal
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

# Training import is a cross-tenant admin operation: it inserts customers/transactions
# for whatever tenant a row names. It must use the admin (superuser) session, which
# bypasses row-level security — the app role is NOBYPASSRLS and, without a per-row
# tenant context, RLS (migration 023) rejects the inserts.
from app.database import AsyncAdminSessionLocal as AsyncSessionLocal
from app.models import TenantBank, Customer, Transaction, FraudOutcome

DATA_DIR = BACKEND / "app" / "ml" / "data"
DEFAULT_FILES = [
    "fraud_training_transactions.csv",
    "fraud_training_transactions_20000.csv",
    "fraud_training_transactions_20k.csv",
]

# Namespace for deriving a stable internal customer UUID from a bank's own account
# identifier. Real cores number accounts "CUST00190", "0123456789", "ACC-77/2" — not
# UUIDs — so an upload's account_id is treated as an EXTERNAL id and mapped to a
# deterministic uuid5. Deterministic (not uuid4) so re-importing the same file, or a
# later file naming the same account, resolves to the same customer row instead of
# fragmenting one customer's history across many ids (which would silently destroy
# the velocity/device/graph features the fraud model depends on).
CUSTOMER_NS = uuid.UUID("6f9d9c2e-3d4b-5a1f-8c7e-2b0a1d4f6e83")


def _training_tenant_hash(tenant_id: uuid.UUID) -> str:
    return hashlib.sha256(f"training_tenant_{tenant_id}".encode()).hexdigest()


def derive_customer_id(tenant_id: uuid.UUID, raw: str) -> uuid.UUID:
    """Internal customer UUID for a raw upload identifier.

    A UUID is passed through unchanged (keeps existing UUID-keyed datasets and the
    seeded demo data working). Anything else is namespaced per tenant, so two banks
    that both use "CUST00190" never collide.
    """
    raw = (raw or "").strip()
    try:
        return uuid.UUID(raw)
    except (ValueError, AttributeError, TypeError):
        return uuid.uuid5(CUSTOMER_NS, f"{tenant_id}:{raw}")


def parse_ts(s: str) -> datetime:
    s = (s or "").strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return datetime.utcnow()


DEBIT_WORDS = {"debit", "dr", "d", "out", "outgoing", "withdrawal", "payment", "send"}
CREDIT_WORDS = {"credit", "cr", "c", "in", "incoming", "deposit", "receive", "received"}


def normalise_direction(raw: str | None) -> str | None:
    """Map whatever the extract calls it onto "debit"/"credit", or None.

    None is a real answer, not a failure: a feed that does not state direction must not be
    guessed at, because the assistant reports "money out" to customers off this column.
    """
    v = (raw or "").strip().lower()
    if v in DEBIT_WORDS:
        return "debit"
    if v in CREDIT_WORDS:
        return "credit"
    return None


def load_rows(file_paths: list[Path]) -> list[dict]:
    rows = []
    for fp in file_paths:
        if not fp.exists():
            print("Skip (not found):", fp)
            continue
        with open(fp, newline="", encoding="utf-8") as f:
            r = csv.DictReader(f)
            for row in r:
                if not row.get("external_tx_id") or not row.get("classification"):
                    continue
                rows.append(row)
        print("Loaded", len(rows), "rows from", fp.name, "so far")
    return rows


async def ensure_tenant(session: AsyncSession, tenant_id: uuid.UUID) -> None:
    r = await session.execute(select(TenantBank).where(TenantBank.id == tenant_id))
    if r.scalar_one_or_none():
        return
    session.add(
        TenantBank(
            id=tenant_id,
            name="Training Tenant",
            country_code="GH",
            api_key_hash=_training_tenant_hash(tenant_id),
            api_key_prefix="train01",
        )
    )
    await session.flush()
    print("Created tenant", tenant_id)


async def ensure_customer(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    customer_id: uuid.UUID,
    external_id: str,
) -> uuid.UUID:
    """Return the id of the customer row for this account, creating it if needed.

    If the bank's account identifier already exists for this tenant under a different
    internal id (e.g. onboarded through the live API before any training import), that
    existing row wins — the import must not create a second customer for one account.
    """
    r = await session.execute(
        select(Customer).where(Customer.id == customer_id, Customer.tenant_id == tenant_id)
    )
    if r.scalar_one_or_none():
        return customer_id

    r = await session.execute(
        select(Customer).where(
            Customer.tenant_id == tenant_id, Customer.external_id == external_id
        )
    )
    existing = r.scalars().first()
    if existing:
        return existing.id

    session.add(
        Customer(
            id=customer_id,
            tenant_id=tenant_id,
            external_id=external_id,
            risk_score=0.0,
        )
    )
    await session.flush()
    return customer_id


async def run_import(
    session: AsyncSession, rows: list[dict], tenant_override: uuid.UUID | None = None
) -> None:
    rows_sorted = sorted(rows, key=lambda r: parse_ts(r.get("tx_timestamp", "")))
    seen_tenant = set()
    customer_ids: dict[tuple[uuid.UUID, str], uuid.UUID] = {}
    existing_tx: set[tuple[uuid.UUID, str]] = set()
    imported = 0
    skipped_existing = 0
    for i, row in enumerate(rows_sorted):
        # --tenant wins over the column. The tenant_id baked into these sample files names a
        # tenant that does not exist in any real deployment (550e8400-...), because the
        # upload API takes the tenant from the caller's key rather than from the file. Without
        # an override the script can only import files that were exported from this same
        # database, which is the opposite of what a sample file is for.
        if tenant_override is not None:
            tenant_id = tenant_override
        else:
            raw_tenant = (row.get("tenant_id") or "").strip()
            try:
                tenant_id = uuid.UUID(raw_tenant)
            except ValueError:
                # tenant_id is stamped by the upload pipeline, so a bad one means a
                # misconfigured trigger rather than bad customer data — fail loudly.
                print(f"Row {i + 1}: tenant_id is not a UUID ({raw_tenant!r}); aborting.")
                sys.exit(1)

        raw_customer = (row.get("customer_id") or "").strip()
        if not raw_customer:
            skipped_existing += 1
            continue

        if tenant_id not in seen_tenant:
            await ensure_tenant(session, tenant_id)
            seen_tenant.add(tenant_id)
            # Existing external_tx_ids for this tenant, so a re-uploaded or overlapping
            # file tops up history instead of duplicating every transaction (duplicates
            # would inflate velocity features and skew the label balance).
            r = await session.execute(
                select(Transaction.external_tx_id).where(Transaction.tenant_id == tenant_id)
            )
            existing_tx.update((tenant_id, x) for x in r.scalars().all())

        key = (tenant_id, raw_customer)
        if key not in customer_ids:
            customer_ids[key] = await ensure_customer(
                session, tenant_id, derive_customer_id(tenant_id, raw_customer), raw_customer
            )
        customer_id = customer_ids[key]

        external_tx_id = row["external_tx_id"].strip()
        if (tenant_id, external_tx_id) in existing_tx:
            skipped_existing += 1
            continue
        existing_tx.add((tenant_id, external_tx_id))

        tx = Transaction(
            tenant_id=tenant_id,
            customer_id=customer_id,
            external_tx_id=external_tx_id,
            amount=Decimal(row.get("amount", 0) or "0"),
            currency=(row.get("currency") or "USD").strip()[:3],
            tx_timestamp=parse_ts(row.get("tx_timestamp", "")),
            merchant_category=(row.get("merchant_category") or "").strip() or None,
            merchant_name=(row.get("merchant_name") or "").strip() or None,
            merchant_id=(row.get("merchant_id") or row.get("merchant_category") or "").strip() or None,
            device_id=(row.get("device_id") or "").strip() or None,
            ip_address_hash=(row.get("ip_address_hash") or "").strip() or None,
            location_country=(row.get("location_country") or "").strip() or None,
            location_city=(row.get("location_city") or "").strip() or None,
            channel=(row.get("channel") or "").strip() or None,
            # The counterparty and the direction are what the network model is built on, and
            # both were being dropped on the floor here: the live /score endpoint accepts them,
            # the graph features read them off the table, but nothing carried them in from a
            # historical file. A tenant's back-book therefore arrived with no transfer edges at
            # all, so ring detection had nothing to work with until live traffic accumulated.
            counterparty_ref=(row.get("counterparty_ref") or "").strip() or None,
            direction=normalise_direction(row.get("direction")),
            status="PENDING",
        )
        session.add(tx)
        await session.flush()

        session.add(
            FraudOutcome(
                tenant_id=tenant_id,
                transaction_id=tx.id,
                classification=row["classification"].strip(),
                source=(row.get("source") or "").strip() or None,
                notes=(row.get("notes") or "").strip() or None,
            )
        )
        imported += 1
        if imported % 2000 == 0:
            print("Imported", imported, "transactions...")
    await session.commit()
    print(
        f"Imported {imported} transactions with outcomes "
        f"({skipped_existing} skipped as already present/unusable), "
        f"{len(customer_ids)} customers across {len(seen_tenant)} tenant(s)."
    )
    if imported == 0:
        print(
            "Nothing new was imported — every transaction in this file already exists. "
            "Training will run on the history already in the database."
        )


async def main() -> None:
    import argparse
    p = argparse.ArgumentParser(description="Import fraud training CSVs into DB")
    p.add_argument("--files", nargs="*", help="CSV paths under backend/app/ml/data or absolute")
    p.add_argument(
        "--tenant",
        help="Import every row for THIS tenant uuid, ignoring the file's tenant_id column. "
             "Needed for the shipped sample files, whose tenant_id names a tenant that only "
             "exists in the file.",
    )
    args = p.parse_args()
    if args.files:
        file_paths = [Path(f) if Path(f).is_absolute() else DATA_DIR / Path(f).name for f in args.files]
    else:
        file_paths = [DATA_DIR / f for f in DEFAULT_FILES]
    rows = load_rows(file_paths)
    if not rows:
        print("No rows to import. Check CSV paths and content.")
        sys.exit(1)
    print("Total rows to import:", len(rows))
    tenant_override = None
    if getattr(args, "tenant", None):
        try:
            tenant_override = uuid.UUID(args.tenant.strip())
        except ValueError:
            print(f"--tenant is not a UUID: {args.tenant!r}")
            sys.exit(1)
        print(f"Importing every row for tenant {tenant_override} (file tenant_id ignored)")
    async with AsyncSessionLocal() as session:
        await run_import(session, rows, tenant_override=tenant_override)
    print("Done. Run fraud training: FRAUD_TRAIN_MODE=real python -m app.ml.train")
    print("Or use Admin dashboard -> Trigger fraud train.")


if __name__ == "__main__":
    asyncio.run(main())
